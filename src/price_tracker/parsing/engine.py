"""Line-by-line receipt parser shared by all chain profiles (differences are options)."""

import re
from dataclasses import dataclass
from typing import Literal

from price_tracker.domain.models import (
    LineType,
    ParsedLine,
    ParsedReceipt,
    Unit,
)
from price_tracker.domain.money import parse_eur
from price_tracker.parsing.common import (
    QTY_RE,
    WEIGHT_RE,
    classify_line,
    find_payment_amount,
    find_total,
    fold,
    is_postal_line,
    is_stop_line,
    parse_date,
    parse_store_address,
    payment_method,
    trailing_price,
)


@dataclass(frozen=True, slots=True)
class ProfileOptions:
    """Where weight / quantity detail lines sit relative to their item line.

    `article_re` matches the leading article number of an item line. Setting it
    switches on price recovery.
    """

    weight_detail: Literal["after", "before"] = "after"
    qty_detail: Literal["after", "before"] = "after"
    article_re: re.Pattern[str] | None = None


@dataclass(frozen=True, slots=True)
class _Detail:
    qty_milli: int
    unit: Unit
    unit_price_cents: int
    kind: Literal["weight", "qty"]
    rest: str  # line text without the matched detail


@dataclass(slots=True)
class _Entry:
    """Provisional line in text order; `cents is None` marks an unpriced article line."""

    idx: int  # index of the text line
    raw: str
    name: str
    cents: int | None
    vat: str | None = None
    detail: _Detail | None = None
    note: str | None = None
    # Weight line following this entry that is not (yet) attached, and its text index.
    weight: tuple[int, _Detail] | None = None


@dataclass(frozen=True, slots=True)
class _Repair:
    entry: _Entry
    cents: int
    note: str
    failure: str  # wording when the repair is rejected
    name: str | None = None
    vat: str | None = None
    detail: _Detail | None = None


_LOST_COMMA_RE = re.compile(r"(?<![\d,.])(\d{3,4})\s*([A-D])$")
# ASCII hyphen, U+2010-U+2015 and the minus sign: a possible minus, not plain OCR noise.
_DASHES = frozenset("-\u2212" + "".join(map(chr, range(0x2010, 0x2016))))
_HEADER_LINES = 15
_DETAIL_LINE_TYPES = (LineType.ITEM, LineType.DEPOSIT, LineType.DEPOSIT_RETURN)


def _expected_cents(det: _Detail) -> int:
    return (det.qty_milli * det.unit_price_cents + 500) // 1000


def _fits(det: _Detail, cents: int) -> bool:
    return abs(_expected_cents(det) - abs(cents)) <= 1


def _one_digit_apart(a: int, b: int) -> bool:
    x, y = str(a), str(b)
    return len(x) == len(y) and sum(p != q for p, q in zip(x, y, strict=True)) == 1


