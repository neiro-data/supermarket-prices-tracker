"""Pure text -> parsed receipt sequence (chain detection, parsing, assessment); no DB access."""

from collections.abc import Sequence
from dataclasses import dataclass

from price_tracker.domain.models import ParsedReceipt, ReceiptStatus
from price_tracker.parsing import profiles as _profiles  # noqa: F401  (registers profiles)
from price_tracker.parsing.base import PARSERS
from price_tracker.parsing.detect import ChainInfo, detect_chain, load_chain_infos
from price_tracker.parsing.validate import assess


@dataclass(frozen=True, slots=True)
class ParseOutcome:
    """Result of parsing one raw text."""

    found: ChainInfo | None
    profile: str
    parsed: ParsedReceipt | None
    status: ReceiptStatus
    reason: str | None
    failure: str | None


def parse_text(
    text: str, ocr_confidence: float | None, chains: Sequence[ChainInfo] | None = None
) -> ParseOutcome:
    """Detect the chain, run its profile parser and assess the result."""
    if chains is None:
        chains = load_chain_infos()
    found = detect_chain(text, chains)
    profile = found.parser_profile if found else "generic"
    parsed: ParsedReceipt | None = None
    failure: str | None = None
    try:
        parsed = PARSERS[profile].parse(text, found.code if found else None)
        status, reason = assess(parsed, ocr_confidence)
    except Exception as e:  # noqa: BLE001 - a parser bug must not lose the ingested file
        failure = f"parser error: {e}"
        status, reason = ReceiptStatus.FAILED, failure
    return ParseOutcome(found, profile, parsed, status, reason, failure)
