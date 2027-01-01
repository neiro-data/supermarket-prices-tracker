"""Page loading on synthetic files."""

from pathlib import Path

import pypdfium2 as pdfium
import pytest
from PIL import Image, ImageDraw

from price_tracker.review.images import load_pages, resolve_archive_path


def receipt_png(path: Path) -> Path:
    img = Image.new("RGB", (600, 900), "black")
    draw = ImageDraw.Draw(img)
    draw.rectangle((100, 50, 500, 850), fill="white")
    draw.text((150, 100), "Testbrot  1,00", fill="black")
    img.save(path)
    return path


def test_image_has_original_and_grayscale_ocr_view(tmp_path: Path) -> None:
    pages = load_pages(receipt_png(tmp_path / "r.png"), "image", "ocr")
    assert len(pages) == 1
    assert pages[0].original.mode == "RGB"
    assert pages[0].ocr_view is not None
    assert pages[0].ocr_view.mode == "L"


def test_text_layer_pdf_has_no_ocr_view(tmp_path: Path) -> None:
    doc = pdfium.PdfDocument.new()
    doc.new_page(200, 300)
    doc.save(tmp_path / "r.pdf")
    doc.close()
    pages = load_pages(tmp_path / "r.pdf", "pdf", "text_layer")
    assert len(pages) == 1
    assert pages[0].ocr_view is None


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_pages(tmp_path / "gone.png", "image", "ocr")


def test_resolve_archive_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "project" / "data"
    (data_dir / "archive").mkdir(parents=True)
    (data_dir / "archive" / "a.png").touch()
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    relative = Path("data/archive/a.png")
    assert (
        resolve_archive_path(str(relative), data_dir) == tmp_path.resolve() / "project" / relative
    )
    assert resolve_archive_path("/abs/b.png", data_dir) == Path("/abs/b.png")
    assert resolve_archive_path("no/c.png", data_dir) == Path("no/c.png")
    monkeypatch.chdir(tmp_path / "project")
    assert resolve_archive_path(str(relative), data_dir) == relative
