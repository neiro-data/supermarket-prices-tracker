"""Conversion between stored receipts and the editable strings of the review window."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from price_tracker.domain.models import LineType, ParsedStore, Unit
from price_tracker.domain.money import format_eur
from price_tracker.review.service import (
    EditedLine,
    EditedReceipt,
    LineView,
    ReceiptView,
    parse_amount,
    parse_date,
)

STORE_FIELDS = {
    "store_name": "name",
    "street": "street",
    "postal_code": "postal_code",
    "city": "city",
    "country_code": "country_code",
}
_QTY_RE = re.compile(r"-?[0-9]+(?:[.,][0-9]{1,3})?")
# cells that make a new row count as filled in; `type`, `qty` and `unit` have defaults
_CONTENT = ("name", "unit_price", "total", "article_no")


@dataclass(frozen=True)
class FieldError:
    """A rejected value; `row` is the 0-based table row, or None for a header field."""

    row: int | None
    field: str
    message: str


def _amount(cents: int | None) -> str:
    return "" if cents is None else format_eur(cents).removesuffix(" €")


def _quantity(milli: int) -> str:
    whole, rest = divmod(abs(milli), 1000)
    decimals = f",{rest:03d}".rstrip("0") if rest else ""
    return f"{'-' if milli < 0 else ''}{whole}{decimals}"


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _is_blank(row: dict[str, object]) -> bool:
    return _line_id(row) is None and not any(_text(row.get(k)) for k in _CONTENT)


def _line_id(row: dict[str, object]) -> int | None:
    value = row.get("line_id")
    # the data editor turns ids into floats (NaN when missing) next to added rows
    if not isinstance(value, int | float) or value != value:
        return None
    return int(value)


def header_from_view(view: ReceiptView) -> dict[str, str]:
    """The header fields of `view` as editable strings."""
    store = view.store
    header = {
        "chain_code": view.chain_code or "",
        "purchased_at": view.purchased_at or "",
        "total": _amount(view.total_cents),
    }
    for key, attr in STORE_FIELDS.items():
        header[key] = "" if store is None else getattr(store, attr) or ""
    return header


def lines_to_rows(lines: Sequence[LineView]) -> list[dict[str, object]]:
    """One table row per line; `line_id` ties a row to its stored line."""
    return [
        {
            "line_id": ln.line_id,
            "type": ln.line_type.value,
            # a non-item line has no product, so its text stands in for the name
            "name": ln.name or ("" if ln.line_type is LineType.ITEM else ln.raw_text.strip()),
            "qty": _quantity(ln.quantity_milli),
            "unit": ln.unit.value,
            "unit_price": _amount(ln.unit_price_cents),
            "total": _amount(ln.line_total_cents),
            "article_no": ln.article_no or "",
            "source": ln.raw_text.strip(),
        }
        for ln in lines
    ]


def placeholder_row() -> dict[str, object]:
    """A blank row carrying every column, so an empty table can still be filled in."""
    return {
        "line_id": None,
        "type": LineType.ITEM.value,
        "name": "",
        "qty": "1",
        "unit": Unit.PC.value,
        "unit_price": "",
        "total": "",
        "article_no": "",
        "source": "",
    }


def check_names(
    edited: EditedReceipt, lines: Sequence[LineView], rows: list[dict[str, object]]
) -> tuple[EditedReceipt, list[str]]:
    """Handle the names of stored lines that have no product.

    A non-item line retyped as `item` must not turn its prefilled receipt text into a new
    product, and the text of a non-item line cannot be cleared.

    Returns:
        The receipt to save, and a notice for each affected table row.
    """
    stored = {ln.line_id: ln for ln in lines}
    numbers = {_line_id(row): number for number, row in enumerate(rows, 1)}
    checked: list[EditedLine] = []
    notices: list[str] = []
    for new in edited.lines:
        old = None if new.line_id is None else stored[new.line_id]
        if old is not None and old.name is None:
            row = numbers[new.line_id]
            text = old.raw_text.strip()
            if old.line_type is not LineType.ITEM:
                if new.line_type is LineType.ITEM and new.name in (None, text):
                    new = replace(new, name=None)
                    notices.append(
                        f"Row {row}: item without a product; type a product name to link one."
                    )
                elif new.line_type is not LineType.ITEM and new.name is None and text:
                    notices.append(
                        f"Row {row}: the name of a non-item line cannot be cleared; "
                        "the receipt text is kept."
                    )
        checked.append(new)
    return replace(edited, lines=tuple(checked)), notices


def _row_to_line(index: int, row: dict[str, object], errors: list[FieldError]) -> EditedLine | None:
    before = len(errors)

    def fail(field: str, message: str) -> None:
        errors.append(FieldError(index, field, message))

    line_type, unit = LineType.ITEM, Unit.PC
    try:
        line_type = LineType(_text(row.get("type")) or LineType.ITEM)
    except ValueError:
        fail("type", f"Unknown line type: {row.get('type')!r}")
    try:
        unit = Unit(_text(row.get("unit")) or Unit.PC)
    except ValueError:
        fail("unit", "Unit must be pc, kg or l")

    qty = _text(row.get("qty")) or "1"
    quantity_milli = 0
    if _QTY_RE.fullmatch(qty):
        quantity_milli = round(float(qty.replace(",", ".")) * 1000)
    else:
        fail("qty", f"Not a quantity: {qty!r} (use e.g. 2 or 0,566)")

    unit_price: int | None = None
    total = 0
    try:
        if text := _text(row.get("unit_price")):
            unit_price = parse_amount(text)
    except ValueError as e:
        fail("unit_price", str(e))
    try:
        total = parse_amount(_text(row.get("total")))
    except ValueError as e:
        fail("total", str(e))

    if len(errors) > before:
        return None
    return EditedLine(
        line_id=_line_id(row),
        line_type=line_type,
        name=_text(row.get("name")) or None,
        article_no=_text(row.get("article_no")) or None,
        quantity_milli=quantity_milli,
        unit=unit,
        unit_price_cents=unit_price,
        line_total_cents=total,
    )


def rows_to_edited(
    header: dict[str, str], rows: list[dict[str, object]]
) -> tuple[EditedReceipt | None, list[FieldError]]:
    """Parse the edited strings; the receipt is None if any value is rejected.

    Added rows with no content are ignored.
    """
    errors: list[FieldError] = []
    total: int | None = None
    if text := header.get("total", "").strip():
        try:
            total = parse_amount(text)
        except ValueError as e:
            errors.append(FieldError(None, "total", str(e)))
    purchased_at: str | None = None
    if text := header.get("purchased_at", "").strip():
        try:
            purchased_at = parse_date(text)
        except ValueError:
            errors.append(
                FieldError(None, "purchased_at", "Date must be ISO, e.g. 2026-11-20T18:42")
            )
    values = {attr: header.get(key, "").strip() or None for key, attr in STORE_FIELDS.items()}
    country = values.pop("country_code") or "DE"
    lines = [_row_to_line(i, row, errors) for i, row in enumerate(rows) if not _is_blank(row)]
    if errors:
        return None, errors
    edited = EditedReceipt(
        chain_code=header.get("chain_code") or None,
        purchased_at=purchased_at,
        total_cents=total,
        store=ParsedStore(country_code=country, **values),
        lines=tuple(ln for ln in lines if ln is not None),
    )
    return edited, []


def sum_check(rows: list[dict[str, object]], total_cents: int | None) -> tuple[int, bool]:
    """Sum of the readable line totals, and whether it equals `total_cents`."""
    total = 0
    for row in rows:
        try:
            total += parse_amount(_text(row.get("total")))
        except ValueError:
            continue
    return total, total == total_cents
