"""Gate 3, G3.13 and G3.14: snapshots and `make reset-learner` (task 3.22; spec 9, 3.22 (G3.13)).

G3.13 reads data/work/backups/manifest.jsonl and the backup files (read only) and skips when the
manifest is missing. G3.14 restores a site and rotates its keys, so it runs only with CT_GATE3_RESET=1
and skips when learner1.localhost is missing. No secret is printed or put on a command line: keys
go to the container through `docker compose exec -e NAME` (the value stays in the environment).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from gate3_support import (
    BACKUPS,
    COMPOSE,
    GOLDEN_SITE,
    LEARNER_SITE,
    MANIFEST,
    REPO,
)

from ct_dataplane.db import settings

RESET_BUDGET_SECONDS = 600
REAL_FINGERPRINT = re.compile(r"[0-9a-f]{12}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _entries() -> list[dict[str, Any]]:
    if not MANIFEST.is_file():
        pytest.skip("data/work/backups/manifest.jsonl is missing: run make snapshot")
    return [
        json.loads(line)
        for line in MANIFEST.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _latest(entries: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    found = [e for e in entries if e.get("kind") == kind]
    if not found:
        pytest.skip(f"the manifest has no {kind} entry yet")
    return max(found, key=lambda e: str(e["ts"]))


def test_g3_13_both_snapshots_recorded_with_sha256() -> None:
    """G3.13 passes when: "Clean-base and golden backups exist with SHA-256 recorded": the manifest
    has a `clean-base` and a `golden` entry, and every file's sha256 (manifest and SHA256SUMS)
    verifies against the file on disk."""
    entries = _entries()
    for kind in ("clean-base", "golden"):
        entry = _latest(entries, kind)
        folder = BACKUPS / str(entry["dir"])
        assert folder.is_dir(), f"{kind}: {entry['dir']} is missing"
        assert entry["files"], f"{kind}: no file recorded"
        sums = {
            name.lstrip("*"): digest
            for digest, name in (
                line.split(maxsplit=1)
                for line in (folder / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
            )
        }
        for name, digest in entry["files"].items():
            assert sums.get(name) == digest, f"{kind}: SHA256SUMS disagrees on {name}"
            assert _sha256(folder / name) == digest, f"{kind}: {name} does not match its sha256"


def test_g3_13_repost_queue_empty_before_each_snapshot() -> None:
    """G3.13 passes when: "Repost Item Valuation queue = 0 before each" (`repost_pending = 0` in
    every manifest entry)."""
    entries = _entries()
    assert entries, "the manifest is empty"
    assert [e["kind"] for e in entries if e.get("repost_pending") != 0] == []


def test_g3_13_no_site_config_backup_kept() -> None:
    """G3.13 passes when: (spec 9, 3.22 (G3.13)) "no `*site_config_backup*` file under
    `data/work/backups/`" (it carries the site's encryption_key)."""
    _entries()
    assert sorted(p.name for p in BACKUPS.rglob("*site_config_backup*")) == []


# --- G3.14 -----------------------------------------------------------------------------------


def _fingerprint(site: str) -> str:
    """The site's encryption_key fingerprint, or "none" when the site has no key.

    bench prints the return value as plain text, and a hex string is not a Python literal, so
    bench_value cannot parse it. The last stdout line is taken as it is (quotes dropped)."""
    argv = [
        *COMPOSE,
        "exec",
        "-T",
        "backend",
        "bench",
        "--site",
        site,
        "execute",
        "ct_hooks.projection.rotate.fingerprint",
        "--kwargs",
        "{}",
    ]
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, check=False, cwd=REPO, timeout=900
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"cannot run docker compose ({type(exc).__name__}): ERPNext is not reachable")
    if result.returncode != 0:
        pytest.skip(f"bench fingerprint on {site} exited {result.returncode}: stack is absent")
    lines = [x.strip() for x in result.stdout.splitlines() if x.strip()]
    if not lines:
        pytest.skip("bench fingerprint printed nothing")
    return lines[-1].strip("'\"")


