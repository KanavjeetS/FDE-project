"""Revision and non-secret workload/configuration binding for fresh Gate 8 receipts."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path

from ct_dataplane.db import REPO_ROOT
from ct_knowledge.bench.common import ENTERPRISE_ROOT

# Never hash passwords, access tokens, connection strings, cookies, raw URLs, or the complete env.
_OPTIONS = (
    "PG_DB",
    "PG_HOST",
    "PG_PORT",
    "PG_USER",
    "PG_APP_USER",
    "KL_MCP_PORT",
    "KL_LLM",
    "KL_RERANK",
    "KL_MODEL_DIR",
    "KL_READER_POOL_SIZE",
    "KEYCLOAK_PORT",
    "KEYCLOAK_REALM",
)
RUN_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)


def validate_run_id(value: str) -> str:
    if not RUN_ID.fullmatch(value):
        raise ValueError("supply a fresh 32-character lowercase hex BENCH_RUN_ID")
    return value


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def corpus_hash(directory: Path) -> str:
    """Bind every regular generated input; never traverse symlinks outside the fixture."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("expected a local generated corpus directory")
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ValueError("links are not allowed in the generated benchmark corpus")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("non-regular benchmark input")
        rel = path.relative_to(directory).as_posix().encode("utf-8")
        digest.update(len(rel).to_bytes(8, "big"))
        digest.update(rel)
        digest.update(bytes.fromhex(file_hash(path)))
    return digest.hexdigest()


def bind(
    values: Mapping[str, str], *, root: Path = REPO_ROOT, workload: Path = ENTERPRISE_ROOT
) -> dict[str, str]:
    executable = shutil.which("git")
    if executable is None:
        raise ValueError("Git is required to identify the tested checkout")

    def git(*args: str) -> str:
        return subprocess.run(  # noqa: S603 -- fixed local read-only arguments
            [executable, "-C", str(root), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        ).stdout.strip()

    if git("status", "--porcelain", "--untracked-files=normal"):
        raise ValueError("Gate 8 evidence requires a clean committed checkout")
    # Validated loopback identity endpoints can differ by realm/path even on a single host.
    # Hash them after rejecting embedded userinfo/query strings; never disclose endpoint values.
    from ct_knowledge.__main__ import server_config
    from ct_knowledge.bench.safety import require_local_url

    cfg = server_config(values)
    require_local_url(cfg.issuer)
    require_local_url(cfg.jwks_url)
    options = {k: values.get(k, "") for k in _OPTIONS}
    options.update(issuer=cfg.issuer, jwks=cfg.jwks_url)
    return {
        "git_commit": git("rev-parse", "HEAD"),
        "git_tree": git("rev-parse", "HEAD^{tree}"),
        "corpus_sha256": corpus_hash(workload),
        "questions_sha256": file_hash(workload / "questions.jsonl"),
        "acl_sha256": file_hash(workload / "acl.jsonl"),
        "config_sha256": hashlib.sha256(json.dumps(options, sort_keys=True).encode()).hexdigest(),
    }
