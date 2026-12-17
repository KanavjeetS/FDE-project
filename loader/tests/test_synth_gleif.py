"""GLEIF scan and synthetic legal-entity plan (Phase 3, task 3.9 B7; spec §2.5, §2.7).

The inputs are the fixture zips under tests/fixtures/gleif/ (small, hand-shaped copies of the three
golden-copy files, with fake LEIs in the TSTF namespace and one CTSY attempt that the real plan
would produce). Nothing is extracted: the test checks that the temp directory stays empty.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import pytest

from ct_loader.synth import gleif, lei
from ct_loader.synth.common import SynthError
from ct_loader.synth.gleif import Template

SEED = "20261213"
FIXTURES = Path(__file__).parent / "fixtures" / "gleif"
PATHS = {
    "lei2": FIXTURES / "lei2-mini.csv.zip",
    "rr": FIXTURES / "rr-mini.csv.zip",
    "repex": FIXTURES / "repex-mini.csv.zip",
}
FIXA = "sup.bpi.FIXA"
FIXA_ATTEMPT_0 = lei.make_lei(SEED, FIXA, 0)


def _suppliers() -> list[str]:
    return [FIXA, *(f"sup.bpi.S{i:03d}" for i in range(30))]


def test_the_required_headers_are_the_names_the_spec_checks() -> None:
    assert gleif.REQUIRED["lei2"] == (
        "LEI",
        "Entity.LegalName",
        "Entity.LegalJurisdiction",
        "Entity.EntityStatus",
        "Registration.RegistrationStatus",
    )
    assert gleif.REQUIRED["rr"] == (
        "Relationship.StartNode.NodeID",
        "Relationship.EndNode.NodeID",
        "Relationship.RelationshipType",
        "Relationship.RelationshipStatus",
    )
    assert gleif.REQUIRED["repex"] == ("LEI", "Exception.Category", "Exception.Reason.1")


def test_a_fixture_file_carries_every_required_header() -> None:
    for kind, path in PATHS.items():
        rows = list(gleif.iter_records(path, kind, gleif.REQUIRED[kind]))
        assert rows, kind


def test_a_missing_header_is_refused_and_the_column_is_named(tmp_path: Path) -> None:
    broken = tmp_path / "lei2-broken.csv.zip"
    header = ",".join(c for c in gleif.REQUIRED["lei2"] if c != "Registration.RegistrationStatus")
    with zipfile.ZipFile(broken, "w") as archive:
        archive.writestr("lei2-broken.csv", header + "\nTSTF000000000000000001,A,NL,ACTIVE\n")
    with pytest.raises(SynthError, match=re.escape("Registration.RegistrationStatus")):
        list(gleif.iter_records(broken, "lei2", gleif.REQUIRED["lei2"]))


def test_the_scan_marks_taken_leis_and_sorts_templates_into_classes() -> None:
    candidates = frozenset({FIXA_ATTEMPT_0, lei.make_lei(SEED, FIXA, 1)})
    scan = gleif.scan_templates(SEED, candidates, PATHS)
    assert scan.taken == frozenset({FIXA_ATTEMPT_0})
    pools = {name: {tpl.lei for tpl in pool} for name, pool in scan.pools.items()}
    assert pools["plain"] == {
        FIXA_ATTEMPT_0,
        "TSTF0000000000000001",
        "TSTF0000000000000002",
        "TSTF0000000000000003",
        "TSTF0000000000000006",
    }
    assert pools["child"] == {"TSTF0000000000000004", "TSTF0000000000000005"}
    assert pools["repex"] == {
        "TSTF0000000000000007",
        "TSTF0000000000000008",
        "TSTF0000000000000009",
    }
    assert pools["lapsed"] == {"TSTF0000000000000010", "TSTF0000000000000011"}
    assert pools["retired"] == {"TSTF0000000000000012", "TSTF0000000000000013"}


def test_templates_keep_jurisdiction_status_and_joined_exceptions() -> None:
    scan = gleif.scan_templates(SEED, frozenset(), PATHS)
    by_lei = {tpl.lei: tpl for pool in scan.pools.values() for tpl in pool}
    repex = by_lei["TSTF0000000000000007"]
    assert repex.status == "ISSUED"
    assert repex.jurisdiction == "NL"
    assert repex.reporting_exceptions == (
        "DIRECT_ACCOUNTING_CONSOLIDATION_PARENT:NATURAL_PERSONS;"
        "ULTIMATE_ACCOUNTING_CONSOLIDATION_PARENT:NO_KNOWN_PERSON"
    )
    assert by_lei["TSTF0000000000000010"].status == "LAPSED"
    assert by_lei["TSTF0000000000000012"].status == "RETIRED"
    assert by_lei["TSTF0000000000000001"].reporting_exceptions is None


def test_pools_are_sorted_by_draw_then_lei() -> None:
    scan = gleif.scan_templates(SEED, frozenset(), PATHS)
    for pool in scan.pools.values():
        keys = [(gleif.template_key(SEED, tpl.lei), tpl.lei) for tpl in pool]
        assert keys == sorted(keys)


def test_a_scan_extracts_nothing_to_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    gleif.scan_templates(SEED, frozenset({FIXA_ATTEMPT_0}), PATHS)
    assert list(tmp_path.iterdir()) == []


def test_the_template_class_rule_uses_status_then_exception_then_parent() -> None:
    assert gleif.template_class(Template("L", "NL", "LAPSED", False, None)) == "lapsed"
    assert gleif.template_class(Template("L", "NL", "RETIRED", True, "x:y")) == "retired"
    assert gleif.template_class(Template("L", "NL", "ISSUED", True, "x:y")) == "repex"
    assert gleif.template_class(Template("L", "NL", "ISSUED", True, None)) == "child"
    assert gleif.template_class(Template("L", "NL", "ISSUED", False, None)) == "plain"


def test_the_entity_plan_gives_the_entity_with_attempt_zero_in_the_file_attempt_one() -> None:
    plan = lei.plan_entities(SEED, _suppliers(), PATHS)
    entity = {e.key: e for e in plan.entities}[FIXA]
    assert entity.lei == lei.make_lei(SEED, FIXA, 1)
    assert entity.lei != FIXA_ATTEMPT_0


def test_the_plan_is_valid_unique_and_free_of_real_leis_and_parents_come_first() -> None:
    plan = lei.plan_entities(SEED, _suppliers(), PATHS)
    seen: set[str] = set()
    position: dict[str, int] = {}
    for index, entity in enumerate(plan.entities):
        position[entity.key] = index
        assert lei.lei_valid(entity.lei)
        assert entity.lei not in seen
        seen.add(entity.lei)
        assert entity.status in {"ISSUED", "LAPSED", "RETIRED"}
        assert entity.legal_name
        if entity.parent_key is not None:
            assert position[entity.parent_key] < index
    assert {e.lei for e in plan.entities}.isdisjoint(
        {"TSTF0000000000000001", "TSTF0000000000000007"}
    )
    assert set(plan.supplier_entity) == set(_suppliers())


def test_the_plan_is_deterministic_and_does_not_depend_on_supplier_order() -> None:
    forward = lei.plan_entities(SEED, _suppliers(), PATHS)
    backward = lei.plan_entities(SEED, list(reversed(_suppliers())), PATHS)
    assert forward == backward


def test_entities_take_templates_of_their_stratum() -> None:
    plan = lei.plan_entities(SEED, _suppliers(), PATHS)
    for entity in plan.entities:
        if entity.stratum == "lapsed":
            assert entity.status == "LAPSED"
        elif entity.stratum == "retired":
            assert entity.status == "RETIRED"
        elif entity.stratum == "repex":
            assert entity.reporting_exceptions is not None
        elif entity.stratum == "child":
            assert entity.parent_key is not None


def test_a_plan_with_no_templates_for_a_stratum_is_refused(tmp_path: Path) -> None:
    lone = tmp_path / "lei2-lone.csv.zip"
    header = ",".join(gleif.REQUIRED["lei2"])
    with zipfile.ZipFile(lone, "w") as archive:
        archive.writestr("lei2-lone.csv", header + "\nTSTF0000000000000099,A,NL,ACTIVE,ISSUED\n")
    paths = {"lei2": lone, "rr": PATHS["rr"], "repex": PATHS["repex"]}
    with pytest.raises(SynthError, match=r"no \w+ templates in the GLEIF files"):
        lei.plan_entities(SEED, _suppliers(), paths)
