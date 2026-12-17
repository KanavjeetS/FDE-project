"""R2 paid before goods receipt on the scratch fixture (Phase 4, task 4.12; PHASE_4_PLAN 3.3, 8.2).

Live, CT_LOGIC_SCRATCH=1. Section 8.2 exactly at the end, and the dated checks (R2-A, 04-04/04-06).
"""

from __future__ import annotations

import pytest

from ct_logic.specs.r2 import SPEC

from .spec_support import Conn, check_clocks, check_end, load_expected, spec_build  # noqa: F401

pytestmark = pytest.mark.usefixtures("spec_build")
EXPECTED = load_expected()


def test_r2_fires_exactly_the_section_8_2_set_at_the_end(logic_conn: Conn) -> None:
    check_end(logic_conn, SPEC, EXPECTED)


def test_r2_dated_checks_of_section_8_2(logic_conn: Conn) -> None:
    check_clocks(logic_conn, SPEC, EXPECTED)
