"""Streamlit window to correct receipts next to their image; started by `ptrack review edit`."""

import base64
import html
import io
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import cv2
import streamlit as st
from PIL import Image

from price_tracker.db.connection import connect
from price_tracker.domain.models import LineType, Unit
from price_tracker.domain.money import format_eur
from price_tracker.review import service, table
from price_tracker.review.images import load_pages, resolve_archive_path

_LABELS = {
    "chain_code": "Chain",
    "purchased_at": "Date (ISO)",
    "total": "Total",
    "store_name": "Store name",
    "street": "Street",
    "postal_code": "Postal code",
    "city": "City",
    "country_code": "Country",
}


@dataclass
class Draft:
    """Unsaved edits of one receipt.

    `base_*` seed the widgets and stay fixed while they live; `header` and `rows` are the
    latest values, which become the base when the widgets are rebuilt.
    """

    view: service.ReceiptView
    base_header: dict[str, str]
    base_rows: list[dict[str, object]]
    header: dict[str, str]
    rows: list[dict[str, object]]
    rev: int = 0
    stale: bool = False


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    conn = connect(Path(os.getenv("PTRACK_DB_PATH", "data/prices.db")))
    try:
        yield conn
    finally:
        conn.close()


def _next_rev() -> int:
    rev: int = st.session_state.get("rev", 0) + 1
    st.session_state.rev = rev
    return rev


def _draft(receipt_id: int) -> Draft:
    drafts: dict[int, Draft] = st.session_state.setdefault("drafts", {})
    if receipt_id not in drafts:
        with _db() as conn:
            view = service.load_receipt(conn, receipt_id)
        header = table.header_from_view(view)
        # the editor needs one row to know its columns
        rows = table.lines_to_rows(view.lines) or [table.placeholder_row()]
        drafts[receipt_id] = Draft(view, header, rows, dict(header), rows, _next_rev())
    elif st.session_state.get("shown") != receipt_id:
        # Streamlit dropped the widget state while another receipt was shown
        draft = drafts[receipt_id]
        draft.base_header = dict(draft.header)
        draft.base_rows = draft.rows or [table.placeholder_row()]
        draft.rev = _next_rev()
    st.session_state.shown = receipt_id
    return drafts[receipt_id]


def _discard(receipt_id: int) -> None:
    st.session_state.drafts.pop(receipt_id, None)


def _move(step: int) -> None:
    """Change receipt; call after the panel so edits sent with the click reach the draft."""
    if step:
        st.session_state.pos += step
        st.rerun()


def _data_uri(image: Image.Image, fmt: str) -> str:
    buffer = io.BytesIO()
    image.save(buffer, fmt)
    return f"data:image/{fmt.lower()};base64,{base64.b64encode(buffer.getvalue()).decode()}"


@st.cache_data(max_entries=8, show_spinner="Loading image...")
def _page_uris(
    path: str, mtime: float, media_type: str, extraction_method: str
) -> list[tuple[str, str | None]]:
    """(original, OCR view) per page; `mtime` only keys the cache."""
    return [
        (
            _data_uri(page.original, "JPEG"),
            None if page.ocr_view is None else _data_uri(page.ocr_view, "PNG"),
        )
        for page in load_pages(Path(path), media_type, extraction_method)
    ]


def _image_panel(view: service.ReceiptView) -> None:
    path = resolve_archive_path(view.archive_path, Path(os.getenv("PTRACK_DATA_DIR", "data")))
    try:
        pages = _page_uris(
            str(path.resolve()), path.stat().st_mtime, view.media_type, view.extraction_method
        )
    except FileNotFoundError:
        st.warning("Image missing: the archived file was not found.")
        return
    except (OSError, RuntimeError, ValueError, cv2.error, Image.DecompressionBombError):
        st.warning("Image cannot be displayed: the archived file could not be read.")
        return
    options = ["Original"] if pages[0][1] is None else ["OCR view", "Original"]
    which = st.radio("Image", options, horizontal=True, key=f"which_{view.id}")
    zoom = st.slider("Zoom %", 25, 300, 100, step=25, key="zoom")
    page = 0
    if len(pages) > 1:
        numbers = range(len(pages))
        page = st.selectbox("Page", numbers, format_func=lambda i: str(i + 1), key=f"pg_{view.id}")
    original, ocr_view = pages[page]
    uri = original if which == "Original" or ocr_view is None else ocr_view
    st.html(
        '<div style="overflow:auto;max-height:80vh">'
        f'<img src="{html.escape(uri)}" style="width:{zoom}%;max-width:none"></div>'
    )


