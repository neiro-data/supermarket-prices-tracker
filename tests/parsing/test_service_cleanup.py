import sqlite3

from price_tracker.parsing.service import parse_source_file

NOISY = "Lidl Filiale\nMILCH O,41 A\nzu zahlen 0,41\n"


def _insert(db: sqlite3.Connection, method: str) -> int:
    cur = db.execute(
        "INSERT INTO source_file (sha256, original_name, archive_path, media_type, "
        "extraction_method, ocr_confidence, raw_text, ingested_at) "
        "VALUES (?, ?, 'x', 'image', ?, 90, ?, '2026-01-01T00:00:00')",
        (method, method, method, NOISY),
    )
    return int(cur.lastrowid or 0)


def _totals(db: sqlite3.Connection, rid: int) -> list[int]:
    rows = db.execute(
        "SELECT line_total_cents FROM receipt_line WHERE receipt_id = ?", (rid,)
    ).fetchall()
    return [r[0] for r in rows]


def test_ocr_cleaned_text_layer_not(db: sqlite3.Connection) -> None:
    ocr = _insert(db, "ocr")
    layer = _insert(db, "text_layer")
    r_ocr = parse_source_file(db, ocr)
    r_layer = parse_source_file(db, layer)
    assert 41 in _totals(db, r_ocr)
    assert 41 not in _totals(db, r_layer)
    raw = db.execute("SELECT raw_text FROM source_file WHERE id = ?", (ocr,)).fetchone()[0]
    assert raw == NOISY
