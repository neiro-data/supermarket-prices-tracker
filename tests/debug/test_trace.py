from price_tracker.debug.run import TraceRow, trace_lines
from price_tracker.ingest.ocr import OcrWord
from tests.parsing.test_profiles import FIXTURES, parse_fixture


def _rows(name: str, words: tuple[OcrWord, ...] = ()) -> dict[str, TraceRow]:
    text = (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")
    return {r.text: r for r in trace_lines(text, parse_fixture(name), words)}


def test_rewe_trace() -> None:
    r = _rows("rewe_ebon")
    assert (r["H-MILCH 3,5% 1,78 B"].status, r["H-MILCH 3,5% 1,78 B"].line_no) == ("item", 1)
    assert (r["2 Stk x 0,89"].status, r["2 Stk x 0,89"].line_no) == ("detail", 1)
    d = r["0,566 kg x 2,99 EUR/kg"]
    assert (d.status, d.line_no) == ("detail", 3)
    assert r["PFAND 0,25 EUR 0,25 A"].status == "deposit"
    assert r["Leergutbon -0,25 A"].status == "deposit_return"
    assert r["Preisvorteil -0,30"].status == "discount"
    assert r["EUR"].status == "ignored"
    assert r["SUMME EUR 7,65"].status == "total"
    assert r["Geg. Mastercard 7,65"].status == "after_stop"


def test_aldi_details_resolve_per_kind_direction() -> None:
    r = _rows("aldi_sued")
    assert r["2 x 0,99"].status == "detail"
    assert r["2 x 0,99"].line_no == r["100001 Mineralwasser 1,98 B"].line_no
    assert r["0,350 kg x 3,98 EUR/kg"].line_no == r["100003 Hackfleisch 1,39 B"].line_no


def test_low_confidence_flag() -> None:
    words = (
        OcrWord("BIO", 40, 0, 0, 1, 1, 1, 1, 1, 1),
        OcrWord("BANANEN", 40, 0, 0, 1, 1, 1, 1, 1, 1),
        OcrWord("1,99", 40, 0, 0, 1, 1, 1, 1, 1, 1),
        OcrWord("B", 40, 0, 0, 1, 1, 1, 1, 1, 1),
    )
    row = _rows("rewe_ebon", words)["BIO BANANEN 1,99 B"]
    assert row.ocr_conf == 40 and row.low_conf


def test_blank_and_row_indexing() -> None:
    text = "REWE Markt\n\nMILCH 1,00 B\n\nSUMME EUR 1,00\n"
    from price_tracker.parsing.pipeline import parse_text

    rows = trace_lines(text, parse_text(text, None).parsed)
    assert [r.idx for r in rows] == [1, 2, 3, 4, 5]
    assert rows[1].status == "blank" and rows[3].status == "blank"
    assert rows[4].status == "total"


def test_unparsed_price_line_is_unmatched() -> None:
    text = "REWE Markt\nMILCH 1,00 B\nSUMME EUR 1,00\n"
    rows = trace_lines(text, None)
    assert rows[1].status == "unmatched" and rows[1].line_no is None


def test_no_words_means_no_confidence() -> None:
    rows = _rows("rewe_ebon")
    assert all(r.ocr_conf is None and not r.low_conf for r in rows.values())


def test_rewe_layout_trace() -> None:
    rows = list(_rows("rewe_layout").values())
    deposit_detail = next(r for r in rows if r.text == "2 Stk x 0,25")
    r = _rows("rewe_layout")
    assert deposit_detail.status == "detail"
    assert deposit_detail.line_no == r["PFAND 0,25 EUR 0,50 A *"].line_no
    assert r["2 Stk x 1,69"].status == "detail"
    assert r["2 Stk x 1,69"].line_no == r["TESTSAFT 0,75 3,38 B"].line_no
