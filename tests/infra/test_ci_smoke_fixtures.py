"""Offline corpus contract: use the actual loader to read the data; never open a DB socket."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from ct_loader import land, sample, stage_ocel, stage_xes
from ct_loader.synth import gleif

_SCRIPT = Path(__file__).resolve().parents[2] / "infra/scripts/ci_smoke_fixtures.py"
_spec = importlib.util.spec_from_file_location("ci_smoke_fixtures", _SCRIPT)
assert _spec and _spec.loader
ci = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ci)


def test_every_landing_and_sample_input_round_trips(tmp_path: Path) -> None:
    data = tmp_path / "data"
    digest = ci.write_inputs(data)
    raw, work = data / "raw", data / "work"
    entries = land.read_manifest(raw / land.MANIFEST_NAME)
    assert set(entries) == set(land.PHASE3_FILES)
    assert {entry.source_version for entry in entries.values()} == {f"urn:fde:fixture:{ci.VERSION}"}
    land.check_files(raw, entries, land.PHASE3_FILES)
    stage_ocel.verify_extracted(
        raw / stage_ocel.ARCHIVE_RELATIVE, raw / stage_ocel.DEFAULT_RELATIVE
    )
    paths = {kind: raw / "gleif" / name for kind, name in gleif.FILES.items()}
    assert all(gleif.scan_templates("smoke-test", frozenset(), paths).pools.values())
    traces = list(stage_xes.iter_traces(raw / ci.XES))
    po_keys = {f"po.bpi.{t.case.company}.{t.case.purchasing_document}" for t in traces}
    assert len(traces) == len(po_keys) == 1536 > sample.DEFAULT_SIZE
    actors = {e.user_code for t in traces for e in t.events}
    assert len(actors) == 32 and all(t.case.company == ci.COMPANY for t in traces)
    assert all(t.events[0].activity == "Create Purchase Order Item" for t in traces)
    assert all(any(e.activity == "Record Goods Receipt" for e in t.events) for t in traces)
    forced = sample.read_forced(work / sample.FORCED_NAME, work / sample.FORCED_SHA_NAME)
    assert len(forced) == 3 and forced < po_keys
    assert (work / sample.JSONL_NAME).exists() is False  # no precalculated answer
    assert digest == ci.write_inputs(tmp_path / "second")
    (raw / ci.XES).write_bytes(b"tampered")
    with pytest.raises(land.LandError, match="sha256 differs"):
        land.check_files(raw, entries, land.PHASE3_FILES)


def test_simulated_reuse_oracle_from_source(tmp_path: Path) -> None:
    ci.write_inputs(tmp_path)
    raw = tmp_path / "raw" / ci.SIM
    # Independent XML count, not the SQL DQ implementation.
    log = ET.fromstring(raw.read_bytes())  # noqa: S314 - repository-owned hand-written fixture
    counts = {}
    for objtype, prefix in (
        ("Invoice", "Receive Invoice"),
        ("Goods Receipt", "Receive Goods"),
        ("Payment", "Make Payment"),
        ("Purchase Order", "Create PO"),
    ):
        ids = {o.get("id") for o in log.findall("./objects/object") if o.get("type") == objtype}
        freq = Counter(
            oid
            for event in log.findall("./events/event")
            if (event.get("type") or "").startswith(prefix)
            for oid in {r.get("object-id") for r in event.findall("./objects/relationship")}
            if oid in ids
        )
        counts[objtype] = sum(n > 1 for n in freq.values())
    assert counts == {"Invoice": 1, "Goods Receipt": 0, "Payment": 0, "Purchase Order": 1}


def test_refuses_to_mix_with_existing_data(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    existing = raw / "manifest.jsonl"
    existing.write_text(json.dumps({"fixture": "not ours"}))
    digest = hashlib.sha256(existing.read_bytes()).digest()
    with pytest.raises(ValueError, match="clean"):
        ci.write_inputs(tmp_path)
    assert hashlib.sha256(existing.read_bytes()).digest() == digest
    assert not (tmp_path / "work").exists()
