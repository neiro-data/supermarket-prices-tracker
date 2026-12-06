from pathlib import Path

import pytest
from PIL import Image
from typer.testing import CliRunner

from price_tracker import cli
from price_tracker.cli import app
from price_tracker.ingest.ocr import OcrResult
from tests.parsing.test_profiles import FIXTURES

runner = CliRunner()


class FakeTesseract:
    def __init__(self, cmd: str | None = None) -> None:
        pass

    def image_to_text(self, img: Image.Image) -> OcrResult:
        return OcrResult((FIXTURES / "rewe_ebon.txt").read_text(encoding="utf-8"), 91.0)


def test_text_mode(tmp_path: Path) -> None:
    out = tmp_path / "o"
    res = runner.invoke(
        app, ["debug", "--text", str(FIXTURES / "rewe_ebon.txt"), "--out", str(out)]
    )
    assert res.exit_code == 0, res.output
    assert (out / "index.html").exists()
    assert "status=" in res.output and "index.html" in res.output.replace("\n", "")


def test_image_default_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PTRACK_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(cli, "TesseractEngine", FakeTesseract)
    img = tmp_path / "r.png"
    Image.new("RGB", (80, 80), "white").save(img)
    res = runner.invoke(app, ["debug", str(img)])
    assert res.exit_code == 0, res.output
    assert "ocr_conf=91.0" in res.output
    assert list((tmp_path / "data" / "debug").glob("r-*/index.html"))


def test_unsupported_extension(tmp_path: Path) -> None:
    f = tmp_path / "a.docx"
    f.write_text("x")
    assert runner.invoke(app, ["debug", str(f)]).exit_code != 0


def test_text_no_clean(tmp_path: Path) -> None:
    res = runner.invoke(
        app,
        ["debug", "--text", "--no-clean", str(FIXTURES / "rewe_ebon.txt"), "--out", str(tmp_path)],
    )
    assert res.exit_code == 0, res.output
