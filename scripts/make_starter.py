"""Build the learner starter repository from course/starter.manifest.

The manifest lists one path per line:

    keep    <path> [<destination>]    copy git-tracked files under a file or directory
    stub    <path>                    write a placeholder for learner-built code (TODO(learner))
    drop    <path>                    leave a path out, even when a kept directory holds it
    redact  <starter-path> <regex>    remove each matching line from the copied file only

The base allowlist is `git ls-files`: only tracked files are copied, so untracked and ignored
work in progress can never reach the starter. Every keep and stub path is checked before anything
is copied. A path under trainer/, an answer_key file, a .env file (not .env.example), a *.pem file,
a seed or a secrets file is refused. Inside kept directories those paths are skipped and listed in
the report.

Usage (from the repository root):

    uv run python scripts/make_starter.py --target build/starter
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = "course/starter.manifest"
DEFAULT_TARGET = "build/starter"

_IGNORED_DIR_NAMES = frozenset(
    {
        ".git",
        "__pycache__",
        ".venv",
        "node_modules",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".terraform",
    }
)
_SECRET_NAME = re.compile(r"(^|[/._-])secrets?([/._-]|$)", re.IGNORECASE)
_STUB_TEST = '''"""TODO(learner): write this test file. Skipped until the code it covers exists."""

import pytest


@pytest.mark.skip(reason="TODO(learner): not built yet")
def test_todo_learner() -> None:
    raise AssertionError("TODO(learner): replace this placeholder test")
'''


class StarterError(Exception):
    """A manifest or build rule was broken. The starter is not written."""


@dataclass(frozen=True)
class ManifestSpec:
    keep: list[tuple[str, str]]
    stub: list[str]
    drop: list[str]
    redact: list[tuple[str, str]]


@dataclass
class BuildReport:
    copied: list[str] = field(default_factory=list)
    stubbed: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    skipped_forbidden: list[str] = field(default_factory=list)
    untracked: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    redacted: dict[str, int] = field(default_factory=dict)


def is_forbidden_path(rel: str) -> str | None:
    """Return the reason a repository-relative path may not reach a learner, or None."""
    norm = rel.replace("\\", "/").strip("/")
    parts = norm.split("/")
    for part in parts:
        if part == "trainer":
            return "trainer/ is the trainer's private package"
        if part == ".env" or (part.startswith(".env.") and part != ".env.example"):
            return "local environment file"
    if "answer_key" in norm:
        return "answer key"
    if "plant_seed" in norm.lower():
        return "planting seed"
    if parts[-1].endswith(".pem"):
        return "private key file"
    if _SECRET_NAME.search(norm):
        return "secrets file"
    return None


def _norm(path: str) -> str:
    cleaned = path.replace("\\", "/").rstrip("/")
    if not cleaned or cleaned.startswith("/") or ".." in cleaned.split("/"):
        raise StarterError(f"path must be relative and stay inside the repo: {path!r}")
    return cleaned


def parse_manifest(text: str) -> ManifestSpec:
    keep: list[tuple[str, str]] = []
    stub: list[str] = []
    drop: list[str] = []
    redact: list[tuple[str, str]] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.split(None, 1)[0] == "redact":
            # The regex is everything after the path, so it may contain spaces.
            parts = line.split(None, 2)
            if len(parts) != 3 or not parts[2].strip():
                raise StarterError(f"line {lineno}: redact takes a starter path and a regex")
            pattern = parts[2].strip()
            try:
                re.compile(pattern)
            except re.error as exc:
                raise StarterError(f"line {lineno}: redact regex does not compile: {exc}") from exc
            redact.append((_norm(parts[1]), pattern))
            continue
        action, *args = line.split()
        if action == "keep":
            if len(args) not in (1, 2):
                raise StarterError(f"line {lineno}: keep takes one or two paths")
            src = _norm(args[0])
            keep.append((src, _norm(args[1]) if len(args) == 2 else src))
        elif action in ("stub", "drop"):
            if len(args) != 1:
                raise StarterError(f"line {lineno}: {action} takes exactly one path")
            (stub if action == "stub" else drop).append(_norm(args[0]))
        else:
            raise StarterError(f"line {lineno}: unknown action {action!r}")
    return ManifestSpec(keep=keep, stub=stub, drop=drop, redact=redact)


def stub_content(rel: str) -> str:
    """Placeholder text for a learner-built file. Python stubs fail loudly until replaced."""
    name = rel.rsplit("/", 1)[-1]
    if name.endswith(".py") and name.startswith("test_"):
        return _STUB_TEST
    if name.endswith(".py"):
        # The typed module __getattr__ lets kept code that imports from this module type-check
        # (mypy) without naming anything the learner has to design; importing still fails loudly.
        return (
            '"""TODO(learner): learner-built module. Replace this stub."""\n\n'
            "from typing import Any\n\n\n"
            "def __getattr__(name: str) -> Any:\n"
            '    raise NotImplementedError(f"TODO(learner): implement {name}")\n\n\n'
            'raise NotImplementedError("TODO(learner): implement this module")\n'
        )
    if name.endswith(".json"):
        return '{\n  "todo": "TODO(learner): learner-built file"\n}\n'
    if name.endswith(".sql"):
        return "-- TODO(learner): learner-built SQL. Replace this stub.\n"
    if name.endswith((".ts", ".tsx", ".js", ".mjs")):
        return "// TODO(learner): learner-built file. Replace this stub.\n"
    return "# TODO(learner): learner-built file. Replace this stub.\n"


def tracked_files(repo_root: Path) -> frozenset[str]:
    """Repository-relative paths that git tracks: the base allowlist for every keep."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv
            ["git", "-C", str(repo_root), "ls-files", "-z"],  # noqa: S607 - git from PATH
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise StarterError(f"cannot run git to list tracked files: {exc}") from exc
    if result.returncode != 0:
        raise StarterError(f"{repo_root} is not a git repository: the builder copies tracked files")
    return frozenset(p for p in result.stdout.decode("utf-8").split("\0") if p)