def _amount(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    euros, rest = divmod(abs(cents), 100)
    return f"{sign}{euros},{rest:02d}"


def _line_sum(entries: list[_Entry]) -> int:
    return sum(e.cents for e in entries if e.cents is not None)


def _repair_for(entry: _Entry) -> _Repair | None:
    """Candidate repair that is only trustworthy if the whole receipt then balances."""
    if entry.cents is None:
        m = _LOST_COMMA_RE.search(entry.name)
        if m is None:
            return None
        return _Repair(
            entry,
            int(m[1]),
            "decimal comma restored",
            "decimal comma not restored",
            name=entry.name[: m.start()].rstrip(" ~-\u2014:"),
            vat=m[2],
        )
    if "pfand" in fold(entry.name) and abs(entry.cents) >= 10_000:
        cents = abs(entry.cents) % 1000
        return _Repair(
            entry,
            cents if entry.cents > 0 else -cents,
            f"deposit price repaired (read {_amount(entry.cents)})",
            "deposit price not repaired",
        )
    if (
        entry.detail is None  # a proven price is never "corrected"
        and entry.weight is not None
        and classify_line(entry.name, entry.cents) is LineType.ITEM
    ):
        det = entry.weight[1]
        expected = _expected_cents(det)
        if _one_digit_apart(expected, entry.cents):
            return _Repair(
                entry,
                expected,
                f"price corrected from weight line (read {_amount(entry.cents)})",
                "price not corrected from weight line",
                detail=det,
            )
    return None


def _recover(entries: list[_Entry], target: int | None, unmatched: set[int]) -> list[str]:
    """Recover lost prices in place; returns notes for rejected repairs.

    A weight line directly under an unpriced article line is local evidence and always
    applied. All other repairs are applied together, and only if the sum then equals
    `target` exactly.
    """
    for entry in entries:
        if entry.cents is None and entry.weight is not None:
            det = entry.weight[1]
            entry.cents, entry.detail = _expected_cents(det), det
            entry.note = "price recovered from weight line"

    current = _line_sum(entries)
    if current == target:
        return []
    repairs = [r for e in entries if (r := _repair_for(e)) is not None]
    repaired = current + sum(r.cents - (r.entry.cents or 0) for r in repairs)
    if repaired != target:
        return [f"text line {r.entry.idx + 1}: {r.failure} (sum does not balance)" for r in repairs]
    for r in repairs:
        r.entry.cents, r.entry.note = r.cents, r.note
        if r.name is not None:
            r.entry.name = r.name
        if r.vat is not None:
            r.entry.vat = r.vat
        if r.detail is not None and r.entry.weight is not None:
            r.entry.detail = r.detail
            unmatched.discard(r.entry.weight[0])
    return []


def _build_lines(entries: list[_Entry]) -> tuple[tuple[ParsedLine, ...], list[str]]:
    """Number the priced entries, link discounts and collect the repair notes."""
    lines: list[ParsedLine] = []
    notes: list[str] = []
    last_item: int | None = None
    for e in entries:
        if e.cents is None:
            continue
        line_no = len(lines) + 1
        ltype = classify_line(e.name, e.cents)
        det = e.detail
        lines.append(
            ParsedLine(
                line_no,
                e.raw,
                ltype,
                e.cents,
                det.qty_milli if det else 1000,
                det.unit if det else Unit.PC,
                det.unit_price_cents if det else None,
                e.vat,
                applies_to_line_no=last_item if ltype is LineType.DISCOUNT else None,
                name=e.name,
                note=e.note,
            )
        )
        if e.note is not None:
            notes.append(f"line {line_no}: {e.note}")
        if ltype is LineType.ITEM:
            last_item = line_no
    return tuple(lines), notes


def _unread_articles(entries: list[_Entry], article_re: re.Pattern[str]) -> list[_Entry]:
    """Unpriced entries that are real articles rather than header lines.

    In the header (above the first priced line), a `12345 City` line and a line
    without letters after its number are not articles.
    """
    first_priced = next((e.idx for e in entries if e.cents is not None), None)
    unread: list[_Entry] = []
    for e in entries:
        m = article_re.match(e.name)
        if e.cents is not None or m is None:
            continue
        in_header = e.idx < _HEADER_LINES and (first_priced is None or e.idx < first_priced)
        has_letters = any(c.isalpha() for c in e.name[m.end() :])
        if not (in_header and (is_postal_line(e.raw) or not has_letters)):
            unread.append(e)
    return unread


def _is_negative_label(name: str, cents: int) -> bool:
    """Whether `name` labels a deposit return or discount, so its amount may be negative."""
    return (
        classify_line(name, cents) is LineType.DEPOSIT_RETURN
        or classify_line(name, 0) is LineType.DISCOUNT
    )


def _takes_noisy_price(entry: _Entry, noise: str, cents: int) -> bool:
    """Whether a price preceded only by punctuation belongs to the unpriced `entry`.

    A dash may be a minus sign, so it counts as noise only if the label allows a
    negative amount or the entry's weight line proves the amount.
    """
    if cents < 0:
        return _is_negative_label(entry.name, cents)
    if not any(ch in _DASHES for ch in noise):
        return True
    if _is_negative_label(entry.name, -cents):
        return False
    return entry.weight is not None and _fits(entry.weight[1], cents)


def match_detail(text: str) -> _Detail | None:
    m = WEIGHT_RE.search(text)
    if m is not None:
        qty = int(m.group(1).replace(",", ""))
        return _Detail(
            qty, Unit.KG, parse_eur(m.group(2)), "weight", (text[: m.start()] + text[m.end() :])
        )
    m = QTY_RE.search(text)
    if m is not None:
        return _Detail(
            int(m.group(1)) * 1000,
            Unit.PC,
            parse_eur(m.group(2)),
            "qty",
            text[: m.start()] + text[m.end() :],
        )
    return None


def item_section_end(lines: list[str], total: tuple[int, int] | None) -> int:
    """Index of the first line after the item section (stop line or total line)."""
    end = len(lines)
    for i, ln in enumerate(lines):
        if is_stop_line(ln):
            end = min(end, i)
            break
    if total is not None:
        end = min(end, total[0])
    return end


def parse_receipt(
    text: str, chain_code: str | None, profile: str, options: ProfileOptions
) -> ParsedReceipt:
    """Parse receipt text into items, discounts and deposits plus header metadata."""
    lines = text.splitlines()
    total = find_total(lines)
    end = item_section_end(lines, total)

    entries: list[_Entry] = []
    unmatched: set[int] = set()  # text indices of detail lines that fit no line
    pending_name: str | None = None
    pending_detail: tuple[int, _Detail] | None = None
    previous = -1  # index of the previous non-blank line

    def add(idx: int, raw: str, name: str, cents: int, vat: str | None) -> _Entry:
        entry = _Entry(idx, raw, name, cents, vat)
        entries.append(entry)
        return entry

    def attach(entry: _Entry, idx: int, det: _Detail) -> None:
        """Attach a detail line to a priced entry if the arithmetic proves it.

        The first detail of an entry wins; any later one stays unmatched.
        """
        if (
            entry.cents is not None
            and entry.detail is None
            and classify_line(entry.name, entry.cents) in _DETAIL_LINE_TYPES
        ):
            if _fits(det, entry.cents):
                entry.detail = det
                return
            if det.kind == "weight":
                entry.weight = (idx, det)
        unmatched.add(idx)

    def discard_pending() -> None:
        """Drop the pending "before" detail, recording it as unmatched."""
        nonlocal pending_detail
        if pending_detail is not None:
            unmatched.add(pending_detail[0])
            pending_detail = None

    def take_article(name: str) -> _Entry | None:
        """Remove the unpriced article entry whose name the current line consumes."""
        if entries and entries[-1].cents is None and entries[-1].name == name:
            return entries.pop()
        return None

    for idx, raw in enumerate(lines[:end]):
        s = raw.strip()
        if not s:
            continue
        above, previous = previous, idx
        det = match_detail(s)
        if det is not None:
            price = trailing_price(det.rest)
            if price is not None:  # detail + total on one line (name on previous line)
                name = pending_name or det.rest[: price.start].strip() or "?"
                article = take_article(pending_name) if pending_name is not None else None
                entry = add(idx, raw, name, price.cents, price.vat_code)
                if classify_line(name, price.cents) is LineType.ITEM:
                    entry.detail = det
                if article is not None and article.weight is not None:
                    attach(entry, *article.weight)
                discard_pending()
                pending_name = None
            elif (
                options.weight_detail if det.kind == "weight" else options.qty_detail
            ) == "before":
                discard_pending()
                pending_detail = (idx, det)
            elif not entries:
                unmatched.add(idx)
            elif entries[-1].cents is not None:
                attach(entries[-1], idx, det)
            elif det.kind == "weight" and entries[-1].idx == above:
                entries[-1].weight = (idx, det)
            else:
                unmatched.add(idx)
            continue
        price = trailing_price(s)
        if price is None:
            pending_name = s
            if options.article_re is not None and options.article_re.match(s):
                entries.append(_Entry(idx, raw, s, None))
                discard_pending()
            continue
        name = s[: price.start].strip()
        article = None
        if not name:
            name = pending_name or "?"
            # A negative amount belongs to an article only if its label says so.
            if price.cents >= 0 or _is_negative_label(name, price.cents):
                article = take_article(name)
            elif entries and entries[-1].cents is None and entries[-1].name == name:
                name = "?"
        elif (
            pending_name is not None
            and not any(ch.isalnum() for ch in name)
            and entries
            and entries[-1].cents is None
            and entries[-1].name == pending_name
            and _takes_noisy_price(entries[-1], name, price.cents)
        ):
            # OCR punctuation noise before the price of the pending article
            article = entries.pop()
            name = article.name
        entry = add(idx, raw, name, price.cents, price.vat_code)
        if pending_detail is not None:
            attach(entry, *pending_detail)
        if article is not None and article.weight is not None:
            attach(entry, *article.weight)
        pending_detail = None
        pending_name = None
    discard_pending()

    recovery = options.article_re is not None
    printed = total[1] if total else None
    payment = find_payment_amount(lines) if recovery else None
    rejected: list[str] = []
    if recovery:
        rejected = _recover(entries, printed if printed is not None else payment, unmatched)
    parsed, notes = _build_lines(entries)
    notes += rejected
    if options.article_re is not None:
        notes += [
            f"text line {e.idx + 1}: no price read for article {e.name!r}"
            for e in _unread_articles(entries, options.article_re)
        ]
    notes += [f"weight/quantity line {i + 1} matches no item" for i in sorted(unmatched)]

    tail = lines[end:]
    purchased_at = parse_date(text)
    store = parse_store_address(lines)
    lines_sum = sum(p.line_total_cents for p in parsed)
    total_cents = printed
    warnings: list[str] = []
    confidence = 1.0
    if printed is None:
        warnings.append("no total line found")
        if payment is not None and payment == lines_sum:
            total_cents = payment
            notes.append("total taken from payment line")
            confidence -= 0.1
        else:
            if payment is not None:
                notes.append(
                    f"payment amount {_amount(payment)} differs from line sum {_amount(lines_sum)}"
                )
            confidence -= 0.4
    elif abs(lines_sum - printed) > 1:
        warnings.append(f"line sum {lines_sum} differs from total {printed}")
        confidence -= 0.1
    if purchased_at is None:
        warnings.append("no purchase date found")
        confidence -= 0.2
    if not any(p.line_type is LineType.ITEM for p in parsed):
        warnings.append("no item lines found")
        confidence -= 0.5
    return ParsedReceipt(
        chain_code=chain_code,
        store=store,
        purchased_at=purchased_at,
        total_cents=total_cents,
        lines=parsed,
        confidence=max(0.0, round(confidence, 2)),
        warnings=tuple(warnings),
        payment_method=payment_method(tail),
        parser_profile=profile,
        review_notes=tuple(notes),
    )
