"""The rule settings file and its environment override (Phase 3, task 3.9; spec §2.2).

Reads only: packs/p2p/settings.json is read, never written. Every call passes an explicit env so a
CT_MATCH_TOLERANCE_EUR set in the shell cannot change the defaults under test.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from ct_loader.settings import REPO_ROOT, SETTINGS_PATH, RuleSettings, load

PACK_DEFAULTS = RuleSettings(
    company="companyID_0000",
    cutover=datetime(2018, 11, 1, tzinfo=UTC),
    tolerance_eur=Decimal("1.00"),
    dup_amount_rel=Decimal("0.005"),
    dup_window_days=30,
    dup_trigram_min=Decimal("0.8"),
    split_window_days=7,
)


def _doc(cutover: str = "2018-11-01T00:00:00Z", mode: str = "absolute") -> dict[str, object]:
    return {
        "version": 1,
        "company": "companyID_0000",
        "cutover": cutover,
        "three_way_match": {"tolerance_eur": "1.00", "mode": mode},
        "duplicate_invoice": {"amount_rel": "0.005", "window_days": 30, "trigram_min": "0.8"},
        "split_po_window_days": 7,
    }


def _write(tmp_path: Path, doc: dict[str, object]) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_defaults_are_read_from_the_pack_file() -> None:
    assert SETTINGS_PATH == REPO_ROOT / "packs" / "p2p" / "settings.json"
    assert SETTINGS_PATH.is_file()
    assert load(env={}) == PACK_DEFAULTS


def test_environment_overrides_the_tolerance_and_nothing_else() -> None:
    settings = load(env={"CT_MATCH_TOLERANCE_EUR": "2.50"})
    assert settings.tolerance_eur == Decimal("2.50")
    assert settings.dup_window_days == 30
    assert settings.split_window_days == 7


@pytest.mark.parametrize("bad", ["2.5", "2", "1.001", "-1.00", "abc", "", " 1.00", "1,00"])
def test_a_bad_tolerance_override_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="CT_MATCH_TOLERANCE_EUR"):
        load(env={"CT_MATCH_TOLERANCE_EUR": bad})


def test_a_refused_override_does_not_echo_the_value() -> None:
    with pytest.raises(ValueError) as info:
        load(env={"CT_MATCH_TOLERANCE_EUR": "9.99x"})
    assert "9.99x" not in str(info.value)


def test_cutover_is_utc_aware() -> None:
    settings = load(env={})
    assert settings.cutover.utcoffset() == timedelta(0)
    assert settings.cutover == datetime(2018, 11, 1, 0, 0, tzinfo=UTC)


def test_a_cutover_with_an_offset_is_converted_to_utc(tmp_path: Path) -> None:
    settings = load(_write(tmp_path, _doc(cutover="2018-11-01T02:00:00+02:00")), env={})
    assert settings.cutover == datetime(2018, 11, 1, tzinfo=UTC)


def test_a_naive_cutover_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="cutover"):
        load(_write(tmp_path, _doc(cutover="2018-11-01T00:00:00")), env={})


def test_only_absolute_tolerance_mode_is_supported(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="absolute"):
        load(_write(tmp_path, _doc(mode="relative")), env={})


def test_load_reads_the_path_it_is_given(tmp_path: Path) -> None:
    doc = _doc()
    doc["split_po_window_days"] = 9
    settings = load(_write(tmp_path, doc), env={})
    assert settings.split_window_days == 9
    assert settings.company == "companyID_0000"
