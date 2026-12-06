from typing import Any

import pytest
from PIL import Image

from price_tracker.ingest.ocr import TesseractEngine


def test_words_and_mean_confidence(monkeypatch: pytest.MonkeyPatch) -> None:
    import pytesseract

    data: dict[str, list[Any]] = {
        "text": ["REWE", "", "1,49", "noise"],
        "conf": [90, 95, 70, -1],
        "left": [1, 2, 3, 4],
        "top": [5, 6, 7, 8],
        "width": [10, 11, 12, 13],
        "height": [20, 21, 22, 23],
        "page_num": [1, 1, 1, 1],
        "block_num": [1, 1, 1, 1],
        "par_num": [1, 1, 1, 1],
        "line_num": [1, 1, 2, 2],
    }
    monkeypatch.setattr(pytesseract, "get_languages", lambda config="": ["deu", "eng"])
    monkeypatch.setattr(pytesseract, "image_to_string", lambda *a, **k: "REWE\n1,49\n")
    monkeypatch.setattr(pytesseract, "image_to_data", lambda *a, **k: data)
    res = TesseractEngine().image_to_text(Image.new("L", (10, 10)))
    assert [w.text for w in res.words] == ["REWE", "1,49"]
    w = res.words[1]
    assert (w.conf, w.left, w.top, w.width, w.height, w.line) == (70.0, 3, 7, 12, 22, 2)
    assert res.mean_confidence == pytest.approx((90 + 70) / 2)
