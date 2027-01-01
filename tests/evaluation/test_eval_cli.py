"""End-to-end `ptrack eval` with invented receipts and a fake OCR engine."""

import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from typer.testing import CliRunner, Result

from price_tracker.cli import app
from price_tracker.evaluation import cli
from price_tracker.ingest.ocr import OcrResult

runner = CliRunner()

TEXT = """Phantasiemarkt
Mondbeere 1,11 A
Quarzseife 2,22 A
Samthafer 3,33 A
SUMME 6,66
01.02.2031 10:11
"""


class FakeEngine:
    text = TEXT
    confidence = 95.0

    def __init__(self, cmd: str | None = None) -> None:
        pass

    def image_to_text(self, img: Image.Image) -> OcrResult:
        return OcrResult(self.text, self.confidence)


@pytest.fixture
def data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "data"
    (root / "inbox").mkdir(parents=True)
    Image.new("RGB", (80, 80), "white").save(root / "inbox" / "fantasy.png")
    monkeypatch.setenv("PTRACK_DATA_DIR", str(root))
    monkeypatch.setattr(cli, "TesseractEngine", FakeEngine)
    return root


def invoke(*args: str) -> Result:
    return runner.invoke(app, ["eval", *args])


def draft(data: Path, *extra: str) -> Result:
    return invoke("draft", str(data / "inbox" / "fantasy.png"), *extra)


def edit(data: Path, **changes: Any) -> dict[str, Any]:
    path = data / "eval" / "fantasy.json"
    content: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    content.update(changes)
    path.write_text(json.dumps(content), encoding="utf-8")
    return content


def verified(data: Path) -> dict[str, Any]:
    res = draft(data)
    assert res.exit_code == 0, res.output
    return edit(data, verified=True)


@pytest.mark.parametrize("flags", [(), ("--ocr",)])
def test_perfect_parse(data: Path, flags: tuple[str, ...]) -> None:
    content = verified(data)
    assert len(content["lines"]) == 3 and content["total_cents"] == 666
    res = invoke("run", *flags)
    assert res.exit_code == 0, res.output
    assert "status=parsed silent_error=no" in res.output
    assert "recall=100.0% precision=100.0%" in res.output
    assert "total=100.0% qty=100.0% unit_price=100.0% article_no=100.0%" in res.output
    assert "total=100.0% date=100.0% chain=100.0%" in res.output
    assert "silent errors: 0 (of 1" in res.output


def test_missing_and_extra_lines(data: Path) -> None:
    lines = verified(data)["lines"]
    edit(data, lines=[lines[0], lines[2]])
    res = invoke("run")
    assert "recall=100.0% precision=66.7%" in res.output
    assert res.exit_code == 1, res.output
    edit(data, lines=[*lines, {**lines[0], "name": "Nebelkeks", "total_cents": 444}])
    res = invoke("run")
    assert "recall=75.0% precision=100.0%" in res.output


def test_wrong_price_on_parsed_receipt_is_silent(data: Path) -> None:
    lines = verified(data)["lines"]
    edit(data, lines=[{**lines[0], "total_cents": 999}, *lines[1:]])
    res = invoke("run")
    assert res.exit_code == 1, res.output
    assert "silent errors: 1" in res.output


def test_wrong_price_on_reviewed_receipt_is_not_silent(data: Path) -> None:
    lines = verified(data)["lines"]
    # Low OCR confidence sends the saved text to review, as in the real pipeline.
    edit(data, ocr_confidence=10.0, lines=[{**lines[0], "total_cents": 999}, *lines[1:]])
    res = invoke("run")
    assert res.exit_code == 0, res.output
    assert "status=needs_review" in res.output
    assert "silent errors: 0" in res.output


def test_summary_has_no_names_or_stems(data: Path) -> None:
    verified(data)
    res = invoke("run", "--summary")
    assert res.exit_code == 0, res.output
    assert "fantasy" not in res.output and "Mondbeere" not in res.output
    assert "silent errors: 0" in res.output


def test_unverified_is_skipped(data: Path) -> None:
    assert draft(data).exit_code == 0
    res = invoke("run")
    assert res.exit_code == 0, res.output
    assert "skipped (not verified): fantasy" in res.output
    assert "no verified receipts" in res.output


def test_draft_refuses_to_overwrite(data: Path) -> None:
    assert draft(data).exit_code == 0
    edit(data, chain="mine")
    assert draft(data).exit_code == 2
    assert edit(data)["chain"] == "mine"
    assert draft(data, "--force").exit_code == 0
    assert edit(data)["chain"] is None
    edit(data, verified=True, chain="mine")
    assert draft(data, "--force").exit_code == 2
    assert edit(data)["chain"] == "mine"


def test_draft_keeps_unreadable_file(data: Path) -> None:
    assert draft(data).exit_code == 0
    path = data / "eval" / "fantasy.json"
    path.write_text("{", encoding="utf-8")
    assert draft(data, "--force").exit_code == 2
    assert path.read_text(encoding="utf-8") == "{"


@pytest.mark.parametrize("content", ["{", "[]", '{"verified": "yes", "lines": []}'])
def test_malformed_json_names_the_file(data: Path, content: str) -> None:
    (data / "eval").mkdir()
    (data / "eval" / "broken.json").write_text(content, encoding="utf-8")
    res = invoke("run")
    assert res.exit_code == 2
    assert "broken.json" in res.output and "Traceback" not in res.output
    assert "broken" not in invoke("run", "--summary").output


def test_ocr_without_photo(data: Path) -> None:
    verified(data)
    (data / "inbox" / "fantasy.png").unlink()
    res = invoke("run", "--ocr")
    assert res.exit_code == 2
    assert "found 0" in res.output


def test_empty_folder(data: Path) -> None:
    res = invoke("run")
    assert res.exit_code == 0
    assert "no truth files" in res.output
