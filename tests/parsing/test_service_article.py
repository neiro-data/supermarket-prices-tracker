"""Article numbers as match evidence and provisional prices (invented data only)."""

import sqlite3
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from price_tracker.analytics import queries
from price_tracker.analytics.engine import connect_analytics
from price_tracker.cli import app
from price_tracker.domain.models import LineType, ParsedLine, ParsedReceipt, ReceiptStatus, Unit
from price_tracker.parsing import service
from price_tracker.parsing.detect import ChainInfo
from price_tracker.parsing.pipeline import ParseOutcome
from price_tracker.products import catalog
from price_tracker.products.matching import assign, find_by_article
from price_tracker.products.normalize import identity_key
from tests.parsing.test_review_cli import cli_db  # noqa: F401

runner = CliRunner()


def _line(
    name: str,
    article: str | None = None,
    qty: int = 1000,
    unit: Unit = Unit.PC,
    total: int = 100,
    no: int = 1,
) -> ParsedLine:
    return ParsedLine(no, name, LineType.ITEM, total, qty, unit, article_no=article, name=name)


def _parse(
    db: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    *lines: ParsedLine,
    chain: str = "aldi_sued",
    source_id: int | None = None,
) -> int:
    parsed = ParsedReceipt(chain, None, None, None, tuple(lines), 1.0)
    outcome = ParseOutcome(
        ChainInfo(chain, chain, ()), chain, parsed, ReceiptStatus.PARSED, None, None
    )
    monkeypatch.setattr(service, "parse_text", lambda *_: outcome)
    if source_id is None:
        n = db.execute("SELECT COUNT(*) FROM source_file").fetchone()[0]
        source_id = db.execute(
            "INSERT INTO source_file (sha256, original_name, archive_path, media_type, "
            "extraction_method, raw_text, ingested_at) "
            "VALUES (?, 'x', 'x', 'pdf', 'text_layer', '', 't')",
            (f"sha{n}",),
        ).lastrowid
    assert source_id is not None
    return service.parse_source_file(db, source_id)


def _products(db: sqlite3.Connection) -> list[str | None]:
    return [r[0] for r in db.execute("SELECT article_no FROM chain_product ORDER BY id")]


def _values(db: sqlite3.Connection) -> list[tuple[int | None, int | None, str | None]]:
    return [
        tuple(r)
        for r in db.execute(
            "SELECT base_quantity_milli, price_per_base_cents, price_base_unit "
            "FROM v_line_effective ORDER BY line_id"
        )
    ]


