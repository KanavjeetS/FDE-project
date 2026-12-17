"""DQ1 data quality on the scratch fixture (Phase 4, task 4.13; PHASE_4_PLAN sections 3.10, 8.2).

Live, CT_LOGIC_SCRATCH=1. Section 8.2 exactly at the end: the event-timestamp fires on items and the
reused simulated source ids on their invoices (both adopt the loader's rows, same key). The dated
check of DQ-B (2019-01-01: the 2020 event is not visible yet).
"""

from __future__ import annotations

import pytest

from ct_logic.specs.dq1 import SPEC

from .spec_support import Conn, check_clocks, check_end, load_expected, spec_build  # noqa: F401

pytestmark = pytest.mark.usefixtures("spec_build")
EXPECTED = load_expected()


def test_dq1_fires_exactly_the_section_8_2_set_at_the_end(logic_conn: Conn) -> None:
    check_end(logic_conn, SPEC, EXPECTED)


def test_dq1_dated_checks_of_section_8_2(logic_conn: Conn) -> None:
    check_clocks(logic_conn, SPEC, EXPECTED)
