"""R3 duplicate invoice on the scratch fixture (Phase 4, task 4.13; PHASE_4_PLAN sections 3.4, 8.2).

Live, CT_LOGIC_SCRATCH=1. With resolve_entities true the fired set is section 8.2 exactly. With
false (L8) only the entity-basis pair goes quiet; every supplier-basis fire stays.
"""

from __future__ import annotations

import pytest

from ct_logic.specs.r3 import SPEC
from ct_logic.types import END_OF_TIME

from .spec_support import (
    Conn,
    assert_matches,
    check_end,
    fires,
    live_ctx,
    load_expected,
    spec_build,  # noqa: F401
)

pytestmark = pytest.mark.usefixtures("spec_build")
EXPECTED = load_expected()


def test_r3_fires_exactly_the_section_8_2_set_at_the_end(logic_conn: Conn) -> None:
    check_end(logic_conn, SPEC, EXPECTED)


def test_r3_without_entity_resolution_drops_only_the_entity_pairs(logic_conn: Conn) -> None:
    off = live_ctx(END_OF_TIME, resolve_entities=False)
    supplier_only = [e for e in EXPECTED.end if e.rule == "R3" and "ENTITY" not in e.note]
    entity_only = [e for e in EXPECTED.end if e.rule == "R3" and "ENTITY" in e.note]
    assert entity_only, "section 8.2 has an entity-basis R3 row (R3-F)"
    assert_matches(fires(logic_conn, SPEC, off), supplier_only, "R3 resolve_entities=false")