def _is_dropped(rel: str, drops: list[str]) -> bool:
    return any(rel == d or rel.startswith(d + "/") for d in drops)


def _validate(repo_root: Path, spec: ManifestSpec) -> None:
    for src, dst in spec.keep:
        for path in (src, dst):
            reason = is_forbidden_path(path)
            if reason is not None:
                raise StarterError(f"refusing keep of {path!r}: {reason}")
        if not (repo_root / src).exists():
            raise StarterError(f"keep source does not exist: {src}")
    for rel in spec.stub:
        reason = is_forbidden_path(rel)
        if reason is not None:
            raise StarterError(f"refusing stub of {rel!r}: {reason}")
    for rel, _pattern in spec.redact:
        reason = is_forbidden_path(rel)
        if reason is not None:
            raise StarterError(f"refusing redact of {rel!r}: {reason}")


def _copy_one(
    repo_root: Path,
    rel: str,
    out_rel: str,
    target: Path,
    drops: list[str],
    report: BuildReport,
) -> None:
    if _is_dropped(rel, drops):
        report.dropped.append(rel)
        return
    if is_forbidden_path(rel) or is_forbidden_path(out_rel):
        report.skipped_forbidden.append(rel)
        return
    source = repo_root / rel
    if source.is_symlink() or not source.is_file():
        report.missing.append(rel)
        return
    dest = target / out_rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
    report.copied.append(out_rel)


def _untracked_on_disk(repo_root: Path, src: str, tracked: frozenset[str]) -> list[str]:
    """Files under src that exist on disk but that git does not track. They are never copied."""
    source = repo_root / src
    if source.is_file():
        return [] if src in tracked else [src]
    found: list[str] = []
    if not source.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(source):
        # Prune ignored directories and nested repositories (submodules have a .git entry).
        dirnames[:] = [
            d
            for d in dirnames
            if d not in _IGNORED_DIR_NAMES and not (Path(dirpath) / d / ".git").exists()
        ]
        for name in filenames:
            rel = (Path(dirpath) / name).relative_to(repo_root).as_posix()
            if rel not in tracked:
                found.append(rel)
    return sorted(found)


def _copy_keep(
    repo_root: Path,
    src: str,
    dst: str,
    target: Path,
    drops: list[str],
    tracked: frozenset[str],
    report: BuildReport,
) -> None:
    if src in tracked:
        _copy_one(repo_root, src, dst, target, drops, report)
    else:
        prefix = src + "/"
        for rel in sorted(p for p in tracked if p.startswith(prefix)):
            _copy_one(repo_root, rel, dst + rel[len(src) :], target, drops, report)
    report.untracked.extend(_untracked_on_disk(repo_root, src, tracked))


def _redact(target: Path, rel: str, pattern: str, report: BuildReport) -> None:
    """Remove every line of the copied file that matches pattern. The source file is not touched."""
    dest = target / rel
    if not dest.is_file():
        raise StarterError(f"redact target is not in the starter: {rel}")
    regex = re.compile(pattern)
    with dest.open(encoding="utf-8", newline="") as handle:
        lines = handle.readlines()
    kept = [line for line in lines if regex.search(line) is None]
    removed = len(lines) - len(kept)
    if removed == 0:
        raise StarterError(f"redact matched no line in {rel}: {pattern!r} (stale manifest rule?)")
    with dest.open("w", encoding="utf-8", newline="") as handle:
        handle.writelines(kept)
    report.redacted[rel] = report.redacted.get(rel, 0) + removed


def build_starter(repo_root: Path, manifest_path: Path, target: Path) -> BuildReport:
    """Write the starter into target. Refuses a target that already holds files."""
    spec = parse_manifest(manifest_path.read_text(encoding="utf-8"))
    _validate(repo_root, spec)
    tracked = tracked_files(repo_root)
    if target.exists() and any(target.iterdir()):
        raise StarterError(f"target is not empty: {target}")
    target.mkdir(parents=True, exist_ok=True)
    report = BuildReport()
    for src, dst in spec.keep:
        _copy_keep(repo_root, src, dst, target, spec.drop, tracked, report)
    for rel in spec.stub:
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(stub_content(rel), encoding="utf-8")
        report.stubbed.append(rel)
    for rel, pattern in spec.redact:
        _redact(target, rel, pattern, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--manifest", type=Path, default=Path(DEFAULT_MANIFEST))
    parser.add_argument("--target", type=Path, default=Path(DEFAULT_TARGET))
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    manifest = args.manifest if args.manifest.is_absolute() else repo / args.manifest
    target = args.target if args.target.is_absolute() else repo / args.target
    try:
        report = build_starter(repo, manifest, target)
    except StarterError as exc:
        print(f"make_starter: {exc}", file=sys.stderr)
        return 1
    print(
        f"make_starter: copied {len(report.copied)} files, stubbed {len(report.stubbed)}, "
        f"dropped {len(report.dropped)}, skipped {len(report.skipped_forbidden)} forbidden, "
        f"not tracked {len(report.untracked)}, redacted lines in {len(report.redacted)} files"
    )
    for rel in report.skipped_forbidden:
        print(f"  skipped (forbidden): {rel}")
    for rel in report.untracked:
        print(f"  not copied (untracked): {rel}")
    for rel, count in sorted(report.redacted.items()):
        print(f"  redacted {count} line(s): {rel}")
    print(f"make_starter: written to {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
