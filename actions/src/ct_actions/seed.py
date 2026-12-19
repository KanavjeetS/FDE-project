"""Load actions/config/authority.json into ops.action_authority (PHASE_5_PLAN A4).

The application role has SELECT only on the authority table, so the seed runs as the owner login
(`python -m ct_actions.seed`). The file is validated first, by the loader the service uses:
a bad file changes nothing. Then every person in the file is upserted and every row not in the file
is removed, in one transaction, so a second run changes nothing.
"""

from __future__ import annotations

import argparse
import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import psycopg

from ct_actions.authority import load_persons
from ct_actions.config import Settings
from ct_actions.db import connect_owner

Connection = psycopg.Connection[tuple[object, ...]]
DEFAULT_PATH: Final = Path(__file__).resolve().parents[2] / "config" / "authority.json"
log = logging.getLogger("ct_actions.seed")


def seed_authority(conn: Connection, path: Path) -> int:
    """Make ops.action_authority match the file. Returns the number of persons loaded."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    persons = load_persons(raw)  # raises ValueError on any bad entry, before anything is written
    with conn.transaction():
        for person in persons.values():
            conn.execute(
                "INSERT INTO ops.action_authority (user_code, roles, limit_eur, enabled)"
                " VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (user_code) DO UPDATE SET roles = EXCLUDED.roles,"
                " limit_eur = EXCLUDED.limit_eur, enabled = EXCLUDED.enabled",
                (
                    person.name,
                    sorted(role.value for role in person.roles),
                    person.limit_eur,
                    person.enabled,
                ),
            )
        conn.execute(
            "DELETE FROM ops.action_authority WHERE NOT (user_code = ANY(%s::text[]))",
            (list(persons),),
        )
    return len(persons)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ct_actions.seed")
    parser.add_argument("--file", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    conn = connect_owner(Settings.from_env())
    try:
        loaded = seed_authority(conn, args.file)
    finally:
        conn.close()
    log.info("authority seeded with %s persons", loaded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
