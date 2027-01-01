"""Read and correct parsed receipts; every rejected request raises `ValueError`.

Private `_apply_*` helpers never open a transaction; each public write wraps exactly one.
"""

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import cast

from price_tracker.domain.models import (
    LineType,
    ParsedLine,
    ParsedReceipt,
    ParsedStore,
    ReceiptStatus,
    Unit,
)
from price_tracker.domain.money import parse_eur
from price_tracker.parsing.service import get_or_create_chain_product, now_utc, transaction
from price_tracker.parsing.stores import find_store
from price_tracker.parsing.validate import assess
from price_tracker.products.matching import backfill_base_quantities

type _Value = str | int | None


class ReviewNotFoundError(ValueError):
    """The receipt or line does not exist."""


class AcceptRefusedError(ValueError):
    """The receipt failed the checks; the message is the reason."""


class StaleReceiptError(ValueError):
    """The receipt changed since it was loaded."""


@dataclass(frozen=True)
class LineView:
    """One stored line; `name` is the linked chain product's name, if any."""

    line_id: int
    line_no: int
    line_type: LineType
    name: str | None
    raw_text: str
    article_no: str | None
    quantity_milli: int
    unit: Unit
    unit_price_cents: int | None
    line_total_cents: int


@dataclass(frozen=True)
class ReceiptView:
    """A receipt with its source file, store and lines."""

    id: int
    status: ReceiptStatus
    review_reason: str | None
    file_name: str
    archive_path: str
    media_type: str
    extraction_method: str
    page_count: int | None
    raw_text: str
    chain_code: str | None
    purchased_at: str | None
    total_cents: int | None
    store: ParsedStore | None
    updated_at: str
    lines: tuple[LineView, ...]


@dataclass(frozen=True)
class EditedLine:
    """Full desired state of a line; `line_id=None` adds a new one."""

    line_id: int | None
    line_type: LineType
    name: str | None
    article_no: str | None
    quantity_milli: int
    unit: Unit
    unit_price_cents: int | None
    line_total_cents: int


@dataclass(frozen=True)
class EditedReceipt:
    """Full desired state of a receipt; stored lines absent from `lines` are deleted."""

    chain_code: str | None
    purchased_at: str | None
    total_cents: int | None
    store: ParsedStore | None
    lines: tuple[EditedLine, ...]


@dataclass(frozen=True)
class SaveSummary:
    """What `save_receipt` changed."""

    receipt_id: int
    changed_fields: tuple[str, ...]
    added: int
    updated: int
    deleted: int
    accepted: bool


