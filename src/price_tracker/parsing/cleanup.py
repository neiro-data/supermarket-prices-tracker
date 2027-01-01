"""Rule-based cleanup of noisy OCR receipt text.

Invariants:
- Rules work per line: one line in, one line out. The line count never changes
  (a fully stripped line stays as ``""``).
- Cleanup is idempotent: ``clean(clean(t)) == clean(t)``.
- Price, quantity and VAT tokens are never stripped (the edge junk set excludes
  ``* - , . x % € /``). ``lead_noise`` additionally removes punctuation, but only
  in front of an article number.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

_QUOTES = "“”„‘’‚"
_JUNK = frozenset("|\\‚“”„‘’©{}[]¦~_")


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    apply: Callable[[str], str]


def _sub(name: str, pattern: str, repl: str) -> Rule:
    rx = re.compile(pattern)
    return Rule(name, lambda line: rx.sub(repl, line))


_QUOTE_RE = re.compile(f"( ?)[{_QUOTES}]+( ?)")
_LEAD_LETTER_RE = re.compile(r"^[a-wyz]\s+(?=\d)")
_VAT_TAIL_RE = re.compile(r"(?<![\d,])(-?\d{1,4},\d{2}-?)\s*([A-D])\s*([*\s]*[x%|][x%*|\s]*)$")
# One junk character per repetition: nesting "+" here backtracks exponentially on rulers.
_LEAD_NOISE_RE = re.compile(
    r"^\s*(?:(?:[^\w\s]|_|[A-WYZa-wyz](?=\s))\s*)+"
    # Article number, then a name - not a lone "x" multiplier.
    r"(?=\d{5,7}\s+(?![xX](?:\s|\d|$))[^\W\d_])"
)


def _quotes(line: str) -> str:
    return _QUOTE_RE.sub(lambda m: " " if m.group(1) or m.group(2) else "", line)


def _edge_junk(line: str) -> str:
    out = line
    removed = False
    while True:
        parts = out.split()
        if parts and parts[0] in _JUNK:
            out = out.lstrip()[len(parts[0]) :]
        elif parts and parts[-1] in _JUNK:
            out = out.rstrip()[: -len(parts[-1])]
        else:
            break
        removed = True
    stripped = _LEAD_LETTER_RE.sub("", out.lstrip())
    if stripped != out.lstrip():
        out, removed = stripped, True
    return out.strip() if removed else line


def _vat_tail(line: str) -> str:
    def repl(m: re.Match[str]) -> str:
        star = "*" if set(m.group(3)) & set("x%*") else ""
        return f"{m.group(1)} {m.group(2)}{star}"

    return _VAT_TAIL_RE.sub(repl, line)


RULES: tuple[Rule, ...] = (
    Rule("quotes", _quotes),
    Rule("edge_junk", _edge_junk),
    _sub("decimal_join", r"(\d)\s*,\s+(\d{2})(?!\d)", r"\1,\2"),
    _sub("date_join", r"(?<![\d.])(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4}|\d{2})(?!\d)", r"\1.\2.\3"),
    Rule(
        "o_for_zero",
        lambda line: re.sub(
            r"(?<=\d)[Oo](?=\d)",
            "0",
            re.sub(r"(?<![A-Za-z])[Oo](?=\d{0,3},\d{2}(?!\d))", "0", line),
        ),
    ),
    _sub("l_for_one", r"(?<=\d)[lI](?=\d)", "1"),
    # After the digit fixes, so a misread article number is recognised on the first pass.
    _sub("lead_noise", _LEAD_NOISE_RE.pattern, ""),
    _sub(
        "g_for_nine",
        r"(?<=[^\W\d_] )([1-9]\d[05]|1000)9(?=\s+-?\d{1,4},\d{2}(?!\d))",
        r"\1g",
    ),
    _sub("unit_kg", r"EUR\s*/\s*k[a-z]\b", "EUR/kg"),
    _sub("qty_dash", r"(\d)\s*x\s*-\s+(\d)", r"\1 x \2"),
    Rule("vat_tail", _vat_tail),
)

CLEANED_METHODS: frozenset[str] = frozenset({"ocr", "text"})


def should_clean(method: str) -> bool:
    return method in CLEANED_METHODS


def clean_line(line: str) -> tuple[str, tuple[str, ...]]:
    fired: list[str] = []
    for rule in RULES:
        new = rule.apply(line)
        if new != line:
            fired.append(rule.name)
            line = new
    return line, tuple(fired)


def clean_ocr_text_traced(text: str) -> tuple[str, tuple[tuple[str, ...], ...]]:
    lines: list[str] = []
    fired: list[tuple[str, ...]] = []
    for raw in text.split("\n"):
        line, names = clean_line(raw)
        lines.append(line)
        fired.append(names)
    return "\n".join(lines), tuple(fired)


def clean_ocr_text(text: str) -> str:
    return clean_ocr_text_traced(text)[0]
