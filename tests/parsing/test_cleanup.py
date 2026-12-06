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
