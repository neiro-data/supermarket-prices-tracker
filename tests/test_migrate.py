import re
import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from price_tracker.cli import app
from price_tracker.db import migrate
from price_tracker.db.connection import connect
from price_tracker.db.migrate import apply_migrations


def test_apply_and_idempotent(tmp_path: Path) -> None:
    conn = connect(tmp_path / "m.db")
    assert apply_migrations(conn) == [1, 2, 3, 4, 5, 6, 7]
    assert apply_migrations(conn) == []
    versions = [r["version"] for r in conn.execute("SELECT version FROM schema_migrations")]
    assert versions == [1, 2, 3, 4, 5, 6, 7]


def test_foreign_keys_on(db: sqlite3.Connection) -> None:
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_view_folds_discount_and_price_per_base(db: sqlite3.Connection) -> None:
    db.execute(
        "INSERT INTO source_file (id, sha256, original_name, archive_path, media_type, "
        "extraction_method, raw_text, ingested_at) VALUES (1, 'x', 'a', 'a', 'pdf', "
        "'text_layer', '', '2024-01-01T00:00:00')"
    )
    db.execute(
        "INSERT INTO receipt (id, source_file_id, parser_profile, parse_confidence, status, "
        "created_at, updated_at) VALUES (1, 1, 'generic', 1.0, 'parsed', 'n', 'n')"
    )
    db.execute(
        "INSERT INTO receipt_line (receipt_id, line_no, raw_text, line_type, line_total_cents, "
        "base_quantity_milli) VALUES (1, 1, 'A', 'item', 200, 500)"
    )
    db.execute(
        "INSERT INTO receipt_line (receipt_id, line_no, raw_text, line_type, line_total_cents, "
        "applies_to_line_no) VALUES (1, 2, 'D', 'discount', -50, 1)"
    )
    row = db.execute(
        "SELECT effective_total_cents, price_per_base_cents FROM v_line_effective"
    ).fetchall()
    assert len(row) == 1
    assert row[0]["effective_total_cents"] == 150
    assert row[0]["price_per_base_cents"] == 300


def test_upgrade_from_3_keeps_data_and_extends_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = connect(tmp_path / "up.db")
    every = migrate._discover()
    with monkeypatch.context() as m:
        m.setattr(migrate, "_discover", lambda: [x for x in every if x[0] <= 3])
        assert apply_migrations(conn) == [1, 2, 3]
    conn.execute("INSERT INTO chain (id, code, name) VALUES (1, 'testchain', 'Testchain')")
    conn.execute(
        "INSERT INTO source_file (id, sha256, original_name, archive_path, media_type, "
        "extraction_method, raw_text, ingested_at) VALUES (1, 'x', 'a', 'a', 'pdf', "
        "'text_layer', '', 't')"
    )
    conn.execute(
        "INSERT INTO receipt (id, source_file_id, chain_id, parser_profile, parse_confidence, "
        "status, created_at, updated_at) VALUES (1, 1, 1, 'x', 1.0, 'parsed', 't', 't')"
    )
    conn.execute(
        "INSERT INTO chain_product (id, chain_id, raw_name, normalized_name, pack_size_milli, "
        "pack_unit) VALUES (1, 1, 'Testnudeln 500g', 'testnudeln #500g', 500, 'kg')"
    )
    conn.execute(
        "INSERT INTO receipt_line (receipt_id, line_no, raw_text, line_type, chain_product_id, "
        "line_total_cents, base_quantity_milli) VALUES (1, 1, 'A', 'item', 1, 100, 500)"
    )

    assert apply_migrations(conn) == [4, 5, 6, 7]

    row = conn.execute("SELECT * FROM v_line_effective").fetchone()
    assert (row["effective_total_cents"], row["price_per_base_cents"]) == (100, 200)
    assert (row["article_no"], row["base_unit"], row["price_base_unit"]) == (None, None, "kg")


