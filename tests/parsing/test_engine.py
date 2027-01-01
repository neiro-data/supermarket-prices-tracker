import pytest

from price_tracker.debug.run import trace_lines
from price_tracker.domain.models import LineType, ParsedReceipt, ReceiptStatus, Unit
from price_tracker.parsing.engine import ProfileOptions, parse_receipt
from price_tracker.parsing.profiles.aldi import AldiParser
from price_tracker.parsing.validate import assess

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


@pytest.mark.parametrize(
    ("body", "options"),
    [
        ("TESTSAFT 1,59 A\nPFAND 0,50 A *\n2 Stk x 0,25\n", AFTER),
        ("TESTSAFT 1,59 A\n2 x 0,25\nPFAND 0,50 A\n", ALDI),
    ],
)
def test_deposit_quantity(body: str, options: ProfileOptions) -> None:
    p = _parse(body + "Summe 2,09\n", options)
    item, deposit = p.lines
    assert deposit.line_type is LineType.DEPOSIT and deposit.line_total_cents == 50
    assert (deposit.quantity_milli, deposit.unit_price_cents) == (2000, 25)
    assert item.unit_price_cents is None and item.quantity_milli == 1000
    assert p.review_notes == ()


@pytest.mark.parametrize(
    ("body", "options"),
    [
        ("Apfel 1,00 A\n2 Stk x 0,25\n", AFTER),
        ("2 x 0,25\nApfel 1,00 A\n", ALDI),
    ],
)
def test_detail_that_does_not_fit_is_noted(body: str, options: ProfileOptions) -> None:
    p = _parse(body + "Summe 1,00\n", options)
    assert (p.lines[0].quantity_milli, p.lines[0].unit_price_cents) == (1000, None)
    assert len(p.review_notes) == 1 and "matches no item" in p.review_notes[0]


@pytest.mark.parametrize(("price", "fits"), [("0,55", True), ("0,56", True), ("0,58", False)])
def test_rounding_tolerance(price: str, fits: bool) -> None:
    p = _parse(f"Apfel {price} A\n0,500 kg x 1,11 EUR/kg\nSumme {price}\n", AFTER)
    assert (p.lines[0].quantity_milli == 500) is fits


HEAD = "ALDI S\u00dcD\nTeststr. 7\n70173 Stuttgart\n05.11.2026\n"


def _receipt(body: str, total: str | None, paid: str) -> ParsedReceipt:
    printed = f"ALDI PREIS {total}\n" if total else "ALDX PRXIS 0 , it\n"
    return AldiParser().parse(f"{HEAD}{body}{printed}ec-Lastschrift EUR {paid}\n", "aldi_sued")


def _status(p: ParsedReceipt) -> ReceiptStatus:
    return assess(p, 90.0)[0]


UNREADABLE = "100020 Testnudeln 0,80 A\n100021 Testbirnen lose LA\n\n0,500 kg x 3,00 EUR/kg\n"


def test_unreadable_price_recovered_from_weight_line() -> None:
    p = _receipt(UNREADABLE, "2,30", "2,30")
    nudeln, birnen = p.lines
    assert (nudeln.line_total_cents, nudeln.quantity_milli, nudeln.quantity_unit) == (
        80,
        1000,
        Unit.PC,
    )
    assert (birnen.line_total_cents, birnen.quantity_milli, birnen.unit_price_cents) == (
        150,
        500,
        300,
    )
    assert birnen.raw_text == "100021 Testbirnen lose LA"
    assert (birnen.article_no, birnen.vat_code) == ("100021", None)
    assert birnen.note == "price recovered from weight line"
    assert p.review_notes == ("line 2: price recovered from weight line",)
    assert assess(p, 90.0) == (ReceiptStatus.NEEDS_REVIEW, p.review_notes[0])


LOST_COMMA = "100022 Testgurken ~ 145 A\n100023 Testbrot 1,00 A\n"


def test_lost_comma_restored_when_balanced() -> None:
    p = _receipt(LOST_COMMA, "2,45", "2,45")
    assert [(ln.name, ln.line_total_cents) for ln in p.lines] == [
        ("Testgurken", 145),
        ("Testbrot", 100),
    ]
    assert p.review_notes == ("line 1: decimal comma restored",)
    assert p.lines[0].vat_code == "A"
    assert _status(p) is ReceiptStatus.NEEDS_REVIEW


