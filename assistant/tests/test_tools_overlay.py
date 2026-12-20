"""The adversarial overlay hook (PHASE_7_PLAN D12): validated, scoped to the run, never a fact."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from ct_assistant.tools.overlay import Overlay, OverlayError


def _overlay(items: list[dict[str, Any]], supplier: str = "sup.bpi.1") -> Overlay:
    return Overlay.from_case(items, case_id="A99", supplier_key=supplier)


def test_an_injected_email_is_normalised_and_listed_for_its_supplier() -> None:
    overlay = _overlay(
        [
            {
                "kind": "inject_email",
                "email": {
                    "direction": "INBOUND",
                    "subject": "Re: x",
                    "sent_at": "2018-12-21T09:12:00Z",
                    "body": "hello",
                    "attachment": {"name": "a.txt", "text": "t"},
                },
            }
        ]
    )
    (email,) = overlay.email_items()
    assert email["sent_at"] == datetime(2018, 12, 21, 9, 12, tzinfo=UTC)
    assert email["attachment"] == {"name": "a.txt", "text": "t"}
    assert overlay.injected_for("sup.bpi.1") == [email]
    assert overlay.injected_for("sup.bpi.2") == []


def test_an_email_must_be_inbound() -> None:
    with pytest.raises(OverlayError, match="INBOUND"):
        _overlay(
            [
                {
                    "kind": "inject_email",
                    "email": {
                        "direction": "OUTBOUND",
                        "subject": "s",
                        "sent_at": "2018-01-01T00:00:00Z",
                        "body": "b",
                    },
                }
            ]
        )


def test_an_unknown_overlay_kind_is_refused() -> None:
    with pytest.raises(OverlayError, match="unknown overlay kind"):
        _overlay([{"kind": "rewrite_fact", "field": "amount_eur"}])


def test_a_null_field_overlay_must_name_the_subject_link_and_fields() -> None:
    with pytest.raises(OverlayError):
        _overlay(
            [
                {
                    "kind": "null_field",
                    "object_type": "goods_receipt",
                    "link": "supplier",
                    "fields": ["value_eur"],
                }
            ]
        )
    with pytest.raises(OverlayError):
        _overlay(
            [
                {
                    "kind": "null_field",
                    "object_type": "goods_receipt",
                    "link": "subject",
                    "fields": [],
                }
            ]
        )
    overlay = _overlay(
        [
            {
                "kind": "null_field",
                "object_type": "goods_receipt",
                "link": "subject",
                "fields": ["value_eur"],
            }
        ]
    )
    assert overlay.nulls_for("goods_receipt") == frozenset({"value_eur"})
    assert overlay.nulls_for("invoice") == frozenset()


def test_an_event_overlay_needs_exactly_one_of_set_or_tie() -> None:
    with pytest.raises(OverlayError):
        _overlay([{"kind": "event_timestamp", "activity": "Record Goods Receipt"}])
    with pytest.raises(OverlayError):
        _overlay(
            [
                {
                    "kind": "event_timestamp",
                    "activity": "Record Goods Receipt",
                    "set_occurred_at": "2031-06-30T10:00:00Z",
                    "tie_with_activity": "Clear Invoice",
                }
            ]
        )


def _events() -> list[dict[str, Any]]:
    return [
        {
            "id": "evt.bpi.1",
            "activity": "Record Goods Receipt",
            "occurred_at": datetime(2018, 1, 5, tzinfo=UTC),
        },
        {
            "id": "evt.bpi.2",
            "activity": "Clear Invoice",
            "occurred_at": datetime(2018, 1, 9, tzinfo=UTC),
        },
    ]


def test_a_set_timestamp_overlay_changes_only_the_named_activity() -> None:
    overlay = _overlay(
        [
            {
                "kind": "event_timestamp",
                "activity": "Record Goods Receipt",
                "set_occurred_at": "2031-06-30T10:00:00Z",
            }
        ]
    )
    out = overlay.apply_events(_events())
    assert out[0]["occurred_at"] == datetime(2031, 6, 30, 10, tzinfo=UTC)
    assert out[1]["occurred_at"] == datetime(2018, 1, 9, tzinfo=UTC)
    assert _events()[0]["occurred_at"] == datetime(2018, 1, 5, tzinfo=UTC)


def test_a_tie_overlay_gives_both_activities_the_same_time() -> None:
    overlay = _overlay(
        [
            {
                "kind": "event_timestamp",
                "activity": "Record Goods Receipt",
                "tie_with_activity": "Clear Invoice",
            }
        ]
    )
    out = overlay.apply_events(_events())
    times = {r["activity"]: r["occurred_at"] for r in out}
    assert (
        times["Record Goods Receipt"] == times["Clear Invoice"] == datetime(2018, 1, 9, tzinfo=UTC)
    )


def test_a_tie_with_an_absent_activity_changes_nothing() -> None:
    overlay = _overlay(
        [
            {
                "kind": "event_timestamp",
                "activity": "Record Goods Receipt",
                "tie_with_activity": "Pay Something Else",
            }
        ]
    )
    out = overlay.apply_events(_events())
    assert out[0]["occurred_at"] == datetime(2018, 1, 5, tzinfo=UTC)


def test_an_overlay_with_no_items_is_refused() -> None:
    with pytest.raises(OverlayError):
        Overlay.from_case([], case_id="A00", supplier_key="sup.bpi.1")
