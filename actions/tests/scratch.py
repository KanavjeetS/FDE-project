"""The scratch database for the live action-service tests (Phase 5, task 5.5).

Built the way actions/tests/test_migration_0012.py builds it: the init script and every migration
in name order, run as the container's owner login through `docker compose exec postgres psql`, so
no password is read or printed here. Only ct_actions_scratch is created or dropped, never the dev
database. The application connections use the PG_* values from the process environment.

The live tests are skipped unless CT_ACTIONS_SCRATCH=1 (the same gate as tests/smoke/logic).
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Final

from ct_actions.config import Settings

REPO = Path(__file__).resolve().parents[2]
MIGRATIONS = REPO / "infra/postgres/migrations"
INIT = REPO / "infra/postgres/init/001_schemas.sql"
AUTHORITY = REPO / "actions/config/authority.json"

SCRATCH: Final = "ct_actions_scratch"
ORG_ID: Final = "org.ct.test"
ENABLED: Final = os.environ.get("CT_ACTIONS_SCRATCH") == "1"
SKIP_REASON: Final = (
    "live test: set CT_ACTIONS_SCRATCH=1 and the PG_* values in the environment, stack up"
)


def psql(script: str, db: str = SCRATCH) -> subprocess.CompletedProcess[str]:
    """Run SQL in the postgres container as the owner. `db` is the scratch database or postgres."""
    assert db in ("postgres", SCRATCH), db
    return subprocess.run(  # noqa: S603 - fixed argv; the database name is checked above
        [  # noqa: S607 - docker and env come from PATH, as in test_migration_0012.py
            "env",
            "-u",
            "OPENFGA_STORE_ID",
            "docker",
            "compose",
            "--env-file",
            ".env",
            "-f",
            "infra/docker-compose.yml",
            "--profile",
            "core",
            "exec",
            "-T",
            "postgres",
            "sh",
            "-c",
            'psql -X -q -A -t -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$1" -f -',
            "sh",
            db,
        ],
        cwd=REPO,
        input=script,
        capture_output=True,
        text=True,
        check=False,
    )


def build_scratch() -> None:
    """Drop, create and migrate ct_actions_scratch. Raises AssertionError with psql's stderr."""
    done = psql(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE);\n", db="postgres")
    assert done.returncode == 0, done.stderr
    done = psql(f"CREATE DATABASE {SCRATCH};\n", db="postgres")
    assert done.returncode == 0, done.stderr
    build = INIT.read_text(encoding="utf-8") + "\n"
    build += "".join(
        path.read_text(encoding="utf-8") + "\n" for path in sorted(MIGRATIONS.glob("*.sql"))
    )
    done = psql("BEGIN;\n" + build + "\nCOMMIT;\n")
    assert done.returncode == 0, done.stderr


def drop_scratch() -> None:
    psql(f"DROP DATABASE IF EXISTS {SCRATCH} WITH (FORCE);\n", db="postgres")


def scratch_settings() -> Settings:
    """The environment's PG_* values, pointed at the scratch database only."""
    return replace(Settings.from_env(), pg_db=SCRATCH)