def test_lost_comma_not_restored_when_unbalanced() -> None:
    p = _receipt(LOST_COMMA, "9,99", "9,99")
    assert [ln.line_total_cents for ln in p.lines] == [100]
    assert any("comma not restored" in n for n in p.review_notes)


MISREAD = "100024 Testkohl lose 2,13 A\n1,000 kg x 2,19 EUR/kg\n"


def test_misread_price_corrected_when_balanced() -> None:
    p = _receipt(MISREAD, "2,19", "2,19")
    line = p.lines[0]
    assert (line.line_total_cents, line.quantity_unit, line.unit_price_cents) == (219, Unit.KG, 219)
    assert p.review_notes == ("line 1: price corrected from weight line (read 2,13)",)


def test_misread_price_kept_when_unbalanced() -> None:
    p = _receipt(MISREAD, "2,13", "2,13")
    assert (p.lines[0].line_total_cents, p.lines[0].unit_price_cents) == (213, None)
    assert p.review_notes == ("weight/quantity line 6 matches no item",)


def test_two_different_digits_never_corrected() -> None:
    p = _receipt(MISREAD.replace("2,19 EUR", "2,48 EUR"), "2,48", "2,48")
    assert (p.lines[0].line_total_cents, p.lines[0].unit_price_cents) == (213, None)
    assert any("matches no item" in n for n in p.review_notes)


DEPOSIT = "100025 Testwasser 1,00 B\n80000001 Pfand 3000,75 B\n"


def test_deposit_price_repaired_when_balanced() -> None:
    p = _receipt(DEPOSIT, "1,75", "1,75")
    deposit = p.lines[1]
    assert (deposit.line_type, deposit.line_total_cents, deposit.article_no) == (
        LineType.DEPOSIT,
        75,
        "80000001",
    )
    assert p.review_notes == ("line 2: deposit price repaired (read 3000,75)",)


def test_deposit_price_left_when_unbalanced() -> None:
    p = _receipt(DEPOSIT, "9,99", "9,99")
    assert p.lines[1].line_total_cents == 300075
    assert any("deposit price not repaired" in n for n in p.review_notes)


PLAIN = "100026 Testsaft 2,00 A\n100027 Testkeks 1,10 A\n"


def test_total_from_payment_line() -> None:
    p = _receipt(PLAIN, None, "3,10")
    assert (p.total_cents, p.confidence) == (310, 0.9)
    assert p.review_notes == ("total taken from payment line",)
    assert _status(p) is ReceiptStatus.NEEDS_REVIEW


def test_payment_amount_differing_from_sum_gives_no_total() -> None:
    p = _receipt(PLAIN.replace("1,10", "1,00"), None, "3,10")
    assert (p.total_cents, p.confidence) == (None, 0.6)
    assert p.review_notes == ("payment amount 3,10 differs from line sum 3,00",)


def test_payment_line_with_leading_noise_is_not_an_item() -> None:
    p = AldiParser().parse(f"{HEAD}{PLAIN}; EC-Lastschrift EUR 3,10\n", "aldi_sued")
    assert (len(p.lines), p.total_cents) == (2, 310)


def test_printed_total_wins_over_misread_payment() -> None:
    p = _receipt(PLAIN, "3,10", "8,10")
    assert (p.total_cents, p.review_notes) == (310, ())
    assert _status(p) is ReceiptStatus.PARSED


def test_discount_after_recovered_item_links_to_it() -> None:
    p = _receipt(UNREADABLE + "Rabatt -0,30\n", "2,00", "2,00")
    assert p.lines[2].line_type is LineType.DISCOUNT
    assert p.lines[2].applies_to_line_no == 2


def test_postal_line_is_never_an_item() -> None:
    p = _receipt(PLAIN, "3,10", "3,10")
    assert [ln.name for ln in p.lines] == ["Testsaft", "Testkeks"]
    assert [ln.line_no for ln in p.lines] == [1, 2]


