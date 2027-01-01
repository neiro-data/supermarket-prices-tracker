"""Review service, on invented receipts."""

import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from price_tracker.domain.models import LineType, ParsedStore, ReceiptStatus, Unit
from price_tracker.parsing.service import parse_source_file
from price_tracker.review import service

STORE = ParsedStore(street="Testweg 1", postal_code="00000", city="Testdorf")
FIXTURES = Path(__file__).parent.parent / "fixtures" / "receipts"


def make_receipt(db: sqlite3.Connection, name: str) -> int:
    source = db.execute(
        "INSERT INTO source_file (sha256, original_name, archive_path, media_type, "
        "extraction_method, raw_text, ingested_at) "
        "VALUES (?, ?, 'x', 'image', 'ocr', 'invented', '2026-01-01T00:00:00')",
        (name, name),
    ).lastrowid
    chain = db.execute("SELECT id FROM chain WHERE code = 'rewe'").fetchone()["id"]
    cur = db.execute(
        "INSERT INTO receipt (source_file_id, chain_id, purchased_at, total_cents, "
        "parser_profile, parse_confidence, status, created_at, updated_at) "
        "VALUES (?, ?, '2026-01-01T10:00:00', 300, 'generic', 1, 'needs_review', "
        "'2026-01-01T00:00:00', '2026-01-01T00:00:00')",
        (source, chain),
    )
    return int(cur.lastrowid or 0)


@pytest.fixture
def rid(db: sqlite3.Connection) -> int:
    receipt_id = make_receipt(db, "a")
    service.add_line(db, receipt_id, name="Testbrot", total_cents=300, article_no="111")
    return receipt_id


def edited(view: service.ReceiptView) -> service.EditedReceipt:
    return service.EditedReceipt(
        view.chain_code,
        view.purchased_at,
        view.total_cents,
        view.store,
        tuple(
            service.EditedLine(
                ln.line_id,
                ln.line_type,
                ln.name,
                ln.article_no,
                ln.quantity_milli,
                ln.unit,
                ln.unit_price_cents,
                ln.line_total_cents,
            )
            for ln in view.lines
        ),
    )


def products(db: sqlite3.Connection) -> dict[str, str | None]:
    rows = db.execute("SELECT raw_name, article_no FROM chain_product").fetchall()
    return {r["raw_name"]: r["article_no"] for r in rows}


def test_update_line_and_rename_carries_article_no(db: sqlite3.Connection, rid: int) -> None:
    service.update_line(
        db,
        rid,
        1,
        total_cents=250,
        quantity_milli=500,
        unit=Unit.KG,
        article_no="222",
        unit_price_cents=500,
        name="Testkaese",
    )
    (line,) = service.load_receipt(db, rid).lines
    assert (line.name, line.article_no, line.unit_price_cents) == ("Testkaese", "222", 500)
    assert (line.line_total_cents, line.quantity_milli, line.unit) == (250, 500, Unit.KG)
    assert products(db)["Testkaese"] == "222"


def test_missing_receipt_and_line(db: sqlite3.Connection, rid: int) -> None:
    assert service.needs_review_ids(db) == [rid]
    with pytest.raises(ValueError, match="No receipt 99"):
        service.load_receipt(db, 99)
    with pytest.raises(ValueError, match="No line 9"):
        service.delete_line(db, rid, 9)


def test_delete_clears_discount_link(db: sqlite3.Connection, rid: int) -> None:
    service.add_line(db, rid, name="Testsaft", total_cents=1)
    db.execute("UPDATE receipt_line SET applies_to_line_no = 1 WHERE line_no = 2")
    service.delete_line(db, rid, 1)
    rows = db.execute("SELECT line_no, applies_to_line_no FROM receipt_line").fetchall()
    assert [tuple(r) for r in rows] == [(2, None)]


