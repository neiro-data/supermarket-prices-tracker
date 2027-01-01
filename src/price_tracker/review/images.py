"""Page images of an archived receipt, for side-by-side review."""

from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from price_tracker.ingest.extract import load_image
from price_tracker.ingest.pdf import render_pages
from price_tracker.ingest.preprocess import preprocess_steps


@dataclass
class PageImages:
    """One page: the original and, if it was OCR'd, the image the OCR saw."""

    original: Image.Image
    ocr_view: Image.Image | None


def resolve_archive_path(stored: str, data_dir: Path) -> Path:
    """Locate a stored `archive_path`.

    A relative path is tried against the working directory, then against the parent of
    `data_dir`; if neither exists it is returned unchanged.
    """
    path = Path(stored)
    if path.is_absolute() or path.exists():
        return path
    fallback = data_dir.resolve().parent / path
    return fallback if fallback.exists() else path


def load_pages(path: Path, media_type: str, extraction_method: str) -> list[PageImages]:
    """Load every page of a receipt file.

    Args:
        path: Archived file.
        media_type: `pdf` or `image`.
        extraction_method: `text_layer` or `ocr`; a text layer has no OCR view.

    Raises:
        FileNotFoundError: If the file is missing.
    """
    if not path.is_file():
        raise FileNotFoundError(path)
    originals = render_pages(path) if media_type == "pdf" else [load_image(path)]
    return [
        PageImages(
            page,
            None
            if extraction_method == "text_layer"
            else Image.fromarray(preprocess_steps(page)[-1].image),
        )
        for page in originals
    ]