def _header_form(draft: Draft, chains: list[str]) -> dict[str, st.delta_generator.DeltaGenerator]:
    """Render the header inputs; return a slot under each for its error."""
    slots = {}
    columns = st.columns(2)
    for i, (field, label) in enumerate(_LABELS.items()):
        with columns[i % 2]:
            key = f"{field}_{draft.view.id}_{draft.rev}"
            current = draft.base_header[field]
            if field == "chain_code":
                choices = ["", *chains]
                draft.header[field] = st.selectbox(
                    label, choices, index=choices.index(current), key=key
                )
            else:
                draft.header[field] = st.text_input(label, value=current, key=key)
            slots[field] = st.empty()
    return slots


def _editor(draft: Draft) -> None:
    text = st.column_config.TextColumn
    draft.rows = st.data_editor(
        draft.base_rows,
        num_rows="dynamic",
        hide_index=True,
        key=f"lines_{draft.view.id}_{draft.rev}",
        column_order=(
            "type",
            "name",
            "qty",
            "unit",
            "unit_price",
            "total",
            "article_no",
            "source",
        ),
        column_config={
            "type": st.column_config.SelectboxColumn(
                "Type", options=[t.value for t in LineType], default=LineType.ITEM.value
            ),
            "name": text("Name"),
            "qty": text("Qty", default="1"),
            "unit": st.column_config.SelectboxColumn(
                "Unit", options=[u.value for u in Unit], default=Unit.PC.value
            ),
            "unit_price": text("Unit price"),
            "total": text("Total"),
            "article_no": text("Article no"),
            "source": text("Receipt text", disabled=True),
        },
    )


def _save(draft: Draft, edited: service.EditedReceipt, *, accept: bool) -> None:
    receipt_id = draft.view.id
    try:
        with _db() as conn:
            done = service.save_receipt(
                conn, receipt_id, edited, draft.view.updated_at, accept=accept
            )
    except service.StaleReceiptError:
        draft.stale = True
        return
    except service.AcceptRefusedError as e:
        st.error(f"Not saved, cannot confirm: {e}")
        return
    except (ValueError, sqlite3.Error) as e:
        st.error(f"Not saved: {e}")
        return
    summary = (
        f"Receipt {receipt_id}: header={','.join(done.changed_fields) or '-'} "
        f"added={done.added} updated={done.updated} deleted={done.deleted}"
        f"{' confirmed' if done.accepted else ''}"
    )
    st.session_state.setdefault("saved", []).append(summary)
    if done_file := os.getenv("PTRACK_REVIEW_DONE"):
        # written per save, so the command can report it after Ctrl+C
        with Path(done_file).with_suffix(".saved").open("a", encoding="utf-8") as log:
            log.write(summary + "\n")
    _discard(receipt_id)
    st.session_state.flash = summary
    st.rerun()


def _close() -> None:
    st.session_state.closed = True
    if done_file := os.getenv("PTRACK_REVIEW_DONE"):
        Path(done_file).write_text("\n".join(st.session_state.get("saved", [])), encoding="utf-8")


def _is_unsaved(draft: Draft) -> bool:
    """Whether the draft would change anything compared with the loaded receipt."""
    current, _ = table.rows_to_edited(draft.header, draft.rows)
    loaded, _ = table.rows_to_edited(
        table.header_from_view(draft.view), table.lines_to_rows(draft.view.lines)
    )
    return current is None or current != loaded


def _keep_editing() -> None:
    st.session_state.confirm_close = False


def _close_panel(clicked: bool) -> None:
    """Close, or first ask to confirm if that would lose edits.

    Runs after the receipt panel, so edits sent along with the click are counted.
    """
    if not clicked and not st.session_state.get("confirm_close"):
        return
    drafts: dict[int, Draft] = st.session_state.get("drafts", {})
    unsaved = sorted(i for i, draft in drafts.items() if _is_unsaved(draft))
    if not unsaved:
        st.session_state.confirm_close = False
        if clicked:
            _close()
            st.rerun()
        return
    st.session_state.confirm_close = True
    st.warning(f"Unsaved edits on receipt {', '.join(map(str, unsaved))} will be lost.")
    st.button("Close anyway", on_click=_close)
    st.button("Keep editing", on_click=_keep_editing)