def test_save_applies_diff_and_prunes(db: sqlite3.Connection, rid: int) -> None:
    view = service.load_receipt(db, rid)
    state = edited(view)
    new = service.EditedLine(None, LineType.ITEM, "Testsaft", "333", 1000, Unit.PC, 199, 199)
    summary = service.save_receipt(
        db,
        rid,
        replace(state, total_cents=199, store=STORE, lines=(new,)),
        view.updated_at,
        accept=True,
    )
    after = service.load_receipt(db, rid)
    assert (summary.added, summary.updated, summary.deleted) == (1, 0, 1)
    assert summary.changed_fields == ("total_cents", "store")
    assert (after.status, after.store) == (ReceiptStatus.CONFIRMED, STORE)
    assert products(db) == {"Testsaft": "333"}


@pytest.mark.parametrize("column", ["canonical_product_id", "ean", "category_id", "match_source"])
def test_prune_keeps_classified_products(db: sqlite3.Connection, rid: int, column: str) -> None:
    db.execute("PRAGMA foreign_keys = OFF")
    value = "manual" if column == "match_source" else 1
    db.execute(f"UPDATE chain_product SET {column} = ?", (value,))  # noqa: S608
    view = service.load_receipt(db, rid)
    service.save_receipt(db, rid, replace(edited(view), lines=()), view.updated_at)
    assert list(products(db)) == ["Testbrot"]


def test_unchanged_save_changes_nothing(db: sqlite3.Connection, rid: int) -> None:
    view = service.load_receipt(db, rid)
    summary = service.save_receipt(db, rid, edited(view), view.updated_at)
    assert (summary.changed_fields, summary.added, summary.updated, summary.deleted) == (
        (),
        0,
        0,
        0,
    )


def test_save_rolls_back(db: sqlite3.Connection, rid: int) -> None:
    view = service.load_receipt(db, rid)
    state = replace(edited(view), total_cents=999)
    with pytest.raises(service.StaleReceiptError):
        service.save_receipt(db, rid, state, "2000-01-01T00:00:00")
    with pytest.raises(service.AcceptRefusedError, match="lines sum"):
        service.save_receipt(db, rid, state, view.updated_at, accept=True)
    bad = replace(state.lines[0], line_id=None, unit="x")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="x"):
        service.save_receipt(db, rid, replace(state, lines=(bad,)), view.updated_at)
    assert service.load_receipt(db, rid) == view


def test_non_item_name_is_text_only(db: sqlite3.Connection, rid: int) -> None:
    service.update_line(db, rid, 1, line_type=LineType.DISCOUNT, name="Testrabatt")
    (line,) = service.load_receipt(db, rid).lines
    assert (line.name, line.raw_text) == (None, "Testrabatt")
    assert "Testrabatt" not in products(db)


def test_store_edits_leave_shared_store_alone(db: sqlite3.Connection, rid: int) -> None:
    other = make_receipt(db, "b")
    service.set_store(db, rid, STORE)
    service.set_store(db, other, STORE)
    assert db.execute("SELECT COUNT(*) FROM store").fetchone()[0] == 1
    with pytest.raises(ValueError, match="Other receipts"):
        service.set_store(db, rid, replace(STORE, city="Anderswo"))
    moved = replace(STORE, street="Beispielgasse 7")
    service.set_store(db, rid, moved)
    assert service.load_receipt(db, other).store == STORE
    assert service.load_receipt(db, rid).store == moved
    service.set_store(db, rid, replace(moved, city="Anderswo"))
    assert service.load_receipt(db, rid).store == replace(moved, city="Anderswo")


def test_city_without_address_does_not_match_other_town(db: sqlite3.Connection, rid: int) -> None:
    other = make_receipt(db, "b")
    service.set_store(db, other, ParsedStore(city="Anderswo"))
    service.set_store(db, rid, ParsedStore(city="Testdorf"))
    assert service.load_receipt(db, rid).store == ParsedStore(city="Testdorf")


