"""Fail a hosted native run if tests skipped or timing observations are absent; no SLO claim."""

from __future__ import annotations

import json
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def main(args: list[str]) -> None:
    mode, path, label = args
    if mode == "junit":
        # Local pytest-generated XML only; reject an empty report, skips, errors and failures.
        root = ET.parse(path).getroot()  # noqa: S314
        cases = list(root.iter("testcase"))
        expected = {
            "dispatch": {
                "test_native_rejection_wins_before_reservation",
                "test_native_approval_reservation_wins_and_reject_cannot_commit",
                "test_native_lost_reply_and_human_identical_retry_reconcile",
                "test_native_dispatch_intent_cannot_be_rewritten",
                "test_native_feedback_write_failure_rolls_back_and_reconciles",
                "test_native_authoritative_refusal_is_distinct_from_rejected",
                "test_native_wire_identity_with_actual_action_asgi_and_loopback",
            },
            "2": {
                "test_legacy_epoch_scopes_and_inflight_invalidation",
                "test_two_overlapping_writers_publish_one_answer",
            },
            "1": {"test_mixed_scope_exact_lookup_latency"},
            "6": {
                "test_signed_http_ask_uses_real_cache_role_view_and_audit[asyncio]",
                "test_one_connection_never_retains_prior_scope_or_session_state",
                "test_transaction_exception_and_cancellation_roll_back[ValueError]",
                "test_transaction_exception_and_cancellation_roll_back[CancelledError]",
                "test_waiting_clients_are_bounded_and_shutdown_returns_no_session",
                "test_a_broken_connection_is_not_returned_to_the_next_caller",
            },
        }[label]
        actual = {case.get("name") for case in cases}
        if (
            actual != expected
            or len(cases) != len(expected)
            or any(
                case.find(status) is not None
                for case in cases
                for status in ("skipped", "failure", "error")
            )
        ):
            raise ValueError(
                f"invalid native proof: expected {len(expected)} executed named cases ({label})"
            )
        return
    if mode != "timings":
        raise ValueError("expected junit or timings")
    lines = [line for line in Path(path).read_text().splitlines() if line.startswith('{"engine"')]
    if len(lines) != 1:
        raise ValueError("missing or ambiguous timing receipt")
    data = json.loads(lines[0])
    if data["seed"] != 23841 or data["unit"] != "ns" or len(data["rounds"]) != 3:
        raise ValueError("unexpected benchmark protocol")
    for arm, size in (("hit", 256), ("miss", 64)):
        samples: list[int] = []
        for row in data["rounds"]:
            batch = row[arm]
            if len(batch) != size or not all(type(v) is int and v > 0 for v in batch):
                raise ValueError(f"incomplete {arm} timing observations")
            samples.extend(batch)
        samples.sort()
        median = samples[math.ceil(0.5 * len(samples)) - 1] / 1e6
        p95 = samples[math.ceil(0.95 * len(samples)) - 1] / 1e6
        print(f"- {label}: {arm}, n={len(samples)}, p50={median:.3f} ms, p95={p95:.3f} ms")


if __name__ == "__main__":
    main(sys.argv[1:])
