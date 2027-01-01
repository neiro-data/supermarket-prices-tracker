"""Saving an unedited window must not change any stored value."""

import sqlite3

import pytest

from price_tracker.parsing.service import parse_source_file
from price_tracker.review import service, table
from tests.parsing.test_review_cli import add_source

PROFILES = ["aldi_sued", "generic_edeka", "lidl", "ocr_noisy_lidl", "rewe_ebon", "rewe_layout"]


@pytest.mark.parametrize("name", PROFILES)
def test_unedited_save_changes_nothing(db: sqlite3.Connection, name: str) -> None:
    rid = parse_source_file(db, add_source(db, name, 90.0))
    view = service.load_receipt(db, rid)
    edited, errors = table.rows_to_edited(
        table.header_from_view(view), table.lines_to_rows(view.lines)
    )
    assert not errors
    assert edited is not None

    done = service.save_receipt(db, rid, edited, view.updated_at)

    assert (done.changed_fields, done.added, done.updated, done.deleted) == ((), 0, 0, 0)
    assert service.load_receipt(db, rid).lines == view.lines


@pytest.mark.parametrize(
    ("text", "cents"), [("1.234,56", 123456), ("-0,30", -30), ("0,30-", -30), (" 7,5 € ", 750)]
)
def test_amount_forms(text: str, cents: int) -> None:
    edited, _ = table.rows_to_edited({"total": text}, [{"line_id": None, "total": text}])
    assert edited is not None
    assert (edited.total_cents, edited.lines[0].line_total_cents) == (cents, cents)


@pytest.mark.parametrize("text", ["1,234", "1.234", "12.34", "1,2,3", "nan"])
def test_ambiguous_amounts_are_rejected(text: str) -> None:
    edited, errors = table.rows_to_edited({"total": text}, [])
    assert edited is None
    assert errors[0].field == "total"


@pytest.mark.parametrize(
    ("text", "stored"),
    [("2026-01-02", "2026-01-02T00:00:00"), ("2026-01-02 18:42", "2026-01-02T18:42:00")],
)
def test_date_forms(text: str, stored: str) -> None:
    edited, _ = table.rows_to_edited({"purchased_at": text}, [])
    assert edited is not None
    assert edited.purchased_at == stored


@pytest.mark.parametrize("text", ["02.01.2026", "2026-02-30", "2026-13-01"])
def test_invalid_dates_are_rejected(text: str) -> None:
    edited, errors = table.rows_to_edited({"purchased_at": text}, [])
    assert edited is None
    assert errors[0].field == "purchased_at"