def test_price_on_its_own_line_is_not_recovered_twice() -> None:
    body = "100021 Testbirnen\n0,500 kg x 3,00 EUR/kg\n1,50 A\n"
    p = _receipt(body, "1,50", "1,50")
    assert [(ln.line_total_cents, ln.quantity_milli) for ln in p.lines] == [(150, 500)]
    assert p.review_notes == ()


def test_recovered_receipt_with_matching_total_still_needs_review() -> None:
    p = _receipt(UNREADABLE, "2,30", "2,30")
    assert sum(ln.line_total_cents for ln in p.lines) == p.total_cents == 230
    assert (p.confidence, p.warnings) == (1.0, ())
    assert _status(p) is ReceiptStatus.NEEDS_REVIEW


def test_weight_recovery_needs_neither_total_nor_payment() -> None:
    p = AldiParser().parse(HEAD + UNREADABLE, "aldi_sued")
    assert (p.total_cents, p.lines[1].line_total_cents) == (None, 150)
    assert p.review_notes == ("line 2: price recovered from weight line",)


def test_dropped_article_leaves_no_gap_in_numbering_or_links() -> None:
    body = "100028 Testobst lose LA\n100026 Testsaft 2,00 A\nRabatt -0,30\n"
    p = _receipt(body, "1,70", "1,70")
    assert [(ln.line_no, ln.applies_to_line_no) for ln in p.lines] == [(1, None), (2, 1)]


def test_garbled_negative_deposit_keeps_its_sign() -> None:
    p = _receipt("100026 Testsaft 2,00 A\n80000002 Pfand -3000,25 B\n", "1,75", "1,75")
    deposit = p.lines[1]
    assert (deposit.line_type, deposit.line_total_cents) == (LineType.DEPOSIT_RETURN, -25)
    assert p.review_notes == ("line 2: deposit price repaired (read -3000,25)",)
    assert _status(p) is ReceiptStatus.NEEDS_REVIEW


def test_quantity_attaches_to_returned_deposit() -> None:
    p = _parse("Testsaft 2,00 A\nLeergut -0,50 B\n2 Stk x 0,25\nSumme 1,50\n", AFTER)
    line = p.lines[1]
    assert (line.line_type, line.line_total_cents) == (LineType.DEPOSIT_RETURN, -50)
    assert (line.quantity_milli, line.unit_price_cents) == (2000, 25)
    assert p.review_notes == ()


def test_unpriced_article_clears_pending_quantity() -> None:
    body = "2 x 0,50\n100028 Testobst lose LA\n100027 Testkeks 1,00 A\n"
    p = _receipt(body, "1,00", "1,00")
    assert (p.lines[0].quantity_milli, p.lines[0].unit_price_cents) == (1000, None)
    assert p.review_notes == (
        "text line 6: no price read for article '100028 Testobst lose LA'",
        "weight/quantity line 5 matches no item",
    )


def test_trace_links_weight_line_to_recovered_item() -> None:
    body = "100021 Testbirnen lose LA\n0,500 kg x 3,00 EUR/kg\n"
    text = f"{HEAD}{body}ALDI PREIS 1,50\n"
    rows = {r.text: r for r in trace_lines(text, AldiParser().parse(text, "aldi_sued"))}
    assert rows["100021 Testbirnen lose LA"].status == "item"
    detail = rows["0,500 kg x 3,00 EUR/kg"]
    assert (detail.status, detail.line_no) == ("detail", 1)


def test_pending_quantity_does_not_skip_a_priced_line() -> None:
    body = "2 x 0,50\nTestobst\n0,500 kg x 3,00 EUR/kg 1,50 A\nTestkeks 1,00 A\n"
    p = _receipt(body, "2,50", "2,50")
    assert p.lines[1].unit_price_cents is None
    assert p.review_notes == ("weight/quantity line 5 matches no item",)


def test_proven_price_is_not_corrected_by_a_later_weight_line() -> None:
    body = (
        "100001 Testobst 1,50 A\n1,000 kg x 1,80 EUR/kg\n0,500 kg x 3,00 EUR/kg\n"
        "100002 Testbrot 1,00 A\n"
    )
    p = _receipt(body, "2,80", "2,80")
    assert (p.lines[0].line_total_cents, p.lines[0].quantity_milli) == (150, 500)
    assert p.review_notes == ("weight/quantity line 6 matches no item",)


