"""Row/receipt conversion on invented lines."""

import pytest

from price_tracker.domain.models import LineType, Unit
from price_tracker.review import table
from price_tracker.review.service import LineView

LINES = (
    LineView(1, 1, LineType.ITEM, "Testkaese", "TESTKAESE", "111", 566, Unit.KG, 1290, 730),
    LineView(2, 2, LineType.DISCOUNT, None, " Testrabatt ", None, 1000, Unit.PC, None, -30),
)
HEADER = {
    "chain_code": "rewe",
    "purchased_at": "2026-01-01T10:00:00",
    "total": "7,00",
    "store_name": "",
    "street": "",
    "postal_code": "",
    "city": "Testdorf",
    "country_code": "",
}


def test_round_trip() -> None:
    edited, errors = table.rows_to_edited(HEADER, table.lines_to_rows(LINES))
    assert not errors
    assert edited is not None
    assert (edited.total_cents, edited.chain_code) == (700, "rewe")
    assert edited.store is not None
    assert (edited.store.city, edited.store.country_code) == ("Testdorf", "DE")
    first, second = edited.lines
    assert (first.line_id, first.quantity_milli, first.unit_price_cents) == (1, 566, 1290)
    assert (second.name, second.line_total_cents) == ("Testrabatt", -30)


@pytest.mark.parametrize(
    ("field", "value"), [("total", "abc"), ("qty", "two"), ("unit", "x"), ("unit_price", "1.5")]
)
def test_bad_cell(field: str, value: str) -> None:
    rows = table.lines_to_rows(LINES)
    rows[1][field] = value
    edited, errors = table.rows_to_edited(HEADER, rows)
    assert edited is None
    assert [(e.row, e.field) for e in errors] == [(1, field)]


@pytest.mark.parametrize("field", ["total", "purchased_at"])
def test_bad_header(field: str) -> None:
    edited, errors = table.rows_to_edited({**HEADER, field: "soon"}, [])
    assert edited is None
    assert [(e.row, e.field) for e in errors] == [(None, field)]


def test_added_deleted_and_blank_rows() -> None:
    rows: list[dict[str, object]] = [
        {**table.lines_to_rows(LINES)[0], "line_id": 1.0},
        {"line_id": float("nan"), "name": "Testsaft", "total": "1,00"},
        {"line_id": None, "type": "item", "qty": "1", "name": None},
    ]
    edited, _ = table.rows_to_edited(HEADER, rows)
    assert edited is not None
    assert [ln.line_id for ln in edited.lines] == [1, None]
    assert (edited.lines[1].quantity_milli, edited.lines[1].unit) == (1000, Unit.PC)


def test_sum_check() -> None:
    rows = table.lines_to_rows(LINES)
    assert table.sum_check(rows, 700) == (700, True)
    assert table.sum_check(rows, 701) == (700, False)
    assert table.sum_check([{"total": "x"}], None) == (0, False)
