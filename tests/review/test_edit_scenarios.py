"""Failure scenarios of the review window, replayed end to end on invented receipts."""

# ruff: noqa: F401, F811 -- imported fixtures are requested by name

import signal
import socket
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from streamlit.proto.WidgetStates_pb2 import WidgetState
from streamlit.testing.v1 import AppTest

from price_tracker.parsing.service import parse_source_file
from price_tracker.review import cli, service
from tests.parsing.test_review_cli import add_source
from tests.review.test_app import APP_PATH, click, field, rid, run
from tests.review.test_app_editor import retype_and_save, send
from tests.review.test_service import make_receipt


@pytest.mark.parametrize("label", ["Save", "Save & accept", "Discard"])
def test_click_from_previous_receipt_does_nothing(
    db: sqlite3.Connection, rid: int, monkeypatch: pytest.MonkeyPatch, label: str
) -> None:
    other = parse_source_file(db, add_source(db, "lidl", 90.0))
    monkeypatch.setenv("PTRACK_REVIEW_IDS", f"{rid},{other}")
    before = [service.load_receipt(db, i) for i in (rid, other)]
    at = run()
    old_id = next(b for b in at.button if b.label == label).id
    click(at, "Next")
    field(at, "City", "Testdorf")

    states = at._tree.get_widget_states()
    states.widgets.append(WidgetState(id=old_id, trigger_value=True))
    at._run(states)

    assert not at.exception
    assert [service.load_receipt(db, i) for i in (rid, other)] == before
    assert next(t for t in at.text_input if t.label == "City").value == "Testdorf"


def test_receipt_without_lines_can_be_filled_and_saved(
    db: sqlite3.Connection, rid: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = make_receipt(db, "empty")
    monkeypatch.setenv("PTRACK_REVIEW_IDS", str(empty))
    at = run()

    send(at, "Save", edited={0: {"name": "Testsaft", "total": "3,00"}})

    assert not at.exception
    lines = service.load_receipt(db, empty).lines
    assert [(ln.name, ln.line_total_cents) for ln in lines] == [("Testsaft", 300)]


def test_untouched_empty_receipt_saves_no_line_and_closes(
    db: sqlite3.Connection, rid: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = make_receipt(db, "empty")
    monkeypatch.setenv("PTRACK_REVIEW_IDS", str(empty))
    at = run()

    click(at, "Close")

    assert (tmp_path / "review.done").exists()
    assert service.load_receipt(db, empty).lines == ()


def test_retyping_to_item_with_a_typed_name_links_it(db: sqlite3.Connection, rid: int) -> None:
    cells: dict[str, object] = {"type": "item", "name": "Testartikel"}

    line, notices = retype_and_save(AppTest.from_file(str(APP_PATH)), db, rid, cells)

    assert (line.line_type, line.name) == ("item", "Testartikel")
    assert not any("without a product" in n for n in notices)


def test_close_asks_after_header_only_edit_elsewhere(
    db: sqlite3.Connection, rid: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = parse_source_file(db, add_source(db, "lidl", 90.0))
    monkeypatch.setenv("PTRACK_REVIEW_IDS", f"{rid},{other}")
    at = run()
    field(at, "City", "Testdorf")
    click(at, "Next")

    click(at, "Close")

    assert any(f"receipt {rid} will be lost" in w.value for w in at.warning)
    assert not (tmp_path / "review.done").exists()


@pytest.mark.parametrize(("listening", "exit_code"), [(True, None), (False, 1), (False, None)])
def test_wait_until_serving(listening: bool, exit_code: int | None) -> None:
    class Proc:
        def poll(self) -> int | None:
            return exit_code

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        if listening:
            sock.listen()

        serving = cli._wait_until_serving(Proc(), sock.getsockname()[1], timeout=0.3)  # type: ignore[arg-type]

    assert serving is listening


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX signals")
def test_repeated_signal_cannot_cut_cleanup_short() -> None:
    original = signal.signal(signal.SIGTERM, lambda *args: None)
    cleaned = False
    try:
        installed = signal.getsignal(signal.SIGTERM)
        with pytest.raises(KeyboardInterrupt), cli._signals_as_interrupt():
            try:
                signal.raise_signal(signal.SIGTERM)
            finally:
                signal.raise_signal(signal.SIGTERM)
                cleaned = True
        restored = signal.getsignal(signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, original)

    assert cleaned
    assert restored is installed


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX signals")
def test_ignored_hangup_stays_ignored() -> None:
    original = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        with cli._signals_as_interrupt():
            signal.raise_signal(signal.SIGHUP)
            inside: Any = signal.getsignal(signal.SIGHUP)
    finally:
        signal.signal(signal.SIGHUP, original)

    assert inside == signal.SIG_IGN