def dump(db: sqlite3.Connection) -> dict[str, list[dict[str, Any]]]:
    """Every row a save may write."""
    return {
        table: [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY id")]  # noqa: S608
        for table in ("receipt", "receipt_line", "chain_product", "store")
    }


def without_stamp(state: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    rows = [{k: v for k, v in r.items() if k != "updated_at"} for r in state["receipt"]]
    return {**state, "receipt": rows}


def new_line(**changes: Any) -> service.EditedLine:
    line = service.EditedLine(None, LineType.ITEM, "Testsaft", None, 1000, Unit.PC, None, 100)
    return replace(line, **changes)


@pytest.mark.parametrize("fixture", sorted(p.stem for p in FIXTURES.glob("*.txt")))
def test_parsed_receipt_round_trip_changes_nothing(db: sqlite3.Connection, fixture: str) -> None:
    source = db.execute(
        "INSERT INTO source_file (sha256, original_name, archive_path, media_type, "
        "extraction_method, ocr_confidence, raw_text, ingested_at) "
        "VALUES (?, ?, 'x', 'image', 'ocr', 90, ?, '2026-01-01T00:00:00')",
        (fixture, fixture, (FIXTURES / f"{fixture}.txt").read_text(encoding="utf-8")),
    ).lastrowid
    receipt_id = parse_source_file(db, int(source or 0))
    view = service.load_receipt(db, receipt_id)
    before = dump(db)
    summary = service.save_receipt(db, receipt_id, edited(view), view.updated_at)
    assert summary == service.SaveSummary(receipt_id, (), 0, 0, 0, False)
    assert without_stamp(dump(db)) == without_stamp(before)


def test_round_trip_of_unlinked_and_non_item_lines(db: sqlite3.Connection, rid: int) -> None:
    view = service.load_receipt(db, rid)
    extra = (
        new_line(name="Testrabatt", line_type=LineType.DISCOUNT, line_total_cents=-10),
        new_line(name="Pfand", line_type=LineType.DEPOSIT, line_total_cents=25),
        new_line(name=None),
    )
    state = edited(view)
    service.save_receipt(db, rid, replace(state, lines=state.lines + extra), view.updated_at)
    db.execute("UPDATE receipt_line SET applies_to_line_no = 1 WHERE line_no = 2")
    view = service.load_receipt(db, rid)
    assert [ln.name for ln in view.lines] == ["Testbrot", None, None, None]
    # an editor may show the text of a non-item line in the name field
    shown = tuple(
        ln if ln.line_type is LineType.ITEM else replace(ln, name=v.raw_text)
        for ln, v in zip(edited(view).lines, view.lines, strict=True)
    )
    before = dump(db)
    for lines in (edited(view).lines, shown):
        current = service.load_receipt(db, rid)
        summary = service.save_receipt(
            db, rid, replace(edited(view), lines=lines), current.updated_at
        )
        assert (summary.added, summary.updated, summary.deleted) == (0, 0, 0)
    assert without_stamp(dump(db)) == without_stamp(before)


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ("unit", ValueError),
        ("line_type", ValueError),
        ("null_total", sqlite3.IntegrityError),
        ("unknown_id", ValueError),
        ("repeated_id", ValueError),
        ("chain", ValueError),
        ("date", ValueError),
        ("store_without_chain", ValueError),
        ("accept", service.AcceptRefusedError),
    ],
)
def test_save_failure_leaves_every_table_untouched(
    db: sqlite3.Connection, rid: int, failure: str, error: type[Exception]
) -> None:
    view = service.load_receipt(db, rid)
    kept = edited(view).lines[0]
    # header, store, delete and insert are all valid; only `failure` is not
    good = replace(edited(view), total_cents=999, store=STORE, lines=(new_line(),))
    bad = {
        "unit": replace(good, lines=(new_line(), new_line(unit="x"))),
        "line_type": replace(good, lines=(new_line(), new_line(line_type="x"))),
        "null_total": replace(good, lines=(new_line(), new_line(line_total_cents=None))),
        "unknown_id": replace(good, lines=(new_line(), replace(kept, line_id=999))),
        "repeated_id": replace(good, lines=(kept, kept)),
        "chain": replace(good, chain_code="nochain"),
        "date": replace(good, purchased_at="tomorrow"),
        "store_without_chain": replace(good, chain_code=None),
        "accept": good,
    }[failure]
    before = dump(db)
    with pytest.raises(error):
        service.save_receipt(db, rid, bad, view.updated_at, accept=failure == "accept")
    assert dump(db) == before
    assert not db.in_transaction


