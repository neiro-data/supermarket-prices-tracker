from pathlib import Path

import pytest

from price_tracker.parsing.cleanup import (
    clean_line,
    clean_ocr_text,
    clean_ocr_text_traced,
    should_clean,
)
from price_tracker.parsing.common import _DATE_RE, _TOTAL_RE, PRICE_RE

FIXTURES = Path(__file__).parent.parent / "fixtures" / "receipts"

CASES = [
    ("33, 06", "33,06", {"decimal_join"}),
    ("0, 25", "0,25", {"decimal_join"}),
    ("SOM. APPLE 0, 33", "SOM. APPLE 0,33", {"decimal_join"}),
    ("14. 11. 2026", "14.11.2026", {"date_join"}),
    ("0,50A%*", "0,50 A*", {"vat_tail"}),
    ("0,25 A x", "0,25 A*", {"vat_tail"}),
    ("0,25 A x |", "0,25 A*", {"edge_junk"}),
    ("| MINI WIENER 2,39 B", "MINI WIENER 2,39 B", {"edge_junk"}),
    ("j 740759 MILCH 1,09 A", "740759 MILCH 1,09 A", {"edge_junk"}),
    ("2 Stk x 1,59 |", "2 Stk x 1,59", {"edge_junk"}),
    ("13,44 ©", "13,44", {"edge_junk"}),
    ("O,41 A", "0,41 A", {"o_for_zero"}),
    ("0,566 kg x 1,99 EUR/ke", "0,566 kg x 1,99 EUR/kg", {"unit_kg"}),
    ("0,566 kg x 1,99 EUR/ka", "0,566 kg x 1,99 EUR/kg", {"unit_kg"}),
    ("2x - 1,19", "2 x 1,19", {"qty_dash"}),
    ("SUMME “EUR 33, 06", "SUMME EUR 33,06", {"quotes", "decimal_join"}),
    ("Kellogg’s", "Kelloggs", {"quotes"}),
    ("; 100010 Kirschtomaten 250g 1,49 A", "100010 Kirschtomaten 250g 1,49 A", {"lead_noise"}),
    ("- 100011 Snack-Paprika 1,29 A", "100011 Snack-Paprika 1,29 A", {"lead_noise"}),
    ("I  — . 100012 Birnen lose 0,71 A", "100012 Birnen lose 0,71 A", {"lead_noise"}),
    ("100013 Skyr Natur 4509 1,19 A", "100013 Skyr Natur 450g 1,19 A", {"g_for_nine"}),
    ("Quark 2509 1,29 A", "Quark 250g 1,29 A", {"g_for_nine"}),
    ("Mehl 10009 0,99 A", "Mehl 1000g 0,99 A", {"g_for_nine"}),
    ("100010 Testkeks 1,00 4", "100010 Testkeks 1,00 A", {"vat_four"}),
    ("100010 Testrabatt -1,00  4 ", "100010 Testrabatt -1,00 A", {"vat_four"}),
    ("100010 Testkeks : 1,00 A", "100010 Testkeks 1,00 A", {"name_tail"}),
    ("100010 Testkeks ; | ~ 1,00 A", "100010 Testkeks 1,00 A", {"name_tail"}),
    ("100010 Testkeks _: -1,00", "100010 Testkeks -1,00", {"name_tail"}),
    ("100010 Testkeks : 1,00 A x", "100010 Testkeks 1,00 A*", {"vat_tail", "name_tail"}),
    ("ALDIT PREIS 9,99", "ALDI PREIS 9,99", {"aldi_total"}),
    ("ALDl PREIS 9,99", "ALDI PREIS 9,99", {"aldi_total"}),
    ("ALD| PREIS 9,99", "ALDI PREIS 9,99", {"aldi_total"}),
    ("2 x q 1,00 .", "2 x 1,00 .", {"qty_letter"}),
    ("3 X k 2,22", "3 X 2,22", {"qty_letter"}),
    (
        "100010 Testkeks 2509 : 1,00 4",
        "100010 Testkeks 250g 1,00 A",
        {"vat_four", "name_tail", "g_for_nine"},
    ),
]

NEGATIVES = [
    "0,25 0,50",
    "2 Stk x 0,55",
    "ANANASWUERF400G",
    "8x220",
    "Rabatt 2x -0,40",
    "Pizza Salami 2 x 1,79 3,58 A",
    "Rabatt Pizza 0,40-",
    "0,566 kg x 1,99 EUR/kg 1,13 B",
    "Datum: 12.10.26 17:05",
    "POLO 1,99 A",
    "PFAND 0,25 EUR 0,25 A *",
    "- 0,274 kg x 2,29 EUR/kg",
    "Wein 2019 5,99 A",
    "Joghurt 6009",
    "Hauptstr. 1009",
    "100002 Butter 1,59 B",
    "x 123456 Foo 1,00 A",
    "- 10000 x 2",
    "-" * 60,
    "*" * 60,
    # vat_four
    "Testkeks 1,00 4",
    "100010 Testkeks 4",
    "100010 Testkeks 1,00 B",
    "12345 Beispielstadt",
    # name_tail
    "Testkeks : 1,00 A",
    "100010 Testkeks: 1,00 A",
    "100010 Testkeks - 1,00 A",
    "100010 Testkeks . 1,00 A",
    # aldi_total
    "ALDI PREIS 5,00",
    "ALDI PREISVORTEIL 1,00",
    "ALDIT PREIS 1,00 A",
    # qty_letter
    "2 x 1,00",
    "Testkeks 2 x q 1,00",
    "2 x q 1,00 A",
]


