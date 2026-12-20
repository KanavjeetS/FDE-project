"""Dry-run and static tests for infra/scripts/backup_all.sh and infra/scripts/restore_rehearsal.sh
(Phase 9, task 9.4, PHASE_9_PLAN D7, gate G9.6).

The scripts run with --dry-run here, which prints each command and touches no container, database or
backup set. The config guard of the rehearsal is also tested on saved JSON, so no Docker is needed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKUP = REPO_ROOT / "infra" / "scripts" / "backup_all.sh"
RESTORE = REPO_ROOT / "infra" / "scripts" / "restore_rehearsal.sh"
PROOF = REPO_ROOT / "infra" / "scripts" / "proof_hidden.sh"
SET_DIR = f"{REPO_ROOT}/data/work/backups/full-20261219T000000Z"


def run(
    script: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    for name in ("UPLOAD", "CT_BACKUP_BUCKET", "KEEP", "RESTORE_PROJECT", "GOLDEN_SITE"):
        merged.pop(name, None)
    merged.update(env or {})
    return subprocess.run(
        ["bash", str(script), *args],
        capture_output=True,
        text=True,
        env=merged,
        cwd=REPO_ROOT,
        timeout=60,
        check=False,
    )


def index_of(lines: list[str], needle: str, start: int = 0) -> int:
    for position in range(start, len(lines)):
        if needle in lines[position]:
            return position
    raise AssertionError(f"no line contains {needle!r}")


# ── backup_all.sh ──────────────────────────────────────────────────────────────


def test_backup_parses_as_bash() -> None:
    result = subprocess.run(
        ["bash", "-n", str(BACKUP)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_backup_dump_excludes_trainer_and_never_names_the_marking_copy() -> None:
    result = run(BACKUP, "--dry-run")
    assert result.returncode == 0, result.stderr
    dump = [line for line in result.stdout.splitlines() if "pg_dump" in line]
    assert len(dump) == 1
    assert "pg_dump -Fc --exclude-schema=trainer" in dump[0]
    assert "-d controltower" in dump[0]
    assert "ct_marking" not in result.stdout


def test_backup_counts_ont_tables_and_erp_documents() -> None:
    out = run(BACKUP, "--dry-run").stdout
    assert "table_schema = 'ont'" in out
    get_count = [line for line in out.splitlines() if "frappe.client.get_count" in line]
    assert len(get_count) == 3
    for doctype in ("Purchase Order", "Purchase Invoice", "Purchase Receipt"):
        assert any(doctype in line for line in get_count), doctype


def test_backup_copies_newest_golden_and_clean_base_snapshots() -> None:
    copies = [line for line in run(BACKUP, "--dry-run").stdout.splitlines() if "cp -a" in line]
    assert any("golden" in line for line in copies)
    assert any("clean-base" in line for line in copies)


def test_backup_writes_a_checksum_file_for_the_whole_set() -> None:
    lines = run(BACKUP, "--dry-run").stdout.splitlines()
    checksum = index_of(lines, "SHA256SUMS")
    assert "sha256sum" in lines[checksum]
    assert index_of(lines, "manifest.json") < checksum


def test_backup_is_timed_and_local_by_default() -> None:
    out = run(BACKUP, "--dry-run").stdout
    assert "elapsed_s" in out
    assert "aws " not in out


def test_backup_upload_needs_a_bucket() -> None:
    result = run(BACKUP, "--dry-run", env={"UPLOAD": "1"})
    assert result.returncode == 2
    assert "refused" in result.stderr


def test_backup_upload_copies_only_the_set_to_the_bucket() -> None:
    result = run(BACKUP, "--dry-run", env={"UPLOAD": "1", "CT_BACKUP_BUCKET": "test-bucket"})
    assert result.returncode == 0, result.stderr
    uploads = [line for line in result.stdout.splitlines() if "aws s3 cp" in line]
    assert len(uploads) == 1
    assert "s3://test-bucket/backups/full-" in uploads[0]


def test_backup_upload_must_be_zero_or_one() -> None:
    result = run(BACKUP, "--dry-run", env={"UPLOAD": "yes"})
    assert result.returncode == 2
    assert "UPLOAD" in result.stderr


def test_backup_refuses_unknown_arguments() -> None:
    result = run(BACKUP, "--bogus")
    assert result.returncode == 2
    assert "unknown argument" in result.stderr


def test_backup_upload_guard_refuses_hidden_and_trainer_files() -> None:
    text = BACKUP.read_text(encoding="utf-8")
    assert "answer_key" in text
    assert "hidden" in text
    assert "trainer" in text


# ── restore_rehearsal.sh ───────────────────────────────────────────────────────


def compose_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if "docker compose" in line]


def test_restore_parses_as_bash() -> None:
    result = subprocess.run(
        ["bash", "-n", str(RESTORE)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_restore_refuses_the_dev_project_name() -> None:
    result = run(RESTORE, "--dry-run", SET_DIR, env={"RESTORE_PROJECT": "ct"})
    assert result.returncode == 2
    assert "refused" in result.stderr


def test_restore_refuses_a_project_outside_the_rehearsal_family() -> None:
    result = run(RESTORE, "--dry-run", SET_DIR, env={"RESTORE_PROJECT": "dev"})
    assert result.returncode == 2
    assert "refused" in result.stderr


def test_restore_every_compose_command_targets_the_rehearsal_project() -> None:
    out = run(RESTORE, "--dry-run", SET_DIR).stdout
    lines = compose_lines(out)
    assert len(lines) >= 4  # config, clean start, up, teardown
    for line in lines:
        assert re.search(r"docker compose -p ctrestore( |$)", line), line
    assert not re.search(r"docker compose -p ct( |$)", out)


def test_restore_renames_the_fixed_dev_volumes() -> None:
    # The compose file pins the ERPNext volumes to ct_db_data_v2 and ct_sites_v2; the rehearsal
    # must never reach those names.
    out = run(RESTORE, "--dry-run", SET_DIR).stdout
    assert "name: ctrestore_db_data" in out
    assert "name: ctrestore_sites" in out
    assert "ct_db_data" not in out
    assert "ct_sites" not in out


def test_restore_requires_the_dev_stack_stopped_before_any_compose_step() -> None:
    lines = run(RESTORE, "--dry-run", SET_DIR).stdout.splitlines()
    guard = index_of(lines, "label=com.docker.compose.project=ct")
    first_up = index_of(lines, " up -d")
    assert guard < first_up


def test_restore_checks_checksums_before_starting_anything() -> None:
    lines = run(RESTORE, "--dry-run", SET_DIR).stdout.splitlines()
    assert index_of(lines, "sha256sum --quiet -c SHA256SUMS") < index_of(lines, " up -d")


def test_restore_order_is_postgres_then_erpnext_then_counts() -> None:
    lines = run(RESTORE, "--dry-run", SET_DIR).stdout.splitlines()
    position = index_of(lines, "pg_restore")
    position = index_of(lines, "ont_counts.csv", position)
    position = index_of(lines, "bench --site golden.localhost restore", position)
    for doctype in ("Purchase Order", "Purchase Invoice", "Purchase Receipt"):
        position = index_of(lines, "get_count", position)
        assert doctype in lines[position], lines[position]
        position += 1


def test_restore_budget_is_thirty_minutes_and_is_reported() -> None:
    out = run(RESTORE, "--dry-run", SET_DIR).stdout
    assert "1800" in out
    assert "elapsed_s" in out


def test_restore_tears_down_only_the_rehearsal_project() -> None:
    out = run(RESTORE, "--dry-run", SET_DIR).stdout
    downs = [line for line in compose_lines(out) if " down -v" in line]
    assert len(downs) == 2  # a clean start, and the teardown after a pass
    assert all("-p ctrestore" in line for line in downs)


def test_restore_keep_one_keeps_the_rehearsal_stack() -> None:
    out = run(RESTORE, "--dry-run", SET_DIR, env={"KEEP": "1"}).stdout
    downs = [line for line in compose_lines(out) if " down -v" in line]
    assert len(downs) == 1


def test_restore_never_runs_the_dev_site_script_or_writes_env() -> None:
    # new_site.sh and env_set.py write the dev project and .env; the rehearsal does neither.
    out = run(RESTORE, "--dry-run", SET_DIR).stdout
    text = RESTORE.read_text(encoding="utf-8")
    assert "new_site.sh" not in out
    assert "new_site.sh" not in text
    assert "env_set.py" not in text


def test_restore_restores_the_golden_set_under_its_container_path() -> None:
    out = run(RESTORE, "--dry-run", SET_DIR).stdout
    assert "/ct/backups/full-20261219T000000Z/golden/" in out
    assert "--force" in out


def test_restore_refuses_a_backup_set_outside_data_work_backups() -> None:
    result = run(RESTORE, "--dry-run", "/srv/elsewhere/full-20261219T000000Z")
    assert result.returncode == 2
    assert "refused" in result.stderr


def test_restore_real_run_refuses_the_dev_project_before_any_docker_call() -> None:
    # Real mode, but the project check fails first: nothing is started, and the exit status is kept.
    result = run(RESTORE, SET_DIR, env={"RESTORE_PROJECT": "ct"})
    assert result.returncode == 2
    assert "docker" not in result.stdout


def test_proof_real_run_refuses_a_bad_keep_before_any_docker_call() -> None:
    result = run(PROOF, env={"KEEP": "yes"})
    assert result.returncode == 2
    assert "KEEP" in result.stderr


def test_restore_refuses_unknown_arguments() -> None:
    result = run(RESTORE, "--bogus")
    assert result.returncode == 2
    assert "unknown argument" in result.stderr


def write_config(tmp_path: Path, config: Mapping[str, object]) -> Path:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def test_config_guard_accepts_only_rehearsal_volumes(tmp_path: Path) -> None:
    config = {
        "name": "ctrestore",
        "volumes": {
            "pg_data": {},
            "db_data": {"name": "ctrestore_db_data"},
            "sites": {"name": "ctrestore_sites"},
        },
    }
    result = run(RESTORE, "--validate-config", str(write_config(tmp_path, config)))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("dev_name", ["ct_db_data_v2", "ct_db_data", "ct_sites_v2", "ct_sites"])
def test_config_guard_refuses_dev_volume_names(tmp_path: Path, dev_name: str) -> None:
    config = {"name": "ctrestore", "volumes": {"db_data": {"name": dev_name}}}
    result = run(RESTORE, "--validate-config", str(write_config(tmp_path, config)))
    assert result.returncode == 3
    assert "config guard" in result.stderr


def test_config_guard_refuses_a_default_name_outside_the_project(tmp_path: Path) -> None:
    config = {"name": "ctrestore", "volumes": {"pg_data": {"name": "ct_pg_data"}}}
    result = run(RESTORE, "--validate-config", str(write_config(tmp_path, config)))
    assert result.returncode == 3


def test_config_guard_refuses_a_rendered_dev_project(tmp_path: Path) -> None:
    config = {"name": "ct", "volumes": {"pg_data": {}}}
    result = run(RESTORE, "--validate-config", str(write_config(tmp_path, config)))
    assert result.returncode == 3


def test_config_guard_refuses_an_unreadable_file(tmp_path: Path) -> None:
    result = run(RESTORE, "--validate-config", str(tmp_path / "missing.json"))
    assert result.returncode == 3


def test_config_guard_needs_a_file() -> None:
    result = run(RESTORE, "--validate-config")
    assert result.returncode == 2
