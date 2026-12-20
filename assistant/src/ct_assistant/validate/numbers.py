"""Scan output text for numbers, percentages, dates and keys, and trace each one (PHASE_7_PLAN D8).

A number traces to a verified cited fact. A percentage traces to a fact, or to two cited facts
whose ratio is within 0.05 points. A date traces when a cited fact's text contains it. A key traces
when it is the subject, the supplier of record, or a cited fact's object. Ambiguous forms (1.2k,
1.234,50, 12/03/2018, 1,25) are refused, so a reader cannot take them two ways.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Final

from ct_assistant.validate.types import Traced, Violation

PERCENT_TOLERANCE: Final = Decimal("0.05")
_CENT: Final = Decimal("0.01")
_KEY_RE: Final = re.compile(
    r"\b(?:inv|poi|po|sup|gr|pay|emp|eml|evt|exc|le|org|mat|pr|rule|policy)\."
    r"[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*"
)
_DMY_RE: Final = re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b")
_ISO_RE: Final = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?\b"
)
_TIME_RE: Final = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_EURO_RE: Final = re.compile(r"(?<![\w.])\d{1,3}(?:\.\d{3})+,\d+(?!\w)")
_DECIMAL_COMMA_RE: Final = re.compile(r"(?<![\w.,])\d+,\d{1,2}(?![\w,])")
_SUFFIX_RE: Final = re.compile(r"(?<![\w.])\d+(?:\.\d+)?\s?[kKmM](?!\w)")
_PERCENT_RE: Final = re.compile(r"(?<![\w.])[-+]?\d+(?:\.\d+)?\s?%")
# Every digit run, whatever letters or underscores touch it ("12000EUR", "EUR12000", "v12000").
# \d matches every Unicode decimal digit (fullwidth, Arabic-Indic), so those runs are seen too.
# A run that is not a plain ASCII number ("12_000", "1.2.3", a fullwidth run) is refused by
# extract, because parse_decimal reads ASCII digits only; it is never skipped.
_DIGITS_RE: Final = re.compile(r"[-+]?\d+(?:[.,_]\d+)*")
# Rule ids of the logic and the data-quality checks: names, not amounts, so they are not scanned.
_RULE_ID_RE: Final = re.compile(r"(?<![\w.])(?:R[1-8]|DQ1)(?!\w)")
_PLAIN_NUMBER_RE: Final = re.compile(r"[-+]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?")

# Each pass blanks what it matched, so later passes never see the same characters again.
_PASSES: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (_KEY_RE, "key"),
    (_DMY_RE, "ambiguous_date"),
    (_ISO_RE, "date"),
    (_TIME_RE, "date"),
    (_EURO_RE, "ambiguous_number"),
    (_DECIMAL_COMMA_RE, "ambiguous_number"),
    (_SUFFIX_RE, "ambiguous_number"),
    (_PERCENT_RE, "percent"),
)


@dataclass(frozen=True)
class Token:
    kind: str
    text: str


def _blank(match: re.Match[str]) -> str:
    return " " * len(match.group())


def extract(text: str) -> list[Token]:
    """Every number, percentage, date and key in `text`, in pass order. A digit run that is not a
    plain number is an ambiguous_number, never dropped."""
    tokens: list[Token] = []
    work = text
    for pattern, kind in _PASSES:
        tokens.extend(Token(kind, match.group()) for match in pattern.finditer(work))
        work = pattern.sub(_blank, work)
    work = _RULE_ID_RE.sub(_blank, work)
    for match in _DIGITS_RE.finditer(work):
        raw = match.group()
        if parse_decimal(raw) is None:
            tokens.append(Token("ambiguous_number", raw))
            continue
        bare = raw.lstrip("+-")
        is_document = "." not in raw and "," not in raw and len(bare) >= 7
        tokens.append(Token("document" if is_document else "number", raw))
    return tokens


def parse_decimal(text: str) -> Decimal | None:
    """A number as a cent-precision Decimal, or None when the text is not a plain number: only
    digits, one thousands grouping by comma, one decimal point, and an optional trailing percent."""
    stripped = text.strip().rstrip("%").strip()
    if _PLAIN_NUMBER_RE.fullmatch(stripped) is None:
        return None
    cleaned = stripped.replace(",", "")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not value.is_finite():
        return None
    try:
        return value.quantize(_CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None


def percent_traced(value: Decimal, traced: Traced) -> bool:
    """A percentage traces to one cited number, or to a cited ratio within tolerance."""
    if value in traced.cited_numbers:
        return True
    return any(
        denominator != 0 and abs(numerator / denominator * 100 - value) <= PERCENT_TOLERANCE
        for numerator in traced.cited_numbers
        for denominator in traced.cited_numbers
    )


def _check_token(where: str, token: Token, traced: Traced) -> list[Violation]:
    if token.kind == "key":
        if token.text in traced.allowed_keys:
            return []
        return [Violation("UNTRACED_KEY", token.text, where)]
    if token.kind == "date":
        if any(token.text in text for text in traced.cited_texts):
            return []
        return [Violation("UNTRACED_DATE", token.text, where)]
    if token.kind == "ambiguous_date":
        return [Violation("AMBIGUOUS_DATE", token.text, where)]
    if token.kind == "ambiguous_number":
        return [Violation("AMBIGUOUS_NUMBER", token.text, where)]
    value = parse_decimal(token.text)
    if value is None:
        return [Violation("AMBIGUOUS_NUMBER", token.text, where)]
    if token.kind == "percent":
        if percent_traced(value, traced):
            return []
        return [Violation("UNTRACED_PERCENT", token.text, where)]
    if value in traced.cited_numbers:
        return []
    if value in traced.other_numbers:
        return [Violation("UNCITED_NUMBER", token.text, where)]
    code = "UNTRACED_DOCUMENT_NUMBER" if token.kind == "document" else "UNTRACED_NUMBER"
    return [Violation(code, token.text, where)]


def check_text(where: str, text: str, traced: Traced) -> list[Violation]:
    """The violations of one free-text field against the traced values."""
    violations: list[Violation] = []
    for token in extract(text):
        violations.extend(_check_token(where, token, traced))
    return violations
