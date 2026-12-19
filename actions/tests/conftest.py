"""Live fixture: the scratch database, built once per module and dropped after.

Skipped unless CT_ACTIONS_SCRATCH=1, because it needs a running stack and the PG_* values in the
environment. The organisation and the authority table are loaded as the owner login, as the
seed does in production.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from scratch import AUTHORITY, ORG_ID, build_scratch, drop_scratch, scratch_settings

from ct_actions.config import Settings
from ct_actions.db import connect_owner
from ct_actions.seed import seed_authority


@pytest.fixture(scope="module")
def live_settings() -> Iterator[Settings]:
    settings = scratch_settings()
    build_scratch()
    try:
        owner = connect_owner(settings)
        try:
            owner.execute(
                "INSERT INTO ont.organization (id, _src_system, _src_record_id, _load_id,"
                " _loaded_at, _ont_hash, name) VALUES (%s, 'ct', 'org-test', 'load-test', now(),"
                " repeat('a', 64), 'Test org') ON CONFLICT DO NOTHING",
                (ORG_ID,),
            )
            seed_authority(owner, AUTHORITY)
            owner.commit()
        finally:
            owner.close()
        yield replace(settings)
    finally:
        drop_scratch()
