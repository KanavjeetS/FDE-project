"""Shared fixtures of the logic unit tests (no database).

The run context uses the activity names of logic/config/activities.json and the tolerance and
duplicate thresholds of packs/p2p/settings.json as the live runs do, so the unit tests see the same
values as the scratch fixture.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from ct_logic import config
from ct_logic.types import RunContext

# Late enough that the fixture-like rows of the unit tests are visible (R4 06-13, R7 08-04, R8 06-01
# 00:30) and early enough that the 2018-09-01 requisition is not (R7 NONE case).
AS_OF = datetime(2018, 8, 31, tzinfo=UTC)


@pytest.fixture
def ctx() -> RunContext:
    _, activities = config.load()
    return RunContext(
        run_id="logic-20261214T090000Z",
        as_of=AS_OF,
        reference_time=AS_OF,
        tolerance_cents=100,
        dup_amount_rel=Decimal("0.005"),
        dup_window_days=30,
        dup_trigram_min=Decimal("0.8"),
        split_window_days=7,
        resolve_entities=True,
        activities=dict(activities),
    )
