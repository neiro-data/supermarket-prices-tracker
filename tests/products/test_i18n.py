"""English canonical names with German/Portuguese translations (invented data only)."""

import sqlite3
import tomllib
import unicodedata
from importlib import resources
from typing import Any

import pytest
from click.testing import Result
from typer.testing import CliRunner

from price_tracker.cli import app
from price_tracker.products import catalog, cli
from price_tracker.products.matching import reject, suggest
from price_tracker.products.normalize import identity_key, normalize_name
from tests.parsing.test_review_cli import cli_db  # noqa: F401
from tests.products.test_matching import add_cp

runner = CliRunner()


def _data(name: str) -> dict[str, Any]:
    text = resources.files("price_tracker").joinpath("data", name).read_text(encoding="utf-8")
    return tomllib.loads(text)


def _names(db: sqlite3.Connection, canonical_id: int) -> tuple[str, str | None, str | None]:
    row = db.execute(
        "SELECT name, name_de, name_pt FROM canonical_product WHERE id = ?", (canonical_id,)
    ).fetchone()
    return row["name"], row["name_de"], row["name_pt"]


# --- suggestions -----------------------------------------------------------------------------


@pytest.mark.parametrize(("chain", "raw"), [("rewe", "KARTOFFELN"), ("continente", "BATATAS")])
def test_suggest_matches_translation(db: sqlite3.Connection, chain: str, raw: str) -> None:
    cid = catalog.add_canonical(db, "Potatoes", "kg", name_de="Kartoffeln", name_pt="Batatas")
    cp = add_cp(db, chain, identity_key(raw))

    result = suggest(db, cp)

    assert [(s.canonical_id, s.name, s.via) for s in result] == [(cid, "Potatoes", "canonical")]


@pytest.mark.parametrize(("chain", "raw"), [("rewe", "KARTOFFELN"), ("continente", "BATATAS")])
def test_suggest_without_translations_finds_nothing(
    db: sqlite3.Connection, chain: str, raw: str
) -> None:
    catalog.add_canonical(db, "Potatoes", "kg")
    cp = add_cp(db, chain, identity_key(raw))

    assert suggest(db, cp) == []


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_suggest_ignores_accents(db: sqlite3.Connection, form: str) -> None:
    name_pt = unicodedata.normalize(form, "Pão de teste")  # type: ignore[arg-type]
    cid = catalog.add_canonical(db, "Test bread", "pc", name_pt=name_pt)
    cp = add_cp(db, "continente", identity_key("PAO DE TESTE"))

    result = suggest(db, cp)

    assert [(s.canonical_id, s.score) for s in result] == [(cid, 100)]
    assert _names(db, cid)[2] == name_pt  # stored accents are kept


def test_rejected_canonical_stays_hidden_through_translations(db: sqlite3.Connection) -> None:
    cid = catalog.add_canonical(db, "Potatoes", "kg", name_de="Kartoffeln", name_pt="Batatas")
    cp = add_cp(db, "continente", "batatas")
    reject(db, cp, cid)

    assert suggest(db, cp) == []


def test_one_suggestion_per_canonical(db: sqlite3.Connection) -> None:
    cid = catalog.add_canonical(db, "Muesli", "kg", name_de="Müsli", name_pt="Muesli")
    mapped = add_cp(db, "lidl", "muesli")
    db.execute("UPDATE chain_product SET canonical_product_id = ? WHERE id = ?", (cid, mapped))
    cp = add_cp(db, "rewe", "muesli")

    result = suggest(db, cp)

    assert [(s.canonical_id, s.via) for s in result] == [(cid, "canonical")]


# --- catalog and canonical CLI ---------------------------------------------------------------


def test_add_strips_names_and_blank_translation_is_null(db: sqlite3.Connection) -> None:
    cid = catalog.add_canonical(db, "  Potatoes ", "kg", name_de="  ", name_pt=" Batatas ")

    assert _names(db, cid) == ("Potatoes", None, "Batatas")


@pytest.mark.parametrize("name", ["", "   "])
def test_add_blank_english_name_rejected(db: sqlite3.Connection, name: str) -> None:
    with pytest.raises(ValueError, match="English name"):
        catalog.add_canonical(db, name, "kg", name_de="Kartoffeln")

    assert db.execute("SELECT COUNT(*) FROM canonical_product").fetchone()[0] == 0


def _add_potatoes() -> None:
    args = ["canonical", "add", "Potatoes", "--unit", "kg"]
    res = runner.invoke(app, [*args, "--name-de", "Kartoffeln", "--name-pt", "Batatas"])
    assert res.exit_code == 0, res.output


def _rename(*args: str) -> Result:
    return runner.invoke(app, ["canonical", "rename", "1", *args])


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--name-pt", "Batata nova"], ("Potatoes", "Kartoffeln", "Batata nova")),
        (["--name-de", "Erdapfel"], ("Potatoes", "Erdapfel", "Batatas")),
        (["Spuds"], ("Spuds", "Kartoffeln", "Batatas")),
        (["--name-pt", ""], ("Potatoes", "Kartoffeln", None)),
        (["--name-de", ""], ("Potatoes", None, "Batatas")),
    ],
)
def test_rename_changes_only_given_names(
    cli_db: sqlite3.Connection,  # noqa: F811
    args: list[str],
    expected: tuple[str, str | None, str | None],
) -> None:
    _add_potatoes()

    res = _rename(*args)

    assert res.exit_code == 0, res.output
    assert _names(cli_db, 1) == expected


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["   "], "English name"),
        (["", "--name-pt", "Outra"], "English name"),
        ([], "nothing to change"),
    ],
)
def test_rename_rejected_leaves_names(
    cli_db: sqlite3.Connection,  # noqa: F811
    args: list[str],
    message: str,
) -> None:
    _add_potatoes()

    res = _rename(*args)

    assert res.exit_code == 1
    assert message in res.output
    assert _names(cli_db, 1) == ("Potatoes", "Kartoffeln", "Batatas")


