"""`aldi` receipt profile."""

import re
from dataclasses import replace

from price_tracker.domain.models import LineType, ParsedReceipt, Unit
from price_tracker.parsing.base import register
from price_tracker.parsing.engine import ProfileOptions, parse_receipt

_ARTICLE_RE = re.compile(r"^(\d{5,8})\s+(?=\S)")  # deposit lines carry 8 digits
_OPTIONS = ProfileOptions(weight_detail="after", qty_detail="before", article_re=_ARTICLE_RE)
_COUNT_RE = re.compile(r"^\s*(\d+)\s+Artikel\b", re.MULTILINE | re.IGNORECASE)


@register
class AldiParser:
    profile = "aldi"

    def parse(self, text: str, chain_code: str | None) -> ParsedReceipt:
        receipt = parse_receipt(text, chain_code, self.profile, _OPTIONS)
        lines = []
        for ln in receipt.lines:
            m = _ARTICLE_RE.match(ln.name)
            lines.append(
                replace(ln, article_no=m[1], name=ln.name[m.end() :]) if m is not None else ln
            )
        warnings = receipt.warnings
        count = _COUNT_RE.search(text)
        if count is not None:
            expected = sum(
                ln.quantity_milli // 1000 if ln.quantity_unit is Unit.PC else 1
                for ln in lines
                if ln.line_type is LineType.ITEM
            )
            if int(count[1]) != expected:
                warnings = (*warnings, f"article count {count[1]} differs from {expected} items")
        return replace(receipt, lines=tuple(lines), warnings=warnings)