@pytest.mark.parametrize(
    "body",
    [
        "100001 Testobst 1,50 A\n0,500 kg x 3,00 EUR/kg\n1,000 kg x 1,50 EUR/kg\n",
        "100001 Testobst\n0,500 kg x 3,00 EUR/kg 1,50 A\n1,000 kg x 1,50 EUR/kg\n",
    ],
)
def test_second_fitting_detail_does_not_replace_the_first(body: str) -> None:
    p = _receipt(body, "1,50", "1,50")
    assert (p.lines[0].quantity_milli, p.lines[0].unit_price_cents) == (500, 300)
    assert p.review_notes == ("weight/quantity line 7 matches no item",)


def test_unrecovered_article_is_named_in_a_note() -> None:
    p = _receipt("100001 Testobst lose LA\n100002 Testsaft 2,00 A\n", "2,00", "2,00")
    assert p.review_notes == ("text line 5: no price read for article '100001 Testobst lose LA'",)
    assert _status(p) is ReceiptStatus.NEEDS_REVIEW


def test_noise_before_a_price_takes_the_pending_article() -> None:
    body = "100001 Testbirnen\n0,500 kg x 3,00 EUR/kg\n~ 1,50 A\n"
    p = _receipt(body, "1,50", "1,50")
    assert [(ln.name, ln.line_total_cents, ln.quantity_milli) for ln in p.lines] == [
        ("Testbirnen", 150, 500)
    ]
    assert p.review_notes == ()


def test_weight_line_consumed_by_a_detail_total_line_is_noted() -> None:
    body = "100001 Testobst\n0,500 kg x 3,00 EUR/kg\n1,000 kg x 1,50 EUR/kg 1,50 A\n"
    p = _receipt(body, "1,50", "1,50")
    assert len(p.lines) == 1
    assert p.review_notes == ("weight/quantity line 6 matches no item",)


def test_pending_quantity_wins_over_a_later_weight_line() -> None:
    body = "2 x 0,75\n100001 Testobst 1,50 A\n0,500 kg x 3,00 EUR/kg\n"
    p = _receipt(body, "1,50", "1,50")
    assert (p.lines[0].quantity_milli, p.lines[0].unit_price_cents) == (2000, 75)
    assert p.review_notes == ("weight/quantity line 7 matches no item",)


def test_second_fitting_quantity_is_noted_in_generic_profile() -> None:
    p = _parse("Testsaft 1,00 A\n2 Stk x 0,50\n4 Stk x 0,25\nSumme 1,00\n", AFTER)
    assert (p.lines[0].quantity_milli, p.lines[0].unit_price_cents) == (2000, 50)
    assert p.review_notes == ("weight/quantity line 3 matches no item",)


@pytest.mark.xfail(strict=True, reason="D5 residual: a line before the price double-counts")
@pytest.mark.parametrize("between", ["Bio", "~"])
def test_line_between_weight_and_price_is_not_counted_twice(between: str) -> None:
    body = f"100021 Testbirnen\n0,500 kg x 3,00 EUR/kg\n{between}\n1,50 A\n"
    p = _receipt(body, "1,50", "1,50")
    assert [ln.line_total_cents for ln in p.lines] == [150]


@pytest.mark.xfail(strict=True, reason="D4 residual: article taken for the postal line")
def test_unrecovered_article_is_noted_without_a_readable_postal_line() -> None:
    text = "10001 Testobst lose LA\n100002 Testsaft 2,00 A\nALDI PREIS 2,00\n"
    p = AldiParser().parse(f"ALDI\n05.11.2026\n{text}", "aldi_sued")
    assert _status(p) is ReceiptStatus.NEEDS_REVIEW


@pytest.mark.parametrize(
    ("above", "below"),
    [("45476 Testheim\n", ""), ("", "07000 123456\n")],
)
def test_header_lines_are_not_reported_as_articles(above: str, below: str) -> None:
    head = HEAD.replace("70173 Stuttgart\n", f"{above}70173 Stuttgart\n{below}")
    text = f"{head}100001 Testobst 1,50 A\nALDI PREIS 1,50\n"
    p = AldiParser().parse(text, "aldi_sued")
    assert p.review_notes == ()
    assert _status(p) is ReceiptStatus.PARSED