def test_save_rejects_line_of_another_receipt(db: sqlite3.Connection, rid: int) -> None:
    other = make_receipt(db, "b")
    service.add_line(db, other, name="Testsaft", total_cents=5)
    view = service.load_receipt(db, rid)
    foreign = edited(service.load_receipt(db, other)).lines
    before = dump(db)
    with pytest.raises(ValueError, match="Unknown or repeated"):
        service.save_receipt(db, rid, replace(edited(view), lines=foreign), view.updated_at)
    assert dump(db) == before


def test_second_save_from_same_view_is_stale(db: sqlite3.Connection, rid: int) -> None:
    # `updated_at` has 1-second resolution: start from an older stamp
    db.execute("UPDATE receipt SET updated_at = '2026-01-01T00:00:00'")
    view = service.load_receipt(db, rid)
    service.save_receipt(db, rid, replace(edited(view), total_cents=1), view.updated_at)
    with pytest.raises(service.StaleReceiptError):
        service.save_receipt(db, rid, edited(view), view.updated_at)
    assert service.load_receipt(db, rid).total_cents == 1


def test_save_edits_and_clears_fields(db: sqlite3.Connection, rid: int) -> None:
    service.update_line(db, rid, 1, unit_price_cents=300)
    view = service.load_receipt(db, rid)
    line = replace(edited(view).lines[0], article_no=None, unit_price_cents=None, name=None)
    state = replace(edited(view), total_cents=None, purchased_at=None, lines=(line,))
    summary = service.save_receipt(db, rid, state, view.updated_at)
    after = service.load_receipt(db, rid)
    assert summary.changed_fields == ("total_cents", "purchased_at")
    assert summary.updated == 1
    assert (after.total_cents, after.purchased_at) == (None, None)
    assert edited(after).lines == (line,)
    assert products(db) == {}
    assert db.execute("SELECT lines_sum_cents FROM receipt").fetchone()[0] == 300


def test_save_delete_unlinks_discount(db: sqlite3.Connection, rid: int) -> None:
    service.add_line(db, rid, name="Testsaft", total_cents=1)
    db.execute("UPDATE receipt_line SET applies_to_line_no = 1 WHERE line_no = 2")
    view = service.load_receipt(db, rid)
    service.save_receipt(
        db, rid, replace(edited(view), lines=edited(view).lines[1:]), view.updated_at
    )
    rows = db.execute("SELECT line_no, applies_to_line_no FROM receipt_line").fetchall()
    assert [tuple(r) for r in rows] == [(2, None)]


def test_prune_keeps_rejected_and_shared_products(db: sqlite3.Connection, rid: int) -> None:
    other = make_receipt(db, "b")
    service.add_line(db, other, name="Testbrot", total_cents=300)
    service.add_line(db, rid, name="Testsaft", total_cents=1)
    canonical = db.execute(
        "INSERT INTO canonical_product (name, base_unit, created_at) "
        "VALUES ('Invented juice', 'l', '2026-01-01T00:00:00')"
    ).lastrowid
    db.execute(
        "INSERT INTO match_rejection SELECT id, ?, '2026-01-01T00:00:00' FROM chain_product "
        "WHERE raw_name = 'Testsaft'",
        (canonical,),
    )
    view = service.load_receipt(db, rid)
    service.save_receipt(db, rid, replace(edited(view), lines=()), view.updated_at)
    assert sorted(products(db)) == ["Testbrot", "Testsaft"]
    assert service.load_receipt(db, other).lines[0].name == "Testbrot"


