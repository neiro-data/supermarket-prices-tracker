"""`ptrack eval`: draft ground truth and measure parser accuracy against it."""

from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer
from PIL import Image

from price_tracker.config import Settings, load_settings
from price_tracker.domain.models import ReceiptStatus
from price_tracker.evaluation import truth
from price_tracker.evaluation.score import LineCounts, ReceiptScore, ratio, score_receipt
from price_tracker.ingest.extract import SUPPORTED_EXTS, extract
from price_tracker.ingest.ocr import TesseractEngine
from price_tracker.parsing.cleanup import clean_ocr_text, should_clean
from price_tracker.parsing.pipeline import parse_text

eval_app = typer.Typer(help="Measure parser accuracy (local only).", no_args_is_help=True)

_INPUT_ERROR = 2
_READ_ERRORS = (OSError, ValueError, RuntimeError, Image.DecompressionBombError)


def _parse(
    raw_text: str, method: str, confidence: float | None
) -> tuple[truth.TruthReceipt, ReceiptStatus]:
    """Clean and parse raw text the way `parsing.service` does."""
    text = clean_ocr_text(raw_text) if should_clean(method) else raw_text
    outcome = parse_text(text, confidence)
    parsed = outcome.parsed
    receipt = truth.TruthReceipt(
        verified=False,
        chain=outcome.found.code if outcome.found else None,
        purchased_at=parsed.purchased_at if parsed else None,
        total_cents=parsed.total_cents if parsed else None,
        lines=tuple(
            truth.TruthLine(
                type=ln.line_type,
                name=ln.name or ln.raw_text.strip(),
                article_no=ln.article_no,
                qty_milli=ln.quantity_milli,
                unit=ln.quantity_unit,
                unit_price_cents=ln.unit_price_cents,
                total_cents=ln.line_total_cents,
            )
            for ln in (parsed.lines if parsed else ())
        ),
        method=method,
        ocr_confidence=confidence,
    )
    return receipt, outcome.status


def _refusal(json_path: Path, txt_path: Path, force: bool) -> str | None:
    """Why the truth files of one stem must not be (over)written, if so."""
    if not (json_path.exists() or txt_path.exists()):
        return None
    if not force:
        return "already exists (use --force)"
    if json_path.exists():
        try:
            if truth.load(json_path).verified:
                return "is verified; never overwritten"
        except truth.TruthError as e:
            return f"cannot be read, so it may be verified; not overwritten ({e})"
    return None


@eval_app.command()
def draft(
    paths: Annotated[
        list[Path], typer.Argument(exists=True, dir_okay=False, help="Receipt files.")
    ],
    force: Annotated[bool, typer.Option("--force", help="Overwrite unverified drafts.")] = False,
) -> None:
    """OCR and parse receipts into draft truth files to be corrected by hand."""
    for path in paths:
        if path.suffix.lower() not in SUPPORTED_EXTS:
            raise typer.BadParameter(f"unsupported file type: {path.suffix!r}", param_hint="PATHS")
    if len({p.stem.casefold() for p in paths}) != len(paths):
        raise typer.BadParameter("file names must differ (without extension)", param_hint="PATHS")
    settings = load_settings()
    out_dir = settings.data_dir / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    engine = TesseractEngine(settings.tesseract_cmd)
    failed = False
    for path in paths:
        json_path = out_dir / f"{path.stem}.json"
        txt_path = out_dir / f"{path.stem}.txt"
        reason = _refusal(json_path, txt_path, force)
        if reason is None:
            try:
                ex = extract(path, engine)
                receipt, _ = _parse(ex.raw_text, ex.method, ex.confidence)
                txt_path.write_text(ex.raw_text, encoding="utf-8")
                truth.save(receipt, json_path)
            except _READ_ERRORS as e:
                reason = f"failed: {e}"
        if reason is None:
            typer.echo(f"drafted {json_path}")
        else:
            failed = True
            typer.echo(f"{json_path}: {reason}", err=True)
    if failed:
        raise typer.Exit(_INPUT_ERROR)


def _photo(settings: Settings, stem: str) -> Path:
    inbox = settings.data_dir / "inbox"
    found = sorted(
        p for p in inbox.glob("*") if p.stem == stem and p.suffix.lower() in SUPPORTED_EXTS
    )
    if len(found) != 1:
        raise ValueError(f"expected one file named {stem!r} in {inbox}, found {len(found)}")
    return found[0]


