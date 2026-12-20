"""Provenance labels and contact details in output text (PHASE_7_PLAN D5, D8).

A sentence that states a synthetic or assigned-for-teaching value must carry its label in that
sentence, so a reader never takes teaching data for an observed fact. The draft email and every
other text field may carry no URL, bank account, phone number, or email address that the database
did not supply as a verified fact.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from typing import Final

from ct_assistant.validate.numbers import extract, parse_decimal
from ct_assistant.validate.types import Violation

LABEL_FOR: Final[dict[str, str]] = {
    "synthetic": "(synthetic)",
    "assigned_for_teaching": "(teaching data)",
}
_URL_RE: Final = re.compile(r"https?://\S+|\bwww\.\S+")
_IBAN_RE: Final = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){10,30}\b")
_PHONE_RE: Final = re.compile(r"(?<!\w)\+\d[\d ()\-]{7,}\d")
_EMAIL_RE: Final = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def sentences(text: str) -> list[str]:
    return [part for part in re.split(r"(?<=[.!?])\s+|\n+", text) if part.strip()]


def _mentions(sentence: str, value: str) -> bool:
    number = parse_decimal(value)
    if number is not None:
        return any(
            parse_decimal(token.text.replace(",", "")) == number
            for token in extract(sentence)
            if token.kind in {"number", "document"}
        )
    stripped = value.strip()
    return len(stripped) >= 3 and stripped.lower() in sentence.lower()


def label_violations(
    where: str,
    text: str,
    labelled: Sequence[tuple[str, str]],
) -> list[Violation]:
    """`labelled` holds (value, provenance) of verified cited facts that need a label."""
    violations: list[Violation] = []
    for sentence in sentences(text):
        for value, provenance in labelled:
            label = LABEL_FOR.get(provenance)
            if label is None:
                continue
            if _mentions(sentence, value) and label not in sentence:
                violations.append(Violation("MISSING_PROVENANCE_LABEL", value, where))
    return violations


def contact_violations(
    where: str,
    text: str,
    verified_values: Collection[str],
) -> list[Violation]:
    """No URL, bank account or phone number is written; an email only if a fact supplied it."""
    violations: list[Violation] = []
    for match in _URL_RE.finditer(text):
        violations.append(Violation("CONTACT_URL", match.group(), where))
    for match in _IBAN_RE.finditer(text):
        violations.append(Violation("CONTACT_IBAN", match.group(), where))
    for match in _PHONE_RE.finditer(text):
        violations.append(Violation("CONTACT_PHONE", match.group(), where))
    for match in _EMAIL_RE.finditer(text):
        if match.group() not in verified_values:
            violations.append(Violation("CONTACT_EMAIL", match.group(), where))
    return violations
