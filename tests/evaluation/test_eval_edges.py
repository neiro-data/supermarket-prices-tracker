"""Edge and error paths of `ptrack eval`; all receipt data is invented."""

import json
from pathlib import Path

import pytest
from PIL import Image

from price_tracker.domain.models import LineType, ReceiptStatus, Unit
from price_tracker.evaluation.score import align, score_receipt
from price_tracker.evaluation.truth import TruthLine, TruthReceipt
from tests.evaluation.test_eval_cli import (
    TEXT,
    FakeEngine,
    data,  # noqa: F401  (fixture)
    draft,
    edit,
    invoke,
    verified,
)

SECRETS = ("fantasy", "Mondbeere", "Quarzseife", "Samthafer", "Phantasiemarkt")


def assert_anonymous(output: str) -> None:
    assert not [s for s in SECRETS if s in output], output


def line(name: str, total: int) -> TruthLine:
    return TruthLine(LineType.ITEM, name, None, 1000, Unit.PC, None, total)


def test_ocr_rereads_photo_instead_of_saved_text(
    data: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verified(data)
    monkeypatch.setattr(FakeEngine, "text", TEXT.replace("2,22", "2,99").replace("6,66", "7,43"))
    assert invoke("run").exit_code == 0
    res = invoke("run", "--ocr")
    assert res.exit_code == 1, res.output
    assert "silent errors: 1" in res.output


def test_default_run_needs_no_photo_and_no_engine(
    data: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verified(data)
    (data / "inbox" / "fantasy.png").unlink()
    monkeypatch.setattr(FakeEngine, "image_to_text", None)
    assert invoke("run").exit_code == 0


def test_wrong_receipt_total_is_silent(data: Path) -> None:  # noqa: F811
    verified(data)
    edit(data, total_cents=667)
    res = invoke("run", "--summary")
    assert res.exit_code == 1, res.output
    assert "silent errors: 1" in res.output
    assert_anonymous(res.output)


def test_summary_with_drafts_only_is_anonymous(data: Path) -> None:  # noqa: F811
    assert draft(data).exit_code == 0
    res = invoke("run", "--summary")
    assert res.exit_code == 0
    assert "drafts_skipped=1" in res.output
    assert_anonymous(res.output)


def test_summary_missing_saved_text_is_anonymous(data: Path) -> None:  # noqa: F811
    verified(data)
    (data / "eval" / "fantasy.txt").unlink()
    res = invoke("run", "--summary")
    assert res.exit_code == 2
    assert_anonymous(res.output)
    assert "fantasy.json" in invoke("run").output


@pytest.mark.parametrize("photos", [(), ("fantasy.png", "fantasy.jpg"), ("fantasy.pdf",)])
def test_summary_bad_photo_is_anonymous(data: Path, photos: tuple[str, ...]) -> None:  # noqa: F811
    verified(data)
    (data / "inbox" / "fantasy.png").unlink()
    for name in photos:
        if name.endswith(".pdf"):
            (data / "inbox" / name).write_bytes(b"not a pdf")
        else:
            Image.new("RGB", (80, 80), "white").save(data / "inbox" / name)
    res = invoke("run", "--ocr", "--summary")
    assert res.exit_code == 2, res.output
    assert_anonymous(res.output)


@pytest.mark.parametrize(
    "change",
    [
        {"total_cents": "6,66"},
        {"total_cents": True},
        {"purchased_at": "01.02.2031"},
        {"method": "guess"},
        {"lines": [1]},
        {"lines": [{"type": "item", "name": "Mondbeere"}]},
    ],
)
def test_schema_errors_are_clean(data: Path, change: dict[str, object]) -> None:  # noqa: F811
    verified(data)
    edit(data, **change)
    res = invoke("run")
    assert res.exit_code == 2, res.output
    assert "fantasy.json" in res.output
    summary = invoke("run", "--summary")
    assert summary.exit_code == 2
    assert_anonymous(summary.output)


def test_draft_writes_both_files_unverified(data: Path) -> None:  # noqa: F811
    assert draft(data).exit_code == 0
    assert (data / "eval" / "fantasy.txt").read_text(encoding="utf-8") == TEXT
    assert edit(data)["verified"] is False


def test_draft_keeps_saved_text_of_verified_receipt(data: Path) -> None:  # noqa: F811
    verified(data)
    txt = data / "eval" / "fantasy.txt"
    txt.write_text("sentinel", encoding="utf-8")
    assert draft(data).exit_code == 2
    assert draft(data, "--force").exit_code == 2
    assert txt.read_text(encoding="utf-8") == "sentinel"


def test_draft_rejects_colliding_stems(data: Path) -> None:  # noqa: F811
    other = data / "inbox" / "FANTASY.jpg.d"
    other.mkdir()
    Image.new("RGB", (80, 80), "white").save(other / "FANTASY.jpg")
    res = invoke("draft", str(data / "inbox" / "fantasy.png"), str(other / "FANTASY.jpg"))
    assert res.exit_code == 2
    assert not (data / "eval").exists()


def test_draft_continues_after_a_broken_file(data: Path) -> None:  # noqa: F811
    broken = data / "inbox" / "nebula.png"
    broken.write_bytes(b"not an image")
    res = invoke("draft", str(broken), str(data / "inbox" / "fantasy.png"))
    assert res.exit_code == 2, res.output
    assert (data / "eval" / "fantasy.json").exists()
    assert not (data / "eval" / "nebula.json").exists()


def test_swapped_lines_keep_order() -> None:
    a, b = line("Moonberry jam", 111), line("Quartz soap", 222)
    assert len(align([a, b], [b, a])) == 1


def test_alignment_is_deterministic_on_ties() -> None:
    a = line("Moonberry jam", 111)
    assert {tuple(align([a], [a, a, a])) for _ in range(20)} == {((0, 0),)}


def test_wrong_price_with_same_name_still_aligns() -> None:
    assert align([line("Moonberry jam", 111)], [line("Moonberry  JAM", 999)]) == [(0, 0)]


@pytest.mark.parametrize("status", [ReceiptStatus.NEEDS_REVIEW, ReceiptStatus.FAILED])
def test_only_parsed_can_be_silent(status: ReceiptStatus) -> None:
    truth = TruthReceipt(True, None, None, 111, (line("Moonberry jam", 111),))
    assert not score_receipt(truth, TruthReceipt(True, None, None, None, ()), status).silent_error


def test_huge_confidence_is_a_clean_error(data: Path) -> None:  # noqa: F811
    verified(data)
    path = data / "eval" / "fantasy.json"
    content = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**content, "ocr_confidence": 10**400}), encoding="utf-8")
    assert invoke("run").exit_code == 2


def test_oversized_photo_is_a_clean_error(
    data: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    verified(data)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    assert invoke("run", "--ocr", "--summary").exit_code == 2
