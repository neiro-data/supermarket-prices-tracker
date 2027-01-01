"""Compare parsed receipts with ground truth (pure functions).

A *silent error* is a receipt with status `parsed` whose total or any line total is wrong.
A missing or extra line counts as a wrong line total: either way a price is lost or
invented without anyone being asked to look.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from price_tracker.domain.models import ReceiptStatus
from price_tracker.evaluation.truth import TruthLine, TruthReceipt

# Without an equal total, names must be at least this similar for two lines to be the same one.
_MIN_NAME_SIMILARITY = 0.5


def name_similarity(a: str, b: str) -> float:
    """Similarity in 0..1, ignoring case and repeated whitespace."""
    return fuzz.ratio(" ".join(a.casefold().split()), " ".join(b.casefold().split())) / 100


def _pair_score(truth: TruthLine, parsed: TruthLine) -> int:
    """How well two lines match; 0 means they must not be aligned."""
    similarity = name_similarity(truth.name, parsed.name)
    same_total = truth.total_cents == parsed.total_cents
    if not same_total and similarity < _MIN_NAME_SIMILARITY:
        return 0
    return 2000 * same_total + 1000 * (truth.type is parsed.type) + round(1000 * similarity)


def align(truth: Sequence[TruthLine], parsed: Sequence[TruthLine]) -> list[tuple[int, int]]:
    """Order-preserving, one-to-one index pairs with the highest total score (deterministic)."""
    scores = [[_pair_score(t, p) for p in parsed] for t in truth]
    # best[i][j]: highest score achievable for truth[i:] against parsed[j:].
    best = [[0] * (len(parsed) + 1) for _ in range(len(truth) + 1)]
    for i in reversed(range(len(truth))):
        for j in reversed(range(len(parsed))):
            paired = scores[i][j] + best[i + 1][j + 1] if scores[i][j] else 0
            best[i][j] = max(paired, best[i + 1][j], best[i][j + 1])
    pairs: list[tuple[int, int]] = []
    i = j = 0
    while i < len(truth) and j < len(parsed):
        if scores[i][j] and best[i][j] == scores[i][j] + best[i + 1][j + 1]:
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return pairs


@dataclass(frozen=True, slots=True)
class LineCounts:
    """Line-level counts; adding them pools receipts."""

    truth: int = 0
    parsed: int = 0
    aligned: int = 0
    total_ok: int = 0
    qty_ok: int = 0
    unit_price_ok: int = 0
    article_no_ok: int = 0
    similarity_sum: float = 0.0

    def __add__(self, other: "LineCounts") -> "LineCounts":
        return LineCounts(
            self.truth + other.truth,
            self.parsed + other.parsed,
            self.aligned + other.aligned,
            self.total_ok + other.total_ok,
            self.qty_ok + other.qty_ok,
            self.unit_price_ok + other.unit_price_ok,
            self.article_no_ok + other.article_no_ok,
            self.similarity_sum + other.similarity_sum,
        )

    @property
    def recall(self) -> float | None:
        return ratio(self.aligned, self.truth)

    @property
    def precision(self) -> float | None:
        return ratio(self.aligned, self.parsed)


def ratio(part: float, whole: int) -> float | None:
    """`part / whole`, or None when there is nothing to measure."""
    return part / whole if whole else None


@dataclass(frozen=True, slots=True)
class ReceiptScore:
    """Result for one receipt."""

    counts: LineCounts
    total_ok: bool
    date_ok: bool
    chain_ok: bool
    status: ReceiptStatus
    silent_error: bool


def score_receipt(truth: TruthReceipt, parsed: TruthReceipt, status: ReceiptStatus) -> ReceiptScore:
    """Score one parse result. Dates are compared by day."""
    pairs = [(truth.lines[i], parsed.lines[j]) for i, j in align(truth.lines, parsed.lines)]
    counts = LineCounts(
        truth=len(truth.lines),
        parsed=len(parsed.lines),
        aligned=len(pairs),
        total_ok=sum(t.total_cents == p.total_cents for t, p in pairs),
        qty_ok=sum((t.qty_milli, t.unit) == (p.qty_milli, p.unit) for t, p in pairs),
        unit_price_ok=sum(t.unit_price_cents == p.unit_price_cents for t, p in pairs),
        article_no_ok=sum(t.article_no == p.article_no for t, p in pairs),
        similarity_sum=sum(name_similarity(t.name, p.name) for t, p in pairs),
    )
    total_ok = truth.total_cents == parsed.total_cents
    lines_ok = counts.total_ok == counts.truth == counts.parsed
    return ReceiptScore(
        counts=counts,
        total_ok=total_ok,
        date_ok=(truth.purchased_at and truth.purchased_at.date())
        == (parsed.purchased_at and parsed.purchased_at.date()),
        chain_ok=truth.chain == parsed.chain,
        status=status,
        silent_error=status is ReceiptStatus.PARSED and not (total_ok and lines_ok),
    )
