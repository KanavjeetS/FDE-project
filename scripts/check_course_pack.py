"""Verify the course pack before it is handed to learners.

Checks, each reported as PASS, WARN or FAIL:

- course/MARKING.md: the weights sum to 100 and the 50-point cap rule is stated.
- DATA_CREDITS.md: every DOI, Zenodo record, licence and GLEIF mention in docs/DATASETS.md appears.
- course/MILESTONES.md: phases 0 to 9 each have a row with a make command, and every make
  target named in a milestone exists in the Makefile.
- course/starter.manifest: no keep or stub path is forbidden, every keep source exists, every redact
  rule targets a kept or stubbed file. A keep whose source git does not track is WARN (it is not
  copied until it is committed).
- course/starter.Makefile (the learner Makefile): the learner targets exist, every target has help
  text, no trainer, plant, seed or answer-key target, and every target it names resolves.
- The built starter (default build/starter): no forbidden path, no spoiler (planted cases, trainer
  tables, answer keys, planting code, MISS_LOG, seed values), no secret, an AGPL LICENSE, a pinned
  .gitmodules entry for the public open-foundry fork (and no copied platform/ tree), a README note
  on `git submodule update --init`, and the learner Makefile. Empty directories, missing workspace
  members and make commands the learner Makefile does not define are WARN.

Usage (from the repository root, after scripts/make_starter.py has built the starter):

    uv run python scripts/check_course_pack.py --starter build/starter

Exit status is 1 when any check is FAIL. Secret values are never printed; only the rule name and
the file path are reported.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_starter

REPO_ROOT = Path(__file__).resolve().parent.parent
PHASES = tuple(range(10))
# Directories a scan never enters: virtualenvs, package and tool caches, and build output. They hold
# generated or third-party files (a .venv can contain any package's text), not course material.
BUILD_ARTIFACT_DIRS = frozenset(
    {
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".terraform",
        "build",
        "dist",
        "htmlcov",
    }
)
# A learner migration may not read an ontology table: those are learner-built, not in the starter.
MIGRATION_DEPENDENCY_RE = re.compile(r"\b(?:ont|trainer)\.[A-Za-z_]")
CAP_PHRASE = "capped at 50"
AGPL_HEAD = "GNU AFFERO GENERAL PUBLIC LICENSE"
# A planting or synthetic seed with a value is a leak. A bare name is caught by the planting words
# below, so only assignments are matched here. Answer-key files are blocked by path.
SEED_VALUE_RE = re.compile(
    r"CT_PLANT_SEED_(?:PUBLIC|HIDDEN)[ \t]*=[ \t]*\S+|CT_SYNTH_SEED[ \t]*=[ \t]*\S{8,}"
)
# Words and names that tell a learner about the trainer's material. Matched anywhere in a file of
# the built starter, case-insensitively unless stated. Learner-needed files are redacted in the
# manifest (redact rules), never shipped with these words.
SPOILER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("planted", re.compile(r"(?i)planted")),
    ("planting", re.compile(r"(?i)planting")),
    ("trainer-table", re.compile(r"\btrainer\.[A-Za-z_]")),
    ("answer-key", re.compile(r"(?i)answer[ _-]keys?")),
    ("planting-code", re.compile(r"(?i)plant_")),
    ("miss-log", re.compile(r"MISS_LOG")),
    ("seed-assignment", SEED_VALUE_RE),
)
# A spoiler token that is a protective exclusion, not a disclosure: a release filter that keeps
# trainer material out of a copy. Each entry is (path, pattern name, line fragment). Only a line of
# that file that contains the fragment is excused, and only for that pattern name.
PROTECTIVE_EXCLUSIONS: tuple[tuple[str, str, str], ...] = (
    ("infra/deploy/deploy.sh", "answer-key", "DRY-RUN: git ls-files"),
    ("infra/deploy/deploy.sh", "answer-key", "grep -zEv '^(trainer|data)/"),
)
LICENCE_TOKENS = ("CC BY 4.0", "CC0")
# A generic credential is skipped when its value or its line says it is a fake or a placeholder.
VALUE_HINTS = ("example", "changeme", "placeholder", "redacted", "set-by", "dummy", "xxxx")
LINE_HINTS = (
    "fake",
    "sentinel",
    "not a credential",
    "not-a-real",
    "not a real",
    "test double",
    "placeholder",
    "example",
    "dummy",
    "redacted",
)
MAX_SCAN_BYTES = 2_000_000

SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws-access-key-id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "aws-secret-access-key",
        re.compile(r"(?i)aws_?secret_?access_?key\s*[:=]\s*['\"]?[A-Za-z0-9/+=]{40}"),
    ),
    ("private-key-block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("anthropic-api-key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}")),
    (
        # A quoted value of 16+ characters, or an unquoted one that is a single token (not a
        # call or attribute such as gateway.new_hash(...)).
        "generic-credential",
        re.compile(
            r"(?i)\b(?:api[_-]?key|api[_-]?secret|secret|token|password|passwd)\b"
            r"\s*[:=]\s*(?:(['\"])([A-Za-z0-9_\-/+=.]{16,})\1|([A-Za-z0-9_\-/+=]{16,})(?![\w.(]))"
        ),
    ),
)

SUBMODULE_TAG = "v0.4.1-ct.3"
SUBMODULE_FORK = "https://github.com/KanavjeetS/open-foundry.git"
SUBMODULE_README_NOTE = "git submodule update --init"
LEARNER_TARGETS = ("help", "up", "down", "test", "lint", "gate")
FORBIDDEN_TARGET_RE = re.compile(r"plant|trainer|answer|hidden|marking|miss|seed", re.IGNORECASE)

DOI_RE = re.compile(r"10\.\d{4,9}/[^\s`)\]|,;\"'<>]+")
ZENODO_RE = re.compile(r"zenodo(?:\.org/(?:api/)?records/|[ .])(\d{7,9})", re.IGNORECASE)
CODE_SPAN_RE = re.compile(r"`([^`]*)`")
MAKE_CMD_RE = re.compile(r"\bmake\s+([a-z][a-z0-9_.-]*)")
TARGET_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:(?!=)", re.MULTILINE)
RULE_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*)\s*:(?![=:])(.*)$")
MAKE_CALL_RE = re.compile(r"\$\(MAKE\)\s+(?:-\S+\s+)*([A-Za-z0-9][\w.-]*)")
PHASE_ROW_RE = re.compile(r"^\|\s*Phase (\d)\s*\|", re.MULTILINE)


@dataclass(frozen=True)
class Finding:
    name: str
    status: str
    detail: str


def _read(path: Path) -> str | None:
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def _is_artifact_dir(name: str) -> bool:
    return name in BUILD_ARTIFACT_DIRS or name.endswith(".egg-info")


def _walk(root: Path) -> list[tuple[Path, list[str]]]:
    """(directory, file names) for root and every directory under it, except build artifacts."""
    tree: list[tuple[Path, list[str]]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not _is_artifact_dir(d))
        tree.append((Path(dirpath), sorted(filenames)))
    return tree


def iter_scan_files(root: Path) -> list[Path]:
    """Every file a scan reads under root. Build artifacts, caches and virtualenvs are skipped."""
    return sorted(directory / name for directory, names in _walk(root) for name in names)


def iter_scan_dirs(root: Path) -> list[Path]:
    """Every directory under root (not root itself) that a scan checks. Artifacts are skipped."""
    return sorted(directory for directory, _names in _walk(root) if directory != root)


def check_marking(repo: Path) -> Finding:
    text = _read(repo / "course" / "MARKING.md")
    if text is None:
        return Finding("marking", "FAIL", "course/MARKING.md is missing")
    parts = text.split("## Weights", 1)
    if len(parts) < 2:
        return Finding("marking", "FAIL", "no '## Weights' section in course/MARKING.md")
    body = parts[1].split("\n## ", 1)[0]
    points: list[int] = []
    for line in body.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[1].isdigit():
            points.append(int(cells[1]))
    total = sum(points)
    has_cap = CAP_PHRASE in text
    ok = total == 100 and has_cap
    detail = (
        f"weights {points} sum to {total}; 50-point cap rule {'stated' if has_cap else 'MISSING'}"
    )
    return Finding("marking", "PASS" if ok else "FAIL", detail)


def _dataset_identifiers(datasets: str) -> tuple[set[str], set[str], set[str]]:
    dois = {match.rstrip(".") for match in DOI_RE.findall(datasets)}
    zenodo = set(ZENODO_RE.findall(datasets))
    licences = {token for token in LICENCE_TOKENS if token in datasets}
    return dois, zenodo, licences


def check_data_credits(repo: Path) -> Finding:
    credits = _read(repo / "DATA_CREDITS.md")
    datasets = _read(repo / "docs" / "DATASETS.md")
    if credits is None:
        return Finding("data_credits", "FAIL", "DATA_CREDITS.md is missing")
    if datasets is None:
        return Finding("data_credits", "FAIL", "docs/DATASETS.md is missing")
    dois, zenodo, licences = _dataset_identifiers(datasets)
    required = sorted(dois | zenodo | licences | ({"GLEIF"} if "GLEIF" in datasets else set()))
    missing = [item for item in required if item not in credits]
    if missing:
        return Finding("data_credits", "FAIL", f"DATA_CREDITS.md lacks: {', '.join(missing)}")
    return Finding("data_credits", "PASS", f"{len(required)} identifiers and licences covered")


def make_targets(repo: Path) -> set[str]:
    text = _read(repo / "Makefile") or ""
    return set(TARGET_RE.findall(text))


def starter_make_targets(repo: Path) -> set[str]:
    """Targets of the learner Makefile (course/starter.Makefile): the ones a milestone may name."""
    text = _read(repo / "course" / "starter.Makefile") or ""
    return set(TARGET_RE.findall(text))


def _milestone_commands(text: str) -> list[str]:
    commands: list[str] = []
    for span in CODE_SPAN_RE.findall(text):
        commands.extend(MAKE_CMD_RE.findall(span))
    return commands


def check_milestones(repo: Path) -> list[Finding]:
    text = _read(repo / "course" / "MILESTONES.md")
    if text is None:
        missing = Finding("milestones_phases", "FAIL", "course/MILESTONES.md is missing")
        return [
            missing,
            Finding("milestones_gate_commands", "FAIL", "course/MILESTONES.md is missing"),
        ]

    found = {int(match) for match in PHASE_ROW_RE.findall(text)}
    absent = [n for n in PHASES if n not in found]
    rows_without_command = [
        line.split("|")[1].strip()
        for line in text.splitlines()
        if PHASE_ROW_RE.match(line) and "make " not in line
    ]
    problems = []
    if absent:
        problems.append(f"no row for phases {absent}")
    if rows_without_command:
        problems.append(f"no make command in rows {rows_without_command}")
    phases = Finding(
        "milestones_phases",
        "FAIL" if problems else "PASS",
        "; ".join(problems) if problems else "phases 0 to 9 each have a row with a make command",
    )

    commands = _milestone_commands(text)
    targets = make_targets(repo) | starter_make_targets(repo)
    unknown = sorted({c for c in commands if c not in targets})
    if not commands:
        gates = Finding("milestones_gate_commands", "FAIL", "no make command found in milestones")
    elif unknown:
        gates = Finding(
            "milestones_gate_commands",
            "FAIL",
            f"make targets not in the Makefile: {', '.join(unknown)}",
        )
    else:
        gates = Finding(
            "milestones_gate_commands",
            "PASS",
            f"{len(commands)} gate commands, all defined in the Makefile",
        )
    return [phases, gates]


def _tracked_or_none(repo: Path) -> frozenset[str] | None:
    """Git-tracked paths of repo, or None when repo is not a git repository."""
    try:
        return make_starter.tracked_files(repo)
    except make_starter.StarterError:
        return None


def check_manifest(repo: Path) -> Finding:
    text = _read(repo / "course" / "starter.manifest")
    if text is None:
        return Finding("manifest", "FAIL", "course/starter.manifest is missing")
    try:
        spec = make_starter.parse_manifest(text)
    except make_starter.StarterError as exc:
        return Finding("manifest", "FAIL", str(exc))
    problems: list[str] = []
    for src, dst in spec.keep:
        for path in (src, dst):
            reason = make_starter.is_forbidden_path(path)
            if reason is not None:
                problems.append(f"keep {path} ({reason})")
        if not (repo / src).exists():
            problems.append(f"keep source missing: {src}")
    for rel in spec.stub:
        reason = make_starter.is_forbidden_path(rel)
        if reason is not None:
            problems.append(f"stub {rel} ({reason})")
    kept_dests = [dst for _, dst in spec.keep]
    for rel, _pattern in spec.redact:
        inside = rel in spec.stub or any(rel == d or rel.startswith(d + "/") for d in kept_dests)
        if not inside:
            problems.append(f"redact {rel} is not a kept or stubbed path")
    if problems:
        return Finding("manifest", "FAIL", "; ".join(problems))

    tracked = _tracked_or_none(repo)
    if tracked is not None:
        untracked = [
            src
            for src, _dst in spec.keep
            if not any(p == src or p.startswith(src + "/") for p in tracked)
        ]
        if untracked:
            return Finding(
                "manifest",
                "WARN",
                "keep sources git does not track (not copied until committed): "
                + ", ".join(untracked),
            )
    return Finding(
        "manifest",
        "PASS",
        f"{len(spec.keep)} keep, {len(spec.stub)} stub, {len(spec.drop)} drop, "
        f"{len(spec.redact)} redact entries; all safe",
    )


def check_learner_makefile(path: Path) -> Finding:
    """The learner Makefile: learner targets exist, have help text, and every name resolves."""
    text = _read(path)
    if text is None:
        return Finding("starter_makefile", "FAIL", f"{path.name} is missing")
    defined: set[str] = set()
    undocumented: list[str] = []
    references: set[str] = set()
    for line in text.splitlines():
        if line.startswith("\t"):
            references.update(MAKE_CALL_RE.findall(line))
            continue
        match = RULE_RE.match(line)
        if match is None:
            continue
        name, rest = match.group(1), match.group(2)
        defined.add(name)
        if "##" not in rest:
            undocumented.append(name)
        prereqs = rest.split("##", 1)[0].split()
        references.update(p for p in prereqs if p != "|" and re.fullmatch(r"[A-Za-z0-9][\w.-]*", p))

    problems: list[str] = []
    missing = [t for t in LEARNER_TARGETS if t not in defined]
    if missing:
        problems.append(f"learner targets missing: {', '.join(missing)}")
    forbidden = sorted(t for t in defined if FORBIDDEN_TARGET_RE.search(t))
    if forbidden:
        problems.append(f"trainer, plant or answer-key targets present: {', '.join(forbidden)}")
    unresolved = sorted(r for r in references if r not in defined)
    if unresolved:
        problems.append(f"names targets that are not defined: {', '.join(unresolved)}")
    if undocumented:
        problems.append(f"targets without help text: {', '.join(sorted(undocumented))}")
    if problems:
        return Finding("starter_makefile", "FAIL", "; ".join(problems))
    return Finding(
        "starter_makefile",
        "PASS",
        f"{len(defined)} targets; learner targets present, help text on each, all names resolve",
    )


def gitmodules_problems(text: str) -> list[str]:
    """Why a .gitmodules text does not pin the public open-foundry fork, or [] when it does."""
    problems: list[str] = []
    if '[submodule "platform/open-foundry"]' not in text:
        problems.append('no [submodule "platform/open-foundry"] section')
    if "path = platform/open-foundry" not in text:
        problems.append("path is not platform/open-foundry")
    if f"url = {SUBMODULE_FORK}" not in text:
        problems.append("url is not the public open-foundry fork")
    if SUBMODULE_TAG not in text:
        problems.append(f"tag {SUBMODULE_TAG} is not named")
    if '[submodule "erpnext/frappe_docker"]' not in text:
        problems.append("no erpnext/frappe_docker section (make build-erp needs it)")
    return problems


def check_starter_submodule(starter: Path) -> Finding:
    text = _read(starter / ".gitmodules")
    problems = ["no .gitmodules"] if text is None else gitmodules_problems(text)
    if (starter / "platform").exists():
        problems.append("a platform/ tree was copied; it must come from the submodule only")
    if problems:
        return Finding("starter_submodule", "FAIL", "; ".join(problems))
    return Finding(
        "starter_submodule",
        "PASS",
        f"platform/open-foundry is a submodule of the public fork, pinned to {SUBMODULE_TAG}",
    )


def check_starter_readme(starter: Path) -> Finding:
    text = _read(starter / "README.md")
    if text is None or SUBMODULE_README_NOTE not in text:
        return Finding(
            "starter_readme", "FAIL", f"README.md does not say `{SUBMODULE_README_NOTE}`"
        )
    return Finding("starter_readme", "PASS", f"README.md explains `{SUBMODULE_README_NOTE}`")


def check_doc_commands(starter: Path) -> Finding:
    targets = set(TARGET_RE.findall(_read(starter / "Makefile") or ""))
    commands: list[str] = []
    for name in ("README.md", "course/MILESTONES.md"):
        commands.extend(_milestone_commands(_read(starter / name) or ""))
    missing = sorted({c for c in commands if c not in targets})
    if missing:
        return Finding(
            "starter_doc_commands",
            "WARN",
            "docs name make targets the learner Makefile does not define: " + ", ".join(missing),
        )
    return Finding("starter_doc_commands", "PASS", "every make command in the docs is defined")


def scan_secrets(root: Path) -> list[str]:
    """Return one 'path: rule' entry per line that matches a secret rule. Values are not shown."""
    hits: list[str] = []
    if not root.exists():
        return hits
    paths = [root] if root.is_file() else iter_scan_files(root)
    for path in paths:
        if path.stat().st_size > MAX_SCAN_BYTES or b"\x00" in path.read_bytes()[:4096]:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        rel = path.relative_to(root).as_posix() if root.is_dir() else path.name
        for lineno, line in enumerate(text.splitlines(), start=1):
            for rule, pattern in SECRET_RULES:
                match = pattern.search(line)
                if match is None:
                    continue
                if rule == "generic-credential":
                    value = (match.group(2) or match.group(3) or "").lower()
                    if any(hint in value for hint in VALUE_HINTS):
                        continue
                    if any(hint in line.lower() for hint in LINE_HINTS):
                        continue
                hits.append(f"{rel}:{lineno}: {rule}")
                break
    return hits


def _is_protective_exclusion(rel: str, name: str, line: str) -> bool:
    return any(
        rel == path and name == pattern_name and fragment in line
        for path, pattern_name, fragment in PROTECTIVE_EXCLUSIONS
    )


def _spoiler_hits(root: Path) -> list[str]:
    """One 'path:line: pattern-name' entry per spoiler match. The matched text is not shown."""
    hits: list[str] = []
    for path in iter_scan_files(root):
        if path.stat().st_size > MAX_SCAN_BYTES or b"\x00" in path.read_bytes()[:4096]:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        rel = path.relative_to(root).as_posix()
        for lineno, line in enumerate(text.splitlines(), start=1):
            for name, pattern in SPOILER_PATTERNS:
                if pattern.search(line) and not _is_protective_exclusion(rel, name, line):
                    hits.append(f"{rel}:{lineno}: {name}")
    return hits


def _workspace_members(pyproject: str) -> list[str]:
    match = re.search(r"members\s*=\s*\[(.*?)\]", pyproject, re.DOTALL)
    if match is None:
        return []
    return re.findall(r"\"([^\"]+)\"", match.group(1))


def check_starter_migrations(starter: Path) -> Finding:
    """Shipped migrations must not read the ontology, whose migrations are not in the starter."""
    folder = starter / "infra" / "postgres" / "migrations"
    if not folder.is_dir():
        return Finding("starter_migrations", "PASS", "no migrations in the starter")
    hits: list[str] = []
    for path in sorted(folder.glob("*.sql")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if line.lstrip().startswith("--"):
                continue
            if MIGRATION_DEPENDENCY_RE.search(line):
                hits.append(f"{path.name}:{lineno}")
    if hits:
        return Finding(
            "starter_migrations",
            "FAIL",
            "shipped migrations read withheld ontology objects: " + "; ".join(hits),
        )
    return Finding(
        "starter_migrations",
        "PASS",
        "every shipped migration is free of ont. and trainer. references",
    )


def check_starter(repo: Path, starter: Path) -> list[Finding]:
    if not starter.is_dir():
        return [Finding("starter_built", "FAIL", f"{starter} is missing: run make_starter first")]
    findings: list[Finding] = []

    forbidden = []
    for path in iter_scan_files(starter):
        rel = path.relative_to(starter).as_posix()
        reason = make_starter.is_forbidden_path(rel)
        if reason is not None:
            forbidden.append(f"{rel} ({reason})")
    findings.append(
        Finding(
            "starter_paths",
            "FAIL" if forbidden else "PASS",
            "; ".join(forbidden)
            if forbidden
            else "no trainer, answer key, seed, env or secret path",
        )
    )

    spoilers = _spoiler_hits(starter)
    findings.append(
        Finding(
            "starter_spoilers",
            "FAIL" if spoilers else "PASS",
            "; ".join(spoilers)
            if spoilers
            else "no planted, trainer, answer-key, planting or seed text in any file",
        )
    )

    secrets = scan_secrets(starter)
    findings.append(
        Finding(
            "starter_secrets",
            "FAIL" if secrets else "PASS",
            "; ".join(secrets) if secrets else "no secret pattern found",
        )
    )

    licence = _read(starter / "LICENSE") or ""
    agpl_ok = AGPL_HEAD in licence[:300] and "Version 3" in licence[:300]
    findings.append(
        Finding(
            "starter_licence",
            "PASS" if agpl_ok else "FAIL",
            "AGPL-3.0 LICENSE present" if agpl_ok else "LICENSE is missing or is not AGPL-3.0",
        )
    )

    findings.append(check_learner_makefile(starter / "Makefile"))
    findings.append(check_starter_submodule(starter))
    findings.append(check_starter_readme(starter))
    findings.append(check_doc_commands(starter))
    findings.append(check_starter_migrations(starter))

    pyproject = _read(starter / "pyproject.toml")
    if pyproject is None:
        findings.append(Finding("starter_workspace", "WARN", "no pyproject.toml in starter"))
    else:
        missing = [m for m in _workspace_members(pyproject) if not (starter / m).is_dir()]
        if missing:
            findings.append(
                Finding("starter_workspace", "WARN", f"workspace members not in starter: {missing}")
            )
        else:
            findings.append(
                Finding("starter_workspace", "PASS", "every workspace member is in the starter")
            )

    empty = sorted(
        d.relative_to(starter).as_posix() for d in iter_scan_dirs(starter) if not any(d.iterdir())
    )
    if empty:
        findings.append(Finding("starter_empty_dirs", "WARN", f"empty directories: {empty}"))

    return findings


def run_checks(repo: Path, starter: Path) -> list[Finding]:
    findings: list[Finding] = [check_marking(repo), check_data_credits(repo)]
    findings.extend(check_milestones(repo))
    findings.append(check_manifest(repo))
    course_secrets = scan_secrets(repo / "course") + scan_secrets(repo / "DATA_CREDITS.md")
    findings.append(
        Finding(
            "course_secrets",
            "FAIL" if course_secrets else "PASS",
            "; ".join(course_secrets)
            if course_secrets
            else "no secret pattern in course/ or DATA_CREDITS.md",
        )
    )
    findings.extend(check_starter(repo, starter))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--starter", type=Path, default=Path("build/starter"))
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    starter = args.starter if args.starter.is_absolute() else repo / args.starter
    findings = run_checks(repo, starter)
    for finding in findings:
        print(f"{finding.status:4} {finding.name}: {finding.detail}")
    failed = [f for f in findings if f.status == "FAIL"]
    print(f"course-pack: {len(findings) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
