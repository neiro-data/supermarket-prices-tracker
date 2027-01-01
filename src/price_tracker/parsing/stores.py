"""Find the stored shop for a receipt address, tolerating OCR misreads."""

import re
import sqlite3

from rapidfuzz import fuzz

from price_tracker.domain.models import ParsedStore
from price_tracker.parsing.common import fold

_MIN_STREET_RATIO = 90.0
_MIN_CITY_RATIO = 80.0
_MAX_POSTAL_MISREADS = 1
# street name, house number, optional single house letter (`Musterweg 12 a`)
_STREET_RE = re.compile(
    r"([^\W\d_]+(?:[ .\-]+[^\W\d_]+)*)"
    r"\W*(\d+)(?:\s?([a-z]))?(?![^\W_])"
)


def _street_key(street: str | None) -> tuple[str, str] | None:
    """Folded street name and house number; None when either is missing."""
    m = _STREET_RE.search(fold(street or ""))
    return (m[1], m[2] + (m[3] or "")) if m else None


def _postal_misreads(a: str | None, b: str | None) -> int | None:
    if a is None or b is None or len(a) != len(b):
        return None
    return sum(x != y for x, y in zip(a, b, strict=True))


def find_store(conn: sqlite3.Connection, chain_id: int, s: ParsedStore) -> int | None:
    """Exact address first, else the closest store of the chain.

    A close match needs the same house number, a similar street and city, and at most one
    different postal digit, so neighbouring shops are not merged.
    """
    rows = conn.execute(
        "SELECT id, street, postal_code, city FROM store WHERE chain_id = ? ORDER BY id",
        (chain_id,),
    ).fetchall()
    for r in rows:
        if (r["street"], r["postal_code"]) == (s.street, s.postal_code):
            return int(r["id"])
    key = _street_key(s.street)
    if key is None or not s.city:
        return None
    best: tuple[float, int] | None = None
    for r in rows:
        other = _street_key(r["street"])
        misreads = _postal_misreads(s.postal_code, r["postal_code"])
        if other is None or other[1] != key[1] or not r["city"]:
            continue
        if misreads is None or misreads > _MAX_POSTAL_MISREADS:
            continue
        street = fuzz.ratio(key[0], other[0])
        if street < _MIN_STREET_RATIO or (
            fuzz.ratio(fold(s.city), fold(r["city"])) < _MIN_CITY_RATIO
        ):
            continue
        score = street - 10 * misreads
        if best is None or score > best[0]:
            best = (score, int(r["id"]))
    return best[1] if best else None
