"""Write the static HTML debug report plus stage / OCR-box PNGs into one directory."""

import re
from collections.abc import Sequence
from html import escape
from pathlib import Path
from string import Template

import numpy as np
from PIL import Image, ImageDraw

from price_tracker.debug.run import DebugReport, PageDebug
from price_tracker.domain.models import LineType, ParsedLine, Unit
from price_tracker.ingest.ocr import OcrWord
from price_tracker.ingest.preprocess import Gray
from price_tracker.products.units import PackSize, base_quantity_for, parse_pack_size

_GREEN, _AMBER, _RED = (0, 160, 0), (230, 150, 0), (210, 0, 0)

_PAGE = Template(
    """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>ptrack debug - $title</title>
<style>
body{font-family:system-ui,sans-serif;margin:1.5rem;color:#222}
h2{margin-top:2rem;border-bottom:1px solid #ccc}
table{border-collapse:collapse;font-size:.85rem}
td,th{border:1px solid #ddd;padding:2px 6px;text-align:left;vertical-align:top}
pre{margin:0;font-size:.8rem}
.thumbs{display:flex;gap:1rem;flex-wrap:wrap}
.thumbs figure{margin:0}.thumbs img{border:1px solid #999}
.texts{display:flex;gap:1rem;align-items:flex-start}
.s-item{background:#e6f4ea}.s-discount{background:#e8f0fe}.s-deposit{background:#fef7e0}
.s-deposit_return{background:#fef7e0}.s-other{background:#f1f3f4}.s-detail{background:#f3e8fd}
.s-name{background:#fff}.s-total{background:#ceead6;font-weight:bold}
.s-ignored,.s-after_stop,.s-blank{color:#888}.s-unmatched{background:#fce8e6}
.low{color:#b00020;font-weight:bold}
</style></head><body>
<h1>$title</h1>
<section id="summary"><h2>Summary</h2>$summary</section>
<section id="stages"><h2>Image stages</h2>$stages</section>
<section id="boxes"><h2>OCR boxes</h2>$boxes</section>
<section id="text"><h2>Text stages</h2><div class="texts">$texts</div></section>
<section id="trace"><h2>Line trace</h2>$trace</section>
<section id="parsed"><h2>Parsed lines</h2>$parsed</section>
</body></html>
"""
)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _boxes_image(binarized: Gray, words: Sequence[OcrWord]) -> Image.Image:
    """RGB copy of the binarized image with word boxes coloured by confidence."""
    img = Image.fromarray(np.asarray(binarized, dtype=np.uint8)).convert("RGB")
    draw = ImageDraw.Draw(img)
    for w in words:
        colour = _GREEN if w.conf >= 80 else _AMBER if w.conf >= 60 else _RED
        draw.rectangle((w.left, w.top, w.left + w.width, w.top + w.height), outline=colour, width=2)
    return img


def _e(value: object) -> str:
    return escape("" if value is None else str(value))


def _eur(cents: int | None) -> str:
    return "n/a" if cents is None else f"{cents / 100:.2f}"


def _pack(pack: PackSize | None) -> str:
    return "" if pack is None else f"{pack.amount_milli / 1000:g} {pack.unit.value}"


