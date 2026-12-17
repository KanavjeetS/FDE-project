"""Logic configuration (Phase 4, task 4.3; PHASE_4_PLAN §5.2, L15, L17, L26, L27).

logic/config/logic.json holds the priority weights, the risk scorecard and the lead-time settings.
logic/config/activities.json maps each activity role of §3.1 to its BPI and simulated names. A key
that is unknown or missing is refused, so a typo cannot fall back silently to a default.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final

from ct_logic.paths import CONFIG_DIR
from ct_logic.types import RULE_IDS

RISK_FACTORS: Final[tuple[str, ...]] = (
    "lead_ratio",
    "late_share",
    "mismatch",
    "duplicate",
    "debit_memo",
    "price_change",
    "cancellation",
    "payment_block",
    "after_the_fact",
    "lei_status",
    "parent_foreign",
    "repex",
    "chain",
)
ROLES: Final[tuple[str, ...]] = (
    "po_create",
    "approval",
    "price_change",
    "vendor_invoice",
    "invoice",
    "clear",
    "pr_create",
    "debit_memo",
    "cancel",
    "payment_block",
)
SEVERITIES: Final[tuple[str, ...]] = ("HIGH", "MEDIUM", "LOW")
_TOP_KEYS: Final = frozenset(
    {
        "version",
        "resolve_entities",
        "severity_weight",
        "rule_weight",
        "decay_half_life_days",
        "analysts",
        "inbox_target_per_analyst",
        "risk",
        "leadtime",
    }
)
_RISK_KEYS: Final = frozenset(
    {"version", "prior_strength", "lead_prior_strength", "weights", "bands"}
)
_BAND_KEYS: Final = frozenset({"RED", "AMBER"})
_LEAD_KEYS: Final = frozenset(
    {"version", "seed", "horizon_days", "train_from", "train_to", "test_from"}
)
_ACTIVITY_SOURCES: Final = frozenset({"bpi", "sim"})


class ConfigError(ValueError):
    """A configuration file that does not follow its schema. The message names the key."""


@dataclass(frozen=True)
class RiskConfig:
    version: str
    prior_strength: int
    lead_prior_strength: int
    weights: Mapping[str, int]
    bands: Mapping[str, int]


@dataclass(frozen=True)
class LeadtimeConfig:
    version: str
    seed: int
    horizon_days: int
    train_from: date
    train_to: date
    test_from: date


@dataclass(frozen=True)
class LogicConfig:
    version: int
    resolve_entities: bool
    severity_weight: Mapping[str, Decimal]
    rule_weight: Mapping[str, Decimal]
    decay_half_life_days: int
    analysts: int
    inbox_target_per_analyst: int
    risk: RiskConfig
    leadtime: LeadtimeConfig
    sha256: str  # of the file bytes


def load(
    path: Path = CONFIG_DIR / "logic.json",
    activities: Path = CONFIG_DIR / "activities.json",
) -> tuple[LogicConfig, Mapping[str, tuple[str, ...]]]:
    """The logic configuration and the activity names per role (BPI and simulated, sorted)."""
    raw = path.read_bytes()
    cfg = _logic(_parse(raw, path.name), hashlib.sha256(raw).hexdigest())
    return cfg, _activities(_parse(activities.read_bytes(), activities.name))


def _parse(raw: bytes, name: str) -> object:
    try:
        doc: object = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{name} is not valid JSON") from exc
    return doc


def _object(doc: object, where: str, keys: frozenset[str]) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ConfigError(f"{where} must be an object")
    for key in doc:
        if key not in keys:
            raise ConfigError(f"{where}: unknown key {key!r}")
    for key in sorted(keys):
        if key not in doc:
            raise ConfigError(f"{where}: missing key {key!r}")
    return doc


def _whole(value: object, where: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"{where} must be a whole number of at least {minimum}")
    return value


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where} must be a non-empty string")
    return value


def _flag(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where} must be true or false")
    return value


def _decimal(value: object, where: str) -> Decimal:
    """Decimals travel as strings ("3", "0.1"), never as JSON numbers."""
    if not isinstance(value, str):
        raise ConfigError(f"{where} must be a string holding a decimal number")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ConfigError(f"{where} must be a decimal number") from exc
    if not number.is_finite():
        raise ConfigError(f"{where} must be a finite decimal number")
    return number


def _date(value: object, where: str) -> date:
    try:
        return date.fromisoformat(_text(value, where))
    except ValueError as exc:
        raise ConfigError(f"{where} must be a date such as 2018-01-01") from exc


def _logic(doc: object, digest: str) -> LogicConfig:
    top = _object(doc, "logic.json", _TOP_KEYS)
    version = _whole(top["version"], "logic.json.version", 1)
    if version != 1:
        raise ConfigError("logic.json.version must be 1")
    severity = _object(top["severity_weight"], "severity_weight", frozenset(SEVERITIES))
    rules = _object_subset(top["rule_weight"], "rule_weight", RULE_IDS)
    return LogicConfig(
        version=version,
        resolve_entities=_flag(top["resolve_entities"], "resolve_entities"),
        severity_weight={
            band: _decimal(severity[band], f"severity_weight.{band}") for band in SEVERITIES
        },
        rule_weight={rule: _decimal(value, f"rule_weight.{rule}") for rule, value in rules.items()},
        decay_half_life_days=_whole(top["decay_half_life_days"], "decay_half_life_days", 1),
        analysts=_whole(top["analysts"], "analysts", 1),
        inbox_target_per_analyst=_whole(
            top["inbox_target_per_analyst"], "inbox_target_per_analyst", 1
        ),
        risk=_risk(top["risk"]),
        leadtime=_leadtime(top["leadtime"]),
        sha256=digest,
    )


def _object_subset(doc: object, where: str, allowed: tuple[str, ...]) -> dict[str, Any]:
    """An object whose keys are some of `allowed` (rule weights: missing rules weigh 1)."""
    if not isinstance(doc, dict):
        raise ConfigError(f"{where} must be an object")
    for key in doc:
        if key not in allowed:
            raise ConfigError(f"{where}: unknown key {key!r}")
    return doc


def _risk(doc: object) -> RiskConfig:
    risk = _object(doc, "risk", _RISK_KEYS)
    weights = _object(risk["weights"], "risk.weights", frozenset(RISK_FACTORS))
    weight_values = {
        factor: _whole(weights[factor], f"risk.weights.{factor}", 0) for factor in RISK_FACTORS
    }
    if sum(weight_values.values()) != 100:
        raise ConfigError("risk.weights must sum to exactly 100")
    bands = _object(risk["bands"], "risk.bands", _BAND_KEYS)
    band_values = {name: _whole(bands[name], f"risk.bands.{name}", 1) for name in ("RED", "AMBER")}
    if band_values["RED"] <= band_values["AMBER"]:
        raise ConfigError("risk.bands: RED must be above AMBER")
    return RiskConfig(
        version=_text(risk["version"], "risk.version"),
        prior_strength=_whole(risk["prior_strength"], "risk.prior_strength", 1),
        lead_prior_strength=_whole(risk["lead_prior_strength"], "risk.lead_prior_strength", 1),
        weights=weight_values,
        bands=band_values,
    )


def _leadtime(doc: object) -> LeadtimeConfig:
    lead = _object(doc, "leadtime", _LEAD_KEYS)
    return LeadtimeConfig(
        version=_text(lead["version"], "leadtime.version"),
        seed=_whole(lead["seed"], "leadtime.seed", 0),
        horizon_days=_whole(lead["horizon_days"], "leadtime.horizon_days", 1),
        train_from=_date(lead["train_from"], "leadtime.train_from"),
        train_to=_date(lead["train_to"], "leadtime.train_to"),
        test_from=_date(lead["test_from"], "leadtime.test_from"),
    )


def _activities(doc: object) -> dict[str, tuple[str, ...]]:
    table = _object(doc, "activities.json", frozenset(ROLES))
    result: dict[str, tuple[str, ...]] = {}
    for role in sorted(ROLES):
        entry = _object(table[role], f"activities.json.{role}", _ACTIVITY_SOURCES)
        names: set[str] = set()
        for source in sorted(_ACTIVITY_SOURCES):
            values = entry[source]
            if not isinstance(values, list) or not all(
                isinstance(name, str) and name for name in values
            ):
                raise ConfigError(
                    f"activities.json.{role}.{source} must be a list of non-empty names"
                )
            names.update(values)
        result[role] = tuple(sorted(names))
    return result
