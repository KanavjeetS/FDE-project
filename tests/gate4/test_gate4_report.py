"""Gate 4, G4.10: the volume report (DESIGN section 6; PHASE_4_PLAN sections 9.1 and 11; task 4.21).

data/work/logic/report-end.json is written by `make logic-report` after `make gate4`. It holds fires
per 1,000 items per rule and source, the open PO groups per analyst, the declare counts and the
synthetic share. When the inbox is above the target per analyst (200), the ADR records it with the
top rules (no semantic tuning, L32). Read only.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest

from gate4.gate4_support import (
    CONFIG_DIR,
    DECISIONS,
    LOGIC_WORK,
    RULE_IDS,
    load_json,
    require_file,
)

MAKE_REPORT: str = "make logic-report"
REPORT: str = "report-end.json"
CHECK_IDS: tuple[str, ...] = ("D1", "D2", "D3", "D4", "D5", "D6", "D7")
TWO_PLACES = Decimal("0.01")


@pytest.fixture
def volume() -> dict[str, Any]:
    found: dict[str, Any] = load_json(require_file(LOGIC_WORK / REPORT, MAKE_REPORT))
    return found


def test_g4_10_report_is_the_end_of_data_report(volume: dict[str, Any]) -> None:
    """G4.10 passes when: the report is the one written at `end` (data/work/logic/report-end)."""
    assert volume["as_of"] == "end"


def test_g4_10_fires_per_1000_items_for_every_rule_and_source(volume: dict[str, Any]) -> None:
    """G4.10 passes when: "fires per 1,000 items per rule and source" are reported for R1 to DQ1.
    A rate is None exactly when the source has no items (no division by zero)."""
    items: dict[str, int] = volume["items"]
    rates: dict[str, dict[str, Any]] = volume["fires_per_1000_items"]
    assert sorted(rates) == sorted(RULE_IDS)
    for rule in RULE_IDS:
        assert set(rates[rule]) == set(items), f"{rule}: sources differ from the item sources"
        for source, rate in rates[rule].items():
            if items[source] == 0:
                assert rate is None, f"{rule}/{source}: a rate without items"
            else:
                assert rate is not None, f"{rule}/{source}: no rate despite items"
                assert Decimal(str(rate)) >= 0


def test_g4_10_open_po_groups_per_analyst_match_the_counts(volume: dict[str, Any]) -> None:
    """G4.10 passes when: the per-analyst count is the open PO groups divided by the analysts, and
    over_inbox_target is the comparison with the target of logic.json."""
    config = load_json(CONFIG_DIR / "logic.json")
    assert volume["analysts"] == config["analysts"]
    assert volume["inbox_target_per_analyst"] == config["inbox_target_per_analyst"]
    per_analyst = Decimal(volume["open_po_groups"]) / Decimal(volume["analysts"])
    assert Decimal(volume["open_po_groups_per_analyst"]) == per_analyst.quantize(
        TWO_PLACES, rounding=ROUND_HALF_UP
    )
    assert volume["over_inbox_target"] is (per_analyst > config["inbox_target_per_analyst"])


def test_g4_10_an_inbox_over_target_is_recorded_in_adr_18(volume: dict[str, Any]) -> None:
    """G4.10 passes when: if the inbox is over 200 per analyst, the ADR records it with the top
    rules. The ADR is written by task 4.23, so its absence skips rather than fails."""
    if not volume["over_inbox_target"]:
        pytest.skip("the inbox is within the target: no ADR entry is required")
    if not DECISIONS.is_file() or "ADR-18" not in DECISIONS.read_text(encoding="utf-8"):
        pytest.skip("ADR-18 is not written yet: task 4.23 records the inbox volume in docs/")
    text = DECISIONS.read_text(encoding="utf-8")
    adr = text[text.index("ADR-18") :]
    assert any(rule in adr for rule in RULE_IDS), "ADR-18 names none of the rules"


def test_g4_10_conformance_counts_cover_every_declare_check(volume: dict[str, Any]) -> None:
    """G4.10 passes when: the declare violations are reported for D1 to D7 as counts."""
    counts: dict[str, Any] = volume["conformance_violations"]
    assert sorted(counts) == sorted(CHECK_IDS)
    assert all(int(value) >= 0 for value in counts.values())


def test_g4_10_synthetic_share_is_a_fraction_or_absent(volume: dict[str, Any]) -> None:
    """G4.10 passes when: the share of active exceptions that rely on synthetic facts is a
    fraction, or None when no exception is active."""
    share = volume["relies_on_synthetic_share"]
    if share is None:
        assert volume["exceptions_open"] == 0
    else:
        assert Decimal(0) <= Decimal(str(share)) <= Decimal(1)