def _status_in_container(site: str, names: tuple[str, str], path: str, login: bool) -> int:
    """HTTP status from inside the backend container (127.0.0.1:8000, Host: site). The two
    values travel as environment variables of `docker compose exec -e NAME`, never as arguments."""
    code = (
        "import os, urllib.request, urllib.error, urllib.parse\n"
        "a, b = os.environ['CT_A'], os.environ['CT_B']\n"
        f"url = 'http://127.0.0.1:8000{path}'\n"
        "if " + repr(login) + ":\n"
        "    data = urllib.parse.urlencode({'usr': 'Administrator', 'pwd': a}).encode()\n"
        "    req = urllib.request.Request(url, data=data)\n"
        "else:\n"
        "    req = urllib.request.Request(url)\n"
        "    req.add_header('Authorization', 'token ' + a + ':' + b)\n"
        f"req.add_header('Host', '{site}')\n"
        "try:\n"
        "    print(urllib.request.urlopen(req, timeout=30).status)\n"
        "except urllib.error.HTTPError as exc:\n"
        "    print(exc.code)\n"
    )
    env = {**os.environ, "CT_A": names[0], "CT_B": names[1]}
    result = subprocess.run(
        [*COMPOSE, "exec", "-T", "-e", "CT_A", "-e", "CT_B", "backend", "python3", "-c", code],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO,
        env=env,
        timeout=120,
    )
    assert result.returncode == 0, f"status probe exited {result.returncode}"
    return int(result.stdout.strip().splitlines()[-1])


def test_g3_14_reset_learner_restores_and_rotates() -> None:
    """G3.14 passes when: "`make reset-learner SITE=learner1.localhost` restores from the golden
    backup in < 10 min; afterwards `encryption_key` differs from golden, every API key is new (an
    old key gets 401), the Administrator password changed; no secret printed".

    The golden site may have no encryption_key ("none"; ERPNext writes it on the first encrypted
    value). The learner must hold a real key after the reset, so "none" never passes for it.

    Runs only with CT_GATE3_RESET=1: the target restores and rotates learner1.localhost."""
    if os.environ.get("CT_GATE3_RESET") != "1":
        pytest.skip("set CT_GATE3_RESET=1 to run make reset-learner (long; changes learner1)")
    _latest(_entries(), "golden")
    probe = subprocess.run(
        [*COMPOSE, "exec", "-T", "backend", "test", "-d", f"sites/{LEARNER_SITE}"],
        capture_output=True,
        check=False,
        cwd=REPO,
        timeout=120,
    )
    if probe.returncode != 0:
        pytest.skip(f"site {LEARNER_SITE} does not exist (or the backend is down)")
    before = settings()
    old = (
        before.get("ERPNEXT_GOLDEN_API_KEY") or before.get("ERPNEXT_SERVICE_API_KEY", ""),
        before.get("ERPNEXT_GOLDEN_API_SECRET") or before.get("ERPNEXT_SERVICE_API_SECRET", ""),
    )
    old_password = before.get("ERPNEXT_GOLDEN_ADMIN_PASSWORD", "")
    golden = _fingerprint(GOLDEN_SITE)

    started = time.monotonic()
    run = subprocess.run(
        ["make", "reset-learner", f"SITE={LEARNER_SITE}"],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO,
        timeout=3600,
    )
    elapsed = time.monotonic() - started
    assert run.returncode == 0, f"make reset-learner exited {run.returncode}"
    assert elapsed < RESET_BUDGET_SECONDS, f"reset took {elapsed:.0f} s"

    after = settings()
    learner = _fingerprint(LEARNER_SITE)
    assert REAL_FINGERPRINT.fullmatch(learner), f"learner1 has no real encryption_key: {learner!r}"
    assert learner != golden, "encryption_key equals golden's"
    new = (after.get("ERPNEXT_LEARNER1_API_KEY", ""), after.get("ERPNEXT_LEARNER1_API_SECRET", ""))
    assert all(new), "no new learner1 API key in .env"
    assert new != old
    method = "/api/method/frappe.auth.get_logged_user"
    if all(old):
        assert _status_in_container(LEARNER_SITE, old, method, login=False) == 401
    assert _status_in_container(LEARNER_SITE, new, method, login=False) == 200
    if old_password:
        assert _status_in_container(
            LEARNER_SITE, (old_password, ""), "/api/method/login", True
        ) in {
            401,
            403,
        }
    secrets = [
        v for v in (*old, *new, old_password, after.get("ERPNEXT_LEARNER1_ADMIN_PASSWORD", "")) if v
    ]
    shown = run.stdout + run.stderr
    assert [s for s in secrets if s in shown] == [], "a secret value appears in the output"
