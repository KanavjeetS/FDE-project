"""Logic configuration (Phase 4, task 4.3; PHASE_4_PLAN §5.2, L15, L17, L26, L27)."""

import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ct_logic import config
from ct_logic.config import ConfigError
from ct_logic.paths import CONFIG_DIR

LOGIC_JSON = CONFIG_DIR / "logic.json"
ACTIVITIES_JSON = CONFIG_DIR / "activities.json"
FACTORS = (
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
ROLES = (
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


def _logic_doc() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(LOGIC_JSON.read_text(encoding="utf-8"))
    return doc


def _activities_doc() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(ACTIVITIES_JSON.read_text(encoding="utf-8"))
    return doc


def _write(tmp_path: Path, name: str, doc: object) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _load_with(tmp_path: Path, logic: dict[str, Any]) -> None:
    config.load(_write(tmp_path, "logic.json", logic), ACTIVITIES_JSON)


def test_defaults_are_the_values_of_the_plan() -> None:
    cfg, _ = config.load()
    assert cfg.version == 1
    assert cfg.resolve_entities is True
    assert cfg.severity_weight == {"HIGH": Decimal(3), "MEDIUM": Decimal(2), "LOW": Decimal(1)}
    assert cfg.rule_weight == {"DQ1": Decimal("0.1")}
    assert cfg.decay_half_life_days == 30
    assert cfg.analysts == 5
    assert cfg.inbox_target_per_analyst == 200


def test_risk_defaults() -> None:
    cfg, _ = config.load()
    assert cfg.risk.version == "1"
    assert cfg.risk.prior_strength == 100
    assert cfg.risk.lead_prior_strength == 10
    assert cfg.risk.bands == {"RED": 60, "AMBER": 30}
    assert tuple(cfg.risk.weights) == FACTORS
    assert dict(cfg.risk.weights) == {
        "lead_ratio": 10,
        "late_share": 15,
        "mismatch": 12,
        "duplicate": 12,
        "debit_memo": 6,
        "price_change": 7,
        "cancellation": 6,
        "payment_block": 6,
        "after_the_fact": 6,
        "lei_status": 6,
        "parent_foreign": 5,
        "repex": 5,
        "chain": 4,
    }
    assert sum(cfg.risk.weights.values()) == 100


def test_leadtime_defaults() -> None:
    cfg, _ = config.load()
    assert cfg.leadtime.version == "1"
    assert cfg.leadtime.seed == 20261213
    assert cfg.leadtime.horizon_days == 180
    assert cfg.leadtime.train_from == date(2018, 1, 1)
    assert cfg.leadtime.train_to == date(2018, 7, 1)
    assert cfg.leadtime.test_from == date(2018, 9, 1)


def test_sha256_is_the_sha256_of_the_file_bytes() -> None:
    cfg, _ = config.load()
    assert cfg.sha256 == hashlib.sha256(LOGIC_JSON.read_bytes()).hexdigest()


def test_activities_are_merged_bpi_and_sim_and_sorted() -> None:
    _, activities = config.load()
    assert activities["po_create"] == (
        "Create PO",
        "Create PO (Batch)",
        "Create Purchase Order Item",
    )
    assert activities["invoice"] == ("Receive Invoice", "Record Invoice Receipt")
    assert activities["clear"] == ("Clear Invoice", "Remove Payment Block")
    assert activities["cancel"] == ("Cancel Invoice Receipt", "Delete Purchase Order Item")
    assert activities["approval"] == ("Change Approval for PO",)
    assert tuple(activities) == tuple(sorted(ROLES))


def test_risk_weights_must_sum_to_exactly_100(tmp_path: Path) -> None:
    doc = _logic_doc()
    doc["risk"]["weights"]["chain"] = 5
    with pytest.raises(ConfigError, match="100"):
        _load_with(tmp_path, doc)


def test_an_unknown_top_level_key_is_refused(tmp_path: Path) -> None:
    doc = _logic_doc()
    doc["bogus"] = 1
    with pytest.raises(ConfigError, match="bogus"):
        _load_with(tmp_path, doc)


def test_an_unknown_key_inside_risk_is_refused(tmp_path: Path) -> None:
    doc = _logic_doc()
    doc["risk"]["extra"] = 1
    with pytest.raises(ConfigError, match="extra"):
        _load_with(tmp_path, doc)


def test_an_unknown_risk_factor_is_refused(tmp_path: Path) -> None:
    doc = _logic_doc()
    doc["risk"]["weights"]["mystery"] = doc["risk"]["weights"].pop("chain")
    with pytest.raises(ConfigError, match="mystery"):
        _load_with(tmp_path, doc)


def test_a_missing_key_is_refused(tmp_path: Path) -> None:
    doc = _logic_doc()
    del doc["analysts"]
    with pytest.raises(ConfigError, match="analysts"):
        _load_with(tmp_path, doc)


def test_version_must_be_1(tmp_path: Path) -> None:
    doc = _logic_doc()
    doc["version"] = 2
    with pytest.raises(ConfigError, match="version"):
        _load_with(tmp_path, doc)


def test_weights_are_strings_of_a_decimal_not_numbers(tmp_path: Path) -> None:
    doc = _logic_doc()
    doc["severity_weight"]["HIGH"] = 3
    with pytest.raises(ConfigError, match="HIGH"):
        _load_with(tmp_path, doc)


def test_severity_weight_needs_exactly_the_three_bands(tmp_path: Path) -> None:
    doc = _logic_doc()
    del doc["severity_weight"]["LOW"]
    with pytest.raises(ConfigError, match="LOW"):
        _load_with(tmp_path, doc)


def test_rule_weight_keys_must_be_rule_ids(tmp_path: Path) -> None:
    doc = _logic_doc()
    doc["rule_weight"] = {"R9": "0.1"}
    with pytest.raises(ConfigError, match="R9"):
        _load_with(tmp_path, doc)


def test_bands_put_red_above_amber(tmp_path: Path) -> None:
    doc = _logic_doc()
    doc["risk"]["bands"] = {"RED": 30, "AMBER": 60}
    with pytest.raises(ConfigError, match="RED"):
        _load_with(tmp_path, doc)


def test_counts_must_be_whole_positive_numbers(tmp_path: Path) -> None:
    doc = _logic_doc()
    doc["analysts"] = 0
    with pytest.raises(ConfigError, match="analysts"):
        _load_with(tmp_path, doc)
    doc = _logic_doc()
    doc["analysts"] = True
    with pytest.raises(ConfigError, match="analysts"):
        _load_with(tmp_path, doc)


def test_the_file_must_hold_an_object(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="object"):
        _load_with(tmp_path, [1, 2])


def test_activities_need_every_role(tmp_path: Path) -> None:
    doc = _activities_doc()
    del doc["payment_block"]
    path = _write(tmp_path, "activities.json", doc)
    with pytest.raises(ConfigError, match="payment_block"):
        config.load(LOGIC_JSON, path)


def test_an_unknown_role_is_refused(tmp_path: Path) -> None:
    doc = _activities_doc()
    doc["mystery"] = {"bpi": [], "sim": []}
    path = _write(tmp_path, "activities.json", doc)
    with pytest.raises(ConfigError, match="mystery"):
        config.load(LOGIC_JSON, path)


def test_activity_names_are_non_empty_strings(tmp_path: Path) -> None:
    doc = _activities_doc()
    doc["approval"]["bpi"] = [""]
    path = _write(tmp_path, "activities.json", doc)
    with pytest.raises(ConfigError, match="approval"):
        config.load(LOGIC_JSON, path)


def test_an_activity_name_listed_twice_is_one_name(tmp_path: Path) -> None:
    doc = _activities_doc()
    doc["approval"]["sim"] = ["Change Approval for PO"]
    path = _write(tmp_path, "activities.json", doc)
    _, activities = config.load(LOGIC_JSON, path)
    assert activities["approval"] == ("Change Approval for PO",)


def test_config_error_is_a_value_error() -> None:
    assert issubclass(ConfigError, ValueError)
