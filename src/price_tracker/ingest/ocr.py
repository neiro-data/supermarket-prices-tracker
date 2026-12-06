"""OCR engines."""

from dataclasses import dataclass
from typing import Any, Protocol

import pytesseract
from PIL import Image


@dataclass(frozen=True, slots=True)
class OcrWord:
    """One recognised word with its bounding box and Tesseract layout ids."""

    text: str
    conf: float
    left: int
    top: int
    width: int
    height: int
    page: int
    block: int
    par: int
    line: int


@dataclass(frozen=True, slots=True)
class OcrResult:
    """OCR text, mean word confidence (0-100) and word boxes."""

    text: str
    mean_confidence: float
    words: tuple[OcrWord, ...] = ()


def _words_from_data(data: dict[str, list[Any]]) -> tuple[OcrWord, ...]:
    """Words with non-blank text and confidence >= 0 from `image_to_data` output."""
    return tuple(
        OcrWord(
            text=str(data["text"][i]),
            conf=float(data["conf"][i]),
            left=int(data["left"][i]),
            top=int(data["top"][i]),
            width=int(data["width"][i]),
            height=int(data["height"][i]),
            page=int(data["page_num"][i]),
            block=int(data["block_num"][i]),
            par=int(data["par_num"][i]),
            line=int(data["line_num"][i]),
        )
        for i in range(len(data["text"]))
        if str(data["text"][i]).strip() and float(data["conf"][i]) >= 0
    )


class OcrEngine(Protocol):
    """Anything that can turn an image into text."""

    def image_to_text(self, img: Image.Image) -> OcrResult: ...


class TesseractEngine:
    """Tesseract via pytesseract (German + English)."""

    def __init__(self, tesseract_cmd: str | None = None) -> None:
        self._checked = False
        if tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd

    def check_available(self) -> None:
        """Raise a clear error if the tesseract binary or language data is missing."""
        try:
            langs = set(pytesseract.get_languages(config=""))
        except pytesseract.TesseractNotFoundError as e:
            raise RuntimeError(
                "Tesseract not found. Install it: brew install tesseract tesseract-lang"
            ) from e
        missing = {"deu", "eng"} - langs
        if missing:
            raise RuntimeError(
                f"Tesseract language data missing: {sorted(missing)}. "
                "Install: brew install tesseract-lang"
            )

    def image_to_text(self, img: Image.Image) -> OcrResult:
        if not self._checked:
            self.check_available()
            self._checked = True
        cfg = "--oem 1 --psm 6"
        text: str = pytesseract.image_to_string(img, lang="deu+eng", config=cfg)
        data = pytesseract.image_to_data(
            img, lang="deu+eng", config=cfg, output_type=pytesseract.Output.DICT
        )
        words = _words_from_data(data)
        mean = sum(w.conf for w in words) / len(words) if words else 0.0
        return OcrResult(text=text, mean_confidence=mean, words=words)
