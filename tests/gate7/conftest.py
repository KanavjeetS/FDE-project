"""Fixtures for the Gate 7 suite (Phase 7, task 7.12).

The live parts run on the stack that Gate 5 uses: learner1 on ERPNext, and the dev database as the
application login (PG_APP_*). They reuse the Gate 5 fixtures unchanged, so each live test skips with
a reason when the stack, a .env value or the learner1 service key is missing. Nothing here prints
a secret.
"""

from __future__ import annotations

from gate5.conftest import conn, invoices, live  # noqa: F401 - pytest fixtures, reused as they are