def test_similar_name_and_article_link(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parse(db, monkeypatch, _line("Testkarotten", "100030"))
    _parse(db, monkeypatch, _line("Testkaratten", "100030"))
    assert _products(db) == ["100030"]
    _parse(db, monkeypatch, _line("Testseife", "100030"))
    assert _products(db) == ["100030", "100030"]


def test_first_misread_article_is_healed(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parse(db, monkeypatch, _line("Testapfel lose", "300031"))
    _parse(db, monkeypatch, _line("Testapfel lose", "100031"))
    assert _products(db) == ["300031"]  # tie keeps the current value
    _parse(db, monkeypatch, _line("Testapfel lose", "100031"))
    assert _products(db) == ["100031"]


def test_pack_conflict_and_other_chain_stay_apart(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parse(db, monkeypatch, _line("Testreis 500g", "100032"))
    _parse(db, monkeypatch, _line("Testreis 1kg", "100032"))
    assert len(_products(db)) == 2
    _parse(db, monkeypatch, _line("Testreis 500g", "100032"), chain="lidl")
    assert len(_products(db)) == 3


def test_without_article_number_names_decide(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parse(db, monkeypatch, _line("Testkarotten"))
    _parse(db, monkeypatch, _line("Testkaratten"))
    assert _products(db) == [None, None]


def test_reparse_keeps_lines_and_article_numbers(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = (_line("Testkarotten", "100030"), _line("Testkaratten", "100030", no=2))
    rid = _parse(db, monkeypatch, *lines)
    source_id = db.execute("SELECT source_file_id FROM receipt WHERE id = ?", (rid,)).fetchone()[0]
    assert _parse(db, monkeypatch, *lines, source_id=source_id) == rid
    stored = [r[0] for r in db.execute("SELECT article_no FROM receipt_line ORDER BY line_no")]
    assert stored == ["100030", "100030"]
    assert _products(db) == ["100030"]


def test_unmapped_provisional_prices(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parse(
        db,
        monkeypatch,
        _line("Testnudeln 500g", qty=2000, total=200),
        _line("Testbirne lose", qty=500, unit=Unit.KG, total=100, no=2),
        _line("Testschwamm", no=3),
    )
    assert _values(db) == [(1000, 200, "kg"), (500, 200, "kg"), (None, None, None)]


def test_mapping_overwrites_provisional_value(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parse(db, monkeypatch, _line("Testnudeln 500g"))
    cp_id = db.execute("SELECT id FROM chain_product").fetchone()[0]
    assign(db, cp_id, catalog.add_canonical(db, "Testitem", "pc"), "manual", False)
    assert _values(db) == [(None, None, "pc")]


def test_weighed_product_sold_by_piece_has_no_value(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parse(db, monkeypatch, _line("Testbirne 500g", qty=500, unit=Unit.KG))
    _parse(db, monkeypatch, _line("Testbirne 500g"))
    assert _values(db)[1][:2] == (None, None)


def test_review_edits_refresh_value(
    cli_db: sqlite3.Connection,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rid = str(_parse(cli_db, monkeypatch, _line("Testnudeln 500g", total=200)))
    assert _values(cli_db) == [(500, 400, "kg")]

    def run(*args: str) -> None:
        res = runner.invoke(app, ["review", *args])
        assert res.exit_code == 0, res.output

    run("line", rid, "1", "--qty", "2")
    assert _values(cli_db) == [(1000, 200, "kg")]
    run("line", rid, "1", "--unit", "kg")
    assert _values(cli_db) == [(2000, 100, "kg")]
    run("line", rid, "1", "--unit", "pc", "--name", "Testschwamm")
    assert _values(cli_db) == [(None, None, None)]
    run("add-line", rid, "--name", "Testreis 1kg", "--total", "3,00")
    assert _values(cli_db)[1] == (1000, 300, "kg")


def _insert(db: sqlite3.Connection, name: str, article: str) -> int:
    chain_id = db.execute("SELECT id FROM chain WHERE code = 'aldi_sued'").fetchone()[0]
    cp_id = service.get_or_create_chain_product(db, chain_id, name, False)
    db.execute("UPDATE chain_product SET article_no = ? WHERE id = ?", (article, cp_id))
    return cp_id


def _find(db: sqlite3.Connection, key: str, article: str) -> int | None:
    chain_id = db.execute("SELECT id FROM chain WHERE code = 'aldi_sued'").fetchone()[0]
    return find_by_article(db, chain_id, key, article, None)


def test_article_candidates_highest_ratio_then_lowest_id(db: sqlite3.Connection) -> None:
    low = _insert(db, "testbrox", "100040")
    _insert(db, "testbroy", "100040")
    assert _find(db, "testbrot", "100040") == low
    closer = _insert(db, "testbrott", "100040")
    assert _find(db, "testbrot", "100040") == closer


def test_ratio_threshold_is_inclusive(db: sqlite3.Connection) -> None:
    cp_id = _insert(db, "abcde", "100041")
    assert _find(db, "abcdx", "100041") == cp_id  # ratio 80
    assert _find(db, "abcxy", "100041") is None  # ratio 60


def test_same_name_wins_over_article(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _insert(db, "Testbrot", "100042")
    _insert(db, "Testbrod", "100043")
    _parse(db, monkeypatch, _line("Testbrot", "100043"))
    used = db.execute("SELECT chain_product_id FROM receipt_line").fetchone()[0]
    assert used == first


def test_tie_without_current_takes_smallest_article(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    _parse(db, monkeypatch, _line("Testlauch", "900001"))
    articles = ("200002", "200002", "100002", "100002")
    _parse(db, monkeypatch, *(_line("Testlauch", a, no=i) for i, a in enumerate(articles, 1)))
    assert _products(db) == ["100002"]


@pytest.mark.parametrize("prefer_attach", [True, False])
def test_price_reports_skip_unmapped_values(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, prefer_attach: bool
) -> None:
    for chain in ("aldi_sued", "lidl"):
        _parse(db, monkeypatch, _line("Testnudeln 500g"), chain=chain)
    db.execute("UPDATE receipt SET purchased_at = '2026-01-15T10:00:00'")
    db.commit()
    assert [v[1] for v in _values(db)] == [200, 200]
    canonical = catalog.add_canonical(db, "Testitem", "kg")
    db.commit()
    con = connect_analytics(tmp_path / "test.db", prefer_attach=prefer_attach)
    try:
        assert queries.price_evolution(con, canonical).is_empty()
        assert queries.cheapest_chain(con, date(2026, 1, 1)).is_empty()
    finally:
        con.close()


def test_add_line_without_chain(
    cli_db: sqlite3.Connection,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rid = str(_parse(cli_db, monkeypatch, _line("Testnudeln 500g")))
    cli_db.execute("UPDATE receipt SET chain_id = NULL")
    cli_db.commit()
    res = runner.invoke(app, ["review", "add-line", rid, "--name", "Testreis", "--total", "1,00"])
    assert res.exit_code == 0, res.output
    row = cli_db.execute(
        "SELECT chain_product_id, base_quantity_milli FROM receipt_line WHERE line_no = 2"
    ).fetchone()
    assert tuple(row) == (None, None)


def test_line_without_pack_and_differing_candidate_packs_does_not_link(
    db: sqlite3.Connection,
) -> None:
    _insert(db, "Testreis 500g", "100044")
    _insert(db, "Testreis 1kg", "100044")
    assert _find(db, "testreis", "100044") is None


def test_differing_numbers_in_name_never_link(db: sqlite3.Connection) -> None:
    _insert(db, "Testmilch 1,5%", "100045")
    assert _find(db, identity_key("Testmilch 3,5%"), "100045") is None


def test_only_qualifying_known_packs_block_a_line_without_pack(db: sqlite3.Connection) -> None:
    sized = _insert(db, "Testreis 500g", "100046")
    _insert(db, "Testreis", "100046")  # unknown pack is not a differing one
    _insert(db, "Testreis 2 1kg", "100046")  # other numbers: its pack must not count
    _insert(db, "Testseife 2kg", "100046")  # other name: its pack must not count
    assert _find(db, "testreis", "100046") == sized
