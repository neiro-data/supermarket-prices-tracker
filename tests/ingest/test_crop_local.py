"""Crop check against private receipt photos in the data inbox (skipped when absent).

The inbox is `$PTRACK_DATA_DIR/inbox`, or `data/inbox` in this checkout when unset.
"""

import os
from pathlib import Path

import pytest

from price_tracker.ingest.extract import load_image
from price_tracker.ingest.preprocess import crop_to_paper, to_rgb

pytestmark = pytest.mark.local_receipts

_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
_INBOX = Path(os.getenv("PTRACK_DATA_DIR") or _DEFAULT_DATA_DIR) / "inbox"
_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic"}


def _photos() -> list[Path]:
    if not _INBOX.is_dir():
        return []
    return sorted(p for p in _INBOX.iterdir() if p.suffix.lower() in _SUFFIXES)


@pytest.mark.parametrize("path", _photos(), ids=lambda p: p.name)
def test_inbox_photo_is_cropped(path: Path) -> None:
    """Paper is found: either cropped, or skipped only because it fills the frame."""
    _, info = crop_to_paper(to_rgb(load_image(path)))
    if info.applied:
        assert 0.15 < info.area_frac < 0.97
    else:
        assert info.reason == "covers frame"
