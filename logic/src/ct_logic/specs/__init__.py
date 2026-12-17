"""Rule specs: one module per rule. Each module exposes SPEC (PHASE_4_PLAN section 5.2).

REGISTRY maps every rule id to its spec in RULE_IDS order: one run evaluates the rules in this order
(PHASE_4_PLAN section 6.1, step 3).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from ct_logic.specs import dq1, r1, r2, r3, r4, r5, r6, r7, r8
from ct_logic.types import RuleId, RuleSpec

REGISTRY: Final[Mapping[RuleId, RuleSpec]] = {
    "R1": r1.SPEC,
    "R2": r2.SPEC,
    "R3": r3.SPEC,
    "R4": r4.SPEC,
    "R5": r5.SPEC,
    "R6": r6.SPEC,
    "R7": r7.SPEC,
    "R8": r8.SPEC,
    "DQ1": dq1.SPEC,
}

__all__ = ["REGISTRY"]
