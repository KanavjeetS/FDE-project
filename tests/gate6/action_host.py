"""Runs the action service or the outbox worker on the host for Gate 6, against learner1.

`python -m tests.gate6.action_host api|worker`. The same code as `python -m ct_actions.api` and
`python -m ct_actions.worker`, with two differences the gate needs:

- ERPNext is reached through the backend container (the Gate 5 ExecTransport). The host cannot reach
  learner1 by name, and the frontend proxy would answer with the default site.
- The service key is learner1's service user (ERPNEXT_LEARNER1_API_KEY and _SECRET), as the Gate 5
  suite uses it, instead of the empty ERPNEXT_SERVICE_* pair.

Nothing here prints a secret. The gate script starts it in the background and stops it on exit.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import Final

import uvicorn

from ct_actions.config import Settings
from ct_actions.erp import ErpClient

from .support import container_id, owner_connection, read_settings

HOST: Final[str] = "127.0.0.1"
# 8099 belongs to the Phase 0 mock-actions container, so the gate's service uses its own port.
PORT: Final[int] = int(os.environ.get("GATE6_ACTIONS_PORT", "8098"))
log = logging.getLogger("gate6.action_host")


def _learner1(container: str) -> tuple[Settings, ErpClient]:
    """The application settings and the ERPNext client, both as learner1's service user."""
    from gate5.gate5_support import erp_client, settings_for

    env = read_settings()
    cfg = settings_for(env)
    return cfg, erp_client(cfg, container)


def _first_org(raw: str) -> str:
    ids = [part.strip() for part in raw.split(",") if part.strip()]
    if not ids:
        raise SystemExit("CT_ORG_IDS is not set (the actions are written for its first entry)")
    return ids[0]


def _organisation(configured: str) -> str:
    """The organisation the actions are written for, as Gate 5 picks it: the configured one when
    the database holds it, else the one owning most purchase orders (ont.action has a foreign key
    to ont.organization; the .env.example default org.ct.fixture is not in the dev data)."""
    with owner_connection(read_settings()) as owner:
        present = {str(row[0]) for row in owner.execute("SELECT id FROM ont.organization")}
        if configured in present:
            return configured
        owning = owner.execute(
            "SELECT org_id FROM ont.purchase_order GROUP BY org_id ORDER BY count(*) DESC LIMIT 1"
        ).fetchone()
    if owning is None:
        raise SystemExit("the dev database holds no organisation for the actions")
    log.warning(
        "CT_ORG_IDS first entry %s is not in ont.organization; using %s", configured, owning[0]
    )
    return str(owning[0])


def serve_api() -> int:
    from ct_actions.api import create_app
    from ct_actions.catalogue import REGISTRY
    from ct_actions.db import connect_actions

    cfg, erp = _learner1(container_id())
    org_id = _organisation(_first_org(read_settings().get("CT_ORG_IDS", "")))
    with erp:
        app = create_app(
            cfg,
            conn_factory=lambda: connect_actions(cfg),
            erp=erp,
            registry=REGISTRY,
            org_id=org_id,
        )
        uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
    return 0


def serve_worker() -> int:
    from ct_actions import worker
    from ct_actions.catalogue import REGISTRY
    from ct_actions.db import connect_actions

    cfg, erp = _learner1(container_id())
    conn = None
    with erp:
        while True:
            handled = 0
            try:
                if conn is None:
                    conn = connect_actions(cfg)
                handled = worker.run_once(conn, erp, REGISTRY, lease_s=cfg.lease_s)
            except Exception as exc:
                log.error("worker pass failed: %s", type(exc).__name__)
                if conn is not None:
                    conn.close()
                conn = None
            if handled == 0:
                time.sleep(cfg.worker_poll_s)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args == ["api"]:
        return serve_api()
    if args == ["worker"]:
        return serve_worker()
    print("usage: python -m tests.gate6.action_host api|worker", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
