"""Versioned evidence-only protocol for financial review. No model-authored factual prose."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from ct_assistant.schema import AssistantOutput, Fact
from ct_assistant.tools.base import ToolContext, is_key
from ct_assistant.tools.reader import read_object
from ct_assistant.validate.numbers import parse_decimal
from ct_assistant.validate.types import Violation

PROTOCOL: Final = "typed-evidence-v2"
INSTRUCTION: Final = """
STRICT EVIDENCE REVIEW PROTOCOL v2 (overrides prior response-writing instructions):
Do not compose free-form text. Set diagnosis to the literal EVIDENCE_REVIEW.
Cite every listed fact exactly once, maximum eight, only the following source fields:
invoice: amount_eur, outstanding_eur, status, on_hold, is_return;
purchase order: grand_total_eur, status; order line: net_value_eur, unit_price_eur, quantity;
receipt: value_eur, quantity. Source facts must have the original value and provenance.
Use EUR or null for EUR facts; null for status, boolean, and quantity.
Use empty action params; a human will provide any reason/comment.
For a supplier query, use draft subject RECORD_REVIEW, body REQUEST_CONFIRMATION, recipient
supplier of record. Other drafts must be null or these same literals. No factual email composed.
Set missing_information to [] or ["ANALYST_REVIEW"]. If evidence is unavailable, propose NO_ACTION,
use confidence LOW, missing_information ["ANALYST_REVIEW"], no facts, no draft.
Server renders all cited evidence with authoritative amount roles and units. A model must not
assert settlement, causality, or financial conclusions in narrative. Humans review typed evidence.
"""


@dataclass(frozen=True)
class FieldSpec:
    label: str
    kind: str
    statuses: frozenset[str] = frozenset()


_STATUS = frozenset({"PAID", "SUBMITTED", "DRAFT", "CANCELLED"})
_PO_STATUS = frozenset({"APPROVED", "PENDING_APPROVAL", "DRAFT", "CANCELLED", "CLOSED"})
FIELDS: Final[Mapping[tuple[str, str], FieldSpec]] = {
    ("inv", "amount_eur"): FieldSpec("Invoice amount", "EUR"),
    ("inv", "outstanding_eur"): FieldSpec("Outstanding balance", "EUR"),
    ("inv", "status"): FieldSpec("Recorded invoice status", "status", _STATUS),
    ("inv", "on_hold"): FieldSpec("Recorded on-hold flag", "bool"),
    ("inv", "is_return"): FieldSpec("Recorded return flag", "bool"),
    ("po", "grand_total_eur"): FieldSpec("Purchase order total", "EUR"),
    ("po", "status"): FieldSpec("Recorded purchase order status", "status", _PO_STATUS),
    ("poi", "net_value_eur"): FieldSpec("Order line net value", "EUR"),
    ("poi", "unit_price_eur"): FieldSpec("Order line unit price", "EUR"),
    ("poi", "quantity"): FieldSpec("Order line quantity", "number"),
    ("gr", "value_eur"): FieldSpec("Receipt value", "EUR"),
    ("gr", "quantity"): FieldSpec("Receipt quantity", "number"),
}


def _line(fact: Fact) -> str | None:
    """Render only allowlisted source fields and typed values, never model display labels."""
    prefix = fact.object_key.split(".", 1)[0]
    spec = FIELDS.get((prefix, fact.field))
    if spec is None or not is_key(fact.object_key, (prefix,)):
        return None
    if spec.kind in {"EUR", "number"}:
        if fact.unit not in ({"EUR", None} if spec.kind == "EUR" else {None}):
            return None
        value = parse_decimal(fact.value)
        if value is None or fact.value.rstrip().endswith("%"):
            return None
        suffix = " EUR" if spec.kind == "EUR" else ""
        # Canonical fixed-point rendering; bound text to avoid pathological model field sizes.
        if len(fact.value) > 40:
            return None
        shown = format(value, "f") + suffix
    else:
        valid = spec.statuses if spec.kind == "status" else {"true", "false"}
        if fact.unit is not None or fact.value not in valid:
            return None
        shown = fact.value
    return f"{fact.object_key}: {spec.label} = {shown} [{fact.provenance_class}]."


def render_evidence(output: AssistantOutput) -> AssistantOutput:
    """Called only after legacy re-read and strict protocol validation both passed."""
    lines = [_line(fact) for fact in output.facts]
    if any(line is None for line in lines):
        raise ValueError("unrenderable typed evidence")
    diagnosis = "\n".join(line for line in lines if line is not None)
    if not diagnosis:
        diagnosis = "No verified evidence supplied. Analyst review required."
    draft = output.draft_email
    if draft is not None:
        draft = draft.model_copy(
            update={
                "subject": "Procurement record review",
                "body": "Please confirm the relevant procurement record details.",
            }
        )
    return output.model_copy(
        update={
            "diagnosis": diagnosis,
            "draft_email": draft,
            "missing_information": (
                ["Analyst review required."] if output.missing_information else []
            ),
        }
    )


def protocol_violations(output: AssistantOutput) -> list[Violation]:
    """Require the closed protocol. Unknown narrative cannot be grounded; reject, don't redact."""
    failures: list[Violation] = []

    def reject(code: str, where: str) -> None:
        failures.append(Violation(code, "", where))

    if output.diagnosis != "EVIDENCE_REVIEW":
        reject("EVIDENCE_PROTOCOL_TEXT", "diagnosis")
    ids = [fact.id for fact in output.facts]
    if len(ids) > 8 or sorted(ids) != sorted(output.cited_fact_ids) or len(ids) != len(set(ids)):
        reject("EVIDENCE_PROTOCOL_CITATIONS", "facts")
    if output.proposed_action.params:
        reject("EVIDENCE_PROTOCOL_PARAMS", "proposed_action.params")
    if output.missing_information not in ([], ["ANALYST_REVIEW"]):
        reject("EVIDENCE_PROTOCOL_TEXT", "missing_information")
    if not ids and (
        output.proposed_action.type.value != "NO_ACTION"
        or output.confidence != "LOW"
        or output.missing_information != ["ANALYST_REVIEW"]
        or output.draft_email is not None
    ):
        reject("EVIDENCE_PROTOCOL_ABSTAIN", "facts")
    draft = output.draft_email
    if draft is not None and (
        draft.subject != "RECORD_REVIEW" or draft.body != "REQUEST_CONFIRMATION"
    ):
        reject("EVIDENCE_PROTOCOL_TEXT", "draft_email")
    lines = [_line(fact) for fact in output.facts]
    if any(line is None for line in lines):
        reject("EVIDENCE_PROTOCOL_FIELD", "facts")
    elif sum(len(line) + 1 for line in lines if line is not None) > 1200:
        reject("EVIDENCE_PROTOCOL_LENGTH", "facts")
    return failures


