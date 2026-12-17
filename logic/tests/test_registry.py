"""The rule registry (PHASE_4_PLAN sections 6.1 and 7.1, task 4.18): one spec per rule, in order."""

from __future__ import annotations

from ct_logic.paths import FEATURES_DIR
from ct_logic.specs import REGISTRY
from ct_logic.types import RULE_IDS


def test_registry_lists_every_rule_in_rule_id_order() -> None:
    assert tuple(REGISTRY) == RULE_IDS


def test_each_spec_carries_its_own_rule_id() -> None:
    for rule_id, spec in REGISTRY.items():
        assert spec.rule_id == rule_id


def test_each_spec_reads_an_existing_feature_file_and_a_known_subject() -> None:
    for spec in REGISTRY.values():
        assert (FEATURES_DIR / spec.sql_file).is_file(), spec.sql_file
        assert spec.subject_type in ("invoice", "po_item", "purchase_order"), spec.rule_id