def _receipt_panel(draft: Draft) -> None:
    view = draft.view
    st.text(f"File: {view.file_name}\nStatus: {view.status.value}")
    if view.review_reason:
        st.text(f"Review: {view.review_reason}")
    with _db() as conn:
        chains = [r["code"] for r in conn.execute("SELECT code FROM chain ORDER BY code")]
    slots = _header_form(draft, chains)
    _editor(draft)

    edited, errors = table.rows_to_edited(draft.header, draft.rows)
    for error in errors:
        if error.row is None:
            slots[error.field].error(error.message)
        else:
            st.error(f"Row {error.row + 1}, {error.field}: {error.message}")
    if edited is not None:
        edited, notices = table.check_names(edited, draft.view.lines, draft.rows)
        for notice in notices:
            st.warning(notice)

    try:
        total: int | None = service.parse_amount(draft.header["total"])
    except ValueError:
        total = None
    lines_sum, _ = table.sum_check(draft.rows, total)
    shown = "-" if total is None else format_eur(total)
    message = f"Sum of lines: {format_eur(lines_sum)} | Total: {shown}"
    # accepting allows a 1 cent difference (parsing/validate.py)
    if total is not None and abs(lines_sum - total) <= 1:
        st.success(message)
    else:
        st.error(message)

    if draft.stale:
        st.warning("This receipt changed since it was loaded. Reload it; your edits will be lost.")
        st.button("Reload", on_click=_discard, args=(view.id,))
    left, middle, right = st.columns(3)
    blocked = edited is None or draft.stale
    # keyed so that a click on the previous receipt's button cannot act on this one
    suffix = f"{view.id}_{draft.rev}"
    save = left.button("Save", disabled=blocked, type="primary", key=f"save_{suffix}")
    accept = middle.button("Save & accept", disabled=blocked, key=f"accept_{suffix}")
    right.button("Discard", on_click=_discard, args=(view.id,), key=f"discard_{suffix}")
    if edited is not None and (save or accept):
        _save(draft, edited, accept=accept)
        if draft.stale:
            st.rerun()

    with st.expander("Raw OCR text"):
        numbered = (f"{i:>3}  {line}" for i, line in enumerate(view.raw_text.splitlines(), 1))
        st.code("\n".join(numbered), language=None)


def main() -> None:
    """Render the review window."""
    st.set_page_config(page_title="Review receipts", layout="wide")
    if st.session_state.get("closed"):
        st.success("Closed. You can close this tab.")
        return
    ids = [int(i) for i in os.getenv("PTRACK_REVIEW_IDS", "").split(",") if i]
    if not ids:
        st.info("No receipts to review.")
        return
    # a second click can arrive before its button is redrawn as disabled
    pos = min(max(st.session_state.get("pos", 0), 0), len(ids) - 1)
    st.session_state.pos = pos
    receipt_id = ids[pos]

    previous, following, close = st.columns(3)
    back = previous.button("Previous", disabled=pos == 0)
    forward = following.button("Next", disabled=pos == len(ids) - 1)
    step = int(forward) - int(back)
    close_clicked = close.button("Close", help="Asks first if there are unsaved edits.")
    close_slot = st.container()
    st.subheader(f"Receipt {receipt_id} ({pos + 1} of {len(ids)})")
    if flash := st.session_state.pop("flash", None):
        st.success(f"Saved. {flash}")

    try:
        draft = _draft(receipt_id)
    except service.ReviewNotFoundError as e:
        st.error(str(e))
        # the previous receipt's widget state is dropped, so returning must rebuild it
        st.session_state.shown = None
        with close_slot:
            _close_panel(close_clicked)
        _move(step)
        return
    image_column, data_column = st.columns([2, 3])
    with image_column:
        _image_panel(draft.view)
    with data_column:
        _receipt_panel(draft)
    with close_slot:
        _close_panel(close_clicked)
    _move(step)


if __name__ == "__main__":
    main()