_VIEW_COLUMNS_V6 = {
    "line_id", "receipt_id", "line_no", "raw_text", "quantity_milli", "quantity_unit",
    "unit_price_cents", "line_total_cents", "effective_total_cents", "base_quantity_milli",
    "price_per_base_cents", "purchased_at", "currency", "receipt_status", "chain_id",
    "chain_code", "chain_name", "store_id", "store_city", "chain_product_id",
    "chain_product_name", "ean", "canonical_product_id", "canonical_product_name", "base_unit",
    "category_id", "category_slug", "category_name_de", "category_name_en",
    "category_name_pt", "parent_category_slug", "parent_category_name_de",
    "parent_category_name_en", "parent_category_name_pt", "article_no", "price_base_unit",
}  # fmt: skip


def _v5_db_with_rows(path: Path, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    """Schema version 5 holding one invented, fully mapped receipt line."""
    conn = connect(path)
    every = migrate._discover()
    with monkeypatch.context() as m:
        m.setattr(migrate, "_discover", lambda: [x for x in every if x[0] <= 5])
        assert apply_migrations(conn) == [1, 2, 3, 4, 5]
    for sql in (
        "INSERT INTO category (id, slug, name_de, name_en) "
        "VALUES (1, 'obst-gemuese', 'Obst', 'Fruit')",
        "INSERT INTO category (id, parent_id, slug, name_de, name_en) "
        "VALUES (2, 1, 'obst', 'Obst', 'Fruit')",
        "INSERT INTO canonical_product (id, name, category_id, base_unit, created_at) "
        "VALUES (1, 'Testfruit', 2, 'kg', 't')",
        "INSERT INTO chain (id, code, name) VALUES (1, 'testchain', 'Testchain')",
        "INSERT INTO source_file (id, sha256, original_name, archive_path, media_type, "
        "extraction_method, raw_text, ingested_at) "
        "VALUES (1, 'x', 'a', 'a', 'pdf', 'text_layer', '', 't')",
        "INSERT INTO receipt (id, source_file_id, chain_id, parser_profile, parse_confidence, "
        "status, created_at, updated_at) VALUES (1, 1, 1, 'x', 1.0, 'parsed', 't', 't')",
        "INSERT INTO chain_product (id, chain_id, raw_name, normalized_name, "
        "canonical_product_id) VALUES (1, 1, 'TESTFRUIT', 'testfruit', 1)",
        "INSERT INTO receipt_line (receipt_id, line_no, raw_text, line_type, chain_product_id, "
        "line_total_cents, base_quantity_milli, article_no) "
        "VALUES (1, 1, 'A', 'item', 1, 100, 500, '000')",
    ):
        conn.execute(sql)
    return conn


def test_upgrade_from_5_keeps_data_and_extends_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = _v5_db_with_rows(tmp_path / "v5.db", monkeypatch)

    applied = apply_migrations(conn)

    assert applied == [6, 7]
    cur = conn.execute("SELECT * FROM v_line_effective")
    assert {d[0] for d in cur.description} == _VIEW_COLUMNS_V6
    row = cur.fetchone()
    assert (row["canonical_product_name"], row["price_per_base_cents"]) == ("Testfruit", 200)
    assert (row["article_no"], row["price_base_unit"]) == ("000", "kg")
    assert (row["category_slug"], row["parent_category_slug"]) == ("fruits", "fruit-vegetables")
    assert (row["category_name_pt"], row["parent_category_name_pt"]) == (None, None)
    canonical = conn.execute("SELECT name_de, name_pt FROM canonical_product").fetchone()
    assert tuple(canonical) == (None, None)


@pytest.mark.parametrize("start", ["fresh", "v5"])
def test_init_fills_portuguese_category_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: str
) -> None:
    path = tmp_path / "init.db"
    if start == "v5":
        _v5_db_with_rows(path, monkeypatch).close()
    monkeypatch.setenv("PTRACK_DB_PATH", str(path))
    monkeypatch.setenv("PTRACK_DATA_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    res = CliRunner().invoke(app, ["init"])

    assert res.exit_code == 0, res.output
    conn = connect(path)
    unfilled = conn.execute("SELECT COUNT(*) FROM category WHERE name_pt IS NULL").fetchone()[0]
    assert unfilled == 0
    if start == "v5":
        row = conn.execute("SELECT * FROM v_line_effective").fetchone()
        assert (row["category_name_pt"], row["parent_category_name_pt"]) == (
            "Fruta",
            "Fruta e Legumes",
        )
    conn.close()


def _v6_db_with_german_slugs(path: Path, monkeypatch: pytest.MonkeyPatch) -> sqlite3.Connection:
    """Schema version 6 with German slugs, one own category and invented products."""
    conn = connect(path)
    every = migrate._discover()
    with monkeypatch.context() as m:
        m.setattr(migrate, "_discover", lambda: [x for x in every if x[0] <= 6])
        apply_migrations(conn)
    conn.executescript(
        """
        INSERT INTO category (id, parent_id, slug, name_de, name_en) VALUES
            (1, NULL, 'obst-gemuese', 'x', 'x'),
            (2, 1, 'gemuese', 'x', 'x'),
            (3, 1, 'kartoffeln-zwiebeln', 'x', 'x'),
            (4, 1, 'my-own', 'x', 'x');
        INSERT INTO chain (id, code, name) VALUES (1, 'testchain', 'Testchain');
        INSERT INTO canonical_product (id, name, category_id, base_unit, created_at) VALUES
            (1, 'Testcarrot', 2, 'kg', 't'), (2, 'Testpotato', 3, 'kg', 't'),
            (3, 'Testown', 4, 'kg', 't');
        INSERT INTO chain_product (id, chain_id, raw_name, normalized_name, category_id)
            VALUES (1, 1, 'X', 'x', 3);
        """
    )
    return conn


@pytest.mark.parametrize("command", [["init"], ["categories", "reseed"]])
def test_english_slugs_keep_links_and_add_no_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    path = tmp_path / "v6.db"
    _v6_db_with_german_slugs(path, monkeypatch).close()
    monkeypatch.setenv("PTRACK_DB_PATH", str(path))
    monkeypatch.setenv("PTRACK_DATA_DIR", str(tmp_path))

    res = CliRunner().invoke(app, command)

    assert res.exit_code == 0, res.output
    conn = connect(path)
    linked = conn.execute(
        "SELECT p.name, c.slug, c.name_en FROM canonical_product AS p "
        "JOIN category AS c ON c.id = p.category_id ORDER BY p.id"
    ).fetchall()
    assert [tuple(r) for r in linked] == [
        ("Testcarrot", "vegetables", "Vegetables"),
        ("Testpotato", "vegetables", "Vegetables"),
        ("Testown", "my-own", "x"),
    ]
    assert conn.execute("SELECT category_id FROM chain_product").fetchone()[0] == 2
    slugs = {r[0] for r in conn.execute("SELECT slug FROM category")}
    assert not slugs & {"obst-gemuese", "gemuese", "kartoffeln-zwiebeln"}
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_slug_map_targets_match_seed_taxonomy(db: sqlite3.Connection) -> None:
    """Every renamed slug exists in categories.toml, so `init` updates it, not adds another."""
    sql = next(body for version, _, body in migrate._discover() if version == 7)
    targets = re.findall(r"^    \('[\w-]+', '([\w-]+)'\)", sql, flags=re.MULTILINE)
    slugs = {r["slug"] for r in db.execute("SELECT slug FROM category")}
    assert len(targets) == len(set(targets)) == 56
    assert slugs - set(targets) == {
        "baby", "butter-margarine", "non-food", "dessert", "ready-meal",
    }  # fmt: skip
    assert set(targets) <= slugs
