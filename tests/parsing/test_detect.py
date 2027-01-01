import pytest

from price_tracker.parsing.detect import detect_chain, load_chain_infos


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("REWE Markt GmbH\nStr. 1", "rewe"),
        ("Lidl sagt Danke", "lidl"),
        ("ALDI SÜD\nTeststr", "aldi_sued"),
        ("ALDI SUED", "aldi_sued"),
        ("aldi-nord filiale", "aldi_nord"),
        ("NETTO Marken-Discount", "netto"),
        ("Unbekannter Laden", None),
    ],
)
def test_detect_chain(text: str, code: str | None) -> None:
    found = detect_chain(text, load_chain_infos())
    assert (found.code if found else None) == code


def test_keyword_beyond_header_ignored() -> None:
    text = "\n".join(["x"] * 20 + ["REWE"])
    assert detect_chain(text, load_chain_infos()) is None


def test_aldi_profiles() -> None:
    found = detect_chain("ALDI SÜD", load_chain_infos())
    assert found is not None and found.parser_profile == "aldi"


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Lidl Portugal\nNIF 503340855", "lidl_pt"),
        ("PINGO DOCE\nIVA", "pingo_doce"),
        ("Continente Modelo", "continente"),
        ("Minipreço", "minipreco"),
    ],
)
def test_portuguese_chains(text: str, code: str) -> None:
    found = detect_chain(text, load_chain_infos())
    assert found is not None
    assert found.code == code


@pytest.mark.parametrize("line", ["Aldi 5xd", "ALDI SUD", "| Aldi 5fd", "  aldi,   s0d. "])
def test_misread_aldi_header_matches_pattern(line: str) -> None:
    # Arrange
    text = f"{line}\nMusterweg 1"

    # Act
    found = detect_chain(text, load_chain_infos())

    # Assert
    assert found is not None
    assert (found.code, found.parser_profile) == ("aldi_sued", "aldi")


@pytest.mark.parametrize(
    "line",
    [
        "Aldi",
        "Aldi Nard",
        "Waldi 5td",
        "Aldi send Danke",
        "Aldi 5xd Filiale",
        "Aldi Sd",
        "Aldi\n5xd",
    ],
)
def test_near_miss_aldi_header_is_not_detected(line: str) -> None:
    # Arrange
    chains = load_chain_infos()

    # Act
    found = detect_chain(line, chains)

    # Assert
    assert found is None


@pytest.mark.parametrize(("other", "code"), [("Aldi Nord", "aldi_nord"), ("REWE", "rewe")])
def test_exact_keyword_wins_over_earlier_pattern_match(other: str, code: str) -> None:
    # Arrange
    text = f"Aldi 5xd\n{other}"

    # Act
    found = detect_chain(text, load_chain_infos())

    # Assert
    assert found is not None
    assert found.code == code


@pytest.mark.parametrize(("lines_before", "code"), [(14, "aldi_sued"), (15, None)])
def test_pattern_is_limited_to_header(lines_before: int, code: str | None) -> None:
    # Arrange
    text = "\n".join(["x"] * lines_before + ["Aldi 5xd"])

    # Act
    found = detect_chain(text, load_chain_infos())

    # Assert
    assert (found.code if found else None) == code


def test_only_aldi_sued_declares_patterns() -> None:
    # Arrange / Act
    with_patterns = [c.code for c in load_chain_infos() if c.patterns]

    # Assert
    assert with_patterns == ["aldi_sued"]
