from price_tracker.domain.models import LineType, Unit
from price_tracker.parsing.engine import ProfileOptions, parse_receipt

ALDI = ProfileOptions(weight_detail="after", qty_detail="before")
AFTER = ProfileOptions()


def _parse(text: str, options: ProfileOptions):  # type: ignore[no-untyped-def]
    return parse_receipt(text, None, "t", options)


def test_weight_after_attaches_to_item_above() -> None:
    p = _parse("Apfel 1,00 A\nMöhren 0,52 A\n0,350 kg x 1,49 EUR/kg\nSumme 1,52\n", ALDI)
    apfel, moehren = p.lines
    assert apfel.unit_price_cents is None
    assert (moehren.quantity_milli, moehren.quantity_unit, moehren.unit_price_cents) == (
        350,
        Unit.KG,
        149,
    )


def test_qty_before_attaches_to_item_below() -> None:
    p = _parse("Apfel 1,00 A\n2 x 0,99\nWasser 1,98 B\nSumme 2,98\n", ALDI)
    apfel, wasser = p.lines
    assert apfel.unit_price_cents is None
    assert (wasser.quantity_milli, wasser.unit_price_cents) == (2000, 99)


def test_after_detail_under_deposit_is_ignored() -> None:
    p = _parse("SOM.APPLE 1,59 A\nPFAND 0,50 A *\n2 Stk x 0,25\nSumme 2,09\n", AFTER)
    item, deposit = p.lines
    assert deposit.line_type is LineType.DEPOSIT and deposit.line_total_cents == 50
    assert item.unit_price_cents is None and item.quantity_milli == 1000


def _aldi(text: str):  # type: ignore[no-untyped-def]
    from price_tracker.parsing.profiles.aldi import AldiParser

    return AldiParser().parse(text, "aldi_sued")


def test_aldi_article_number_split() -> None:
    p = _aldi("100004 Möhren 0,99 A\nALDI PREIS 0,99\n")
    assert (p.lines[0].article_no, p.lines[0].name) == ("100004", "Möhren")
    assert p.lines[0].raw_text == "100004 Möhren 0,99 A"


def test_aldi_article_count_mismatch_warns() -> None:
    p = _aldi("100004 Möhren 0,99 A\n5 Artikel\nALDI PREIS 0,99\n")
    assert "article count 5 differs from 1 items" in p.warnings
    ok = _aldi("100004 Möhren 0,99 A\n1 Artikel\nALDI PREIS 0,99\n")
    assert not any("article count" in w for w in ok.warnings)


def test_aldi_sued_fixture_has_no_warnings() -> None:
    from tests.parsing.test_profiles import parse_fixture

    assert parse_fixture("aldi_sued").warnings == ()
