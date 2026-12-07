"""Settings tests (Phase 1, tasks 1.7 and 1.8). Temporary .env files only; no real .env is read."""

from __future__ import annotations

from pathlib import Path

import pytest

from ct_dataplane.db import REPO_ROOT, read_env_file, settings


def test_comments_blank_lines_and_inline_comments_are_skipped(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "# a comment\n\nPG_HOST=localhost  # local only\nPG_PASSWORD=a=b\nNOT_A_PAIR\n",
        encoding="utf-8",
    )
    assert read_env_file(env) == {"PG_HOST": "localhost", "PG_PASSWORD": "a=b"}


def test_a_missing_env_file_gives_no_values(tmp_path: Path) -> None:
    assert read_env_file(tmp_path / "absent.env") == {}


def test_the_process_environment_overrides_the_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("PG_HOST=from-file\nPG_PORT=5432\n", encoding="utf-8")
    monkeypatch.setenv("PG_HOST", "from-env")
    merged = settings(tmp_path)
    assert merged["PG_HOST"] == "from-env"
    assert merged["PG_PORT"] == "5432"


def test_repo_root_is_the_directory_with_pyproject() -> None:
    assert (REPO_ROOT / "pyproject.toml").is_file()
    assert (REPO_ROOT / "tests" / "fixtures" / "SHA256SUMS").is_file()
