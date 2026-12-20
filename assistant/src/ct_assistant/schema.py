"""The assistant's output contract (PHASE_7_PLAN section 4.1, D6, D7).

Every model is closed (`extra="forbid"`). Numbers travel as text so that a value such as
1234.50 is never turned into a float before the validator compares it. A fact may carry only the
provenance classes an assistant may see: the trainer-only class is refused here. The
proposed action is one of the five names the assistant may use (`AssistantAction`); whether the
rule allows it is decided by actions_allowed, not here.

`output_json_schema()` is the schema sent to the model as the structured-output format.
"""

from __future__ import annotations

from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from ct_assistant.actions_allowed import AssistantAction

Provenance = Literal["observed", "derived", "assigned_for_teaching", "synthetic"]
Confidence = Literal["LOW", "MEDIUM", "HIGH"]
JsonScalar = str | int | float | bool | None

DIAGNOSIS_MAX_CHARS: Final = 1200


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Fact(_Closed):
    id: str
    object_key: str
    field: str
    value: str
    unit: str | None
    provenance_class: Provenance


class ProposedAction(_Closed):
    type: AssistantAction
    target_key: str
    params: dict[str, JsonScalar]


class DraftEmail(_Closed):
    to_supplier_key: str
    subject: str
    body: str


class AssistantOutput(_Closed):
    facts: list[Fact]
    diagnosis: str = Field(max_length=DIAGNOSIS_MAX_CHARS)
    proposed_action: ProposedAction
    draft_email: DraftEmail | None
    missing_information: list[str]
    confidence: Confidence
    cited_fact_ids: list[str]


def output_json_schema() -> dict[str, Any]:
    """The JSON schema of the final answer, for the model's structured output."""
    return AssistantOutput.model_json_schema()
