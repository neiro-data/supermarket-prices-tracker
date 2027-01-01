import json
from pathlib import Path
from typing import Any

import pytest

from price_tracker.domain.models import ParsedReceipt, ReceiptStatus
from price_tracker.parsing import profiles  # noqa: F401
from price_tracker.parsing.base import PARSERS
from price_tracker.parsing.cleanup import clean_ocr_text
from price_tracker.parsing.detect import detect_chain, load_chain_infos
from price_tracker.parsing.validate import assess

FIXTURES = Path(__file__).parent.parent / "fixtures" / "receipts"
NAMES = sorted(
    p.stem for p in FIXTURES.glob("*.txt") if (FIXTURES / f"{p.stem}.expected.json").exists()
)


def parse_fixture(name: str) -> ParsedReceipt:
    text = (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")
    chain = detect_chain(text, load_chain_infos())
    profile = chain.parser_profile if chain else "generic"
    return PARSERS[profile].parse(text, chain.code if chain else None)


def as_dict(p: ParsedReceipt) -> dict[str, Any]:
    return {
        "chain": p.chain_code,
        "profile": p.parser_profile,
        "purchased_at": p.purchased_at.isoformat() if p.purchased_at else None,
        "total_cents": p.total_cents,
        "city": p.store.city if p.store else None,
        "lines": [
            {
                "type": ln.line_type.value,
                "name": ln.name,
                "qty_milli": ln.quantity_milli,
                "unit": ln.quantity_unit.value,
                "unit_price_cents": ln.unit_price_cents,
                "total_cents": ln.line_total_cents,
                "applies_to": ln.applies_to_line_no,
            }
            for ln in p.lines
        ],
    }


@pytest.mark.parametrize("name", NAMES)
def test_fixture_matches_expected(name: str) -> None:
    expected = json.loads((FIXTURES / f"{name}.expected.json").read_text(encoding="utf-8"))
    assert as_dict(parse_fixture(name)) == expected


@pytest.mark.parametrize("name", [n for n in NAMES if n != "ocr_noisy_lidl"])
def test_clean_fixtures_sum_to_total(name: str) -> None:
    p = parse_fixture(name)
    assert sum(ln.line_total_cents for ln in p.lines) == p.total_cents


@pytest.mark.parametrize("name", [n for n in NAMES if n != "ocr_noisy_lidl"])
def test_clean_fixtures_have_no_review_notes(name: str) -> None:
    p = parse_fixture(name)
    assert p.review_notes == ()
    assert assess(p, None)[0] is ReceiptStatus.PARSED


def test_weighed_item_and_discount_link() -> None:
    p = parse_fixture("rewe_ebon")
    grapes = next(ln for ln in p.lines if ln.name.startswith("TAFELTR"))
    assert (grapes.quantity_milli, grapes.quantity_unit.value) == (566, "kg")
    discount = next(ln for ln in p.lines if ln.line_type.value == "discount")
    assert discount.applies_to_line_no == 4


def test_aldi_quantity_prefix_applies_to_next_item() -> None:
    water = parse_fixture("aldi_sued").lines[0]
    assert (water.name, water.quantity_milli, water.unit_price_cents) == (
        "Mineralwasser",
        2000,
        99,
    )


def test_aldi_splits_article_after_ocr_noise() -> None:
    text = "\n".join(
        (
            "ALDI SÜD",
            "Musterweg 1",
            "12345 Beispielstadt",
            "; 100010 Kirschtomaten 250g 1,49 A",
            "- 100011 Snack-Paprika 1,29 A",
            "I  — . 100012 Birnen lose 0,71 A",
            "100013 Skyr Natur 4509 1,19 A",
            "SUMME EUR 4,68",
        )
    )
    chain = detect_chain(text, load_chain_infos())
    assert chain is not None
    assert chain.parser_profile == "aldi"
    parsed = PARSERS["aldi"].parse(clean_ocr_text(text), chain.code)
    assert [(ln.article_no, ln.name) for ln in parsed.lines] == [
        ("100010", "Kirschtomaten 250g"),
        ("100011", "Snack-Paprika"),
        ("100012", "Birnen lose"),
        ("100013", "Skyr Natur 450g"),
    ]


def test_aldi_receipt_with_ocr_defects_parses_end_to_end() -> None:
    # Arrange: invented receipt with a misread header, quantity line, VAT code,
    # stray colon and total label.
    text = "\n".join(
        (
            "Aldi 5xd",
            "Musterweg 1",
            "12345 Beispielstadt",
            "2 x q 1,11",
            "100010 Testkeks 2,22 A",
            "100011 Probewaffel 0,99 4",
            "100012 Mustersaft : 1,79 A",
            "100013 Testbirnen 1,50 A",
            "0,500 kg x 3,00 EUR/kg",
            "ALDIT PREIS 6,50",
        )
    )

    # Act
    cleaned = clean_ocr_text(text)
    chain = detect_chain(cleaned, load_chain_infos())
    assert chain is not None
    parsed = PARSERS[chain.parser_profile].parse(cleaned, chain.code)

    # Assert
    assert (parsed.chain_code, parsed.parser_profile) == ("aldi_sued", "aldi")
    assert parsed.total_cents == 650
    assert [
        (
            ln.article_no,
            ln.name,
            ln.quantity_milli,
            ln.quantity_unit.value,
            ln.unit_price_cents,
            ln.line_total_cents,
        )
        for ln in parsed.lines
    ] == [
        ("100010", "Testkeks", 2000, "pc", 111, 222),
        ("100011", "Probewaffel", 1000, "pc", None, 99),
        ("100012", "Mustersaft", 1000, "pc", None, 179),
        ("100013", "Testbirnen", 500, "kg", 300, 150),
    ]
    assert sum(ln.line_total_cents for ln in parsed.lines) == parsed.total_cents
