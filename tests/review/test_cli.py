"""`ptrack review` exit codes and messages, on invented receipts."""

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from price_tracker.cli import app
from price_tracker.review import service
from tests.review.test_service import dump, make_receipt

runner = CliRunner()


@pytest.fixture
def rid(db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setenv("PTRACK_DB_PATH", db.execute("PRAGMA database_list").fetchone()["file"])
    monkeypatch.chdir(tmp_path)
    receipt_id = make_receipt(db, "a")
    service.add_line(db, receipt_id, name="Testbrot", total_cents=100)
    return receipt_id


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        ("set 99 --total 1,00", 1, "No receipt 99"),
        ("set 1 --total abc", 2, "Not an amount: 'abc' (use e.g. 12,34)"),
        ("set 1 --date soon", 2, "--date must be ISO, e.g. 2026-11-20T18:42"),
        ("set 1 --total 1,00 --chain nochain", 2, "Unknown chain 'nochain'"),
        ("line 99 1 --qty 2", 1, "No receipt 99"),
        ("line 1 9 --qty 2", 1, "No line 9 on receipt 1"),
        ("line 1 1 --total abc", 2, "Not an amount: 'abc'"),
        ("line 1 1 --unit x", 2, "--unit must be pc, kg or l"),
        ("line 1 1 --type x", 2, "--type must be one of ['item', 'discount'"),
        ("add-line 99 --name Testsaft --total 1,00", 1, "No receipt 99"),
        ("add-line 1 --name Testsaft --total abc", 2, "Not an amount: 'abc'"),
        ("add-line 1 --name Testsaft --total 1,00 --unit x", 2, "--unit must be pc, kg or l"),
        ("delete-line 99 1", 1, "No receipt 99"),
        ("delete-line 1 9", 1, "No line 9"),
        ("accept 99", 1, "No receipt 99"),
        ("accept 1", 1, "Not confirmed: lines sum 100 != total 300. Fix it or use --force."),
    ],
)
def test_rejections(db: sqlite3.Connection, rid: int, args: str, code: int, message: str) -> None:
    before = dump(db)
    res = runner.invoke(app, ["review", *args.split()], env={"COLUMNS": "200"})
    assert (res.exit_code, message in res.output) == (code, True), res.output
    assert dump(db) == before


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ("set 1 --total 1,00", "Receipt 1 updated."),
        ("line 1 1 --qty 2", "Line 1 updated."),
        ("add-line 1 --name Testsaft --total 1,00", "Added line 2."),
        ("delete-line 1 1", "Deleted line 1."),
        ("accept 1 --force", "Receipt 1 confirmed."),
    ],
)
def test_success_messages(rid: int, args: str, message: str) -> None:
    res = runner.invoke(app, ["review", *args.split()])
    assert (res.exit_code, res.output.strip()) == (0, message)


def test_missing_receipt_wins_over_bad_option(rid: int) -> None:
    res = runner.invoke(app, ["review", "line", "99", "1", "--total", "abc"])
    assert res.exit_code == 1


def test_missing_line_wins_over_bad_option(rid: int) -> None:
    res = runner.invoke(app, ["review", "line", "1", "9", "--total", "abc"])
    assert (res.exit_code, "No line 9" in res.output) == (1, True), res.output
