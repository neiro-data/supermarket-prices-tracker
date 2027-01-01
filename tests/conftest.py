import os
import shutil
import sqlite3
from collections.abc import Iterator
from importlib import resources
from pathlib import Path

import pytest

from price_tracker.db.connection import connect
from price_tracker.db.migrate import apply_migrations
from price_tracker.db.seed import seed_categories, seed_chains


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(tmp_path / "test.db")
    apply_migrations(conn)
    data = resources.files("price_tracker").joinpath("data")
    seed_categories(conn, Path(str(data.joinpath("categories.toml"))))
    seed_chains(conn, Path(str(data.joinpath("chains.toml"))))
    yield conn
    conn.close()


_DEFAULT_DATA_DIR = Path(__file__).resolve().parents[1] / "data"
_INBOX = Path(os.getenv("PTRACK_DATA_DIR") or _DEFAULT_DATA_DIR) / "inbox"
_IMG_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic"}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Auto-skip `tesseract` / `local_receipts` tests when their prerequisites are absent."""
    checks = [
        (
            "tesseract",
            shutil.which("tesseract") is not None,
            "tesseract binary not installed",
        ),
        (
            "local_receipts",
            _INBOX.is_dir() and any(p.suffix.lower() in _IMG_SUFFIXES for p in _INBOX.iterdir()),
            "no photos in the data inbox",
        ),
    ]
    for keyword, available, reason in checks:
        if available:
            continue
        skip = pytest.mark.skip(reason=reason)
        for item in items:
            if keyword in item.keywords:
                item.add_marker(skip)