def test_accept_and_force(db: sqlite3.Connection, rid: int) -> None:
    service.set_header(db, rid, total_cents=1)
    with pytest.raises(service.AcceptRefusedError, match="lines sum 300 != total 1"):
        service.accept(db, rid)
    assert service.load_receipt(db, rid).status is ReceiptStatus.NEEDS_REVIEW
    service.accept(db, rid, force=True)
    assert service.load_receipt(db, rid).status is ReceiptStatus.CONFIRMED
    assert service.needs_review_ids(db) == []


def test_rejected_single_edits_roll_back(db: sqlite3.Connection, rid: int) -> None:
    before = dump(db)
    with pytest.raises(ValueError, match="Unknown chain"):
        service.set_header(db, rid, total_cents=1, chain_code="nochain")
    db.execute("UPDATE receipt SET chain_id = NULL")
    unchained = dump(db)
    with pytest.raises(ValueError, match="before renaming"):
        service.update_line(db, rid, 1, total_cents=1, name="Testsaft")
    with pytest.raises(ValueError, match="before --store-city"):
        service.set_header(db, rid, total_cents=1, store=STORE)
    assert dump(db) == unchained
    assert without_stamp(unchained)["receipt_line"] == before["receipt_line"]
    assert unchained["receipt"][0]["total_cents"] == before["receipt"][0]["total_cents"]


def test_add_line_writes_article_no_and_unit_price(db: sqlite3.Connection, rid: int) -> None:
    no = service.add_line(
        db, rid, name="Testsaft", total_cents=198, article_no="333", unit_price_cents=99
    )
    line = service.load_receipt(db, rid).lines[no - 1]
    assert (line.article_no, line.unit_price_cents, line.name) == ("333", 99, "Testsaft")
    assert products(db)["Testsaft"] == "333"


def test_exact_address_reuses_the_other_store(db: sqlite3.Connection, rid: int) -> None:
    other = make_receipt(db, "b")
    service.set_store(db, other, STORE)
    service.set_store(db, rid, replace(STORE, street="Beispielgasse 7"))
    service.set_store(db, rid, STORE)
    ids = db.execute("SELECT store_id FROM receipt").fetchall()
    assert ids[0][0] == ids[1][0]
    assert service.load_receipt(db, other).store == STORE


def test_rename_fixes_a_typo_on_a_line_with_article_no(db: sqlite3.Connection, rid: int) -> None:
    service.update_line(db, rid, 1, name="Testbrod")
    assert service.load_receipt(db, rid).lines[0].name == "Testbrod"


def test_city_edit_without_postal_code_is_not_lost(db: sqlite3.Connection, rid: int) -> None:
    other = make_receipt(db, "b")
    address = ParsedStore(street="Testweg 1", city="Testdorf")
    service.set_store(db, rid, address)
    service.set_store(db, other, address)
    service.set_store(db, rid, replace(address, city="Anderswo"))
    service.set_store(db, rid, replace(address, city="Beispielstadt"))
    assert service.load_receipt(db, rid).store == replace(address, city="Beispielstadt")


def test_partial_address_reuses_the_store_with_the_same_city(
    db: sqlite3.Connection, rid: int
) -> None:
    first, second = make_receipt(db, "b"), make_receipt(db, "c")
    address = ParsedStore(street="Testweg 1", city="Testdorf")
    service.set_store(db, first, address)
    service.set_store(db, second, replace(address, city="Anderswo"))
    service.set_store(db, rid, replace(address, city="Anderswo"))
    ids = db.execute("SELECT store_id FROM receipt WHERE id IN (?, ?)", (rid, second)).fetchall()
    assert ids[0][0] == ids[1][0]
    assert db.execute("SELECT COUNT(*) FROM store").fetchone()[0] == 2


