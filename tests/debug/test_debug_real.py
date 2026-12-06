from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from price_tracker.debug.render import render_report
from price_tracker.debug.run import debug_receipt
from price_tracker.ingest.ocr import TesseractEngine

pytestmark = pytest.mark.tesseract


def test_real_tesseract(tmp_path: Path) -> None:
    img = Image.new("RGB", (600, 200), "white")
    ImageDraw.Draw(img).text((20, 60), "REWE 1,49", fill="black", font=ImageFont.load_default(48))
    src = tmp_path / "r.png"
    img.save(src)
    rep = debug_receipt(src, TesseractEngine())
    assert rep.pages[0].ocr is not None and rep.pages[0].ocr.words
    render_report(rep, tmp_path / "out")
    assert (tmp_path / "out" / "p1-ocr-boxes.png").exists()
