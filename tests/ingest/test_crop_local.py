"""Crop check against private receipt photos in data/inbox/ (skipped when absent)."""

from pathlib import Path

import pytest

from price_tracker.ingest.extract import load_image
from price_tracker.ingest.preprocess import crop_to_paper, to_rgb

pytestmark = pytest.mark.local_receipts

_INBOX = Path(__file__).resolve().parents[2] / "data" / "inbox"
_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic"}


def _photos() -> list[Path]:
    if not _INBOX.is_dir():
        return []
    return sorted(p for p in _INBOX.iterdir() if p.suffix.lower() in _SUFFIXES)


@pytest.mark.parametrize("path", _photos(), ids=lambda p: p.name)
def test_inbox_photo_is_cropped(path: Path) -> None:
    _, info = crop_to_paper(to_rgb(load_image(path)))
    assert info.applied, info.reason
    assert 0.15 < info.area_frac < 0.97
