"""Check private receipts kept in the gitignored `tests/fixtures/local/` (skipped when absent)."""

import json
from pathlib import Path

import pytest

from price_tracker.domain.models import ParsedReceipt
from price_tracker.parsing.base import PARSERS
from price_tracker.parsing.detect import detect_chain, load_chain_infos
from tests.parsing.test_profiles import as_dict

LOCAL = Path(__file__).parent.parent / "fixtures" / "local"
NAMES = sorted(p.stem for p in LOCAL.glob("*.txt") if (LOCAL / f"{p.stem}.expected.json").exists())


def _parse(text: str) -> ParsedReceipt:
    chain = detect_chain(text, load_chain_infos())
    return PARSERS[chain.parser_profile if chain else "generic"].parse(
        text, chain.code if chain else None
    )


@pytest.mark.skipif(not NAMES, reason="no local receipt fixtures")
@pytest.mark.parametrize("name", NAMES or ["none"])
def test_local_fixture_matches_expected(name: str) -> None:
    text = (LOCAL / f"{name}.txt").read_text(encoding="utf-8")
    expected = json.loads((LOCAL / f"{name}.expected.json").read_text(encoding="utf-8"))
    assert as_dict(_parse(text)) == expected
