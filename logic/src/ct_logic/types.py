"""Shared types of the logic layer (PHASE_4_PLAN §5.1)."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final, Literal, Protocol

RuleId = Literal["R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "DQ1"]
RULE_IDS: Final[tuple[RuleId, ...]] = ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "DQ1")
Severity = Literal["LOW", "MEDIUM", "HIGH"]
SubjectType = Literal["invoice", "po_item", "purchase_order"]
InputValue = bool | int | str
END_OF_TIME: Final = datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)
SEVERITY_RANK: Final[Mapping[str, int]] = {"NONE": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3}


@dataclass(frozen=True)
class Decision:
    fire: bool
    severity: Literal["NONE", "LOW", "MEDIUM", "HIGH"]
    reason: str


@dataclass(frozen=True)
class RunContext:
    run_id: str
    as_of: datetime
    reference_time: datetime  # least(as_of, data_end)
    tolerance_cents: int
    dup_amount_rel: Decimal
    dup_window_days: int
    dup_trigram_min: Decimal
    split_window_days: int
    resolve_entities: bool
    activities: Mapping[str, tuple[str, ...]]  # role -> names (bpi and sim merged, sorted)


@dataclass(frozen=True)
class Candidate:
    rule_id: RuleId
    subject_type: SubjectType
    subject_key: str
    item_id: str | None
    po_id: str | None
    supplier_id: str | None
    inputs: Mapping[str, InputValue]  # the engine input; money in cents
    features: Mapping[str, object]  # snapshot; canonical() must accept it
    feature_sources: Mapping[str, tuple[str, str]]  # feature -> (ont table, column)
    evidence: Mapping[str, object]
    evidence_at: datetime | None
    value_at_risk_eur: Decimal | None
    recommended_action: str | None
    recommended_target: str | None
    rank: tuple[str, ...] = ()  # tie-break among candidates of one subject


@dataclass(frozen=True)
class Fired:
    candidate: Candidate
    decision: Decision
    rule_version: str


class RuleSpec(Protocol):
    # Read-only members: each spec declares them as Final class constants.
    @property
    def rule_id(self) -> RuleId: ...
    @property
    def subject_type(self) -> SubjectType: ...
    @property
    def sql_file(self) -> str: ...

    def params(self, ctx: RunContext) -> dict[str, object]: ...
    def to_candidate(self, row: Mapping[str, object], ctx: RunContext) -> Candidate: ...
