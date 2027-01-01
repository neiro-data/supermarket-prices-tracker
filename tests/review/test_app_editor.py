"""Line-table edits sent to `st.data_editor` the way the browser sends them."""

# ruff: noqa: F401, F811 -- imported fixtures are requested by name

import json
import sqlite3
from pathlib import Path
from typing import Any

import cv2
import pytest
from PIL import Image
from streamlit.proto.WidgetStates_pb2 import WidgetState
from streamlit.testing.v1 import AppTest

from price_tracker.parsing.service import parse_source_file
from price_tracker.review import images, service
from tests.parsing.test_review_cli import add_source
from tests.review.test_app import APP_PATH, click, field, rid, run
from tests.review.test_service import make_receipt


def editor(at: AppTest) -> Any:
    return at.dataframe[0]


def send(
    at: AppTest,
    button: str | None = None,
    *,
    edited: dict[int, dict[str, object]] | None = None,
    added: list[dict[str, object]] | None = None,
    deleted: list[int] | None = None,
) -> AppTest:
    """One rerun carrying the editor delta and, optionally, a button click.

    AppTest has no data editor driver, so the widget state is built by hand.
    """
    delta = {"edited_rows": edited or {}, "added_rows": added or [], "deleted_rows": deleted or []}
    widget_id = editor(at).proto.id
    if button:
        next(b for b in at.button if b.label == button).click()
    states = at._tree.get_widget_states()
    states.widgets.append(WidgetState(id=widget_id, string_value=json.dumps(delta)))
    return at._run(states)


def test_delete_edit_and_add_map_to_the_right_lines(db: sqlite3.Connection, rid: int) -> None:
    before = service.load_receipt(db, rid).lines
    assert len(before) >= 3
    at = run()
    send(
        at,
        "Save",
        deleted=[0],
        edited={2: {"total": "9,99"}},
        added=[{"name": "Testsaft", "total": "1,00"}],
    )
    assert not at.exception
    after = service.load_receipt(db, rid).lines
    assert [ln.line_id for ln in after[:-1]] == [ln.line_id for ln in before[1:]]
    by_id = {ln.line_id: ln for ln in after}
    assert by_id[before[2].line_id].line_total_cents == 999
    assert by_id[before[1].line_id] == before[1]
    assert (after[-1].name, after[-1].line_total_cents) == ("Testsaft", 100)


def test_untouched_save_changes_no_line(db: sqlite3.Connection, rid: int) -> None:
    before = service.load_receipt(db, rid).lines
    at = run()
    send(at, "Save")
    assert service.load_receipt(db, rid).lines == before
    assert any("header=- added=0 updated=0 deleted=0" in s.value for s in at.success)


def test_bad_cell_in_added_row_blocks_save(db: sqlite3.Connection, rid: int) -> None:
    before = service.load_receipt(db, rid)
    at = run()
    send(at, added=[{"name": "Testsaft", "total": "1.00"}])
    assert any("Not an amount" in e.value for e in at.error)
    assert next(b for b in at.button if b.label == "Save").disabled
    assert service.load_receipt(db, rid) == before


def test_line_edits_survive_navigation_and_save(
    db: sqlite3.Connection, rid: int, monkeypatch: Any
) -> None:
    other = parse_source_file(db, add_source(db, "lidl", 90.0))
    monkeypatch.setenv("PTRACK_REVIEW_IDS", f"{rid},{other}")
    before = service.load_receipt(db, rid).lines
    untouched = service.load_receipt(db, other)
    at = run()
    send(at, deleted=[0], added=[{"name": "Testsaft", "total": "1,00"}])
    send(at, "Next", deleted=[0], added=[{"name": "Testsaft", "total": "1,00"}])
    click(at, "Previous")
    click(at, "Save")
    assert not at.exception
    after = service.load_receipt(db, rid).lines
    assert len(after) == len(before)
    assert before[0].line_id not in {ln.line_id for ln in after}
    assert after[-1].name == "Testsaft"
    assert service.load_receipt(db, other) == untouched


def test_receipt_without_lines_offers_every_column(
    db: sqlite3.Connection, rid: int, monkeypatch: Any
) -> None:
    empty = make_receipt(db, "empty")
    monkeypatch.setenv("PTRACK_REVIEW_IDS", str(empty))
    at = run()
    assert {"name", "qty", "unit", "unit_price", "total", "article_no"} <= set(
        editor(at).value.columns
    )


def test_columns_remain_after_deleting_all_rows_and_navigating(
    db: sqlite3.Connection, rid: int, monkeypatch: Any
) -> None:
    other = parse_source_file(db, add_source(db, "lidl", 90.0))
    monkeypatch.setenv("PTRACK_REVIEW_IDS", f"{rid},{other}")
    every = list(range(len(service.load_receipt(db, rid).lines)))
    at = run()
    send(at, deleted=every)
    send(at, "Next", deleted=every)
    click(at, "Previous")
    assert {"name", "total"} <= set(editor(at).value.columns)


def retype_and_save(at: AppTest, db: sqlite3.Connection, rid: int, cells: dict[str, object]) -> Any:
    """Add a non-item line, edit its cells, save; return the stored line."""
    db.execute(
        "INSERT INTO receipt_line (receipt_id, line_no, raw_text, line_type, quantity_milli, "
        "quantity_unit, line_total_cents) VALUES (?, 99, 'TESTPFAND 0,25', 'deposit', 1000, "
        "'pc', 25)",
        (rid,),
    )
    at.run()
    row = len(service.load_receipt(db, rid).lines) - 1
    send(at, edited={row: cells})
    notices = [w.value for w in at.warning]
    send(at, "Save", edited={row: cells})
    return service.load_receipt(db, rid).lines[-1], notices