def _ancestors(ctx: ToolContext, key: str) -> set[str]:
    """Case links are read from the ontology, not model assertions."""
    found = {key}
    current = key
    for _ in range(2):
        obj = read_object(ctx, current)
        fields = obj["fields"] if obj else {}
        prefix = current.split(".", 1)[0]
        link = {"inv": "po_item_id", "gr": "po_item_id", "poi": "purchase_order_id"}.get(prefix)
        if link is None:
            break
        parent = fields.get(link, {}).get("value")
        if not isinstance(parent, str) or parent in found:
            break
        found.add(parent)
        current = parent
    return found


def scope_violations(output: AssistantOutput, ctx: ToolContext) -> list[Violation]:
    """Only the subject/its linked line, order or sibling receipt/invoice facts may be shown.
    Merely sharing a purchase order is insufficient for separate line-specific cases.
    """
    subject = ctx.subject_key
    if subject is None:
        return [Violation("EVIDENCE_PROTOCOL_SCOPE", "", "facts")]
    allowed = _ancestors(ctx, subject)
    lines = {key for key in allowed if key.startswith("poi.")}
    failures: list[Violation] = []
    for fact in output.facts:
        if fact.object_key in allowed:
            continue
        path = _ancestors(ctx, fact.object_key)
        if subject in path or lines.intersection(path):
            continue
        failures.append(Violation("EVIDENCE_PROTOCOL_SCOPE", "", "facts"))
    return failures
