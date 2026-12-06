import pytest

from price_tracker.parsing import pipeline
from price_tracker.parsing.pipeline import parse_text

from .test_profiles import FIXTURES, NAMES, parse_fixture


@pytest.mark.parametrize("name", NAMES)
def test_parse_text_matches_fixture_parse(name: str) -> None:
    out = parse_text((FIXTURES / f"{name}.txt").read_text(encoding="utf-8"), None)
    expected = parse_fixture(name)
    assert out.parsed == expected
    assert out.profile == expected.parser_profile
    assert out.failure is None


def test_parser_error_becomes_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    class Boom:
        profile = "generic"

        def parse(self, text: str, chain_code: str | None) -> None:
            raise RuntimeError("boom")

    monkeypatch.setitem(pipeline.PARSERS, "generic", Boom())  # type: ignore[arg-type]
    out = parse_text("nothing here", None, chains=[])
    assert out.status.value == "failed"
    assert out.failure is not None and out.failure.startswith("parser error:")
    assert out.parsed is None
