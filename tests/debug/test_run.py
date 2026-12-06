from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from price_tracker.debug import run
from price_tracker.debug.run import debug_receipt
from price_tracker.ingest.ocr import OcrResult, OcrWord
from tests.parsing.test_profiles import FIXTURES, parse_fixture

TEXT = (FIXTURES / "rewe_ebon.txt").read_text(encoding="utf-8")


class FakeEngine:
    def image_to_text(self, img: Image.Image) -> OcrResult:
        return OcrResult(TEXT, 88.0, (OcrWord("REWE", 88, 5, 5, 40, 20, 1, 1, 1, 1),))


def _png(tmp_path: Path) -> Path:
    img = Image.new("RGB", (300, 400), "white")
    ImageDraw.Draw(img).rectangle((20, 20, 200, 40), fill="black")
    p = tmp_path / "r.png"
    img.save(p)
    return p


def test_image_ocr(tmp_path: Path) -> None:
    rep = debug_receipt(_png(tmp_path), FakeEngine())
    assert rep.method == "ocr" and len(rep.pages) == 1 and len(rep.pages[0].stages) == 4
    assert rep.outcome.parsed == parse_fixture("rewe_ebon")
    assert rep.ocr_confidence == 88.0


def test_text_only() -> None:
    rep = debug_receipt(FIXTURES / "rewe_ebon.txt", None, text_only=True)
    assert rep.method == "text" and rep.pages == () and rep.ocr_confidence is None
    assert rep.lines_sum is not None


def test_pdf_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"")
    monkeypatch.setattr(run, "extract_text_layer", lambda p: [TEXT])
    monkeypatch.setattr(run, "has_usable_text", lambda pages: True)
    rep = debug_receipt(pdf, None)
    assert rep.method == "text_layer" and rep.pages == ()
    monkeypatch.setattr(run, "has_usable_text", lambda pages: False)
    monkeypatch.setattr(run, "render_pages", lambda p: [Image.new("RGB", (50, 50), "white")] * 2)
    rep = debug_receipt(pdf, FakeEngine())
    assert rep.method == "ocr" and [p.index for p in rep.pages] == [1, 2]


def test_unsupported_ext(tmp_path: Path) -> None:
    f = tmp_path / "a.docx"
    f.write_text("x")
    with pytest.raises(ValueError):
        debug_receipt(f, None)
