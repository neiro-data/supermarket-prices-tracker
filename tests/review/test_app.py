"""Review window tests via streamlit AppTest, on invented receipts without an archived image."""

import sqlite3
from pathlib import Path

import pytest
from PIL import Image
from streamlit.testing.v1 import AppTest

from price_tracker.parsing.service import parse_source_file
from price_tracker.review import cli, service
from tests.parsing.test_review_cli import add_source

APP_PATH = Path(cli.__file__).parent / "app.py"


@pytest.fixture
def rid(db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    receipt_id = parse_source_file(db, add_source(db, "rewe_ebon", 90.0))
    monkeypatch.setenv("PTRACK_DB_PATH", db.execute("PRAGMA database_list").fetchone()["file"])
    monkeypatch.setenv("PTRACK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PTRACK_REVIEW_IDS", str(receipt_id))
    monkeypatch.setenv("PTRACK_REVIEW_DONE", str(tmp_path / "review.done"))
    monkeypatch.chdir(tmp_path)
    return receipt_id


def run() -> AppTest:
    return AppTest.from_file(str(APP_PATH), default_timeout=30).run()


def click(at: AppTest, label: str) -> AppTest:
    return next(b for b in at.button if b.label == label).click().run()


def field(at: AppTest, label: str, value: str) -> None:
    next(t for t in at.text_input if t.label == label).input(value).run()


def test_renders_with_missing_image(rid: int) -> None:
    at = run()
    assert not at.exception
    assert any("Image missing" in w.value for w in at.warning)


def test_save_writes_header_then_close_reports(
    db: sqlite3.Connection, rid: int, tmp_path: Path
) -> None:
    raw = service.load_receipt(db, rid).raw_text
    at = run()
    field(at, "City", "Testdorf")
    click(at, "Save")
    assert not at.exception
    view = service.load_receipt(db, rid)
    assert view.store is not None
    assert view.store.city == "Testdorf"
    assert view.raw_text == raw
    click(at, "Close")
    assert "store" in (tmp_path / "review.done").read_text(encoding="utf-8")
    assert (tmp_path / "review.saved").exists()


def test_edited_line_rows_are_saved(db: sqlite3.Connection, rid: int) -> None:
    at = run()
    draft = at.session_state["drafts"][rid]
    draft.base_rows = [*draft.rows, {"line_id": None, "name": "Testsaft", "total": "1,00"}]
    draft.rev += 1000
    at.run()
    click(at, "Save")
    assert not at.exception
    assert service.load_receipt(db, rid).lines[-1].line_total_cents == 100


def test_save_and_accept_refused_rolls_back(db: sqlite3.Connection, rid: int) -> None:
    before = service.load_receipt(db, rid)
    at = run()
    field(at, "Total", "99,00")
    click(at, "Save & accept")
    assert any("cannot confirm" in e.value for e in at.error)
    assert service.load_receipt(db, rid) == before


def test_discard_writes_nothing(db: sqlite3.Connection, rid: int) -> None:
    before = service.load_receipt(db, rid)
    at = run()
    field(at, "Total", "99,00")
    click(at, "Discard")
    assert service.load_receipt(db, rid) == before
    assert next(t for t in at.text_input if t.label == "Total").value == "7,65"


def test_invalid_total_blocks_save(rid: int) -> None:
    at = run()
    field(at, "Total", "abc")
    assert any("Not an amount" in e.value for e in at.error)
    assert next(b for b in at.button if b.label == "Save").disabled


def test_stale_receipt_offers_reload(db: sqlite3.Connection, rid: int) -> None:
    at = run()
    db.execute("UPDATE receipt SET updated_at = '2030-01-01T00:00:00' WHERE id = ?", (rid,))
    field(at, "City", "Testdorf")
    click(at, "Save")
    assert any("changed since it was loaded" in w.value for w in at.warning)
    assert service.load_receipt(db, rid).updated_at == "2030-01-01T00:00:00"
    click(at, "Reload")
    assert not at.warning or all("changed since" not in w.value for w in at.warning)


def test_edits_survive_navigation(
    db: sqlite3.Connection, rid: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = parse_source_file(db, add_source(db, "lidl", 90.0))
    monkeypatch.setenv("PTRACK_REVIEW_IDS", f"{rid},{other}")
    at = run()
    field(at, "City", "Testdorf")
    click(at, "Next")
    click(at, "Previous")
    assert next(t for t in at.text_input if t.label == "City").value == "Testdorf"


def test_shows_archived_image(db: sqlite3.Connection, rid: int, tmp_path: Path) -> None:
    Image.new("RGB", (300, 400), "white").save(tmp_path / "r.png")
    db.execute("UPDATE source_file SET archive_path = ?", (str(tmp_path / "r.png"),))
    at = run()
    assert not at.exception
    assert not at.warning
    assert at.radio[0].options == ["OCR view", "Original"]
    assert len(at.get("html")) == 1
    at.radio[0].set_value("Original").run()
    assert not at.exception
