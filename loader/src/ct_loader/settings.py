"""The rule settings of the pack (Phase 3, task 3.9; packs/p2p/settings.json, spec §2.2).

The file is teaching data, committed. The one environment override is CT_MATCH_TOLERANCE_EUR
(owner decision O1: three-way match tolerance, absolute euros). A value that does not match
NNN.NN is refused, and the refusal does not echo the value.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final

REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]
SETTINGS_PATH: Final[Path] = REPO_ROOT / "packs" / "p2p" / "settings.json"
TOLERANCE_ENV: Final[str] = "CT_MATCH_TOLERANCE_EUR"
_MONEY: Final[re.Pattern[str]] = re.compile(r"\d+\.\d{2}")


@dataclass(frozen=True)
class RuleSettings:
    company: str
    cutover: datetime
    tolerance_eur: Decimal
    dup_amount_rel: Decimal
    dup_window_days: int
    dup_trigram_min: Decimal
    split_window_days: int


def load(
    path: Path = SETTINGS_PATH,
    env: Mapping[str, str] | None = None,
) -> RuleSettings:
    """Read the settings file, then apply the environment override (os.environ when env is None)."""
    values = os.environ if env is None else env
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{path.name} must hold a JSON object")
    if doc.get("version") != 1:
        raise ValueError(f"{path.name}: version must be 1")
    match = _section(doc, "three_way_match")
    if match.get("mode") != "absolute":
        raise ValueError("three_way_match.mode must be 'absolute'")
    duplicate = _section(doc, "duplicate_invoice")
    tolerance = _money(_text(match, "tolerance_eur"), "three_way_match.tolerance_eur")
    override = values.get(TOLERANCE_ENV)
    if override is not None:
        tolerance = _money(override, TOLERANCE_ENV)
    return RuleSettings(
        company=_text(doc, "company"),
        cutover=_utc(_text(doc, "cutover"), "cutover"),
        tolerance_eur=tolerance,
        dup_amount_rel=_decimal(_text(duplicate, "amount_rel"), "duplicate_invoice.amount_rel"),
        dup_window_days=_int(duplicate, "window_days", "duplicate_invoice.window_days"),
        dup_trigram_min=_decimal(_text(duplicate, "trigram_min"), "duplicate_invoice.trigram_min"),
        split_window_days=_int(doc, "split_po_window_days", "split_po_window_days"),
    )


def _section(doc: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = doc.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"settings section {key!r} is missing or not an object")
    return value


def _text(doc: Mapping[str, object], key: str) -> str:
    value = doc.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"settings value {key!r} must be a non-empty string")
    return value


def _int(doc: Mapping[str, object], key: str, name: str) -> int:
    value = doc.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"settings value {name!r} must be a non-negative whole number")
    return value


def _money(text: str, name: str) -> Decimal:
    if not _MONEY.fullmatch(text):
        raise ValueError(f"{name} must look like 1.00 (digits, a point, two decimals)")
    return Decimal(text)


def _decimal(text: str, name: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"settings value {name!r} is not a decimal number") from exc


def _utc(text: str, name: str) -> datetime:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"settings value {name!r} is not an ISO-8601 time") from exc
    if moment.tzinfo is None:
        raise ValueError(f"settings value {name!r} must carry a UTC offset")
    return moment.astimezone(UTC)
