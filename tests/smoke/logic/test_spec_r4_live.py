"""R4 PO after invoice on the scratch fixture (Phase 4, task 4.12; PHASE_4_PLAN sections 3.5, 8.2).

Live, CT_LOGIC_SCRATCH=1. Section 8.2 exactly at the end and the dated check (R4-A at 06-05).
"""

from __future__ import annotations

import pytest

from ct_logic.specs.r4 import SPEC

from .spec_support import Conn, check_clocks, check_end, load_expected, spec_build  # noqa: F401

pytestmark = pytest.mark.usefixtures("spec_build")
EXPECTED = load_expected()


def test_r4_fires_exactly_the_section_8_2_set_at_the_end(logic_conn: Conn) -> None:
    check_end(logic_conn, SPEC, EXPECTED)


def test_r4_dated_checks_of_section_8_2(logic_conn: Conn) -> None:
    check_clocks(logic_conn, SPEC, EXPECTED)
