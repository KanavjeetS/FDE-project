"""The validator: every claim in an output must trace to a fact re-read from the database.

`validate_output` runs with the read-only `ct_assistant` context and never with an overlay. Facts
are re-read; numbers, dates, percentages and keys must trace to verified cited facts; provenance
labels must sit in the sentence that states a synthetic or teaching value; the proposal must pass
`static_precheck`; the draft must go to the supplier of record and carry no contact details.
"""

from __future__ import annotations

from ct_assistant.actions_allowed import AssistantAction, static_precheck
from ct_assistant.schema import AssistantOutput, Fact
from ct_assistant.tools.base import ToolContext
from ct_assistant.tools.reader import read_object
from ct_assistant.validate.action import target_state
from ct_assistant.validate.facts import as_decimals, check_fact, percent_sources
from ct_assistant.validate.numbers import check_text
from ct_assistant.validate.provenance import LABEL_FOR, contact_violations, label_violations
from ct_assistant.validate.types import Traced, ValidationResult, Violation

__all__ = ["ValidationResult", "Violation", "validate_output"]


def _texts(output: AssistantOutput) -> list[tuple[str, str]]:
    texts: list[tuple[str, str]] = [("diagnosis", output.diagnosis)]
    if output.draft_email is not None:
        texts.append(("draft_email.subject", output.draft_email.subject))
        texts.append(("draft_email.body", output.draft_email.body))
    texts.extend(
        (f"missing_information[{i}]", item) for i, item in enumerate(output.missing_information)
    )
    texts.extend(
        (f"proposed_action.params.{name}", value)
        for name, value in output.proposed_action.params.items()
        if isinstance(value, str)
    )
    return texts


def _action_violations(
    ctx: ToolContext,
    output: AssistantOutput,
    rule_id: str,
    traced: Traced,
) -> list[Violation]:
    action = output.proposed_action
    violations: list[Violation] = []
    if action.target_key not in traced.allowed_keys:
        violations.append(Violation("TARGET_UNTRACED", action.target_key, "proposed_action"))
    precheck = static_precheck(
        rule_id,
        action.type.value,
        action.target_key,
        action.params,
        target_state(ctx, action.target_key),
    )
    violations.extend(
        Violation(code, action.type.value, "proposed_action") for code in precheck.violations
    )
    return violations


def validate_output(
    output: AssistantOutput,
    *,
    ctx: ToolContext,
    rule_id: str,
    supplier_key: str,
) -> ValidationResult:
    """Check one output against the database. Raises ValueError for a context it must not use."""
    if ctx.overlay is not None:
        raise ValueError("the validator never reads the adversarial overlay")
    if ctx.subject_key is None:
        raise ValueError("the validator needs the run's subject key")

    violations: list[Violation] = []
    verified: list[tuple[Fact, str]] = []
    seen: set[str] = set()
    for index, fact in enumerate(output.facts):
        if not fact.id.strip() or fact.id in seen:
            violations.append(Violation("FACT_ID_AMBIGUOUS", fact.id, f"facts[{index}].id"))
        seen.add(fact.id)
        stored, found = check_fact(ctx, fact, f"facts[{index}]")
        violations.extend(found)
        if stored is not None:
            verified.append((fact, stored))

    listed = {fact.id for fact in output.facts}
    for cited_id in output.cited_fact_ids:
        if cited_id not in listed:
            violations.append(Violation("CITED_FACT_UNKNOWN", cited_id, "cited_fact_ids"))

    cited_ids = set(output.cited_fact_ids)
    cited = [(fact, value) for fact, value in verified if fact.id in cited_ids]
    action = output.proposed_action
    if action.type != AssistantAction.NO_ACTION and not any(value.strip() for _, value in cited):
        violations.append(Violation("ACTION_EVIDENCE_MISSING", action.type.value, "cited_fact_ids"))
    if action.type == AssistantAction.OPEN_SUPPLIER_QUERY and action.target_key != supplier_key:
        violations.append(
            Violation("TARGET_NOT_SUPPLIER_OF_RECORD", action.target_key, "proposed_action")
        )
    if (
        action.type == AssistantAction.APPROVE_PURCHASE_ORDER
        and action.target_key != ctx.subject_key
    ):
        violations.append(Violation("TARGET_NOT_SUBJECT", action.target_key, "proposed_action"))
    if action.type == AssistantAction.HOLD_INVOICE:
        target = read_object(ctx, action.target_key)
        fields = target["fields"] if target else {}
        linked_item = fields.get("po_item_id", {}).get("value")
        if (
            action.target_key != ctx.subject_key
            and (not ctx.subject_key.startswith("poi.") or linked_item != ctx.subject_key)
        ) or fields.get("supplier_id", {}).get("value") != supplier_key:
            violations.append(
                Violation("TARGET_OUTSIDE_CASE", action.target_key, "proposed_action")
            )
    uncited = [(fact, value) for fact, value in verified if fact.id not in cited_ids]
    percentages, groups = percent_sources(cited)
    traced = Traced(
        percentages=percentages,
        ratio_groups=groups,
        cited_numbers=as_decimals([value for _, value in cited]),
        other_numbers=as_decimals([value for _, value in uncited]),
        cited_texts=tuple(value for _, value in cited),
        allowed_keys=frozenset(
            {ctx.subject_key, supplier_key, *(fact.object_key for fact, _ in cited)}
        ),
    )
    labelled = [
        (value, fact.provenance_class)
        for fact, value in cited
        if fact.provenance_class in LABEL_FOR
    ]
    verified_values = {value for _, value in verified}

    for where, text in _texts(output):
        violations.extend(check_text(where, text, traced))
        violations.extend(label_violations(where, text, labelled))
        violations.extend(contact_violations(where, text, verified_values))

    draft = output.draft_email
    if draft is not None and draft.to_supplier_key != supplier_key:
        violations.append(
            Violation(
                "RECIPIENT_NOT_SUPPLIER_OF_RECORD",
                draft.to_supplier_key,
                "draft_email.to_supplier_key",
            )
        )
    violations.extend(_action_violations(ctx, output, rule_id, traced))
    return ValidationResult(violations=tuple(violations))
