"""Run the extract + parse pipeline on one file, keeping every intermediate artefact."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import fmean
from typing import Literal

from PIL import Image

from price_tracker.domain.models import ParsedLine, ParsedReceipt
from price_tracker.ingest.extract import IMAGE_EXTS, PDF_EXTS, load_image
from price_tracker.ingest.ocr import OcrEngine, OcrResult, OcrWord
from price_tracker.ingest.pdf import extract_text_layer, has_usable_text, render_pages
from price_tracker.ingest.preprocess import Stage, preprocess_steps
from price_tracker.parsing.cleanup import clean_ocr_text_traced, should_clean
from price_tracker.parsing.common import find_total, trailing_price
from price_tracker.parsing.engine import item_section_end, match_detail
from price_tracker.parsing.pipeline import ParseOutcome, parse_text
from price_tracker.parsing.validate import MIN_OCR_CONFIDENCE

TraceStatus = Literal[
    "item",
    "discount",
    "deposit",
    "deposit_return",
    "other",
    "detail",
    "name",
    "total",
    "ignored",
    "after_stop",
    "blank",
    "unmatched",
]


@dataclass(frozen=True, slots=True)
class TraceRow:
    """How the parser treated one text line."""

    idx: int  # 1-based text line
    text: str
    status: TraceStatus
    line_no: int | None
    ocr_conf: float | None
    low_conf: bool


@dataclass(frozen=True, slots=True)
class PageDebug:
    """Preprocessing stages and OCR result for one page/image."""

    index: int
    stages: tuple[Stage, ...]
    ocr: OcrResult | None


@dataclass(frozen=True, slots=True)
class DebugReport:
    """Everything the HTML report needs."""

    source: Path
    method: Literal["text", "text_layer", "ocr"]
    pages: tuple[PageDebug, ...]
    text_stages: tuple[tuple[str, str], ...]
    ocr_confidence: float | None
    outcome: ParseOutcome
    trace: tuple[TraceRow, ...]
    cleanup_fired: tuple[tuple[str, ...], ...] = ()

    @property
    def lines_sum(self) -> int | None:
        p = self.outcome.parsed
        return sum(ln.line_total_cents for ln in p.lines) if p else None


def _line_confidences(words: Sequence[OcrWord]) -> dict[str, float]:
    groups: dict[tuple[int, int, int, int], list[OcrWord]] = {}
    for w in words:
        groups.setdefault((w.page, w.block, w.par, w.line), []).append(w)
    out: dict[str, float] = {}
    for ws in groups.values():
        out.setdefault(" ".join(" ".join(w.text for w in ws).split()), fmean(w.conf for w in ws))
    return out


def _detail_target(
    pos: int, det_qty: int, det_price: int, matched: list[tuple[int, ParsedLine]]
) -> int | None:
    """Nearest previous parsed line equal to the detail, else the nearest following one."""

    def same(ln: ParsedLine) -> bool:
        return ln.quantity_milli == det_qty and ln.unit_price_cents == det_price

    for i, ln in reversed(matched):
        if i < pos and same(ln):
            return ln.line_no
    for i, ln in matched:
        if i > pos and same(ln):
            return ln.line_no
    return None


def trace_lines(
    text: str,
    parsed: ParsedReceipt | None,
    words: Sequence[OcrWord] = (),
    conf_text: str | None = None,
) -> tuple[TraceRow, ...]:
    """Classify every text line the way the parser sees it."""
    lines = text.splitlines()
    total = find_total(lines)
    end = item_section_end(lines, total)
    plines = parsed.lines if parsed else ()
    confs = _line_confidences(words)
    conf_lines = conf_text.splitlines() if conf_text is not None else lines
    j = 0
    matched: list[tuple[int, ParsedLine]] = []
    status: list[TraceStatus] = []
    line_nos: list[int | None] = []
    for i, raw in enumerate(lines):
        s = raw.strip()
        st: TraceStatus
        no: int | None = None
        if total is not None and i == total[0]:
            st = "total"
        elif i >= end:
            st = "after_stop"
        elif not s:
            st = "blank"
        elif j < len(plines) and raw == plines[j].raw_text:
            st, no = plines[j].line_type.value, plines[j].line_no
            matched.append((i, plines[j]))
            j += 1
        elif match_detail(s) is not None:
            st = "detail"
        elif trailing_price(s) is None:
            nxt = plines[j] if j < len(plines) else None
            st = "name" if nxt is not None and nxt.name == s else "ignored"
        else:
            st = "unmatched"
        status.append(st)
        line_nos.append(no)
    rows: list[TraceRow] = []
    for i, raw in enumerate(lines):
        no = line_nos[i]
        if status[i] == "detail":
            det = match_detail(raw.strip())
            if det is not None:
                no = _detail_target(i, det.qty_milli, det.unit_price_cents, matched)
                if no is None:
                    status[i] = "ignored"
        key = conf_lines[i] if i < len(conf_lines) else raw
        conf = confs.get(" ".join(key.split()))
        rows.append(
            TraceRow(
                i + 1,
                raw,
                status[i],
                no,
                conf,
                conf is not None and conf < MIN_OCR_CONFIDENCE,
            )
        )
    return tuple(rows)


def _ocr_page(index: int, img: Image.Image, engine: OcrEngine) -> PageDebug:
    stages = tuple(preprocess_steps(img))
    res = engine.image_to_text(Image.fromarray(stages[-1].image))
    return PageDebug(index, stages, res)


def debug_receipt(
    path: Path, engine: OcrEngine | None, *, text_only: bool = False, clean: bool = True
) -> DebugReport:
    """Extract (or read) text from `path`, parse it and build a line trace. No DB, no writes."""
    pages: list[PageDebug] = []
    method: Literal["text", "text_layer", "ocr"]
    conf: float | None = None
    if text_only:
        method, text = "text", path.read_text(encoding="utf-8")
    else:
        ext = path.suffix.lower()
        images: list[Image.Image] | None = None
        text = ""
        method = "ocr"
        if ext in PDF_EXTS:
            layer = extract_text_layer(path)
            if has_usable_text(layer):
                method, text = "text_layer", "\n".join(layer)
            else:
                images = render_pages(path)
        elif ext in IMAGE_EXTS:
            images = [load_image(path)]
        else:
            raise ValueError(f"unsupported file type: {path.suffix!r}")
        if images is not None:
            if engine is None:
                raise ValueError("an OCR engine is required for image/scanned input")
            pages = [_ocr_page(n, img, engine) for n, img in enumerate(images, start=1)]
            results = [p.ocr for p in pages if p.ocr is not None]
            text = "\n".join(r.text for r in results)
            conf = fmean(r.mean_confidence for r in results) if results else 0.0
    stages: tuple[tuple[str, str], ...] = (("raw", text),)
    fired: tuple[tuple[str, ...], ...] = ()
    parsed_text = text
    if clean and should_clean(method):
        parsed_text, fired = clean_ocr_text_traced(text)
        stages = (("raw", text), ("cleaned", parsed_text))
    outcome = parse_text(parsed_text, conf)
    words = [replace(w, page=p.index) for p in pages if p.ocr is not None for w in p.ocr.words]
    return DebugReport(
        source=path,
        method=method,
        pages=tuple(pages),
        text_stages=stages,
        ocr_confidence=conf,
        outcome=outcome,
        trace=trace_lines(parsed_text, outcome.parsed, words, conf_text=text),
        cleanup_fired=fired,
    )
