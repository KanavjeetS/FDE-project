"""The catalogue registry: one SPEC per ActionType, and the only action needing confirmation."""

from ct_actions.authority import ActionType
from ct_actions.catalogue import REGISTRY


def test_registry_covers_every_action_type_exactly_once() -> None:
    assert set(REGISTRY) == set(ActionType)
    assert len(REGISTRY) == len(ActionType) == 8


def test_each_spec_is_keyed_by_its_own_action_type() -> None:
    for action_type, spec in REGISTRY.items():
        assert spec.action_type is action_type


def test_every_catalogue_action_writes_to_erpnext() -> None:
    assert all(spec.writes_erpnext for spec in REGISTRY.values())


def test_only_supplier_query_needs_explicit_confirmation() -> None:
    confirmed = {
        action_type
        for action_type, spec in REGISTRY.items()
        if getattr(spec, "requires_confirmation", False)
    }
    assert confirmed == {ActionType.SUPPLIER_QUERY}
