"""The named metric catalog (PHASE_8_PLAN D8, task 8.5): the only SQL the knowledge server runs.

knowledge/config/metrics.yaml holds one fixed, parameterised SELECT per metric. load_catalog checks
every entry when the file is read: one SELECT, no statement separators or comments, no bare percent
signs, placeholders that match the declared parameters, and table references only to kl.v_* views.
build() checks the parameter names and values, then returns the catalog text with its bound values.
Nothing here builds SQL from input.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Final

import yaml

from ct_knowledge.auth import CONFIG_DIR

CATALOG_PATH: Final = CONFIG_DIR / "metrics.yaml"
ALLOWED_VIEW_PREFIX: Final = "kl.v_"
NAME_RE: Final = re.compile(r"^[a-z][a-z0-9_]{0,60}$")
SUPPLIER_CODE_RE: Final = re.compile(
    r"^(vendorID_\d{1,9}|sup\.[a-z0-9]{1,40}\.[A-Za-z0-9._@-]{1,160})$"
)
TYPES: Final[dict[str, re.Pattern[str]]] = {
    "supplier_code": SUPPLIER_CODE_RE,
    "invoice_population": re.compile(r"(?:all|held|unheld|open|paid|draft|submitted|cancelled)"),
}
PLACEHOLDER: Final = re.compile(r"%\((\w+)\)s")
FORBIDDEN: Final = re.compile(
    r"(;|--|/\*|\*/|\b(insert|update|delete|drop|alter|create|grant|revoke|truncate|copy|call|"
    r"execute|set|reset|vacuum|analyze|do|union|into)\b)",
    re.IGNORECASE,
)
TABLE_REFERENCE: Final = re.compile(r"\b(?:from|join)\s+([A-Za-z_][\w.]*)", re.IGNORECASE)


class MetricError(ValueError):
    """A metric is unknown, a parameter is not allowed, or the catalog file breaks a rule."""


@dataclass(frozen=True)
class ParamSpec:
    name: str
    type: str
    required: bool


@dataclass(frozen=True)
class Metric:
    name: str
    description: str
    sql: str
    params: dict[str, ParamSpec] = field(default_factory=dict)


def _check_sql(name: str, sql: str, params: Mapping[str, ParamSpec]) -> None:
    if not sql.lstrip().upper().startswith("SELECT"):
        raise MetricError(f"{name}: sql must be a single SELECT")
    if FORBIDDEN.search(sql):
        raise MetricError(f"{name}: sql contains a forbidden keyword, separator or comment")
    if "%" in PLACEHOLDER.sub("", sql):
        raise MetricError(f"{name}: a bare percent sign is not allowed; use named placeholders")
    used = set(PLACEHOLDER.findall(sql))
    for placeholder in sorted(used - set(params)):
        raise MetricError(f"{name}: placeholder %({placeholder})s is not a declared parameter")
    for declared in sorted(set(params) - used):
        raise MetricError(f"{name}: parameter {declared} is declared but not used in the sql")
    for table in TABLE_REFERENCE.findall(sql):
        if not table.startswith(ALLOWED_VIEW_PREFIX):
            raise MetricError(f"{name}: {table} is not a kl view; metrics read kl.v_* only")


def load_catalog(path: Path = CATALOG_PATH) -> dict[str, Metric]:
    """Read and check the catalog file. Any broken rule raises MetricError naming the metric."""
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    entries = document.get("metrics") if isinstance(document, dict) else None
    if not isinstance(entries, dict):
        raise MetricError("the catalog has no metrics mapping")
    catalog: dict[str, Metric] = {}
    for name, entry in entries.items():
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise MetricError(f"metric name is not usable: {name!r}")
        if not isinstance(entry, dict):
            raise MetricError(f"{name}: the entry must be a mapping")
        description = str(entry.get("description", "")).strip()
        if not description:
            raise MetricError(f"{name}: a description is required")
        params: dict[str, ParamSpec] = {}
        for param_name, spec in (entry.get("params") or {}).items():
            if not NAME_RE.match(str(param_name)):
                raise MetricError(f"{name}: parameter name is not usable: {param_name!r}")
            kind = spec.get("type") if isinstance(spec, dict) else None
            if kind not in TYPES:
                raise MetricError(f"{name}.{param_name}: unknown type {kind!r}")
            params[str(param_name)] = ParamSpec(
                name=str(param_name),
                type=str(kind),
                required=bool(spec.get("required", False)),
            )
        sql = " ".join(str(entry.get("sql", "")).split())
        _check_sql(name, sql, params)
        catalog[name] = Metric(name=name, description=description, sql=sql, params=params)
    return catalog


@cache
def _default_catalog() -> dict[str, Metric]:
    return load_catalog(CATALOG_PATH)


def build(
    name: str,
    params: Mapping[str, Any] | None = None,
    catalog: Mapping[str, Metric] | None = None,
) -> tuple[str, dict[str, Any]]:
    """The catalog SQL for a metric and its bound values. Refuses unknown names and bad values."""
    known = catalog if catalog is not None else _default_catalog()
    metric = known.get(name)
    if metric is None:
        raise MetricError(f"unknown metric: {name}")
    given = dict(params or {})
    unexpected = sorted(set(given) - set(metric.params))
    if unexpected:
        raise MetricError(f"unknown parameter for {name}: {', '.join(unexpected)}")
    values: dict[str, Any] = {}
    for spec in metric.params.values():
        value = given.get(spec.name)
        if value is None:
            if spec.required:
                raise MetricError(f"{name}: parameter {spec.name} is required")
            values[spec.name] = None
            continue
        if not isinstance(value, str) or not TYPES[spec.type].fullmatch(value):
            raise MetricError(f"{name}: {spec.name} is not a valid {spec.type}")
        values[spec.name] = value
    return metric.sql, values