def _evaluate(
    settings: Settings, path: Path, expected: truth.TruthReceipt, engine: TesseractEngine | None
) -> ReceiptScore:
    if engine is None:
        raw = path.with_suffix(".txt").read_text(encoding="utf-8")
        method, confidence = expected.method, expected.ocr_confidence
    else:
        ex = extract(_photo(settings, path.stem), engine)
        raw, method, confidence = ex.raw_text, ex.method, ex.confidence
    parsed, status = _parse(raw, method, confidence)
    return score_receipt(expected, parsed, status)


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _line_report(c: LineCounts) -> list[str]:
    return [
        f"  lines: recall={_pct(c.recall)} precision={_pct(c.precision)} "
        f"(truth={c.truth} parsed={c.parsed} aligned={c.aligned})",
        f"  aligned: total={_pct(ratio(c.total_ok, c.aligned))} "
        f"qty={_pct(ratio(c.qty_ok, c.aligned))} "
        f"unit_price={_pct(ratio(c.unit_price_ok, c.aligned))} "
        f"article_no={_pct(ratio(c.article_no_ok, c.aligned))} "
        f"name_similarity={_pct(ratio(c.similarity_sum, c.aligned))}",
    ]


def _receipt_report(stem: str, s: ReceiptScore) -> list[str]:
    def mark(ok: bool) -> str:
        return "ok" if ok else "WRONG"

    return [
        f"{stem}: status={s.status.value} silent_error={'YES' if s.silent_error else 'no'}",
        *_line_report(s.counts),
        f"  receipt: total={mark(s.total_ok)} date={mark(s.date_ok)} chain={mark(s.chain_ok)}",
    ]


def _overall_report(scores: Sequence[ReceiptScore], skipped: int) -> list[str]:
    n = len(scores)
    statuses = Counter(s.status for s in scores)
    return [
        f"overall: receipts={n} drafts_skipped={skipped}",
        f"  silent errors: {sum(s.silent_error for s in scores)} "
        f"(of {statuses[ReceiptStatus.PARSED]} with status parsed; target 0)",
        *_line_report(sum((s.counts for s in scores), LineCounts())),
        f"  receipt: total={_pct(ratio(sum(s.total_ok for s in scores), n))} "
        f"date={_pct(ratio(sum(s.date_ok for s in scores), n))} "
        f"chain={_pct(ratio(sum(s.chain_ok for s in scores), n))}",
        "  status: " + " ".join(f"{st.value}={c}" for st, c in sorted(statuses.items())),
    ]


@eval_app.command()
def run(
    ocr: Annotated[
        bool, typer.Option("--ocr", help="Re-read the photos in the inbox (whole pipeline).")
    ] = False,
    summary: Annotated[
        bool, typer.Option("--summary", help="Overall numbers only: no names or file names.")
    ] = False,
) -> None:
    """Score verified truth files; exit 1 on any silent error, 2 on unreadable input."""
    settings = load_settings()
    files = sorted((settings.data_dir / "eval").glob("*.json"))
    if not files:
        typer.echo("no truth files found; create drafts with `ptrack eval draft PATH...`")
        return
    engine = TesseractEngine(settings.tesseract_cmd) if ocr else None
    scored: list[tuple[str, ReceiptScore]] = []
    drafts: list[str] = []
    for path in files:
        try:
            expected = truth.load(path)
            if expected.verified:
                scored.append((path.stem, _evaluate(settings, path, expected, engine)))
            else:
                drafts.append(path.stem)
        except _READ_ERRORS as e:
            detail = "run without --summary for details" if summary else f"{path.name}: {e}"
            typer.echo(f"error in a truth file: {detail}", err=True)
            raise typer.Exit(_INPUT_ERROR) from None
    if not summary:
        for stem in drafts:
            typer.echo(f"skipped (not verified): {stem}")
        for stem, s in scored:
            typer.echo("\n".join(_receipt_report(stem, s)))
    if not scored:
        typer.echo(f"no verified receipts (drafts_skipped={len(drafts)})")
        return
    typer.echo("\n".join(_overall_report([s for _, s in scored], len(drafts))))
    if any(s.silent_error for _, s in scored):
        raise typer.Exit(1)
