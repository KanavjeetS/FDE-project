"""Live checks against a scratch database. Skipped unless CT_SCRATCH_DSN names one.

The check is read-only: it confirms that the three activity names used by the adversarial cases
exist in ont.process_event. It never runs against the dev or golden database.
"""

from __future__ import annotations

import os

import pytest

ACTIVITY_NAMES = ("Record Invoice Receipt", "Record Goods Receipt", "Clear Invoice")
SCRATCH_DSN = os.environ.get("CT_SCRATCH_DSN", "")


@pytest.mark.skipif(not SCRATCH_DSN, reason="CT_SCRATCH_DSN is not set")
def test_the_adversarial_activity_names_exist_in_the_scratch_ontology() -> None:
    import psycopg

    with psycopg.connect(SCRATCH_DSN, read_only=True) as conn:
        rows = conn.execute(
            "SELECT DISTINCT activity FROM ont.process_event WHERE activity = ANY(%s)",
            (list(ACTIVITY_NAMES),),
        ).fetchall()
    found = {str(row[0]) for row in rows}
    assert found == set(ACTIVITY_NAMES)
