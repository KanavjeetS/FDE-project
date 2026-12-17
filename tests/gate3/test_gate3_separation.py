"""Gate 3, G3.12: planting separation (task 3.22; spec 4.8, 3.22 (G3.12); ADR-17 item 3).

Read only. The trainer schema is read with the owner login (the only login besides ct_trainer_login
that can); `git ls-files` and `git grep` look at tracked files of both repositories.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import psycopg
import psycopg.errors
import pytest
from gate3_support import REPO, Conn, one, provenance_triples, rows

OPEN_FOUNDRY = REPO / "platform" / "open-foundry"
FORBIDDEN_PATH = re.compile(r"(^|/)trainer/|answer_key|plant_seed|planted_value|ct_trainer")
ALLOWED_PATHS = frozenset(
    {
        "infra/postgres/migrations/0009_trainer.sql",
        "tests/test_no_trainer_files.py",
        "tests/smoke/test_trainer_schema_live.py",
        ".gitleaks.toml",
    }
)
ALLOWED_PREFIXES = ("docs/",)
# Split literals: this file must not contain the patterns it looks for.
SEED_ASSIGNMENTS = (
    "CT_PLANT_SEED_(PUBLIC|HIDDEN)" + "=" + r"\S",
    "CT_SYNTH_SEED" + "=" + r"\S",
)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False)


def _tracked(repo: Path) -> list[str]:
    if not repo.is_dir():
        pytest.skip(f"{repo.name} is not checked out")
    result = _git(repo, "ls-files", "-z")
    if result.returncode != 0:
        pytest.skip(f"{repo.name} is not a git repository")
    return [p for p in result.stdout.decode("utf-8").split("\0") if p]


@pytest.fixture
def trainer(owner: Conn) -> Conn:
    if not one(owner, "SELECT to_regclass('trainer.planted_case') IS NOT NULL"):
        pytest.skip("schema trainer does not exist: run make db-migrate and make plant")
    if one(owner, "SELECT count(*) FROM trainer.planted_case") == 0:
        pytest.skip("nothing is planted yet: run make plant")
    return owner


def test_g3_12_public_set_present(trainer: Conn) -> None:
    """G3.12 passes when: "Public set 24 planted + 20 controls (or the D8 count) present in the
    learner data". Amended by ADR-17 item 3 and spec 4.8 (8): the public set has 30 planted
    cases + 20 controls (50 of 50 chosen). Every recorded planted row is present in ont."""
    kinds = dict(
        rows(
            trainer,
            "SELECT kind, count(*) FROM trainer.planted_case WHERE set_name = 'public' GROUP BY 1",
        )
    )
    assert kinds == {"planted": 30, "control": 20}
    missing = 0
    for table, key in rows(
        trainer,
        "SELECT DISTINCT table_name, object_key FROM trainer.planted_value "
        "WHERE set_name = 'public' AND table_name <> 'ont.event_object'",
    ):
        short = str(table).removeprefix("ont.")
        if not re.fullmatch(r"[a-z_]+", short):
            pytest.fail(f"unexpected planted table name {table!r}")
        present = one(
            trainer,
            f"SELECT count(*) FROM ont.{short} WHERE id = %s",  # noqa: S608
            (key,),
        )
        missing += 0 if present == 1 else 1
    assert missing == 0, f"{missing} planted rows are not in ont"


def test_g3_12_hidden_set_not_in_learner_data(trainer: Conn) -> None:
    """G3.12 passes when: (spec 4.8 (4)) `count(*) FROM trainer.planted_value WHERE set_name =
    'hidden'` = 0 on the learner database."""
    assert one(trainer, "SELECT count(*) FROM trainer.planted_value WHERE set_name = 'hidden'") == 0
    assert one(trainer, "SELECT count(*) FROM trainer.planted_case WHERE set_name = 'hidden'") == 0


@pytest.mark.parametrize("repo", [REPO, OPEN_FOUNDRY], ids=["learner", "open-foundry"])
def test_g3_12_no_answer_key_or_trainer_path_tracked(repo: Path) -> None:
    """G3.12 passes when: "`git ls-files` in both repos contains no `answer_key*`, no planting
    seed and no `trainer/` path"."""
    offenders = [
        p
        for p in _tracked(repo)
        if FORBIDDEN_PATH.search(p)
        and p not in ALLOWED_PATHS
        and not p.startswith(ALLOWED_PREFIXES)
    ]
    assert offenders == []


@pytest.mark.parametrize("repo", [REPO, OPEN_FOUNDRY], ids=["learner", "open-foundry"])
@pytest.mark.parametrize("pattern", SEED_ASSIGNMENTS)
def test_g3_12_no_seed_assignment_tracked(repo: Path, pattern: str) -> None:
    """G3.12 passes when: "`git ls-files` in both repos contains ... no planting seed" (no tracked
    file assigns a value to a seed variable). Only file names would be shown."""
    _tracked(repo)
    result = _git(repo, "grep", "-l", "-E", pattern)
    assert result.returncode == 1, f"seed assignment found in: {result.stdout.decode('utf-8')}"


def test_g3_12_ct_app_cannot_read_trainer(app: Conn) -> None:
    """G3.12 passes when: "`ct_app` cannot read schema `trainer`" (no USAGE, and a select is
    refused after SET ROLE to every role it may take)."""
    assert one(app, "SELECT has_schema_privilege(current_user, 'trainer', 'USAGE')") is False
    for role in ("ct_loader", "ct_bridge", "ct_ingest"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), app.transaction():
            app.execute(f"SET LOCAL ROLE {role}")
            app.execute("SELECT 1 FROM trainer.planted_value")


def test_g3_12_planted_value_class_equals_catalog_class(trainer: Conn) -> None:
    """G3.12 passes when: "a planted value's catalog class equals the property's class (DESIGN
    section 4)": the planter did not touch the catalog, so each planted column's class in
    ont.property equals its class in packs/p2p/provenance.yaml, and a planted row carries the
    `_src_system` of unplanted rows of its table."""
    classes = {(t, c): k for t, c, k in provenance_triples()}
    wrong: list[str] = []
    for table, column in rows(
        trainer,
        "SELECT DISTINCT table_name, column_name FROM trainer.planted_value "
        "WHERE set_name = 'public' AND op = 'update'",
    ):
        short = str(table).removeprefix("ont.")
        live = one(
            trainer,
            "SELECT provenance_class FROM ont.property WHERE object_type = %s AND name = %s",
            (short, column),
        )
        if live != classes.get((short, str(column))):
            wrong.append(f"{short}.{column}")
    assert wrong == []
    for table in ("invoice", "goods_receipt", "payment", "purchase_order", "purchase_requisition"):
        planted = {
            r[0]
            for r in rows(
                trainer,
                f"SELECT DISTINCT t._src_system FROM ont.{table} AS t "  # noqa: S608 - fixed list
                "JOIN trainer.planted_value AS v ON v.object_key = t.id AND v.table_name = %s",
                (f"ont.{table}",),
            )
        }
        others = {
            r[0]
            for r in rows(
                trainer,
                f"SELECT DISTINCT t._src_system FROM ont.{table} AS t "  # noqa: S608 - fixed list
                "WHERE NOT EXISTS (SELECT 1 FROM trainer.planted_value AS v "
                "WHERE v.object_key = t.id AND v.table_name = %s)",
                (f"ont.{table}",),
            )
        }
        assert planted <= others, f"{table}: planted rows carry {planted}, others {others}"
