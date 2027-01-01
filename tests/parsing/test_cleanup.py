from pathlib import Path

import pytest

from price_tracker.parsing import profiles  # noqa: F401
from price_tracker.parsing.base import PARSERS
from price_tracker.parsing.cleanup import (
    clean_line,
    clean_ocr_text,
    clean_ocr_text_traced,
    should_clean,
)
from price_tracker.parsing.common import _DATE_RE, _TOTAL_RE, PRICE_RE

FIXTURES = Path(__file__).parent.parent / "fixtures" / "receipts"

CASES = [
    ("77, 07", "77,07", {"decimal_join"}),
    ("0, 25", "0,25", {"decimal_join"}),
    ("TEST. SAFT 0, 75", "TEST. SAFT 0,75", {"decimal_join"}),
    ("23. 09. 2026", "23.09.2026", {"date_join"}),
    ("0,50A%*", "0,50 A*", {"vat_tail"}),
    ("0,25 A x", "0,25 A*", {"vat_tail"}),
    ("0,25 A x |", "0,25 A*", {"edge_junk"}),
    ("| TEST HAPPEN 2,22 B", "TEST HAPPEN 2,22 B", {"edge_junk"}),
    ("j 100014 MILCH 1,09 A", "100014 MILCH 1,09 A", {"edge_junk"}),
    ("2 Stk x 1,59 |", "2 Stk x 1,59", {"edge_junk"}),
    ("77,77 ©", "77,77", {"edge_junk"}),
    ("O,43 A", "0,43 A", {"o_for_zero"}),
    ("0,566 kg x 1,99 EUR/ke", "0,566 kg x 1,99 EUR/kg", {"unit_kg"}),
    ("0,566 kg x 1,99 EUR/ka", "0,566 kg x 1,99 EUR/kg", {"unit_kg"}),
    ("2x - 1,23", "2 x 1,23", {"qty_dash"}),
    ("SUMME “EUR 77, 07", "SUMME EUR 77,07", {"quotes", "decimal_join"}),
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
    ("100010 Testbrot 1,11A 7", "100010 Testbrot 1,11 A", {"vat_stray"}),
    ("100011 Testreis 2,22A F", "100011 Testreis 2,22 A", {"vat_stray"}),
    ("100012 Testmehl 2kg 3,33 B &", "100012 Testmehl 2kg 3,33 B", {"vat_stray"}),
    ("0,400 kg x. 2,50 EUR/kg", "0,400 kg x 2,50 EUR/kg", {"weight_dot"}),
    ("Testjoghurt 0.77 B", "Testjoghurt 0,77 B", {"dot_decimal"}),
    ("SUMME 12.34", "SUMME 12,34", {"dot_decimal"}),
    ("100013.Testwasser 0,44 B", "100013 Testwasser 0,44 B", {"article_dot"}),
    ("100013,Testwasser 0,44 B", "100013 Testwasser 0,44 B", {"article_dot"}),
    ("100013:Testwasser 0,44 B", "100013 Testwasser 0,44 B", {"article_dot"}),
    ("0,400 kg x, 2,50 EUR/kg", "0,400 kg x 2,50 EUR/kg", {"weight_dot"}),
    ("0,400 kg x: 2,50 EUR/kg", "0,400 kg x 2,50 EUR/kg", {"weight_dot"}),
    ("Testrabatt -0.50 B", "Testrabatt -0,50 B", {"dot_decimal"}),
]