def test_rename_unknown_id_fails(cli_db: sqlite3.Connection) -> None:  # noqa: F811
    res = runner.invoke(app, ["canonical", "rename", "99", "--name-de", "X"])

    assert res.exit_code == 1
    assert "no canonical_product 99" in res.output


def test_list_shows_translations(
    cli_db: sqlite3.Connection,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli.console, "_width", 200)
    _add_potatoes()

    res = runner.invoke(app, ["canonical", "list"])

    assert res.exit_code == 0, res.output
    assert "Kartoffeln" in res.output
    assert "Batatas" in res.output


def test_merge_keeps_target_translation_and_fills_missing(db: sqlite3.Connection) -> None:
    src = catalog.add_canonical(db, "Spuds", "kg", name_de="Erdapfel", name_pt="Batatas")
    tgt = catalog.add_canonical(db, "Potatoes", "kg", name_de="Kartoffeln")

    catalog.merge_canonical(db, src, tgt)

    assert _names(db, tgt) == ("Potatoes", "Kartoffeln", "Batatas")
    assert db.execute("SELECT COUNT(*) FROM canonical_product").fetchone()[0] == 1


# --- match review ----------------------------------------------------------------------------


def _review(*answers: str) -> Result:
    # choice "n", the given answers, then unit, category and "remember as rule"
    keys = ["n", *answers, "kg", "", "n"]
    res = runner.invoke(app, ["match", "review"], input="".join(f"{k}\n" for k in keys))
    assert res.exit_code == 0, res.output
    return res


def test_review_blank_english_name_asks_again(cli_db: sqlite3.Connection) -> None:  # noqa: F811
    add_cp(cli_db, "rewe", "kartoffeln")

    res = _review("", "   ", "Potatoes", "", "")

    assert res.output.count("The English name is required.") == 2
    assert _names(cli_db, 1)[0] == "Potatoes"


@pytest.mark.parametrize(
    ("chain", "normalized", "expected"),
    [
        ("rewe", "kartoffeln", ("Potatoes", "Kartoffeln", None)),
        ("continente", "batatas", ("Potatoes", None, "Batatas")),
    ],
)
def test_review_enter_takes_default_of_chain_language(
    cli_db: sqlite3.Connection,  # noqa: F811
    chain: str,
    normalized: str,
    expected: tuple[str, str | None, str | None],
) -> None:
    add_cp(cli_db, chain, normalized)

    _review("Potatoes", "", "")

    assert _names(cli_db, 1) == expected


@pytest.mark.parametrize(
    ("chain", "normalized", "answers", "expected"),
    [
        ("rewe", "kartoffeln", ("-", ""), ("Potatoes", None, None)),
        ("continente", "batatas", ("", "-"), ("Potatoes", None, None)),
        ("rewe", "kartoffeln", ("Erdapfel", "Batatas"), ("Potatoes", "Erdapfel", "Batatas")),
    ],
)
def test_review_translation_can_be_skipped_or_typed(
    cli_db: sqlite3.Connection,  # noqa: F811
    chain: str,
    normalized: str,
    answers: tuple[str, str],
    expected: tuple[str, str | None, str | None],
) -> None:
    add_cp(cli_db, chain, normalized)

    _review("Potatoes", *answers)

    assert _names(cli_db, 1) == expected


# --- categories and abbreviations ------------------------------------------------------------


def test_every_seed_category_has_portuguese_name() -> None:
    top = _data("categories.toml")["categories"]
    nodes = dict(top)
    for node in top.values():
        nodes.update(node.get("children", {}))

    missing = [slug for slug, n in nodes.items() if not str(n.get("name_pt", "")).strip()]

    assert missing == []


def test_categories_add_and_list_portuguese_name(
    cli_db: sqlite3.Connection,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli.console, "_width", 200)
    args = ["categories", "add", "x-top", "--name-de", "X", "--name-en", "X"]

    added = runner.invoke(app, [*args, "--name-pt", "Categoria de teste"])
    listed = runner.invoke(app, ["categories", "list"])

    assert added.exit_code == 0, added.output
    assert "Categoria de teste" in listed.output


def test_abbreviation_keys_unique_ignoring_case() -> None:
    # tomllib already rejects exact duplicates; lookup lowercases keys
    keys = [k.lower() for k in _data("abbreviations.toml")["abbreviations"]]

    assert len(keys) == len(set(keys))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("IOG NATURAL", "iogurte natural"),
        ("QJO.FRANG", "queijo frango"),
        ("MANT", "manteiga"),
        ("DESNAT", "desnatado"),
        ("REFR CONG", "refrigerante congelado"),
    ],
)
def test_portuguese_abbreviations_expand(raw: str, expected: str) -> None:
    assert normalize_name(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Mantel", "mantel"),
        ("Frankfurter", "frankfurter"),
        ("Refill Conga", "refill conga"),
        ("TK-Gemüse", "tiefkuehl gemuese"),
    ],
)
def test_german_names_normalise_as_before(raw: str, expected: str) -> None:
    assert normalize_name(raw) == expected
