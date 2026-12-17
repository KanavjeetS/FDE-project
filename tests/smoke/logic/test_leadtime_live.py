"""The lead-time population on the scratch fixture (Phase 4, task 4.15; PHASE_4_PLAN 3.13, 8.1).
Live, CT_LOGIC_SCRATCH=1; the scratch copy is rolled back after each test.

The fixture is too small to train (its history ends in 2018 and the follow-up window needs more), so
the full-data run is part of Gate 4. Here: the population query returns the BPI three-way and
consignment items of section 8.1 with the flows the model is defined on, and a model that has not
shipped writes no prediction.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from ct_logic import config, features
from ct_logic.leadtime import cli, model

from .spec_support import Conn, spec_build  # noqa: F401

pytestmark = pytest.mark.usefixtures("spec_build")
CFG, ROLES = config.load()


def test_the_population_is_the_three_way_and_consignment_items_of_the_fixture(
    logic_conn: Conn,
) -> None:
    features.ensure_item_facts(logic_conn, ROLES)
    items = cli.load_items(logic_conn, ROLES)
    assert items
    assert all(
        item.flow_type == "CONSIGNMENT" or item.flow_type.startswith("THREE_WAY_") for item in items
    )
    assert "poi.bpi.R1-A" in {item.item_id for item in items}
    assert [item.item_id for item in items] == sorted(item.item_id for item in items)


def test_a_model_that_has_not_shipped_leaves_the_predictions_untouched(logic_conn: Conn) -> None:
    before = logic_conn.execute("SELECT count(*) FROM feat.lead_time_pred").fetchone()
    assert before is not None
    written = model.write_predictions(
        logic_conn,
        [],
        shipped=False,
        run_id="logic-20261214T090000Z",
        as_of=datetime(2018, 10, 15, tzinfo=UTC),
        model_version=CFG.leadtime.version,
    )
    assert written == 0
    after = logic_conn.execute("SELECT count(*) FROM feat.lead_time_pred").fetchone()
    assert after == before