@pytest.mark.parametrize(("inp", "exp", "rules"), CASES)
def test_cases(inp: str, exp: str, rules: set[str]) -> None:
    out, fired = clean_line(inp)
    assert out == exp
    assert rules <= set(fired)


@pytest.mark.parametrize("line", NEGATIVES)
def test_negatives(line: str) -> None:
    assert clean_line(line) == (line, ())


def test_parser_ready() -> None:
    for row in ("33, 06", "0,50A%*", "0,25 A x |", "O,41 A", "2 Stk x 1,59 |"):
        cleaned = clean_line(row)[0]
        assert PRICE_RE.search(cleaned), cleaned
    assert _TOTAL_RE.match(clean_line("SUMME “EUR 33, 06")[0])
    assert _DATE_RE.search(clean_line("14. 11. 2026")[0])


def test_idempotent() -> None:
    texts = [p.read_text(encoding="utf-8") for p in sorted(FIXTURES.glob("*.txt"))]
    texts += [c[0] for c in CASES]
    for t in texts:
        once = clean_ocr_text(t)
        assert clean_ocr_text(once) == once


def test_noop_on_existing_fixtures() -> None:
    for exp in sorted(FIXTURES.glob("*.expected.json")):
        t = (FIXTURES / exp.name.replace(".expected.json", ".txt")).read_text(encoding="utf-8")
        assert clean_ocr_text(t) == t, exp.name


def test_traced_preserves_line_count() -> None:
    text = "a\n| \nb"
    cleaned, fired = clean_ocr_text_traced(text)
    assert len(cleaned.split("\n")) == len(fired) == 3
    assert cleaned.split("\n")[1] == ""
    assert fired[1] == ("edge_junk",)


def test_should_clean() -> None:
    assert should_clean("ocr")
    assert should_clean("text")
    assert not should_clean("text_layer")


def test_synthetic_ocr_fixture() -> None:
    cleaned = clean_ocr_text((FIXTURES / "ocr_real_synthetic.txt").read_text(encoding="utf-8"))
    lines = cleaned.split("\n")
    for expected in (
        "14.11.2026 17:05",
        "740759 MILCH 0,41 A",
        "MINI WIENER 2,39 B",
        "0,25 A*",
        "0,50 A*",
        "Kelloggs Choco 3,58 A",
        "0,566 kg x 1,99 EUR/kg 1,13 B",
        "2 x 1,19",
        "SUMME EUR 33,06",
    ):
        assert expected in lines, expected


@pytest.mark.parametrize(
    "line",
    [
        "Rabatt -0,40",
        "2 x 1,19",
        "12345 Beispielstadt",
        "Testtee 10509 1,00",
        "Testtee 959 1,00",
        "Testtee 4519 1,00",
    ],
)
def test_new_rules_leave_line_alone(line: str) -> None:
    assert clean_line(line) == (line, ())


@pytest.mark.parametrize("unit", ["-*_=. ", "- ", "_ ", "a "])
def test_lead_noise_long_ruler_does_not_backtrack(unit: str) -> None:
    # Exponential backtracking would hang here rather than fail an assertion.
    for tail in ("", " 1234 Foo"):
        clean_line(unit * 2000 + tail)


@pytest.mark.parametrize("line", ["- 1O0010 Testkeks 1,00 A", "- 10l010 Testkeks 1,00 A"])
def test_lead_noise_idempotent_with_misread_article_digit(line: str) -> None:
    once = clean_ocr_text(line)
    assert clean_ocr_text(once) == once


@pytest.mark.parametrize("name", ["Xylit", "XXL Testwurst", "X-Mas Testkeks"])
def test_lead_noise_strips_before_name_starting_with_x(name: str) -> None:
    assert clean_line(f"; 100010 {name} 1,00 A") == (f"100010 {name} 1,00 A", ("lead_noise",))


@pytest.mark.parametrize(
    "line",
    ["- 10000 x 2", "- 10000 X 2", "- 10000 x2", "- 10000 x", "- 10000x 2", "- 10000x- 2"],
)
def test_lead_noise_keeps_dash_before_multiplier(line: str) -> None:
    once = clean_ocr_text(line)
    assert once.startswith("- 10000")
    assert clean_ocr_text(once) == once


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("100010 " + "1,00 " * 2000 + "x", id="vat_four-prices"),
        pytest.param("100010 Testkeks 1,00" + " " * 2000 + "4x", id="vat_four-spaces"),
        pytest.param("100010 Testkeks " + ": " * 2000 + "1,00 A", id="name_tail-junk"),
        pytest.param("100010 Testkeks 1,00" + " " * 2000 + "x", id="name_tail-spaces"),
        pytest.param("ALDIT" + " " * 2000 + "PREIS " + "1,00 " * 2000 + "x", id="aldi_total"),
        pytest.param("2 x q 1,00" + " ." * 2000 + "x", id="qty_letter-tail"),
        pytest.param("2 x" + " " * 2000 + "q" + " " * 2000 + "x", id="qty_letter-spaces"),
    ],
)
def test_new_rules_long_input_does_not_backtrack(line: str) -> None:
    # Arrange: long near-miss input. Catastrophic backtracking would hang here.

    # Act
    out, _ = clean_line(line)

    # Assert
    assert clean_line(out)[0] == out
