"""Static and dry-run tests for infra/scripts/proof_hidden.sh (Phase 9, task 9.1, PHASE_9_PLAN D6).

The script runs only with --dry-run here: it prints every command it would run and touches no
database, container or trainer file. Nothing is planted and no answer key is read.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "infra" / "scripts" / "proof_hidden.sh"
DRY_DB_BYTES = "1000000000"  # 1 GB: well under the free space of any machine that runs the proof


def run_script(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    merged.pop("KEEP", None)
    merged.pop("DRY_RUN_DB_BYTES", None)
    merged["DRY_RUN_DB_BYTES"] = DRY_DB_BYTES
    merged["DRY_RUN_FREE_BYTES"] = str(25 * 1024**3)
    merged.update(env or {})
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=merged,
        cwd=REPO_ROOT,
        timeout=60,
        check=False,
    )


def dry(env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return run_script("--dry-run", env=env)


def index_of(lines: list[str], needle: str, start: int = 0) -> int:
    for position in range(start, len(lines)):
        if needle in lines[position]:
            return position
    raise AssertionError(f"no line contains {needle!r}")


def test_script_parses_as_bash() -> None:
    result = subprocess.run(
        ["bash", "-n", str(SCRIPT)], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_dry_run_order_is_create_plant_score_drop() -> None:
    result = dry()
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    position = 0
    for needle in (
        "CREATE DATABASE ct_marking TEMPLATE controltower",
        "ct_trainer.run apply --set hidden --dsn-env CT_MARKING_DB",
        "ct_trainer.run check --set hidden --dsn-env CT_MARKING_DB",
        "ct_trainer.run key --set hidden --dsn-env CT_MARKING_DB",
        "ct_logic.run --as-of end --resolve-entities false",
        "ct_logic.run --as-of end --export",
        "ct_trainer.score --export",
        "DROP DATABASE IF EXISTS ct_marking",
    ):
        position = index_of(lines, needle, position) + 1


def test_hidden_steps_touch_only_the_marking_copy() -> None:
    result = dry()
    assert result.returncode == 0, result.stderr
    for line in result.stdout.splitlines():
        if "--set hidden" in line or "ct_logic.run" in line or "ct_trainer.score" in line:
            assert "PG_DB=controltower" not in line, line
            assert "CT_MARKING_DB" in line or "PG_DB=ct_marking" in line, line
    assert "--set hidden" in result.stdout


def test_no_public_set_writes_and_no_rule_writes() -> None:
    result = dry()
    assert "--set public" not in result.stdout
    script = SCRIPT.read_text(encoding="utf-8")
    assert "--set public" not in script
    assert "answer_key.json" not in script  # the public key is never touched by this script
    assert "sed -i" not in script


def test_logic_runs_cover_noer_and_a_labels() -> None:
    lines = dry().stdout.splitlines()
    logic = [line for line in lines if "ct_logic.run" in line]
    assert len(logic) == 2
    noer = [line for line in logic if "--resolve-entities false" in line]
    a_run = [line for line in logic if "--resolve-entities" not in line]
    assert len(noer) == 1 and len(a_run) == 1
    scores = [line for line in lines if "ct_trainer.score" in line]
    assert any("--label noer" in line for line in scores)
    assert any("--label a" in line for line in scores)


def test_score_reads_the_hidden_key_and_the_marking_copy() -> None:
    # The scorer resolves case scopes with one read; PG_DB must name the marking copy so the
    # hidden targets (which exist only there) resolve, and the key must be the hidden key.
    scores = [line for line in dry().stdout.splitlines() if "ct_trainer.score" in line]
    assert len(scores) == 2
    for line in scores:
        assert "PG_DB=ct_marking" in line, line
        assert "PG_DB=controltower" not in line, line
        assert "--as-of end" in line, line
        assert "trainer/answer_key_hidden.json" in line, line


def test_run_records_are_renamed_to_proof_hidden() -> None:
    out = dry().stdout
    assert "gate4-end-<sha8>.json" in out
    assert "proof-hidden-<sha8>.json" in out


def test_drops_the_marking_copy_by_default() -> None:
    result = dry()
    assert "DROP DATABASE IF EXISTS ct_marking WITH (FORCE)" in result.stdout
    assert "kept" not in result.stdout


def test_keep_one_keeps_the_marking_copy() -> None:
    result = dry({"KEEP": "1"})
    assert result.returncode == 0, result.stderr
    assert "psql postgres: DROP DATABASE" not in result.stdout
    assert "kept ct_marking" in result.stdout


def test_keep_must_be_zero_or_one() -> None:
    result = dry({"KEEP": "yes"})
    assert result.returncode == 2
    assert "KEEP" in result.stderr


def test_refuses_when_the_disk_cannot_hold_the_copy() -> None:
    # Free space must cover the database size plus 15 GB; a 1 PB database never fits.
    result = dry({"DRY_RUN_DB_BYTES": str(10**15)})
    assert result.returncode == 3
    assert "refused" in result.stderr
    assert "CREATE DATABASE" not in result.stdout


def test_proceeds_when_the_disk_can_hold_the_copy() -> None:
    result = dry({"DRY_RUN_DB_BYTES": "1000"})
    assert result.returncode == 0, result.stderr


def test_unknown_argument_is_rejected() -> None:
    result = run_script("--bogus")
    assert result.returncode == 2
    assert "unknown argument" in result.stderr


def test_no_cloud_or_remote_tools_in_the_script() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    for forbidden in ("aws ", "gh ", "curl ", "s3://", "git push"):
        assert forbidden not in script, forbidden


def test_output_carries_no_case_detail() -> None:
    # --show prints case ids; the proof run prints counts only.
    assert " --show" not in dry().stdout
    assert "cat " not in SCRIPT.read_text(encoding="utf-8")


def test_refuses_the_learner_database_for_any_hidden_write() -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    assert 'MARKING_DB="ct_marking"' in script
    assert 'LEARNER_DB="controltower"' in script
    assert "refuse_learner_name" in script