def test_retyping_to_item_creates_no_product(db: sqlite3.Connection, rid: int) -> None:
    count = "SELECT COUNT(*) FROM chain_product"
    before = db.execute(count).fetchone()[0]
    line, notices = retype_and_save(AppTest.from_file(str(APP_PATH)), db, rid, {"type": "item"})
    assert (line.line_type, line.name) == ("item", None)
    assert db.execute(count).fetchone()[0] == before
    assert any("item without a product" in n for n in notices)


def test_clearing_a_non_item_name_is_announced(db: sqlite3.Connection, rid: int) -> None:
    line, notices = retype_and_save(AppTest.from_file(str(APP_PATH)), db, rid, {"name": ""})
    assert line.raw_text == "TESTPFAND 0,25"
    assert any("cannot be cleared" in n for n in notices)


def test_close_asks_before_dropping_edits_of_another_receipt(
    db: sqlite3.Connection, rid: int, tmp_path: Path, monkeypatch: Any
) -> None:
    other = parse_source_file(db, add_source(db, "lidl", 90.0))
    monkeypatch.setenv("PTRACK_REVIEW_IDS", f"{rid},{other}")
    at = run()
    send(at, deleted=[0])
    send(at, "Next", deleted=[0])
    click(at, "Close")
    assert any(f"receipt {rid} will be lost" in w.value for w in at.warning)
    assert not (tmp_path / "review.done").exists()
    click(at, "Keep editing")
    assert all("will be lost" not in w.value for w in at.warning)
    click(at, "Close")
    click(at, "Close anyway")
    assert (tmp_path / "review.done").exists()


def test_close_counts_an_edit_sent_with_the_click(
    db: sqlite3.Connection, rid: int, tmp_path: Path
) -> None:
    at = run()
    send(at, "Close", deleted=[0])
    assert any("will be lost" in w.value for w in at.warning)
    assert not (tmp_path / "review.done").exists()


def test_untouched_receipt_closes_without_asking(rid: int, tmp_path: Path) -> None:
    at = run()
    click(at, "Close")
    assert (tmp_path / "review.done").exists()


def test_action_buttons_differ_between_receipts(
    db: sqlite3.Connection, rid: int, monkeypatch: Any
) -> None:
    other = parse_source_file(db, add_source(db, "lidl", 90.0))
    monkeypatch.setenv("PTRACK_REVIEW_IDS", f"{rid},{other}")
    labels = ("Save", "Save & accept", "Discard")
    at = run()
    first = {b.id for b in at.button if b.label in labels}
    click(at, "Next")
    second = {b.id for b in at.button if b.label in labels}
    assert len(first) == len(second) == 3
    assert not first & second


@pytest.mark.parametrize(("pos", "shown"), [(5, "(1 of 1)"), (-1, "(1 of 1)")])
def test_position_out_of_range_is_clamped(rid: int, pos: int, shown: str) -> None:
    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.session_state["pos"] = pos
    at.run()
    assert not at.exception
    assert shown in at.subheader[0].value


@pytest.mark.parametrize(("total", "green"), [("7,66", True), ("7,67", False)])
def test_sum_colour_allows_one_cent(rid: int, total: str, green: bool) -> None:
    at = run()
    field(at, "Total", total)
    messages = at.success if green else at.error
    assert any("Sum of lines" in m.value for m in messages)


@pytest.mark.parametrize("error", [cv2.error("bad"), Image.DecompressionBombError("big")])
def test_image_decoder_errors_keep_the_edit_panel(
    db: sqlite3.Connection, rid: int, tmp_path: Path, monkeypatch: Any, error: Exception
) -> None:
    (tmp_path / "r.png").write_bytes(b"invented")
    db.execute("UPDATE source_file SET archive_path = ?", (str(tmp_path / "r.png"),))

    def boom(*args: object) -> None:
        raise error

    monkeypatch.setattr(images, "load_pages", boom)
    at = run()
    assert not at.exception
    assert any("cannot be displayed" in w.value for w in at.warning)
    assert any(b.label == "Save" for b in at.button)


def test_edits_sent_with_a_navigation_click_are_kept(
    db: sqlite3.Connection, rid: int, monkeypatch: Any
) -> None:
    other = parse_source_file(db, add_source(db, "lidl", 90.0))
    monkeypatch.setenv("PTRACK_REVIEW_IDS", f"{rid},{other}")
    before = service.load_receipt(db, rid).lines
    at = run()
    next(t for t in at.text_input if t.label == "Total").set_value("9,99")
    send(at, "Next", deleted=[0])
    click(at, "Previous")
    assert next(t for t in at.text_input if t.label == "Total").value == "9,99"
    click(at, "Save")
    assert not at.exception
    after = service.load_receipt(db, rid)
    assert after.total_cents == 999
    assert [ln.line_id for ln in after.lines] == [ln.line_id for ln in before[1:]]


def test_edits_survive_a_visit_to_a_missing_receipt(
    db: sqlite3.Connection, rid: int, monkeypatch: Any
) -> None:
    monkeypatch.setenv("PTRACK_REVIEW_IDS", f"{rid},999999")
    at = run()
    field(at, "Total", "9,99")
    click(at, "Next")
    click(at, "Previous")
    assert not at.exception
    assert next(t for t in at.text_input if t.label == "Total").value == "9,99"