def _per_unit(ln: ParsedLine, pack: PackSize | None) -> tuple[int, Unit] | None:
    """Cents per kg, l or piece of an item line, before discounts; None if unknown."""
    if ln.line_type is not LineType.ITEM:
        return None
    amount = base_quantity_for(ln.quantity_milli, ln.quantity_unit.value, pack)
    if amount is None or amount <= 0:
        return None
    unit: Unit
    if ln.quantity_unit in (Unit.KG, Unit.L):
        unit = ln.quantity_unit
    elif pack is not None:
        unit = pack.unit
    else:
        return None
    return (ln.line_total_cents * 1000 + amount // 2) // amount, unit


def _write_page_images(page: PageDebug, out_dir: Path) -> tuple[list[tuple[str, str]], str | None]:
    thumbs: list[tuple[str, str]] = []
    for n, stage in enumerate(page.stages, start=1):
        fname = f"p{page.index}-stage-{n:02d}-{_slug(stage.name)}.png"
        Image.fromarray(stage.image).save(out_dir / fname)
        thumbs.append((f"p{page.index} {stage.name}", fname))
    boxes: str | None = None
    if page.stages and page.ocr is not None:
        boxes = f"p{page.index}-ocr-boxes.png"
        _boxes_image(page.stages[-1].image, page.ocr.words).save(out_dir / boxes)
    return thumbs, boxes


def _summary(r: DebugReport) -> str:
    o = r.outcome
    p = o.parsed
    chain = o.found.code if o.found else "unknown"
    rows = [
        ("File", r.source.name),
        ("Method", r.method),
        ("Chain / profile", f"{chain} / {o.profile}"),
        ("Date", p.purchased_at.isoformat() if p and p.purchased_at else "n/a"),
        ("Total", _eur(p.total_cents if p else None)),
        ("Lines sum", _eur(r.lines_sum)),
        ("Status", o.status.value),
        ("Review reason", o.reason or ""),
        ("OCR confidence", "n/a" if r.ocr_confidence is None else f"{r.ocr_confidence:.1f}"),
    ]
    return (
        "<table>"
        + "".join(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in rows)
        + "</table>"
    )


def _text_stages(r: DebugReport) -> str:
    out: list[str] = []
    for name, text in r.text_stages:
        body = "\n".join(f"{i:>3}  {ln}" for i, ln in enumerate(text.splitlines(), start=1))
        out.append(f"<div><h3>{_e(name)}</h3><pre>{_e(body)}</pre></div>")
    return "".join(out)


def _trace(r: DebugReport) -> str:
    head = (
        "<tr><th>#</th><th>text</th><th>status</th><th>line</th>"
        "<th>ocr conf</th><th>cleanup</th></tr>"
    )
    rows: list[str] = []
    for t in r.trace:
        conf = "" if t.ocr_conf is None else f"{t.ocr_conf:.0f}"
        flag = ' class="low"' if t.low_conf else ""
        label = _e(t.status) + (" (low conf)" if t.low_conf else "")
        fired = r.cleanup_fired[t.idx - 1] if t.idx <= len(r.cleanup_fired) else ()
        rows.append(
            f'<tr class="s-{_e(t.status)}"><td>{t.idx}</td><td><pre>{_e(t.text)}</pre></td>'
            f"<td>{label}</td><td>{_e(t.line_no)}</td><td{flag}>{conf}</td>"
            f"<td>{_e(', '.join(fired))}</td></tr>"
        )
    return f"<table>{head}{''.join(rows)}</table>"


def _parsed(r: DebugReport) -> str:
    p = r.outcome.parsed
    if p is None:
        return f"<p>{_e(r.outcome.failure or 'no parse result')}</p>"
    cols = [
        *("line_no", "type", "name", "qty", "unit", "unit_price", "pack", "per unit"),
        *("total", "vat", "applies_to", "article_no", "note"),
    ]
    head = "<tr>" + "".join(f"<th>{c}</th>" for c in cols) + "</tr>"
    rows = "".join(_parsed_row(ln) for ln in p.lines)
    return f"<table>{head}{rows}</table>"


def _parsed_row(ln: ParsedLine) -> str:
    pack = parse_pack_size(ln.name)
    per_unit = _per_unit(ln, pack)
    values = (
        ln.line_no,
        ln.line_type.value,
        ln.name,
        ln.quantity_milli / 1000,
        ln.quantity_unit.value,
        _eur(ln.unit_price_cents) if ln.unit_price_cents is not None else "",
        _pack(pack),
        "" if per_unit is None else f"{_eur(per_unit[0])}/{per_unit[1].value}",
        _eur(ln.line_total_cents),
        ln.vat_code,
        ln.applies_to_line_no,
        ln.article_no,
        ln.note,
    )
    return "<tr>" + "".join(f"<td>{_e(v)}</td>" for v in values) + "</tr>"


def render_report(report: DebugReport, out_dir: Path) -> Path:
    """Write PNGs and `index.html` under `out_dir` (created if needed); return the HTML path."""
    out_dir.mkdir(parents=True, exist_ok=True)
    thumbs: list[tuple[str, str]] = []
    boxes: list[str] = []
    for page in report.pages:
        t, b = _write_page_images(page, out_dir)
        thumbs += t
        if b:
            boxes.append(b)
    stages_html = (
        '<div class="thumbs">'
        + "".join(
            f'<figure><a href="{_e(f)}"><img src="{_e(f)}" width="240" alt="{_e(n)}"></a>'
            f"<figcaption>{_e(n)}</figcaption></figure>"
            for n, f in thumbs
        )
        + "</div>"
        if thumbs
        else "<p>No image stages (text input or PDF text layer).</p>"
    )
    boxes_html = (
        "".join(f'<a href="{_e(b)}"><img src="{_e(b)}" style="max-width:100%"></a>' for b in boxes)
        or "<p>No OCR boxes.</p>"
    )
    html = _PAGE.substitute(
        title=_e(report.source.name),
        summary=_summary(report),
        stages=stages_html,
        boxes=boxes_html,
        texts=_text_stages(report),
        trace=_trace(report),
        parsed=_parsed(report),
    )
    index = out_dir / "index.html"
    index.write_text(html, encoding="utf-8")
    return index
