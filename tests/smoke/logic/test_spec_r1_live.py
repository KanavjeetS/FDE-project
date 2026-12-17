"""R1 three-way match on the scratch fixture (Phase 4, task 4.12; PHASE_4_PLAN sections 3.2, 8.2).

Live, CT_LOGIC_SCRATCH=1. The fired set at the end of the data is section 8.2 exactly, the dated
checks of section 8.2 hold (LC-A at 02-15, R1-E at 03-10, and the rest), and the Zen tables agree
with the Python twin (checked inside fires()).
"""

from __future__ import annotations

import pytest

from ct_logic.specs.r1 import SPEC

from .spec_support import Conn, check_clocks, check_end, load_expected, spec_build  # noqa: F401

pytestmark = pytest.mark.usefixtures("spec_build")
EXPECTED = load_expected()


def test_r1_fires_exactly_the_section_8_2_set_at_the_end(logic_conn: Conn) -> None:
    check_end(logic_conn, SPEC, EXPECTED)


def test_r1_dated_checks_of_section_8_2(logic_conn: Conn) -> None:
    check_clocks(logic_conn, SPEC, EXPECTED)


def test_the_parsed_table_has_the_section_8_2_totals() -> None:
    # "Totals at end: R1 4, R2 2, R3 4, R4 2, R5 5, R6 3, R7 5, R8 2, DQ1 7 = 34" (section 8.2).
    counts: dict[str, int] = {}
    for expect in EXPECTED.end:
        counts[expect.rule] = counts.get(expect.rule, 0) + 1
    assert counts == {
        "R1": 4,
        "R2": 2,
        "R3": 4,
        "R4": 2,
        "R5": 5,
        "R6": 3,
        "R7": 5,
        "R8": 2,
        "DQ1": 7,
    }
    assert len(EXPECTED.end) == 34
