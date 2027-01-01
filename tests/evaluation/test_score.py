from price_tracker.domain.models import LineType, ReceiptStatus, Unit
from price_tracker.evaluation.score import align, score_receipt
from price_tracker.evaluation.truth import TruthLine, TruthReceipt


def line(name: str, total: int) -> TruthLine:
    return TruthLine(LineType.ITEM, name, None, 1000, Unit.PC, None, total)


def receipt(*lines: TruthLine) -> TruthReceipt:
    return TruthReceipt(True, None, None, sum(ln.total_cents for ln in lines), lines)


A, B, C = line("Moonberry jam", 111), line("Quartz soap", 222), line("Velvet oats", 333)


def test_missing_line_keeps_neighbours_aligned() -> None:
    assert align([A, B, C], [A, C]) == [(0, 0), (2, 1)]


def test_extra_line_is_left_unaligned() -> None:
    assert align([A, C], [A, B, C]) == [(0, 0), (1, 2)]


def test_identical_lines_align_one_to_one() -> None:
    assert align([A, A], [A, A]) == [(0, 0), (1, 1)]
    assert len(align([A, A], [A])) == 1


def test_unrelated_lines_are_not_aligned() -> None:
    assert align([A], [B]) == []


def test_missing_line_is_a_silent_error_only_when_parsed() -> None:
    truth, parsed = receipt(A, B), receipt(A)
    assert score_receipt(truth, parsed, ReceiptStatus.PARSED).silent_error
    assert not score_receipt(truth, parsed, ReceiptStatus.NEEDS_REVIEW).silent_error


def test_empty_receipts_have_no_line_shares() -> None:
    counts = score_receipt(receipt(), receipt(), ReceiptStatus.FAILED).counts
    assert counts.recall is None and counts.precision is None
