import re
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from price_tracker.debug.render import _per_unit, render_report
from price_tracker.debug.run import debug_receipt
from price_tracker.domain.models import LineType, ParsedLine, ParsedReceipt, Unit
from price_tracker.ingest.ocr import OcrResult, OcrWord
from price_tracker.products.units import PackSize, parse_pack_size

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


def _line(
    name: str,
    total: int,
    *,
    qty: int = 1000,
    unit: Unit = Unit.PC,
    line_type: LineType = LineType.ITEM,
    note: str | None = None,
) -> ParsedLine:
    return ParsedLine(
        1, name, line_type, total, quantity_milli=qty, quantity_unit=unit, name=name, note=note
    )


def _parsed_table(tmp_path: Path, line: ParsedLine) -> tuple[list[str], dict[str, str]]:
    src = tmp_path / "r.txt"
    src.write_text(TEXT, encoding="utf-8")
    report = debug_receipt(src, None, text_only=True)
    parsed = ParsedReceipt(None, None, None, None, (line,), 1.0)
    report = replace(report, outcome=replace(report.outcome, parsed=parsed))
    html = render_report(report, tmp_path / "out").read_text("utf-8")
    table = html.split('id="parsed"', 1)[1].split("</table>", 1)[0]
    cols = re.findall(r"<th>(.*?)</th>", table)
    cells = re.findall(r"<td>(.*?)</td>", table)
    assert len(cells) == len(cols)
    return cols, dict(zip(cols, cells, strict=True))


def test_parsed_table_column_order(tmp_path: Path) -> None:
    line = _line("Testseife", 100)

    cols, _ = _parsed_table(tmp_path, line)

    start = cols.index("unit_price")
    assert cols[start + 1 : start + 3] == ["pack", "per unit"]
    assert cols[-1] == "note"


@pytest.mark.parametrize(
    ("line", "pack", "per_unit"),
    [
        (_line("Testkartoffeln 2kg", 300), "2 kg", "1.50/kg"),
        (_line("Testjoghurt 500g", 200, qty=2000), "0.5 kg", "2.00/kg"),
        (_line("Testsaft 1,5l", 300), "1.5 l", "2.00/l"),
        (_line("Testcola 6x0,5l", 300), "3 l", "1.00/l"),
        (_line("Testriegel 6er", 300), "6 pc", "0.50/pc"),
        (_line("Testeier 10 Stk", 200), "10 pc", "0.20/pc"),
        (_line("Testobst", 100, qty=400, unit=Unit.KG), "", "2.50/kg"),
        (_line("Testseife", 100), "", ""),
        (_line("Testpfand 1,5l", 25, line_type=LineType.DEPOSIT), "1.5 l", ""),
        (_line("Testrabatt 500g", -50, line_type=LineType.DISCOUNT), "0.5 kg", ""),
    ],
)
def test_parsed_table_pack_and_per_unit(
    tmp_path: Path, line: ParsedLine, pack: str, per_unit: str
) -> None:
    _, row = _parsed_table(tmp_path, line)

    assert (row["pack"], row["per unit"]) == (pack, per_unit)


@pytest.mark.parametrize(
    ("note", "expected"),
    [(None, ""), ("from <b>total</b> & qty", "from &lt;b&gt;total&lt;/b&gt; &amp; qty")],
)
def test_parsed_table_note_escaped(tmp_path: Path, note: str | None, expected: str) -> None:
    line = _line("Testseife", 100, note=note)

    _, row = _parsed_table(tmp_path, line)

    assert row["note"] == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (_line("Testeier 8 Stk", 100), (13, Unit.PC)),  # 12.5 rounds up
        (_line("Testmehl 3kg", 100), (33, Unit.KG)),
        (_line("Testmilch", 120, qty=750, unit=Unit.L), (160, Unit.L)),
        (_line("Testobst 2kg", 100, qty=400, unit=Unit.KG), (250, Unit.KG)),
        (_line("Testseife", 100), None),
        (_line("Testobst", 100, qty=0, unit=Unit.KG), None),
        (_line("Testwasser 0g", 100), None),
        (_line("Testpfand 1l", 25, line_type=LineType.DEPOSIT), None),
        (_line("Testpfand 1l", -25, line_type=LineType.DEPOSIT_RETURN), None),
        (_line("Testrabatt 1kg", -50, line_type=LineType.DISCOUNT), None),
        (_line("Testzeile 1kg", 50, line_type=LineType.OTHER), None),
    ],
)
def test_per_unit(line: ParsedLine, expected: tuple[int, Unit] | None) -> None:
    pack: PackSize | None = parse_pack_size(line.name)

    result = _per_unit(line, pack)

    assert result == expected
