"""`ptrack review ...` — inspect and correct parsed receipts."""

import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import webbrowser
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Annotated, cast

import typer
from rich.box import SIMPLE_HEAD
from rich.console import Console
from rich.markup import escape
from rich.table import Column, Table

from price_tracker.config import load_settings
from price_tracker.db.connection import connect
from price_tracker.domain.models import LineType, ParsedStore, Unit
from price_tracker.domain.money import format_eur
from price_tracker.parsing.service import parse_source_file
from price_tracker.review import service

review_app = typer.Typer(help="Review and correct parsed receipts.", no_args_is_help=True)
console = Console()


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    conn = connect(load_settings().db_path)
    try:
        yield conn
    finally:
        conn.close()


def _receipt(conn: sqlite3.Connection, receipt_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM receipt WHERE id = ?", (receipt_id,)).fetchone()
    if row is None:
        console.print(f"[red]No receipt {receipt_id}[/red]")
        raise typer.Exit(1)
    return cast(sqlite3.Row, row)


@contextmanager
def _errors() -> Iterator[None]:
    """Print a rejected request and exit: 1 for missing or refused, 2 for bad input."""
    try:
        yield
    except service.AcceptRefusedError as e:
        console.print(f"[red]Not confirmed: {e}. Fix it or use --force.[/red]")
        raise typer.Exit(1) from None
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1 if isinstance(e, service.ReviewNotFoundError) else 2) from None


def _parse_unit(unit: str) -> Unit:
    try:
        return Unit(unit)
    except ValueError:
        raise ValueError("--unit must be pc, kg or l") from None


def _parse_type(line_type: str) -> LineType:
    try:
        return LineType(line_type)
    except ValueError:
        raise ValueError(f"--type must be one of {[t.value for t in LineType]}") from None


