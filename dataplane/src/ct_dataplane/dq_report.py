"""`make dq-report`: writes the data-quality report as HTML (Phase 1, task 1.7).

Reads raw.manifest, raw.manifest_acl and ops.dead_letter from the local Postgres and writes nothing
to the database. Run `make ingest-demo` first so there is something to report.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path

from ct_dataplane.db import REPO_ROOT, connect, settings
from ct_dataplane.dq import build_report, headline, load_input, render_html
from ct_dataplane.pg import PgExecutor

DEFAULT_OUT = REPO_ROOT / "build" / "dq-report.html"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the data-quality report as HTML.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="HTML file to write")
    args = parser.parse_args(argv)
    with connect(settings()) as conn:
        report = build_report(load_input(PgExecutor(conn)))
    generated = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_html(report, generated), encoding="utf-8")
    for line in headline(report):
        print(line)
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
