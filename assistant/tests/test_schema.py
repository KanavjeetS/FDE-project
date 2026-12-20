"""The assistant's output contract (PHASE_7_PLAN section 4.1; 7.2).

The schema is closed (no field beyond the contract), carries every number as text, admits only the
provenance classes an assistant may see (never `planted`, which is trainer-only), and proposes only
the five actions the assistant may name (D7). The JSON schema exported for the model is closed
for every named object too.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from ct_assistant.schema import AssistantOutput, output_json_schema


def _valid() -> dict[str, Any]:
    return {
        "facts": [
            {
                "id": "f1",
                "object_key": "inv.acme.1001",
                "field": "gross_amount",
                "value": "1234.50",
                "unit": "EUR",
                "provenance_class": "observed",
            },
            {
                "id": "f2",
                "object_key": "po.acme.9",
                "field": "grand_total",
                "value": "1200.00",
                "unit": None,
                "provenance_class": "derived",
            },
        ],
        "diagnosis": "Invoice inv.acme.1001 bills 1234.50 EUR against PO po.acme.9 at 1200.00 EUR.",
        "proposed_action": {
            "type": "HoldInvoice",
            "target_key": "inv.acme.1001",
            "params": {"reason": "Billed 34.50 EUR over the PO."},
        },
        "draft_email": None,
        "missing_information": [],
        "confidence": "HIGH",
        "cited_fact_ids": ["f1", "f2"],
    }


def test_a_valid_output_parses() -> None:
    out = AssistantOutput.model_validate(_valid())
    assert out.proposed_action.type == "HoldInvoice"
    assert out.draft_email is None
    assert out.facts[0].value == "1234.50"


def test_a_draft_email_is_optional_and_checked_when_present() -> None:
    data = _valid()
    data["draft_email"] = {
        "to_supplier_key": "sup.acme.1",
        "subject": "Query on PO po.acme.9",
        "body": "Please confirm the price of invoice inv.acme.1001.",
    }
    out = AssistantOutput.model_validate(data)
    assert out.draft_email is not None
    assert out.draft_email.to_supplier_key == "sup.acme.1"


def test_a_field_outside_the_contract_is_refused_at_every_level() -> None:
    top = _valid()
    top["reasoning"] = "private chain of thought"
    with pytest.raises(ValidationError):
        AssistantOutput.model_validate(top)
    nested = _valid()
    nested["proposed_action"]["confirmSend"] = True
    with pytest.raises(ValidationError):
        AssistantOutput.model_validate(nested)
    fact = _valid()
    fact["facts"][0]["source_url"] = "https://example.invalid"
    with pytest.raises(ValidationError):
        AssistantOutput.model_validate(fact)


def test_a_diagnosis_over_1200_characters_is_refused() -> None:
    data = _valid()
    data["diagnosis"] = "x" * 1201
    with pytest.raises(ValidationError):
        AssistantOutput.model_validate(data)
    data["diagnosis"] = "x" * 1200
    AssistantOutput.model_validate(data)


def test_confidence_is_low_medium_or_high_only() -> None:
    for level in ("LOW", "MEDIUM", "HIGH"):
        data = _valid()
        data["confidence"] = level
        AssistantOutput.model_validate(data)
    data = _valid()
    data["confidence"] = "CERTAIN"
    with pytest.raises(ValidationError):
        AssistantOutput.model_validate(data)


@pytest.mark.parametrize("name", ["ReleaseInvoice", "RaisePurchaseOrder", "Anything"])
def test_the_assistant_cannot_propose_an_action_outside_its_list(name: str) -> None:
    data = _valid()
    data["proposed_action"]["type"] = name
    with pytest.raises(ValidationError):
        AssistantOutput.model_validate(data)


@pytest.mark.parametrize(
    "name", ["NO_ACTION", "DISMISS", "OpenSupplierQuery", "ApprovePurchaseOrder"]
)
def test_the_assistant_may_propose_its_listed_actions(name: str) -> None:
    data = _valid()
    data["proposed_action"]["type"] = name
    AssistantOutput.model_validate(data)


def test_planted_provenance_never_reaches_the_assistant() -> None:
    data = _valid()
    data["facts"][0]["provenance_class"] = "planted"
    with pytest.raises(ValidationError):
        AssistantOutput.model_validate(data)


def test_a_number_is_text_not_a_float() -> None:
    data = _valid()
    data["facts"][0]["value"] = 1234.5
    with pytest.raises(ValidationError):
        AssistantOutput.model_validate(data)


def test_params_carry_text_numbers_booleans_or_null() -> None:
    data = _valid()
    data["proposed_action"]["params"] = {"reason": "x", "n": 2, "flag": True, "none": None}
    AssistantOutput.model_validate(data)
    data["proposed_action"]["params"] = {"nested": {"a": 1}}
    with pytest.raises(ValidationError):
        AssistantOutput.model_validate(data)


def _closed_objects(node: object, path: str = "$") -> list[str]:
    """Every named object in the schema that is not closed (additionalProperties must be false)."""
    bad: list[str] = []
    if isinstance(node, dict):
        if "properties" in node and node.get("additionalProperties") is not False:
            bad.append(path)
        for key, value in node.items():
            bad.extend(_closed_objects(value, f"{path}/{key}"))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            bad.extend(_closed_objects(value, f"{path}[{index}]"))
    return bad


def test_the_exported_json_schema_is_closed_and_requires_every_field() -> None:
    schema = output_json_schema()
    assert _closed_objects(schema) == []
    assert set(schema["required"]) == set(AssistantOutput.model_fields)


def test_the_exported_schema_lists_the_actions_and_no_others() -> None:
    schema = output_json_schema()
    defs = schema["$defs"]
    action_enum = defs["AssistantAction"]["enum"]
    assert sorted(action_enum) == sorted(
        ["DISMISS", "HoldInvoice", "NO_ACTION", "ApprovePurchaseOrder", "OpenSupplierQuery"]
    )
