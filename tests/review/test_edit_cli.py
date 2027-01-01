"""`ptrack review edit` launching, with the server and browser faked."""

import sqlite3
import subprocess
import time
import webbrowser
from pathlib import Path

import pytest
from typer.testing import CliRunner

from price_tracker.cli import app
from price_tracker.review import cli
from tests.review.test_service import make_receipt

runner = CliRunner()


class FakeServer:
    """Saves once and closes as soon as it starts."""

    calls: list[list[str]] = []

    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        self.calls.append(argv)
        done = Path(env["PTRACK_REVIEW_DONE"])
        done.with_suffix(".saved").write_text(f"saved {env['PTRACK_REVIEW_IDS']}\n")
        done.touch()
        self.stopped = False

    def poll(self) -> None:
        return None

    def terminate(self) -> None:
        self.stopped = True

    def wait(self, timeout: float | None = None) -> int:
        return 0


@pytest.fixture
def urls(db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setenv("PTRACK_DB_PATH", db.execute("PRAGMA database_list").fetchone()["file"])
    monkeypatch.chdir(tmp_path)
    opened: list[str] = []
    FakeServer.calls = []
    monkeypatch.setattr(subprocess, "Popen", FakeServer)
    monkeypatch.setattr(webbrowser, "open", opened.append)
    monkeypatch.setattr(cli, "_port_is_free", lambda port: True)
    monkeypatch.setattr(cli, "_wait_until_serving", lambda proc, port: True)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    return opened


def test_edit_binds_localhost_and_prints_saves(db: sqlite3.Connection, urls: list[str]) -> None:
    rid = make_receipt(db, "a")
    result = runner.invoke(app, ["review", "edit", "--port", "9001"])
    assert result.exit_code == 0, result.output
    argv = FakeServer.calls[0]
    assert argv[1:4] == ["-m", "streamlit", "run"]
    assert argv[argv.index("--server.address") + 1] == "127.0.0.1"
    assert argv[argv.index("--server.port") + 1] == "9001"
    assert urls == ["http://127.0.0.1:9001"]
    assert f"saved {rid}" in result.output


def test_empty_queue_starts_nothing(urls: list[str]) -> None:
    result = runner.invoke(app, ["review", "edit"])
    assert result.exit_code == 0
    assert "No receipts need review." in result.output
    assert not FakeServer.calls


def test_unknown_receipt(urls: list[str]) -> None:
    result = runner.invoke(app, ["review", "edit", "99"])
    assert result.exit_code == 1
    assert not FakeServer.calls


def test_busy_port(
    db: sqlite3.Connection, urls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    make_receipt(db, "a")
    monkeypatch.setattr(cli, "_port_is_free", lambda port: False)
    result = runner.invoke(app, ["review", "edit"])
    assert result.exit_code == 1
    assert not FakeServer.calls