@review_app.command("list")
def list_receipts(
    status: Annotated[str | None, typer.Option("--status", help="Filter by status.")] = None,
) -> None:
    """List receipts with their source file; review reasons follow the table."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT r.id, r.status, r.purchased_at, c.code AS chain, r.total_cents, "
            "r.lines_sum_cents, r.review_reason, s.original_name FROM receipt r "
            "INNER JOIN source_file s ON s.id = r.source_file_id "
            "LEFT JOIN chain c ON c.id = r.chain_id "
            "WHERE (? IS NULL OR r.status = ?) ORDER BY r.id",
            (status, status),
        ).fetchall()
    # fold, never cut: the file name is needed to find the photo
    file = Column("file", min_width=19, overflow="fold")
    table = Table(
        "id",
        file,
        "status",
        "date",
        "chain",
        "total",
        "sum",
        box=SIMPLE_HEAD,
        pad_edge=False,
        collapse_padding=True,
    )
    for r in rows:
        table.add_row(
            str(r["id"]),
            escape(r["original_name"]),
            r["status"],
            (r["purchased_at"] or "-")[:10],
            r["chain"] or "-",
            format_eur(r["total_cents"]) if r["total_cents"] is not None else "-",
            format_eur(r["lines_sum_cents"]) if r["lines_sum_cents"] is not None else "-",
        )
    console.print(table)
    for r in rows:
        if r["review_reason"]:
            console.print(f"[yellow]Receipt {r['id']}:[/yellow] {escape(r['review_reason'])}")


@review_app.command()
def show(receipt_id: int) -> None:
    """Show header, lines, sum vs total and the first 40 raw lines."""
    with _db() as conn:
        r = _receipt(conn, receipt_id)
        lines = conn.execute(
            "SELECT l.line_no, l.line_type, l.raw_text, cp.raw_name, l.quantity_milli, "
            "l.quantity_unit, l.unit_price_cents, l.line_total_cents, l.applies_to_line_no "
            "FROM receipt_line l LEFT JOIN chain_product cp ON cp.id = l.chain_product_id "
            "WHERE l.receipt_id = ? ORDER BY l.line_no",
            (receipt_id,),
        ).fetchall()
        src = conn.execute(
            "SELECT original_name, raw_text FROM source_file WHERE id = ?", (r["source_file_id"],)
        ).fetchone()
    console.print(
        f"Receipt {r['id']} \\[{r['status']}] file={escape(src['original_name'])} "
        f"chain_id={r['chain_id']} store_id={r['store_id']} "
        f"date={r['purchased_at']} profile={r['parser_profile']} "
        f"confidence={r['parse_confidence']:.2f}"
    )
    if r["review_reason"]:
        console.print(f"[yellow]Review: {escape(r['review_reason'])}[/yellow]")
    table = Table("#", "type", "name", "qty", "unit", "unit price", "total", "for")
    for ln in lines:
        table.add_row(
            str(ln["line_no"]),
            ln["line_type"],
            ln["raw_name"] or ln["raw_text"].strip(),
            f"{ln['quantity_milli'] / 1000:g}",
            ln["quantity_unit"],
            format_eur(ln["unit_price_cents"]) if ln["unit_price_cents"] is not None else "-",
            format_eur(ln["line_total_cents"]),
            str(ln["applies_to_line_no"] or ""),
        )
    console.print(table)
    total = r["total_cents"]
    console.print(
        f"Sum of lines: {format_eur(r['lines_sum_cents'] or 0)}  "
        f"Total: {format_eur(total) if total is not None else '-'}"
    )
    console.print("--- raw text (first 40 lines) ---")
    for text in src["raw_text"].splitlines()[:40]:
        console.print(text, markup=False)


@review_app.command("set")
def set_header(
    receipt_id: int,
    total: Annotated[str | None, typer.Option(help="e.g. 12,34")] = None,
    date: Annotated[str | None, typer.Option(help="ISO, e.g. 2026-11-20T18:42")] = None,
    chain: Annotated[str | None, typer.Option(help="Chain code, e.g. rewe")] = None,
    store_city: Annotated[str | None, typer.Option(help="Store city")] = None,
) -> None:
    """Correct receipt header fields."""
    with _db() as conn, _errors():
        current = service.load_receipt(conn, receipt_id).store
        service.set_header(
            conn,
            receipt_id,
            total_cents=None if total is None else service.parse_amount(total),
            purchased_at=None if date is None else service.parse_date(date),
            chain_code=chain,
            store=None
            if store_city is None
            else replace(current or ParsedStore(), city=store_city),
        )
    console.print(f"Receipt {receipt_id} updated.")


@review_app.command()
def line(
    receipt_id: int,
    line_no: int,
    total: Annotated[str | None, typer.Option()] = None,
    qty: Annotated[float | None, typer.Option(help="Quantity, e.g. 0.566 or 2")] = None,
    unit: Annotated[str | None, typer.Option(help="pc|kg|l")] = None,
    type_: Annotated[str | None, typer.Option("--type", help="Line type")] = None,
    name: Annotated[str | None, typer.Option(help="Item name")] = None,
) -> None:
    """Correct one line."""
    with _db() as conn, _errors():
        # a missing receipt or line outranks a bad option value
        if all(ln.line_no != line_no for ln in service.load_receipt(conn, receipt_id).lines):
            raise service.ReviewNotFoundError(f"No line {line_no} on receipt {receipt_id}")
        service.update_line(
            conn,
            receipt_id,
            line_no,
            total_cents=None if total is None else service.parse_amount(total),
            quantity_milli=None if qty is None else round(qty * 1000),
            unit=None if unit is None else _parse_unit(unit),
            line_type=None if type_ is None else _parse_type(type_),
            name=name,
        )
    console.print(f"Line {line_no} updated.")


@review_app.command("add-line")
def add_line(
    receipt_id: int,
    name: Annotated[str, typer.Option()],
    total: Annotated[str, typer.Option()],
    qty: Annotated[float, typer.Option()] = 1.0,
    unit: Annotated[str, typer.Option()] = "pc",
) -> None:
    """Add a missing item line."""
    with _db() as conn, _errors():
        line_no = service.add_line(
            conn,
            receipt_id,
            name=name,
            total_cents=service.parse_amount(total),
            quantity_milli=round(qty * 1000),
            unit=_parse_unit(unit),
        )
    console.print(f"Added line {line_no}.")


@review_app.command("delete-line")
def delete_line(receipt_id: int, line_no: int) -> None:
    """Delete a line (discounts that pointed at it become unlinked)."""
    with _db() as conn, _errors():
        service.delete_line(conn, receipt_id, line_no)
    console.print(f"Deleted line {line_no}.")


@review_app.command()
def accept(
    receipt_id: int,
    force: Annotated[bool, typer.Option("--force", help="Confirm even if sums differ.")] = False,
) -> None:
    """Confirm a receipt after re-checking it (sum must match unless --force)."""
    with _db() as conn, _errors():
        service.accept(conn, receipt_id, force=force)
    console.print(f"Receipt {receipt_id} confirmed.")


@review_app.command()
def reparse(
    receipt_id: Annotated[int | None, typer.Argument()] = None,
    status: Annotated[str | None, typer.Option("--status")] = None,
    all_: Annotated[bool, typer.Option("--all")] = False,
    include_confirmed: Annotated[bool, typer.Option("--include-confirmed")] = False,
) -> None:
    """Re-run the parser on stored raw text (skips confirmed receipts by default)."""
    if receipt_id is None and status is None and not all_:
        console.print("[red]Give a receipt ID, --status or --all[/red]")
        raise typer.Exit(2)
    with _db() as conn:
        rows = conn.execute(
            "SELECT s.id AS source_id, r.id AS receipt_id, r.status FROM source_file s "
            "LEFT JOIN receipt r ON r.source_file_id = s.id "
            "WHERE (? IS NULL OR r.id = ?) AND (? IS NULL OR r.status = ?) ORDER BY s.id",
            (receipt_id, receipt_id, status, status),
        ).fetchall()
        done = skipped = 0
        for row in rows:
            if row["status"] == "confirmed" and not include_confirmed:
                skipped += 1
                continue
            parse_source_file(conn, row["source_id"])
            done += 1
    console.print(f"reparsed={done} skipped_confirmed={skipped}")


def _port_is_free(port: int) -> bool:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _wait_until_serving(proc: subprocess.Popen[bytes], port: int, timeout: float = 60) -> bool:
    """Wait until the server accepts connections, exits, or `timeout` passes.

    Returns:
        True if the server accepts connections.
    """
    deadline = time.monotonic() + timeout
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(0.2)
    return False


@contextmanager
def _signals_as_interrupt() -> Iterator[None]:
    """Treat SIGTERM and SIGHUP like Ctrl+C, so the server is stopped before exiting."""
    names = ("SIGTERM", "SIGHUP")  # Windows has no SIGHUP
    signums = [getattr(signal, name) for name in names if hasattr(signal, name)]
    # an ignored signal (e.g. SIGHUP under nohup) stays ignored
    previous = {n: h for n in signums if (h := signal.getsignal(n)) != signal.SIG_IGN}

    def interrupt(signum: int, frame: object) -> None:
        for n in previous:
            signal.signal(n, signal.SIG_IGN)  # a repeat must not cut the cleanup short
        raise KeyboardInterrupt

    for n in previous:
        signal.signal(n, interrupt)
    try:
        yield
    finally:
        for n, handler in previous.items():
            signal.signal(n, handler)


def _stop(proc: subprocess.Popen[bytes]) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


@review_app.command()
def edit(
    receipt_id: Annotated[int | None, typer.Argument()] = None,
    port: Annotated[int, typer.Option(help="Port to serve on.")] = 8502,
) -> None:
    """Correct receipts in a local browser window (default: all that need review)."""
    settings = load_settings()
    with _db() as conn, _errors():
        if receipt_id is None:
            ids = service.needs_review_ids(conn)
        else:
            ids = [service.load_receipt(conn, receipt_id).id]
    if not ids:
        console.print("No receipts need review.")
        return
    if not _port_is_free(port):
        console.print(f"[red]Port {port} is in use; choose another with --port.[/red]")
        raise typer.Exit(1)
    app_path = Path(__file__).parent / "app.py"
    with _signals_as_interrupt(), tempfile.TemporaryDirectory(prefix="ptrack-review-") as tmp:
        done = Path(tmp) / "review.done"
        env = os.environ | {
            "PTRACK_DB_PATH": str(settings.db_path),
            "PTRACK_DATA_DIR": str(settings.data_dir),
            "PTRACK_REVIEW_IDS": ",".join(map(str, ids)),
            "PTRACK_REVIEW_DONE": str(done),
        }
        # Fixed argv (no user-controlled strings besides the int port), no shell.
        proc = subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                str(app_path),
                "--server.address",
                "127.0.0.1",
                "--server.headless",
                "true",
                "--server.port",
                str(port),
                "--browser.gatherUsageStats",
                "false",
            ],
            env=env,
        )
        failure = None
        died = "The review server stopped unexpectedly."
        try:
            if _wait_until_serving(proc, port):
                url = f"http://127.0.0.1:{port}"
                console.print(f"Reviewing at {url} (Close in the window, or Ctrl+C here).")
                webbrowser.open(url)
                while not done.exists():
                    if proc.poll() is not None:
                        failure = died
                        break
                    time.sleep(0.3)
                else:
                    time.sleep(1)  # let the window show its closing message
            elif proc.poll() is None:
                failure = "The review server did not start in time."
            else:
                failure = died
        except KeyboardInterrupt:
            pass
        finally:
            _stop(proc)
        log = done.with_suffix(".saved")
        saved = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    for summary in saved or ["Nothing saved."]:
        console.print(summary, markup=False)
    if failure:
        console.print(f"[red]{failure}[/red]")
        raise typer.Exit(1)
