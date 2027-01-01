"""Lifetime of the streamlit subprocess behind `ptrack review edit`; no server is started."""

# ruff: noqa: F401, F811 -- imported fixtures are requested by name

import signal
import socket
import sqlite3
import subprocess
import time
import webbrowser
from pathlib import Path

import pytest

from price_tracker.cli import app
from price_tracker.review import cli
from tests.review.test_edit_cli import FakeServer, runner, urls
from tests.review.test_service import make_receipt


class Server(FakeServer):
    """Never closes; records how it was stopped."""

    last: "Server"
    exit_code: int | None = None
    ignores_terminate = False

    def __init__(self, argv: list[str], env: dict[str, str]) -> None:
        self.env = env
        self.events: list[str] = []
        Server.last = self

    def poll(self) -> int | None:  # type: ignore[override]
        return self.exit_code

    def terminate(self) -> None:
        self.events.append("terminate")

    def kill(self) -> None:
        self.events.append("kill")

    def wait(self, timeout: float | None = None) -> int:
        if self.ignores_terminate and "kill" not in self.events:
            raise subprocess.TimeoutExpired("streamlit", timeout or 0)
        return 0


@pytest.fixture
def server(db: sqlite3.Connection, urls: list[str], monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(subprocess, "Popen", Server)
    monkeypatch.setattr(Server, "exit_code", None)
    monkeypatch.setattr(Server, "ignores_terminate", False)
    return make_receipt(db, "a")


def interrupt_after_one_save(seconds: float) -> None:
    Path(Server.last.env["PTRACK_REVIEW_DONE"]).with_suffix(".saved").write_text("saved one\n")
    raise KeyboardInterrupt


def test_ctrl_c_stops_server_and_reports_saves(
    server: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "sleep", interrupt_after_one_save)
    result = runner.invoke(app, ["review", "edit"])
    assert result.exit_code == 0, result.output
    assert "saved one" in result.output
    assert Server.last.events == ["terminate"]


def test_server_dying_early_is_an_error(server: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "exit_code", 1)
    result = runner.invoke(app, ["review", "edit"])
    assert result.exit_code == 1
    assert "stopped unexpectedly" in result.output
    assert "Nothing saved." in result.output


def test_server_ignoring_terminate_is_killed(server: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Server, "ignores_terminate", True)
    monkeypatch.setattr(Server, "exit_code", 1)
    runner.invoke(app, ["review", "edit"])
    assert Server.last.events == ["terminate", "kill"]


def test_unexpected_error_still_stops_server(server: int, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(url: str) -> None:
        raise RuntimeError("no browser")

    monkeypatch.setattr(webbrowser, "open", boom)
    result = runner.invoke(app, ["review", "edit"])
    assert isinstance(result.exception, RuntimeError)
    assert Server.last.events == ["terminate"]


@pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
def test_termination_signal_stops_server_and_reports_saves(
    server: int, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    signum = getattr(signal, name)

    def save_then_signal(seconds: float) -> None:
        Path(Server.last.env["PTRACK_REVIEW_DONE"]).with_suffix(".saved").write_text("saved one\n")
        signal.raise_signal(signum)

    monkeypatch.setattr(time, "sleep", save_then_signal)
    # a harmless handler, so a regression fails the test instead of killing pytest
    original = signal.signal(signum, lambda *args: None)
    try:
        result = runner.invoke(app, ["review", "edit"])
    finally:
        signal.signal(signum, original)
    assert result.exit_code == 0, result.output
    assert "saved one" in result.output
    assert Server.last.events == ["terminate"]


@pytest.mark.parametrize(
    ("exit_code", "message"), [(None, "did not start in time"), (1, "stopped unexpectedly")]
)
def test_browser_stays_closed_if_server_never_serves(
    server: int,
    urls: list[str],
    monkeypatch: pytest.MonkeyPatch,
    exit_code: int | None,
    message: str,
) -> None:
    monkeypatch.setattr(Server, "exit_code", exit_code)
    monkeypatch.setattr(cli, "_wait_until_serving", lambda proc, port: False)
    result = runner.invoke(app, ["review", "edit"])
    assert result.exit_code == 1
    assert message in result.output
    assert not urls
    assert Server.last.events == ["terminate"]


def test_port_check_detects_a_listener() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = sock.getsockname()[1]
        assert not cli._port_is_free(port)
    assert cli._port_is_free(port)