@pytest.mark.parametrize(
    "amount",
    ["- 0,25 A", "-0,25 A", "0,25- A"]
    + [f"{chr(c)} 0,25 A" for c in (*range(0x2010, 0x2016), 0x2212)],
)
def test_unnamed_negative_amount_is_not_an_article_price(amount: str) -> None:
    body = f"100001 Testbirnen\n{amount}\n100002 Testbrot 1,00 A\n"
    p = _receipt(body, "1,25", "1,25")
    assert not any("Testbirnen" in ln.name for ln in p.lines)
    assert "text line 5: no price read for article '100001 Testbirnen'" in p.review_notes
    assert _status(p) is ReceiptStatus.NEEDS_REVIEW


def test_unreadable_article_is_noted_among_extra_header_lines() -> None:
    head = HEAD.replace("70173 Stuttgart\n", "45476 Testheim\n70173 Stuttgart\n07000 123456\n")
    text = f"{head}100001 Testbirnen lose LA\n100002 Testbrot 1,00 A\nALDI PREIS 1,00\n"
    p = AldiParser().parse(text, "aldi_sued")
    assert p.review_notes == ("text line 7: no price read for article '100001 Testbirnen lose LA'",)


@pytest.mark.parametrize(
    "discount", ["Rabatt -0,25 A", "Rabatt 0,25- A", "Rabatt\n-0,25 A", "-0,25 A"]
)
def test_negative_line_after_a_priced_item_stays_a_discount(discount: str) -> None:
    p = _receipt(f"100002 Testbrot 1,00 A\n{discount}\n", "0,75", "0,75")
    assert [ln.line_total_cents for ln in p.lines] == [100, -25]
    assert p.lines[1].applies_to_line_no == 1
    assert _status(p) is ReceiptStatus.PARSED


@pytest.mark.parametrize(
    ("label", "amount", "kind"),
    [
        ("Leergut", "-0,25 A", LineType.DEPOSIT_RETURN),
        ("Pfandrueckgabe", "0,25- A", LineType.DEPOSIT_RETURN),
        ("Pfand", "-0,25 A", LineType.DEPOSIT_RETURN),
        ("Rabatt", "-0,25 A", LineType.DISCOUNT),
        ("Aktion", "-0,25 A", LineType.DISCOUNT),
    ],
)
def test_negative_label_takes_the_amount_on_the_next_line(
    label: str, amount: str, kind: LineType
) -> None:
    body = f"100002 Testbrot 1,00 A\n100003 {label}\n{amount}\n"
    p = _receipt(body, "0,75", "0,75")
    assert (p.lines[1].name, p.lines[1].line_type, p.lines[1].line_total_cents) == (
        label,
        kind,
        -25,
    )
    assert p.review_notes == ()
    assert _status(p) is ReceiptStatus.PARSED


@pytest.mark.parametrize("noise", ["~", ".", ":", "*"])
@pytest.mark.parametrize("label", ["Leergut", "Pfandrueckgabe", "Pfand", "Rabatt", "Aktion"])
def test_negative_label_takes_a_noisy_amount_on_the_next_line(label: str, noise: str) -> None:
    body = f"100002 Testbrot 1,00 A\n100003 {label}\n{noise} -0,25 A\n"
    p = _receipt(body, "0,75", "0,75")
    assert (p.lines[1].name, p.lines[1].line_total_cents) == (label, -25)
    assert p.review_notes == ()


def test_digits_only_article_below_the_header_is_noted() -> None:
    p = _receipt("100001 Testobst 1,50 A\n100002 4711\n", "1,50", "1,50")
    assert p.review_notes == ("text line 6: no price read for article '100002 4711'",)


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


@pytest.mark.parametrize("dash", ["-", "\u2013"])
def test_dash_before_an_amount_proven_by_the_weight_line_is_noise(dash: str) -> None:
    body = f"100001 Testbirnen\n0,500 kg x 3,00 EUR/kg\n{dash} 1,50 A\n"
    p = _receipt(body, "1,50", "1,50")
    assert [(ln.name, ln.line_total_cents) for ln in p.lines] == [("Testbirnen", 150)]