NEGATIVES = [
    "0,25 0,50",
    "2 Stk x 0,66",
    "TESTWUERFEL300G",
    "6x150",
    "Rabatt 2x -0,40",
    "Pizza Salami 2 x 1,79 3,58 A",
    "Rabatt Pizza 0,40-",
    "0,566 kg x 1,99 EUR/kg 1,13 B",
    "Datum: 12.10.26 17:05",
    "POLO 1,99 A",
    "PFAND 0,25 EUR 0,25 A *",
    "- 0,321 kg x 4,44 EUR/kg",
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
    # dot_decimal
    "Datum 14.11.26",
    "am 14.11",
    "14.11.26 A",
    "Tel. 0000.12",
    # vat_stray
    "Testbrot 1,11 A 7",
    "100010 Testbrot 1,11 A 7 8",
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
    for row in ("77, 07", "0,50A%*", "0,25 A x |", "O,43 A", "2 Stk x 1,59 |"):
        cleaned = clean_line(row)[0]
        assert PRICE_RE.search(cleaned), cleaned
    assert _TOTAL_RE.match(clean_line("SUMME “EUR 77, 07")[0])
    assert _DATE_RE.search(clean_line("23. 09. 2026")[0])


def test_idempotent() -> None:
    texts = [p.read_text(encoding="utf-8") for p in sorted(FIXTURES.glob("*.txt"))]
    texts += [c[0] for c in CASES]
    for t in texts:
        once = clean_ocr_text(t)
        assert clean_ocr_text(once) == once


def test_noop_on_existing_fixtures() -> None:
    for exp in sorted(FIXTURES.glob("*.expected.json")):
        if exp.name == "ocr_noisy_lidl.expected.json":
            continue  # has a dot price; see test_noisy_lidl_cleaned_sums_to_total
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
        "23.09.2026 17:05",
        "100014 MILCH 0,43 A",
        "TEST HAPPEN 2,22 B",
        "0,25 A*",
        "0,50 A*",
        "Kelloggs Choco 3,58 A",
        "0,566 kg x 1,99 EUR/kg 1,13 B",
        "2 x 1,23",
        "SUMME EUR 77,07",
    ):
        assert expected in lines, expected


@pytest.mark.parametrize(
    "line",
    [
        "Rabatt -0,40",
        "2 x 1,23",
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


def test_noisy_lidl_cleaned_sums_to_total() -> None:
    text = (FIXTURES / "ocr_noisy_lidl.txt").read_text(encoding="utf-8")
    parsed = PARSERS["lidl"].parse(clean_ocr_text(text), "lidl")
    assert parsed.total_cents is not None
    assert sum(ln.line_total_cents for ln in parsed.lines) == parsed.total_cents


@pytest.mark.parametrize("line", ["Testjoghurt O0.43 B", "; 100013.Testwasser 0,44 B"])
def test_new_rules_idempotent_near_other_rules(line: str) -> None:
    once = clean_ocr_text(line)
    assert clean_ocr_text(once) == once


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("100010 " + "1,00 " * 2000 + "x", id="vat_stray-prices"),
        pytest.param("100010 Testbrot 1,11" + " " * 2000 + "A" + " " * 2000 + "77", id="vat_stray"),
        pytest.param("2kg" + " " * 2000 + "x" + " " * 2000 + ". x", id="weight_dot"),
        pytest.param("kg x " * 2000, id="weight_dot-repeated"),
        pytest.param("Testbrot " + "1.11 " * 2000 + "z", id="dot_decimal-prices"),
        pytest.param("SUMME 1.11" + " " * 2000 + "A" + " " * 2000 + "z", id="dot_decimal-tail"),
        pytest.param("Testbrot 1.11 A" + " *" * 2000 + "z", id="dot_decimal-stars"),
        pytest.param("100013" + "." * 2000, id="article_dot"),
    ],
)
def test_ocr_damage_rules_long_input_does_not_backtrack(line: str) -> None:
    out, _ = clean_line(line)
    assert clean_line(out)[0] == out


def test_weight_dot_with_dot_price_is_cleaned_in_one_pass() -> None:
    once = clean_ocr_text("Testobst 2 kg x. 1.11 A")
    assert once == "Testobst 2 kg x 1,11 A"
    assert clean_ocr_text(once) == once


@pytest.mark.parametrize("dash", ["-", "\u2013", "\u2014", "\u2212"])
def test_vat_stray_keeps_trailing_minus(dash: str) -> None:
    line = f"100010 Testbrot 1,11 A {dash}"
    assert clean_line(line)[0] == line
