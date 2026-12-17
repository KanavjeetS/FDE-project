"""R5 approval limit on the scratch fixture (Phase 4, task 4.14; PHASE_4_PLAN sections 3.6, 8.2).

Live, CT_LOGIC_SCRATCH=1. The subjects are purchase orders. Section 8.2 exactly at the end (the
split fire is on the later order, po.bpi.R5-P2) and the dated checks.
"""

from __future__ import annotations

import pytest

from ct_logic.specs.r5 import SPEC

from .spec_support import Conn, check_clocks, check_end, load_expected, spec_build  # noqa: F401

pytestmark = pytest.mark.usefixtures("spec_build")
EXPECTED = load_expected()


def test_r5_fires_exactly_the_section_8_2_set_at_the_end(logic_conn: Conn) -> None:
    check_end(logic_conn, SPEC, EXPECTED)


def test_r5_dated_checks_of_section_8_2(logic_conn: Conn) -> None:
    check_clocks(logic_conn, SPEC, EXPECTED)
