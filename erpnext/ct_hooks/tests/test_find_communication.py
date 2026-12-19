"""Host tests for the Communication lookup (ct_hooks/api.py, PHASE_5_PLAN A7).

The method runs inside ERPNext, so frappe is faked here, as test_guard.py fakes it. The lookup is
read-only: it validates the action id with one strict pattern before any query, reads the database
directly, and returns only the name and the modified stamp of the stored Communication, or nothing.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, Final

import pytest

CT_HOOKS_ROOT = Path(__file__).resolve().parents[1]
if str(CT_HOOKS_ROOT) not in sys.path:
    sys.path.insert(0, str(CT_HOOKS_ROOT))

ACTION: Final = "act.ct.7f3c9a1e5b2d4c1a9e7f0a1b2c3d4e5f"
MODIFIED: Final = "2026-12-01 10:00:00.000000"


class FakeValidationError(Exception):
    """Stands in for frappe.ValidationError."""


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state = SimpleNamespace(row=None, calls=[], whitelist=None, module=None)

    def get_value(doctype: str, filters: Any, fieldname: Any, as_dict: bool = False) -> Any:
        state.calls.append((doctype, filters, fieldname, as_dict))
        return state.row

    def whitelist(**kwargs: Any) -> Any:
        state.whitelist = kwargs
        return lambda function: function

    def throw(message: str, exc: type[Exception] = Exception) -> None:
        raise exc(message)

    frappe = ModuleType("frappe")
    frappe.ValidationError = FakeValidationError  # type: ignore[attr-defined]
    frappe.throw = throw  # type: ignore[attr-defined]
    frappe.whitelist = whitelist  # type: ignore[attr-defined]
    frappe.db = SimpleNamespace(get_value=get_value)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    sys.modules.pop("ct_hooks.api", None)
    state.module = importlib.import_module("ct_hooks.api")
    yield state
    sys.modules.pop("ct_hooks.api", None)


def test_the_lookup_is_a_whitelisted_post_method_with_no_guest_access(api: SimpleNamespace) -> None:
    assert api.whitelist == {"methods": ["POST"]}


def test_a_stored_communication_is_returned_by_name_and_modified(api: SimpleNamespace) -> None:
    api.row = {"name": "COMM-0001", "modified": MODIFIED}
    assert api.module.find_communication(ACTION) == {"name": "COMM-0001", "modified": MODIFIED}


def test_the_lookup_filters_on_the_action_id_at_database_level(api: SimpleNamespace) -> None:
    api.module.find_communication(ACTION)
    assert api.calls == [("Communication", {"ct_action_id": ACTION}, ["name", "modified"], True)]


def test_nothing_stored_is_none(api: SimpleNamespace) -> None:
    api.row = None
    assert api.module.find_communication(ACTION) is None


def test_the_answer_carries_only_the_name_and_the_stamp(api: SimpleNamespace) -> None:
    api.row = {"name": "COMM-0001", "modified": MODIFIED, "content": "secret body", "sender": "x"}
    assert set(api.module.find_communication(ACTION)) == {"name", "modified"}


@pytest.mark.parametrize(
    "good",
    ["act.ct.1", ACTION, "act.ct." + "x" * 190, "act.ct.a.b_c@d-e"],
)
def test_a_well_formed_action_id_is_queried(api: SimpleNamespace, good: str) -> None:
    api.module.find_communication(good)
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "act.ct.",
        "ct.1",
        "ACT.CT.1",
        "act.ct.a b",
        "act.ct.a\n",
        "act.ct.a'--",
        "act.ct.a/b",
        "act.ct.a&limit=1",
        "act.ct." + "x" * 191,
        "x" * 300,
    ],
)
def test_an_action_id_outside_the_pattern_is_refused_before_any_query(
    api: SimpleNamespace, bad: str
) -> None:
    with pytest.raises(FakeValidationError) as caught:
        api.module.find_communication(bad)
    assert str(caught.value) == "invalid action id"
    assert "'" not in str(caught.value)
    assert api.calls == []


@pytest.mark.parametrize("bad", [None, 7, ["act.ct.1"]])
def test_a_non_text_action_id_is_refused_before_any_query(api: SimpleNamespace, bad: Any) -> None:
    with pytest.raises(FakeValidationError):
        api.module.find_communication(bad)
    assert api.calls == []
