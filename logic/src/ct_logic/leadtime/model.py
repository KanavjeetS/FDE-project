"""The lead-time model (Phase 4, task 4.15; PHASE_4_PLAN sections 3.13, 7.1 and L27).

train() fits two LightGBM quantile regressors (P50 and P90) on the train window, compares them on
the test window with the supplier and spend-area baselines, and reports whether the model ships (it
ships only when both pinball losses beat the baselines). predictions() scores the open items at the
clock; write_predictions() replaces feat.lead_time_pred and only runs when the model shipped.

Every feature of a row is known at its c_at (dataset.py builds the supplier history that way), so
the model cannot read the future. Single-threaded and deterministic: two trainings give byte-equal
model text, and write_outputs() writes the models, the report and SHA256SUMS under data/work/models.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any, Final

import lightgbm as lgb
import numpy as np
import psycopg

from ct_logic.canon import canonical
from ct_logic.config import LeadtimeConfig
from ct_logic.leadtime.dataset import Item, Prior, prior_history, value_band

Conn = psycopg.Connection[Any]

FEATURES: Final[tuple[str, ...]] = (
    "spend_area",
    "flow_type",
    "doc_type",
    "value_band",
    "month",
    "sup_n_prior",
    "sup_median_prior",
)
CATEGORICAL: Final[tuple[str, ...]] = ("spend_area", "flow_type", "doc_type")
_BASE_ALPHA: Final = 0.5
_TAIL_ALPHA: Final = 0.9
_TOP_SHARE: Final = Decimal("0.10")
_CENT: Final = Decimal("0.01")
_TREES: Final = 300
_RATE: Final = 0.05
_LEAVES: Final = 31
_MIN_CHILD: Final = 50
_PRECISION_PLACES: Final = 4
_MODEL_FILES: Final[tuple[str, ...]] = ("p50.txt", "p90.txt", "report.json")
_INSERT: Final = (
    "INSERT INTO feat.lead_time_pred (item_id, model_version, as_of, run_id, p50_days, p90_days, "
    "promised_date, predicted_late) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)
_DELETE: Final = "DELETE FROM feat.lead_time_pred"


@dataclass(frozen=True)
class Split:
    """The train window, the embargo (ceil of the train P90) and the first test day (3.13)."""

    train_from: date
    train_to: date
    test_from: date
    embargo_days: int
    test_cutoff: datetime


@dataclass(frozen=True)
class Report:
    """Everything the model decision rests on. Carries no clock: it is hashed and compared."""

    version: str
    seed: int
    shipped: bool
    split: Split
    train_rows: int
    test_rows: int
    features: tuple[str, ...]
    metrics: Mapping[str, str]

    def to_json(self) -> str:
        return canonical(
            {
                "version": self.version,
                "seed": self.seed,
                "shipped": self.shipped,
                "split": {
                    "train_from": self.split.train_from,
                    "train_to": self.split.train_to,
                    "test_from": self.split.test_from,
                    "embargo_days": self.split.embargo_days,
                    "test_cutoff": self.split.test_cutoff,
                },
                "train_rows": self.train_rows,
                "test_rows": self.test_rows,
                "features": list(self.features),
                "metrics": dict(self.metrics),
            }
        )


@dataclass(frozen=True)
class Encoder:
    """Categories as sorted codes learnt on the train rows; an unseen or missing value is -1."""

    codes: Mapping[str, Mapping[str, int]]

    @classmethod
    def fit(cls, rows: Sequence[Mapping[str, object]]) -> Encoder:
        codes: dict[str, dict[str, int]] = {}
        for column in CATEGORICAL:
            values = sorted({str(row[column]) for row in rows if row[column] is not None})
            codes[column] = {value: index for index, value in enumerate(values)}
        return cls(codes=codes)

    def matrix(self, rows: Sequence[Mapping[str, object]]) -> np.ndarray:
        out = np.empty((len(rows), len(FEATURES)), dtype=np.float64)
        for row_index, row in enumerate(rows):
            for column_index, name in enumerate(FEATURES):
                out[row_index, column_index] = self._value(name, row[name])
        return out

    def _value(self, name: str, value: object) -> float:
        if name in CATEGORICAL:
            if value is None:
                return -1.0
            return float(self.codes[name].get(str(value), -1))
        if value is None:
            return math.nan
        return float(value)  # type: ignore[arg-type]  # int, float or Decimal


@dataclass(frozen=True)
class Baselines:
    """Train medians and 90th percentiles per spend area and per supplier, and globally."""

    area_median: Mapping[str | None, float]
    area_p90: Mapping[str | None, float]
    supplier_p90: Mapping[str, float]
    global_median: float
    global_p90: float

    @classmethod
    def fit(cls, rows: Sequence[Mapping[str, object]]) -> Baselines:
        by_area: dict[str | None, list[float]] = {}
        by_supplier: dict[str, list[float]] = {}
        leads: list[float] = []
        for row in rows:
            lead = float(row["lead_days"])  # type: ignore[arg-type]
            leads.append(lead)
            area = None if row["spend_area"] is None else str(row["spend_area"])
            by_area.setdefault(area, []).append(lead)
            by_supplier.setdefault(str(row["supplier_id"]), []).append(lead)
        return cls(
            area_median={
                key: median_of(values) for key, values in sorted(by_area.items(), key=_key)
            },
            area_p90={
                key: percentile(values, 0.9) for key, values in sorted(by_area.items(), key=_key)
            },
            supplier_p90={
                key: percentile(values, 0.9) for key, values in sorted(by_supplier.items())
            },
            global_median=median_of(leads),
            global_p90=percentile(leads, 0.9),
        )

    def p50(self, row: Mapping[str, object]) -> float:
        if row["sup_median_prior"] is not None:
            return float(row["sup_median_prior"])  # type: ignore[arg-type]
        area = None if row["spend_area"] is None else str(row["spend_area"])
        return self.area_median.get(area, self.global_median)

    def p90(self, row: Mapping[str, object]) -> float:
        supplier = str(row["supplier_id"])
        if supplier in self.supplier_p90:
            return self.supplier_p90[supplier]
        area = None if row["spend_area"] is None else str(row["spend_area"])
        return self.area_p90.get(area, self.global_p90)


@dataclass(frozen=True)
class Trained:
    """The fitted models (as LightGBM text), their report and the encoders they need."""

    report: Report
    p50_model: str
    p90_model: str
    encoder: Encoder
    baselines: Baselines
    booster50: lgb.Booster
    booster90: lgb.Booster


@dataclass(frozen=True)
class Prediction:
    item_id: str
    p50_days: Decimal
    p90_days: Decimal
    promised_date: date | None
    predicted_late: bool | None


def _key(entry: tuple[str | None, list[float]]) -> str:
    return "" if entry[0] is None else entry[0]


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=UTC)


def percentile(values: Sequence[float], q: float) -> float:
    """Linear interpolation between order statistics (the numpy default), without numpy."""
    if not values:
        raise ValueError("a percentile needs at least one value")
    ordered = sorted(values)
    position = q * (len(ordered) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def median_of(values: Sequence[float]) -> float:
    return percentile(values, 0.5)


def ceil_days(value: float) -> int:
    return math.ceil(value)


def pinball(actual: Sequence[float], predicted: Sequence[float], alpha: float) -> float:
    """Mean pinball (quantile) loss at level alpha."""
    if not actual:
        raise ValueError("pinball loss needs at least one row")
    total = 0.0
    for truth, guess in zip(actual, predicted, strict=True):
        error = truth - guess
        total += max(alpha * error, (alpha - 1.0) * error)
    return total / len(actual)


def split_for(p90_lead: float, cfg: LeadtimeConfig) -> Split:
    """The test window: from max(test_from, train_to + ceil(train P90)) on (embargo, 3.13)."""
    embargo = ceil_days(p90_lead)
    cutoff = max(_midnight(cfg.test_from), _midnight(cfg.train_to) + timedelta(days=embargo))
    return Split(
        train_from=cfg.train_from,
        train_to=cfg.train_to,
        test_from=cfg.test_from,
        embargo_days=embargo,
        test_cutoff=cutoff,
    )


def _fit(features: np.ndarray, lead: np.ndarray, alpha: float, cfg: LeadtimeConfig) -> lgb.Booster:
    """One quantile booster with the parameters of 3.13. The native API is used because the
    scikit-learn wrapper needs scikit-learn, which the lock does not carry; the values are the same
    (min_child_samples = min_data_in_leaf, random_state = seed, n_jobs = num_threads)."""
    params: dict[str, Any] = {
        "objective": "quantile",
        "alpha": alpha,
        "learning_rate": _RATE,
        "num_leaves": _LEAVES,
        "min_data_in_leaf": _MIN_CHILD,
        "deterministic": True,
        "force_row_wise": True,
        "num_threads": 1,
        "seed": cfg.seed,
        "verbosity": -1,
    }
    return lgb.train(params, lgb.Dataset(features, label=lead), num_boost_round=_TREES)


def _precision_top(rows: Sequence[Mapping[str, object]], predicted_p90: Sequence[float]) -> float:
    """Share of the 10% highest P90 (ties by item id) that are late; late = GR date > promised."""
    labelled = [index for index, row in enumerate(rows) if row["promised_date"] is not None]
    if not labelled:
        return 0.0
    ranked = sorted(
        labelled, key=lambda index: (-predicted_p90[index], str(rows[index]["item_id"]))
    )
    top = math.ceil(len(labelled) * float(_TOP_SHARE))
    late = 0
    for index in ranked[:top]:
        promised = rows[index]["promised_date"]
        received = rows[index]["gr_first_at"]
        if not isinstance(received, datetime) or not isinstance(promised, date):
            raise TypeError("a labelled row needs a receipt time and a promised date")
        if received.astimezone(UTC).date() > promised:
            late += 1
    return late / top


def _fmt(value: float) -> str:
    return f"{value:.4f}"


def train(rows: Sequence[Mapping[str, object]], cfg: LeadtimeConfig) -> Trained:
    """Fit P50 and P90 on the train window, score the test window, decide whether to ship."""
    train_from = _midnight(cfg.train_from)
    train_to = _midnight(cfg.train_to)
    train_rows = [row for row in rows if train_from <= _at(row) < train_to]
    if not train_rows:
        raise ValueError("no rows in the train window")
    train_leads = [float(row["lead_days"]) for row in train_rows]  # type: ignore[arg-type]
    split = split_for(percentile(train_leads, 0.9), cfg)
    test_rows = [row for row in rows if _at(row) >= split.test_cutoff]
    if not test_rows:
        raise ValueError("no rows after the embargo")

    encoder = Encoder.fit(train_rows)
    baselines = Baselines.fit(train_rows)
    features = encoder.matrix(train_rows)
    lead = np.asarray(train_leads, dtype=np.float64)
    p50_model = _fit(features, lead, _BASE_ALPHA, cfg).model_to_string()
    p90_model = _fit(features, lead, _TAIL_ALPHA, cfg).model_to_string()
    booster50 = lgb.Booster(model_str=p50_model)
    booster90 = lgb.Booster(model_str=p90_model)

    actual = [float(row["lead_days"]) for row in test_rows]  # type: ignore[arg-type]
    test_matrix = encoder.matrix(test_rows)
    pred50 = [float(value) for value in booster50.predict(test_matrix)]
    pred90 = [float(value) for value in booster90.predict(test_matrix)]
    base50 = [baselines.p50(row) for row in test_rows]
    base90 = [baselines.p90(row) for row in test_rows]
    pinball50 = pinball(actual, pred50, _BASE_ALPHA)
    pinball90 = pinball(actual, pred90, _TAIL_ALPHA)
    base_pinball50 = pinball(actual, base50, _BASE_ALPHA)
    base_pinball90 = pinball(actual, base90, _TAIL_ALPHA)
    coverage = sum(1 for truth, guess in zip(actual, pred90, strict=True) if truth <= guess)
    metrics = {
        "pinball50": _fmt(pinball50),
        "pinball90": _fmt(pinball90),
        "base_pinball50": _fmt(base_pinball50),
        "base_pinball90": _fmt(base_pinball90),
        "p90_coverage": _fmt(coverage / len(actual)),
        "top10_precision": _fmt(_precision_top(test_rows, pred90)),
    }
    shipped = pinball50 < base_pinball50 and pinball90 < base_pinball90
    report = Report(
        version=cfg.version,
        seed=cfg.seed,
        shipped=shipped,
        split=split,
        train_rows=len(train_rows),
        test_rows=len(test_rows),
        features=FEATURES,
        metrics=metrics,
    )
    return Trained(
        report=report,
        p50_model=p50_model,
        p90_model=p90_model,
        encoder=encoder,
        baselines=baselines,
        booster50=booster50,
        booster90=booster90,
    )


def _at(row: Mapping[str, object]) -> datetime:
    value = row["c_at"]
    if not isinstance(value, datetime):
        raise TypeError("a dataset row needs its order time as c_at")
    return value


def item_row(item: Item, prior: Prior) -> dict[str, object]:
    """The feature row of an item, the same shape dataset.build gives a completed item."""
    return {
        "spend_area": item.spend_area,
        "flow_type": item.flow_type,
        "doc_type": item.doc_type,
        "value_band": value_band(item.net_value_eur),
        "month": item.c_at.astimezone(UTC).month,
        "sup_n_prior": prior.n,
        "sup_median_prior": prior.median,
    }


def _days(value: float) -> Decimal:
    return max(Decimal(0), Decimal(str(value))).quantize(_CENT, rounding=ROUND_HALF_UP)


def predictions(trained: Trained, items: Sequence[Item], as_of: datetime) -> list[Prediction]:
    """P50 and P90 for the open items at as_of: ordered by c_at, not yet received at as_of.

    `items` is the population of leadtime_dataset.sql (every item the supplier history is built on).
    Nothing is predicted unless the model shipped.
    """
    if not trained.report.shipped:
        return []
    priors = prior_history(items)
    open_items = sorted(
        (
            item
            for item in items
            if item.c_at <= as_of and (item.gr_first_at is None or item.gr_first_at > as_of)
        ),
        key=lambda item: item.item_id,
    )
    if not open_items:
        return []
    rows = [item_row(item, priors[item.item_id]) for item in open_items]
    matrix = trained.encoder.matrix(rows)
    p50 = trained.booster50.predict(matrix)
    p90 = trained.booster90.predict(matrix)
    result: list[Prediction] = []
    for item, low, high in zip(open_items, p50, p90, strict=True):
        p50_days = _days(float(low))
        p90_days = _days(float(high))
        late: bool | None = None
        if item.promised_date is not None:
            expected = item.c_at + timedelta(days=float(p90_days))
            late = expected.astimezone(UTC).date() > item.promised_date
        result.append(
            Prediction(
                item_id=item.item_id,
                p50_days=p50_days,
                p90_days=p90_days,
                promised_date=item.promised_date,
                predicted_late=late,
            )
        )
    return result


def write_predictions(
    conn: Conn,
    predicted: Sequence[Prediction],
    *,
    shipped: bool,
    run_id: str,
    as_of: datetime,
    model_version: str,
) -> int:
    """Replace feat.lead_time_pred with the predictions, only when the model shipped (3.13)."""
    if not shipped:
        return 0
    conn.execute(_DELETE)
    for row in predicted:
        conn.execute(
            _INSERT,
            (
                row.item_id,
                model_version,
                as_of,
                run_id,
                row.p50_days,
                row.p90_days,
                row.promised_date,
                row.predicted_late,
            ),
        )
    return len(predicted)


def write_outputs(trained: Trained, out_root: Path) -> Path:
    """Write data/work/models/leadtime-<version>/ and leadtime-report.json beside it."""
    folder = out_root / f"leadtime-{trained.report.version}"
    folder.mkdir(parents=True, exist_ok=True)
    report_text = trained.report.to_json() + "\n"
    files: dict[str, str] = {
        "p50.txt": trained.p50_model,
        "p90.txt": trained.p90_model,
        "report.json": report_text,
    }
    sums: list[str] = []
    for name in _MODEL_FILES:
        data = files[name].encode("utf-8")
        (folder / name).write_bytes(data)
        sums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    (folder / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    (out_root / "leadtime-report.json").write_text(report_text, encoding="utf-8")
    return folder


__all__ = [
    "CATEGORICAL",
    "FEATURES",
    "Baselines",
    "Encoder",
    "Prediction",
    "Report",
    "Split",
    "Trained",
    "ceil_days",
    "item_row",
    "median_of",
    "percentile",
    "pinball",
    "predictions",
    "split_for",
    "train",
    "write_outputs",
    "write_predictions",
]
