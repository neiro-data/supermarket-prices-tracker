"""Store lookup tolerates OCR misreads without merging different shops (invented data)."""

import sqlite3

import pytest

from price_tracker.domain.models import ParsedReceipt, ParsedStore
from price_tracker.parsing.common import parse_store_address
from price_tracker.parsing.service import _store_id


def _id(db: sqlite3.Connection, street: str | None, postal: str, city: str, chain: int = 1) -> int:
    store = ParsedStore(street=street, postal_code=postal, city=city)
    found = _store_id(db, chain, ParsedReceipt(None, store, None, None, (), 1.0))
    assert found is not None
    return found


@pytest.mark.parametrize(
    ("street", "postal", "city"),
    [
        ("Musterstraße 12", "12345", "Musterstadt"),
        ("Musterstraße 12", "92345", "Musterstadt"),
        ("Mustersträße 12", "92345", "Musterstadt"),
        ("Musterstraßie 12 nn", "12345", "Musterstadt"),
        ("E | Musterstraße 12°  |", "12345", "Musterstadt |"),
    ],
)
def test_misread_address_is_same_store(
    db: sqlite3.Connection, street: str, postal: str, city: str
) -> None:
    first = _id(db, "Musterstraße 12", "12345", "Musterstadt")
    assert _id(db, street, postal, city) == first


@pytest.mark.parametrize(
    ("street", "postal", "city", "chain"),
    [
        ("Musterstraße 1", "12345", "Musterstadt", 1),
        ("Musterstraße 12a", "12345", "Musterstadt", 1),
        ("Gartenweg 12", "12345", "Musterstadt", 1),
        ("Musterstraße 12", "12399", "Musterstadt", 1),
        ("Musterstraße 12", "12346", "Beispielheim", 1),
        (None, "12345", "Musterstadt", 1),
        ("Musterstraße 12", "12345", "Musterstadt", 2),
    ],
)
def test_different_shop_stays_separate(
    db: sqlite3.Connection, street: str | None, postal: str, city: str, chain: int
) -> None:
    first = _id(db, "Musterstraße 12", "12345", "Musterstadt")
    assert _id(db, street, postal, city, chain) != first


def test_noise_before_postal_code() -> None:
    s = parse_store_address(["Aldi", "Musterweg 3", "2... 12345 Musterstadt", "EUR"])
    assert s == ParsedStore(street="Musterweg 3", postal_code="12345", city="Musterstadt")


@pytest.mark.parametrize("line", ["- 12345 Milch 1,49 A", "123456 Milch", "7 912345 Milch"])
def test_article_line_is_not_a_noisy_address(line: str) -> None:
    assert parse_store_address(["Aldi", line]) is None