def parse_date(text: str) -> str:
    """Normalise an ISO date/time to the stored format.

    Raises:
        ValueError: If `text` is not ISO.
    """
    try:
        return datetime.fromisoformat(text).strftime("%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise ValueError("--date must be ISO, e.g. 2026-11-20T18:42") from None


def parse_amount(text: str) -> int:
    """Parse a euro amount into cents.

    Raises:
        ValueError: If `text` is not an amount.
    """
    try:
        return parse_eur(text)
    except ValueError:
        raise ValueError(f"Not an amount: {text!r} (use e.g. 12,34)") from None


def _receipt_row(conn: sqlite3.Connection, receipt_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM receipt WHERE id = ?", (receipt_id,)).fetchone()
    if row is None:
        raise ReviewNotFoundError(f"No receipt {receipt_id}")
    return cast(sqlite3.Row, row)


def _store(conn: sqlite3.Connection, store_id: int | None) -> ParsedStore | None:
    if store_id is None:
        return None
    r = conn.execute(
        "SELECT name, street, postal_code, city, country_code FROM store WHERE id = ?", (store_id,)
    ).fetchone()
    return ParsedStore(**dict(r))


def load_receipt(conn: sqlite3.Connection, receipt_id: int) -> ReceiptView:
    """Load one receipt for display or editing.

    Raises:
        ValueError: If the receipt does not exist.
    """
    r = _receipt_row(conn, receipt_id)
    src = conn.execute("SELECT * FROM source_file WHERE id = ?", (r["source_file_id"],)).fetchone()
    chain = conn.execute("SELECT code FROM chain WHERE id = ?", (r["chain_id"],)).fetchone()
    rows = conn.execute(
        "SELECT l.*, cp.raw_name FROM receipt_line l "
        "LEFT JOIN chain_product cp ON cp.id = l.chain_product_id "
        "WHERE l.receipt_id = ? ORDER BY l.line_no",
        (receipt_id,),
    ).fetchall()
    lines = tuple(
        LineView(
            line_id=ln["id"],
            line_no=ln["line_no"],
            line_type=LineType(ln["line_type"]),
            name=ln["raw_name"],
            raw_text=ln["raw_text"],
            article_no=ln["article_no"],
            quantity_milli=ln["quantity_milli"],
            unit=Unit(ln["quantity_unit"]),
            unit_price_cents=ln["unit_price_cents"],
            line_total_cents=ln["line_total_cents"],
        )
        for ln in rows
    )
    return ReceiptView(
        id=r["id"],
        status=ReceiptStatus(r["status"]),
        review_reason=r["review_reason"],
        file_name=src["original_name"],
        archive_path=src["archive_path"],
        media_type=src["media_type"],
        extraction_method=src["extraction_method"],
        page_count=src["page_count"],
        raw_text=src["raw_text"],
        chain_code=chain["code"] if chain else None,
        purchased_at=r["purchased_at"],
        total_cents=r["total_cents"],
        store=_store(conn, r["store_id"]),
        updated_at=r["updated_at"],
        lines=lines,
    )


def needs_review_ids(conn: sqlite3.Connection) -> list[int]:
    """Ids of the receipts waiting for review, oldest first."""
    rows = conn.execute("SELECT id FROM receipt WHERE status = 'needs_review' ORDER BY id")
    return [int(r["id"]) for r in rows.fetchall()]


def _touch(conn: sqlite3.Connection, receipt_id: int) -> None:
    """Recompute the lines sum and bump `updated_at` after an edit."""
    conn.execute(
        "UPDATE receipt SET lines_sum_cents = (SELECT COALESCE(SUM(line_total_cents), 0) "
        "FROM receipt_line WHERE receipt_id = ?), updated_at = ? WHERE id = ?",
        (receipt_id, now_utc(), receipt_id),
    )


def _apply_total(conn: sqlite3.Connection, receipt_id: int, total_cents: int | None) -> None:
    conn.execute("UPDATE receipt SET total_cents = ? WHERE id = ?", (total_cents, receipt_id))


def _apply_date(conn: sqlite3.Connection, receipt_id: int, purchased_at: str | None) -> None:
    stamp = None if purchased_at is None else parse_date(purchased_at)
    conn.execute("UPDATE receipt SET purchased_at = ? WHERE id = ?", (stamp, receipt_id))


def _apply_chain(conn: sqlite3.Connection, receipt_id: int, chain_code: str | None) -> None:
    chain_id = None
    if chain_code is not None:
        row = conn.execute("SELECT id FROM chain WHERE code = ?", (chain_code,)).fetchone()
        if row is None:
            raise ValueError(f"Unknown chain {chain_code!r}")
        chain_id = row["id"]
    conn.execute("UPDATE receipt SET chain_id = ? WHERE id = ?", (chain_id, receipt_id))
    if chain_id is None:
        return
    # products are per chain: move the item lines to the new chain's products
    stale = conn.execute(
        "SELECT l.id, l.quantity_unit, l.article_no, cp.raw_name FROM receipt_line l "
        "JOIN chain_product cp ON cp.id = l.chain_product_id "
        "WHERE l.receipt_id = ? AND l.line_type = 'item' AND cp.chain_id != ?",
        (receipt_id, chain_id),
    ).fetchall()
    for line in stale:
        cp_id = get_or_create_chain_product(
            conn,
            chain_id,
            line["raw_name"],
            line["quantity_unit"] == Unit.KG,
            line["article_no"] or None,
        )
        conn.execute(
            "UPDATE receipt_line SET chain_product_id = ? WHERE id = ?", (cp_id, line["id"])
        )
        _recompute_base(conn, line["id"])


def _apply_store(conn: sqlite3.Connection, receipt_id: int, store: ParsedStore) -> None:
    """Point the receipt at `store` without ever editing a store other receipts use."""
    r = _receipt_row(conn, receipt_id)
    chain_id, current_id = r["chain_id"], r["store_id"]
    if chain_id is None:
        raise ValueError("Set --chain before --store-city")
    current = conn.execute("SELECT * FROM store WHERE id = ?", (current_id,)).fetchone()
    same_chain = current is not None and current["chain_id"] == chain_id
    if same_chain and _store(conn, current_id) == store:
        return
    if store.street is None or store.postal_code is None:
        # a partial address identifies a shop only together with its city
        row = conn.execute(
            "SELECT id FROM store WHERE chain_id = ? AND street IS ? AND postal_code IS ? "
            "AND city IS ? ORDER BY id",
            (chain_id, store.street, store.postal_code, store.city),
        ).fetchone()
        hit = None if row is None else row["id"]
        if same_chain and (current["street"], current["postal_code"], current["city"]) == (
            store.street,
            store.postal_code,
            store.city,
        ):
            hit = None  # the address is unchanged, so keep the receipt's own store
    else:
        hit = find_store(conn, chain_id, store)
    if hit is not None and hit != current_id:
        conn.execute("UPDATE receipt SET store_id = ? WHERE id = ?", (hit, receipt_id))
        return
    values = (chain_id, store.name, store.street, store.postal_code, store.city, store.country_code)
    shared = (
        current is not None
        and conn.execute(
            "SELECT 1 FROM receipt WHERE store_id = ? AND id != ?", (current_id, receipt_id)
        ).fetchone()
        is not None
    )
    if current is not None and not shared:
        conn.execute(
            "UPDATE store SET chain_id = ?, name = ?, street = ?, postal_code = ?, city = ?, "
            "country_code = ? WHERE id = ?",
            (*values, current_id),
        )
        return
    if (
        same_chain
        and store.street is not None
        and store.postal_code is not None
        and (current["street"], current["postal_code"]) == (store.street, store.postal_code)
    ):
        # UNIQUE(chain_id, street, postal_code) rules out a private copy
        raise ValueError("Other receipts use this store; change its street or postal code too")
    cur = conn.execute(
        "INSERT INTO store (chain_id, name, street, postal_code, city, country_code) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        values,
    )
    conn.execute("UPDATE receipt SET store_id = ? WHERE id = ?", (cur.lastrowid, receipt_id))


def set_header(
    conn: sqlite3.Connection,
    receipt_id: int,
    *,
    total_cents: int | None = None,
    purchased_at: str | None = None,
    chain_code: str | None = None,
    store: ParsedStore | None = None,
) -> None:
    """Correct header fields; `None` leaves a field unchanged.

    Raises:
        ValueError: If the receipt is missing or a value is rejected.
    """
    with transaction(conn):
        _receipt_row(conn, receipt_id)
        if total_cents is not None:
            _apply_total(conn, receipt_id, total_cents)
        if purchased_at is not None:
            _apply_date(conn, receipt_id, purchased_at)
        if chain_code is not None:
            _apply_chain(conn, receipt_id, chain_code)
        if store is not None:
            _apply_store(conn, receipt_id, store)
        _touch(conn, receipt_id)


def set_store(conn: sqlite3.Connection, receipt_id: int, store: ParsedStore) -> None:
    """Set the receipt's store address (the receipt needs a chain).

    Raises:
        ValueError: If the receipt is missing, has no chain, or the store cannot be changed.
    """
    set_header(conn, receipt_id, store=store)


def _recompute_base(conn: sqlite3.Connection, line_id: int) -> None:
    """Drop the line's stale base quantity and recompute it for its product."""
    conn.execute("UPDATE receipt_line SET base_quantity_milli = NULL WHERE id = ?", (line_id,))
    cp_id = conn.execute(
        "SELECT chain_product_id FROM receipt_line WHERE id = ?", (line_id,)
    ).fetchone()["chain_product_id"]
    if cp_id is not None:
        backfill_base_quantities(conn, cp_id)


def _rename(conn: sqlite3.Connection, receipt_id: int, line_id: int, name: str | None) -> None:
    """Relink an item line to the product `name`; other lines only keep the text."""
    line = conn.execute(
        "SELECT line_type, quantity_unit, article_no FROM receipt_line WHERE id = ?", (line_id,)
    ).fetchone()
    cp_id = None
    if line["line_type"] != LineType.ITEM:
        if name is not None:
            conn.execute("UPDATE receipt_line SET raw_text = ? WHERE id = ?", (name, line_id))
    elif name is not None:
        chain_id = _receipt_row(conn, receipt_id)["chain_id"]
        if chain_id is None:
            raise ValueError("Set --chain before renaming items")
        # no article number in the lookup: it would re-find the product being renamed
        cp_id = get_or_create_chain_product(conn, chain_id, name, line["quantity_unit"] == Unit.KG)
        conn.execute(
            "UPDATE chain_product SET article_no = COALESCE(article_no, ?) WHERE id = ?",
            (line["article_no"] or None, cp_id),
        )
    conn.execute("UPDATE receipt_line SET chain_product_id = ? WHERE id = ?", (cp_id, line_id))


def _apply_line(
    conn: sqlite3.Connection, receipt_id: int, line_id: int, changes: Mapping[str, _Value]
) -> None:
    """Write the changed columns of one line; the key `name` relinks the product."""
    for column in (
        "line_total_cents",
        "quantity_milli",
        "quantity_unit",
        "line_type",
        "article_no",
        "unit_price_cents",
    ):
        if column in changes:
            # `column` comes from the fixed tuple above, never from input
            conn.execute(
                f"UPDATE receipt_line SET {column} = ? WHERE id = ?",  # noqa: S608
                (changes[column], line_id),
            )
    if "name" in changes:
        name = changes["name"]
        _rename(conn, receipt_id, line_id, None if name is None else str(name))
    if changes.keys() & {"quantity_milli", "quantity_unit", "line_type", "name"}:
        _recompute_base(conn, line_id)


def _apply_add(conn: sqlite3.Connection, receipt_id: int, line: EditedLine) -> int:
    """Insert a manual line after the last one; return its line number."""
    chain_id = _receipt_row(conn, receipt_id)["chain_id"]
    line_no: int = conn.execute(
        "SELECT COALESCE(MAX(line_no), 0) + 1 AS n FROM receipt_line WHERE receipt_id = ?",
        (receipt_id,),
    ).fetchone()["n"]
    unit = Unit(line.unit)
    article_no = line.article_no or None
    cp_id = None
    if LineType(line.line_type) is LineType.ITEM and chain_id is not None and line.name:
        cp_id = get_or_create_chain_product(conn, chain_id, line.name, unit is Unit.KG, article_no)
    cur = conn.execute(
        "INSERT INTO receipt_line (receipt_id, line_no, raw_text, line_type, chain_product_id, "
        "article_no, quantity_milli, quantity_unit, unit_price_cents, line_total_cents) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            receipt_id,
            line_no,
            f"{line.name or ''} (manual)".lstrip(),
            LineType(line.line_type).value,
            cp_id,
            article_no,
            line.quantity_milli,
            unit.value,
            line.unit_price_cents,
            line.line_total_cents,
        ),
    )
    _recompute_base(conn, int(cur.lastrowid or 0))
    return line_no


def _apply_delete(conn: sqlite3.Connection, receipt_id: int, line_no: int) -> None:
    conn.execute(
        "UPDATE receipt_line SET applies_to_line_no = NULL "
        "WHERE receipt_id = ? AND applies_to_line_no = ?",
        (receipt_id, line_no),
    )
    cur = conn.execute(
        "DELETE FROM receipt_line WHERE receipt_id = ? AND line_no = ?", (receipt_id, line_no)
    )
    if cur.rowcount == 0:
        raise ReviewNotFoundError(f"No line {line_no}")


def update_line(
    conn: sqlite3.Connection,
    receipt_id: int,
    line_no: int,
    *,
    total_cents: int | None = None,
    quantity_milli: int | None = None,
    unit: Unit | None = None,
    line_type: LineType | None = None,
    name: str | None = None,
    article_no: str | None = None,
    unit_price_cents: int | None = None,
) -> None:
    """Correct one line; `None` leaves a field unchanged.

    Raises:
        ValueError: If the receipt or line is missing or a value is rejected.
    """
    given: dict[str, _Value] = {
        "line_total_cents": total_cents,
        "quantity_milli": quantity_milli,
        "quantity_unit": None if unit is None else Unit(unit).value,
        "line_type": None if line_type is None else LineType(line_type).value,
        "article_no": article_no,
        "unit_price_cents": unit_price_cents,
        "name": name,
    }
    with transaction(conn):
        _receipt_row(conn, receipt_id)
        row = conn.execute(
            "SELECT id FROM receipt_line WHERE receipt_id = ? AND line_no = ?",
            (receipt_id, line_no),
        ).fetchone()
        if row is None:
            raise ReviewNotFoundError(f"No line {line_no} on receipt {receipt_id}")
        changes: dict[str, _Value] = {k: v for k, v in given.items() if v is not None}
        if changes.get("article_no") == "":
            changes["article_no"] = None  # an empty article number clears the field
        _apply_line(conn, receipt_id, row["id"], changes)
        _touch(conn, receipt_id)


def add_line(
    conn: sqlite3.Connection,
    receipt_id: int,
    *,
    name: str,
    total_cents: int,
    quantity_milli: int = 1000,
    unit: Unit = Unit.PC,
    article_no: str | None = None,
    unit_price_cents: int | None = None,
) -> int:
    """Add a missing item line and return its line number.

    Raises:
        ValueError: If the receipt is missing or a value is rejected.
    """
    line = EditedLine(
        None,
        LineType.ITEM,
        name,
        article_no,
        quantity_milli,
        unit,
        unit_price_cents,
        total_cents,
    )
    with transaction(conn):
        _receipt_row(conn, receipt_id)
        line_no = _apply_add(conn, receipt_id, line)
        _touch(conn, receipt_id)
    return line_no


def delete_line(conn: sqlite3.Connection, receipt_id: int, line_no: int) -> None:
    """Delete a line; discounts that pointed at it become unlinked.

    Raises:
        ValueError: If the receipt or line is missing.
    """
    with transaction(conn):
        _receipt_row(conn, receipt_id)
        _apply_delete(conn, receipt_id, line_no)
        _touch(conn, receipt_id)


def _apply_accept(conn: sqlite3.Connection, receipt_id: int, *, force: bool) -> None:
    r = _receipt_row(conn, receipt_id)
    lines = conn.execute(
        "SELECT line_no, raw_text, line_type, line_total_cents FROM receipt_line "
        "WHERE receipt_id = ?",
        (receipt_id,),
    ).fetchall()
    probe = ParsedReceipt(
        chain_code=None,
        store=None,
        purchased_at=datetime.fromisoformat(r["purchased_at"]) if r["purchased_at"] else None,
        total_cents=r["total_cents"],
        lines=tuple(
            ParsedLine(
                ln["line_no"], ln["raw_text"], LineType(ln["line_type"]), ln["line_total_cents"]
            )
            for ln in lines
        ),
        confidence=1.0,
    )
    status, reason = assess(probe, None)
    if status is not ReceiptStatus.PARSED and not force:
        raise AcceptRefusedError(reason)
    conn.execute(
        "UPDATE receipt SET status = 'confirmed', review_reason = NULL, updated_at = ? "
        "WHERE id = ?",
        (now_utc(), receipt_id),
    )


def accept(conn: sqlite3.Connection, receipt_id: int, *, force: bool = False) -> None:
    """Confirm a receipt after re-checking it.

    Raises:
        ValueError: If the receipt is missing, or a check fails and `force` is not set.
    """
    with transaction(conn):
        _apply_accept(conn, receipt_id, force=force)


def _prune_chain_products(conn: sqlite3.Connection, ids: set[int]) -> None:
    """Delete those products that nothing refers to and nobody has classified."""
    conn.executemany(
        "DELETE FROM chain_product WHERE id = ? AND canonical_product_id IS NULL "
        "AND ean IS NULL AND category_id IS NULL AND match_source IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM receipt_line l WHERE l.chain_product_id = chain_product.id) "
        "AND NOT EXISTS (SELECT 1 FROM match_rejection m "
        "WHERE m.chain_product_id = chain_product.id)",
        [(i,) for i in ids],
    )


def _linked_products(conn: sqlite3.Connection, receipt_id: int) -> set[int]:
    """Ids of the chain products the receipt's lines point at."""
    rows = conn.execute(
        "SELECT chain_product_id FROM receipt_line "
        "WHERE receipt_id = ? AND chain_product_id IS NOT NULL",
        (receipt_id,),
    ).fetchall()
    return {int(r["chain_product_id"]) for r in rows}


def _line_changes(old: LineView, new: EditedLine) -> dict[str, _Value]:
    """Columns of `old` that `new` changes."""
    pairs: tuple[tuple[str, _Value, _Value], ...] = (
        ("line_total_cents", old.line_total_cents, new.line_total_cents),
        ("quantity_milli", old.quantity_milli, new.quantity_milli),
        ("quantity_unit", old.unit, Unit(new.unit).value),
        ("line_type", old.line_type, LineType(new.line_type).value),
        ("article_no", old.article_no, new.article_no or None),
        ("unit_price_cents", old.unit_price_cents, new.unit_price_cents),
    )
    changes = {column: after for column, before, after in pairs if before != after}
    name = new.name or None
    # a non-item line has no product, so its text is what an editor shows as the name
    unchanged_text = new.line_type is not LineType.ITEM and name == old.raw_text.strip()
    if name != old.name and not unchanged_text:
        changes["name"] = name
    return changes


def _save_header(
    conn: sqlite3.Connection, view: ReceiptView, edited: EditedReceipt
) -> tuple[str, ...]:
    """Apply the header differences and return the changed field names."""
    changed: list[str] = []
    if edited.total_cents != view.total_cents:
        _apply_total(conn, view.id, edited.total_cents)
        changed.append("total_cents")
    stamp = parse_date(edited.purchased_at) if edited.purchased_at else None
    if stamp != view.purchased_at:
        _apply_date(conn, view.id, stamp)
        changed.append("purchased_at")
    if edited.chain_code != view.chain_code:
        _apply_chain(conn, view.id, edited.chain_code)
        changed.append("chain_code")
    store = edited.store
    if store is not None and replace(store, country_code="DE") == ParsedStore():
        store = None if view.store is None else store
    if store != view.store:
        changed.append("store")
        if store is None:
            conn.execute("UPDATE receipt SET store_id = NULL WHERE id = ?", (view.id,))
        else:
            _apply_store(conn, view.id, store)
    elif store is not None and "chain_code" in changed and edited.chain_code is not None:
        _apply_store(conn, view.id, store)  # a store belongs to one chain
    return tuple(changed)


def save_receipt(
    conn: sqlite3.Connection,
    receipt_id: int,
    edited: EditedReceipt,
    expected_updated_at: str,
    *,
    accept: bool = False,
) -> SaveSummary:
    """Apply the difference between the stored receipt and `edited` in one transaction.

    Args:
        conn: Open database connection.
        receipt_id: Receipt to save.
        edited: Full desired state; stored lines it does not list are deleted.
        expected_updated_at: `updated_at` of the view the edit started from.
        accept: Also confirm the receipt; a failed check rolls the whole save back.

    Raises:
        StaleReceiptError: If the receipt changed since it was loaded.
        ValueError: If the receipt is missing or the edit is rejected.
    """
    with transaction(conn):
        view = load_receipt(conn, receipt_id)
        if view.updated_at != expected_updated_at:
            raise StaleReceiptError(f"Receipt {receipt_id} changed since it was loaded; reload it")
        stored = {ln.line_id: ln for ln in view.lines}
        kept = [ln.line_id for ln in edited.lines if ln.line_id is not None]
        if len(kept) != len(set(kept)) or not stored.keys() >= set(kept):
            raise ValueError(f"Unknown or repeated line id on receipt {receipt_id}")
        products = _linked_products(conn, receipt_id)
        changed = _save_header(conn, view, edited)
        # a chain change links new products that a later rename or delete may abandon
        products |= _linked_products(conn, receipt_id)
        removed = [ln for line_id, ln in stored.items() if line_id not in kept]
        for old in removed:
            _apply_delete(conn, receipt_id, old.line_no)
        added = updated = 0
        for new in edited.lines:
            if new.line_id is None:
                _apply_add(conn, receipt_id, new)
                added += 1
            elif changes := _line_changes(stored[new.line_id], new):
                _apply_line(conn, receipt_id, new.line_id, changes)
                updated += 1
        _touch(conn, receipt_id)
        _prune_chain_products(conn, products)
        if accept:
            _apply_accept(conn, receipt_id, force=False)
    return SaveSummary(receipt_id, changed, added, updated, len(removed), accept)