def test_save_with_new_chain_relinks_item_lines(db: sqlite3.Connection, rid: int) -> None:
    service.add_line(db, rid, name="Testsaft", total_cents=1)
    view = service.load_receipt(db, rid)
    chain = db.execute("SELECT id, code FROM chain WHERE code != 'rewe' ORDER BY id").fetchone()

    service.save_receipt(db, rid, replace(edited(view), chain_code=chain["code"]), view.updated_at)

    rows = db.execute(
        "SELECT cp.chain_id, cp.raw_name FROM receipt_line l "
        "JOIN chain_product cp ON cp.id = l.chain_product_id ORDER BY l.line_no"
    ).fetchall()
    assert [tuple(r) for r in rows] == [(chain["id"], "Testbrot"), (chain["id"], "Testsaft")]
    assert products(db) == {"Testbrot": "111", "Testsaft": None}


@pytest.mark.parametrize("path", ["add_line", "save_receipt", "update_line"])
def test_empty_article_no_is_stored_as_null(db: sqlite3.Connection, rid: int, path: str) -> None:
    view = service.load_receipt(db, rid)

    if path == "add_line":
        service.add_line(db, rid, name="Testsaft", total_cents=1, article_no="")
    elif path == "save_receipt":
        state = edited(view)
        lines = (*state.lines, new_line(article_no=""))
        service.save_receipt(db, rid, replace(state, lines=lines), view.updated_at)
    else:
        service.update_line(db, rid, 1, article_no="")

    stored = db.execute("SELECT article_no FROM receipt_line ORDER BY line_no DESC").fetchone()
    assert stored["article_no"] is None
    assert "" not in products(db).values()


def test_street_of_another_town_keeps_the_typed_city(db: sqlite3.Connection, rid: int) -> None:
    other = make_receipt(db, "b")
    far = ParsedStore(street="Beispielgasse 7", city="Anderswo")
    service.set_store(db, other, far)
    service.set_store(db, rid, ParsedStore(street="Testweg 1", city="Testdorf"))

    service.set_store(db, rid, replace(far, city="Testdorf"))

    assert service.load_receipt(db, rid).store == replace(far, city="Testdorf")
    assert service.load_receipt(db, other).store == far


def test_set_header_chain_relinks_item_lines(db: sqlite3.Connection, rid: int) -> None:
    chain = db.execute("SELECT id, code FROM chain WHERE code != 'rewe' ORDER BY id").fetchone()

    service.set_header(db, rid, chain_code=chain["code"])

    row = db.execute(
        "SELECT cp.chain_id, cp.raw_name, cp.article_no FROM receipt_line l "
        "JOIN chain_product cp ON cp.id = l.chain_product_id"
    ).fetchone()
    assert tuple(row) == (chain["id"], "Testbrot", "111")


@pytest.mark.parametrize("abandon", ["rename", "delete"])
def test_chain_change_leaves_no_orphan_products(
    db: sqlite3.Connection, rid: int, abandon: str
) -> None:
    view = service.load_receipt(db, rid)
    wanted = edited(view)
    first, *rest = wanted.lines
    other = db.execute(
        "SELECT code FROM chain WHERE code != ? ORDER BY id", (view.chain_code,)
    ).fetchone()["code"]
    lines = (replace(first, name="Umbenannt"), *rest) if abandon == "rename" else tuple(rest)

    service.save_receipt(db, rid, replace(wanted, chain_code=other, lines=lines), view.updated_at)

    orphans = db.execute(
        "SELECT raw_name FROM chain_product WHERE id NOT IN "
        "(SELECT chain_product_id FROM receipt_line WHERE chain_product_id IS NOT NULL)"
    ).fetchall()
    assert [r["raw_name"] for r in orphans] == []


def test_second_partial_address_edit_keeps_the_private_copy(
    db: sqlite3.Connection, rid: int
) -> None:
    shared = ParsedStore(name="Laden", street="Nebenweg 1", city="Musterstadt")
    service.set_store(db, rid, shared)
    other = make_receipt(db, "other.txt")
    service.set_header(db, other, chain_code=service.load_receipt(db, rid).chain_code)
    service.set_store(db, other, shared)
    service.set_store(db, rid, replace(shared, name="Neu"))

    service.set_store(db, rid, replace(shared, name="Neuer"))

    assert service.load_receipt(db, rid).store == replace(shared, name="Neuer")
    assert service.load_receipt(db, other).store == shared
