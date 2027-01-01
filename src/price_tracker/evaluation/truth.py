"""Ground-truth receipts: load, validate and save `<stem>.json`."""

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from price_tracker.domain.models import LineType, Unit

_METHODS = ("ocr", "text_layer", "text")


class TruthError(ValueError):
    """A truth file that cannot be read or does not match the schema."""


@dataclass(frozen=True, slots=True)
class TruthLine:
    """One receipt line as it should be (or was) parsed."""

    type: LineType
    name: str
    article_no: str | None
    qty_milli: int
    unit: Unit
    unit_price_cents: int | None
    total_cents: int


@dataclass(frozen=True, slots=True)
class TruthReceipt:
    """One receipt; `method` and `ocr_confidence` describe the saved raw text."""

    verified: bool
    chain: str | None
    purchased_at: datetime | None
    total_cents: int | None
    lines: tuple[TruthLine, ...]
    method: str = "ocr"
    ocr_confidence: float | None = None


def _get(obj: dict[str, Any], key: str, kind: type, *, nullable: bool = False) -> Any:
    if key not in obj:
        raise TruthError(f"missing key {key!r}")
    value = obj[key]
    if value is None and nullable:
        return None
    # `type(...) is`, not isinstance: bool must not pass as int.
    if type(value) is not kind:
        raise TruthError(f"{key!r} must be {kind.__name__}{' or null' if nullable else ''}")
    return value


def _line(obj: Any) -> TruthLine:
    if not isinstance(obj, dict):
        raise TruthError("line must be an object")
    return TruthLine(
        type=LineType(_get(obj, "type", str)),
        name=_get(obj, "name", str),
        article_no=_get(obj, "article_no", str, nullable=True),
        qty_milli=_get(obj, "qty_milli", int),
        unit=Unit(_get(obj, "unit", str)),
        unit_price_cents=_get(obj, "unit_price_cents", int, nullable=True),
        total_cents=_get(obj, "total_cents", int),
    )


def validate(data: Any) -> TruthReceipt:
    """Turn decoded JSON into a `TruthReceipt`; raise `TruthError` on any schema problem."""
    if not isinstance(data, dict):
        raise TruthError("top level must be an object")
    lines: list[TruthLine] = []
    for no, obj in enumerate(_get(data, "lines", list), start=1):
        try:
            lines.append(_line(obj))
        except ValueError as e:
            raise TruthError(f"line {no}: {e}") from e
    date = _get(data, "purchased_at", str, nullable=True)
    try:
        purchased_at = None if date is None else datetime.fromisoformat(date)
    except ValueError as e:
        raise TruthError(f"'purchased_at' is not an ISO date: {e}") from e
    method = data.get("method", "ocr")
    if method not in _METHODS:
        raise TruthError(f"'method' must be one of {', '.join(_METHODS)}")
    conf = data.get("ocr_confidence")
    if conf is not None and type(conf) not in (int, float):
        raise TruthError("'ocr_confidence' must be a number or null")
    return TruthReceipt(
        verified=_get(data, "verified", bool),
        chain=_get(data, "chain", str, nullable=True),
        purchased_at=purchased_at,
        total_cents=_get(data, "total_cents", int, nullable=True),
        lines=tuple(lines),
        method=method,
        ocr_confidence=None if conf is None else float(conf),
    )


def load(path: Path) -> TruthReceipt:
    """Read and validate one truth file; errors name the file."""
    try:
        return validate(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, OverflowError) as e:
        raise TruthError(f"{path}: {e}") from e


def save(receipt: TruthReceipt, path: Path) -> None:
    """Write one truth file as readable JSON."""
    data = asdict(receipt)
    if receipt.purchased_at is not None:
        data["purchased_at"] = receipt.purchased_at.isoformat()
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
