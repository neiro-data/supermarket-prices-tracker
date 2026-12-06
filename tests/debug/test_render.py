from pathlib import Path

from PIL import Image

from price_tracker.debug.render import render_report
from price_tracker.debug.run import debug_receipt
from price_tracker.ingest.ocr import OcrResult, OcrWord

SECTIONS = ("summary", "stages", "boxes", "text", "trace", "parsed")
TEXT = "REWE Markt\n<b>&X 1,00 B\nSUMME EUR 1,00\n"


class Fake:
    def image_to_text(self, img: Image.Image) -> OcrResult:
        return OcrResult(TEXT, 90.0, (OcrWord("REWE", 90, 5, 5, 40, 20, 1, 1, 1, 1),))


def test_escaping_and_sections(tmp_path: Path) -> None:
    src = tmp_path / "r.txt"
    src.write_text(TEXT, encoding="utf-8")
    out = tmp_path / "out"
    html = render_report(debug_receipt(src, None, text_only=True), out).read_text("utf-8")
    assert "&lt;b&gt;&amp;X" in html and "<b>&X" not in html
    for s in SECTIONS:
        assert f'id="{s}"' in html


def test_ocr_files_only_under_out_dir(tmp_path: Path) -> None:
    src = tmp_path / "r.png"
    Image.new("RGB", (100, 100), "white").save(src)
    rep = debug_receipt(src, Fake())
    before = {p for p in tmp_path.rglob("*")}
    out = tmp_path / "out"
    render_report(rep, out)
    created = {p for p in tmp_path.rglob("*")} - before
    assert all(out == p or out in p.parents for p in created)
    names = {p.name for p in out.iterdir()}
    assert {"index.html", "p1-ocr-boxes.png", "p1-stage-01-original-gray.png"} <= names
    assert "p1-stage-02-paper-mask.png" in names
    assert any(n.startswith("p1-stage-03-cropped") for n in names)
    assert any(n.startswith("p1-stage-05-deskewed") for n in names)
    assert "p1-stage-06-binarized.png" in names


def test_source_name_and_reason_escaped(tmp_path: Path) -> None:
    src = tmp_path / "a<i>x.txt"
    src.write_text(TEXT, encoding="utf-8")
    html = render_report(debug_receipt(src, None, text_only=True), tmp_path / "o").read_text(
        "utf-8"
    )
    assert "<i>x" not in html


def test_text_report_has_no_images(tmp_path: Path) -> None:
    src = tmp_path / "r.txt"
    src.write_text(TEXT, encoding="utf-8")
    out = tmp_path / "o"
    render_report(debug_receipt(src, None, text_only=True), out)
    assert [p.name for p in out.iterdir()] == ["index.html"]


def test_cleaned_stage_and_rule_rendered(tmp_path: Path) -> None:
    src = tmp_path / "r.txt"
    src.write_text("REWE Markt\nMILCH 1, 00 B\nSUMME EUR 1,00\n", encoding="utf-8")
    html = render_report(debug_receipt(src, None, text_only=True), tmp_path / "o").read_text(
        "utf-8"
    )
    assert "<h3>cleaned</h3>" in html and "decimal_join" in html
