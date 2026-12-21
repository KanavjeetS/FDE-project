"""Tests for the course pack (task 9.6): scripts/make_starter.py and scripts/check_course_pack.py.

The first group runs on temporary git repositories and pins the builder and checker rules. The last
group runs the checks against the real repository files.
"""

from __future__ import annotations

import importlib.util
import runpy
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name: str) -> ModuleType:
    path = REPO / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


starter = _load("make_starter")
checker = _load("check_course_pack")


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def _track(root: Path, *rels: str) -> None:
    """Make root a git repository and stage rels: the builder copies only git-tracked files."""
    for args in (("init", "-q"), ("add", "--", *rels)):
        argv = ["git", "-C", str(root), *args]
        subprocess.run(argv, check=True, capture_output=True)  # noqa: S603 - fixed argv


def _statuses(findings: list[object]) -> list[str]:
    return [f.status for f in findings]  # type: ignore[attr-defined]


def _status(findings: list[object], name: str) -> str:
    for finding in findings:
        if finding.name == name:  # type: ignore[attr-defined]
            return finding.status  # type: ignore[attr-defined]
    raise AssertionError(f"no finding named {name!r}")


# --- make_starter: forbidden paths ----------------------------------------------------------------


@pytest.mark.parametrize(
    "rel",
    [
        "trainer/x.py",
        "trainer",
        "infra/answer_key_hidden.json",
        "loader/answer_key.json",
        ".env",
        "app/.env.local",
        "certs/server.pem",
        "config/secrets.yaml",
        "secrets/readme.md",
        "x/plant_seed.txt",
    ],
)
def test_forbidden_paths_are_refused(rel: str) -> None:
    assert starter.is_forbidden_path(rel) is not None


@pytest.mark.parametrize(
    "rel",
    [
        ".env.example",
        "course/README.md",
        "loader/src/ct_loader/land.py",
        "packs/p2p/pack.yaml",
        "LICENSE",
    ],
)
def test_ordinary_paths_are_allowed(rel: str) -> None:
    assert starter.is_forbidden_path(rel) is None


# --- make_starter: manifest parsing ---------------------------------------------------------------


def test_parse_manifest_reads_keep_stub_drop_and_comments() -> None:
    spec = starter.parse_manifest(
        "# comment\n\nkeep course/README.md README.md\nkeep LICENSE\n"
        "stub loader/src/x.py\ndrop loader/src/y.py\n"
    )
    assert spec.keep == [("course/README.md", "README.md"), ("LICENSE", "LICENSE")]
    assert spec.stub == ["loader/src/x.py"]
    assert spec.drop == ["loader/src/y.py"]


def test_parse_manifest_reads_redact_rules() -> None:
    spec = starter.parse_manifest("keep README.md\nredact README.md ^\\s*#\\s*planted\n")
    assert spec.redact == [("README.md", r"^\s*#\s*planted")]


def test_parse_manifest_rejects_unknown_action() -> None:
    with pytest.raises(starter.StarterError):
        starter.parse_manifest("copy a b\n")


@pytest.mark.parametrize(
    "text",
    ["keep\n", "stub a b\n", "drop a b\n", "keep a b c\n", "redact README.md\n"],
)
def test_parse_manifest_rejects_bad_arity(text: str) -> None:
    with pytest.raises(starter.StarterError):
        starter.parse_manifest(text)


@pytest.mark.parametrize("text", ["redact README.md (unclosed\n", "redact README.md [\n"])
def test_parse_manifest_rejects_a_regex_that_does_not_compile(text: str) -> None:
    with pytest.raises(starter.StarterError):
        starter.parse_manifest(text)


# --- make_starter: building ----------------------------------------------------------------------


TRACKED = (
    "LICENSE",
    "course/README.md",
    "loader/src/ct_loader/land.py",
    "loader/src/ct_loader/build_ont/run.py",
    "loader/src/ct_loader/crosscheck.py",
    "loader/src/ct_loader/.env",  # tracked on purpose: the builder must still refuse it
    "tests/test_build_ont_run.py",
)


@pytest.fixture
def fake_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(
        root,
        {
            "LICENSE": "GNU AFFERO GENERAL PUBLIC LICENSE\n   Version 3, 19 November 2007\n",
            "course/README.md": "# Learner README\n",
            "loader/src/ct_loader/land.py": "def land() -> None:\n    return None\n",
            "loader/src/ct_loader/build_ont/run.py": "def build() -> None:\n    return None\n",
            "loader/src/ct_loader/crosscheck.py": "X = 1\n",
            "loader/src/ct_loader/.env": "TOKEN=abc\n",
            "tests/test_build_ont_run.py": "def test_x() -> None:\n    assert True\n",
            # Work in progress: never tracked, must never reach the starter.
            "loader/src/ct_loader/wip.py": "def wip() -> None:\n    return None\n",
            "loader/src/ct_loader/__pycache__/land.cpython-312.pyc": "bytes",
            "trainer/ct_trainer/run.py": "ANSWER = 1\n",
            ".env": "PG_PASSWORD=x\n",
        },
    )
    _track(root, *TRACKED)
    return root


GOOD_MANIFEST = (
    "keep LICENSE\n"
    "keep course/README.md README.md\n"
    "keep loader/src/ct_loader/\n"
    "drop loader/src/ct_loader/crosscheck.py\n"
    "stub loader/src/ct_loader/build_ont/run.py\n"
    "stub tests/test_build_ont_run.py\n"
)


def _manifest(root: Path, text: str) -> Path:
    path = root / "starter.manifest"
    path.write_text(text, encoding="utf-8")
    return path


def test_build_copies_keeps_drops_and_stubs(fake_repo: Path, tmp_path: Path) -> None:
    target = tmp_path / "starter"
    report = starter.build_starter(fake_repo, _manifest(fake_repo, GOOD_MANIFEST), target)

    assert (target / "LICENSE").read_text(encoding="utf-8").startswith("GNU AFFERO")
    assert (target / "README.md").read_text(encoding="utf-8") == "# Learner README\n"
    assert (target / "loader/src/ct_loader/land.py").is_file()
    assert not (target / "loader/src/ct_loader/crosscheck.py").exists()
    assert not (target / "trainer").exists()
    assert not (target / ".env").exists()
    assert not (target / "loader/src/ct_loader/.env").exists()
    assert not (target / "loader/src/ct_loader/__pycache__").exists()

    stub = (target / "loader/src/ct_loader/build_ont/run.py").read_text(encoding="utf-8")
    assert "TODO(learner)" in stub and "NotImplementedError" in stub
    skip = (target / "tests/test_build_ont_run.py").read_text(encoding="utf-8")
    assert "pytest.mark.skip" in skip

    assert "loader/src/ct_loader/.env" in report.skipped_forbidden
    assert "loader/src/ct_loader/crosscheck.py" not in report.copied


def test_untracked_files_never_leak(fake_repo: Path, tmp_path: Path) -> None:
    target = tmp_path / "starter"
    report = starter.build_starter(fake_repo, _manifest(fake_repo, GOOD_MANIFEST), target)
    assert not (target / "loader/src/ct_loader/wip.py").exists()
    assert "loader/src/ct_loader/wip.py" in report.untracked
    assert "loader/src/ct_loader/wip.py" not in report.copied


def test_untracked_file_named_explicitly_is_not_copied(fake_repo: Path, tmp_path: Path) -> None:
    _write(fake_repo, {"NOTES.md": "draft\n"})
    target = tmp_path / "starter"
    report = starter.build_starter(fake_repo, _manifest(fake_repo, "keep NOTES.md\n"), target)
    assert not (target / "NOTES.md").exists()
    assert "NOTES.md" in report.untracked


def test_builder_needs_a_git_repository(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    _write(root, {"LICENSE": "text\n"})
    with pytest.raises(starter.StarterError):
        starter.build_starter(root, _manifest(root, "keep LICENSE\n"), tmp_path / "s")


def test_build_refuses_forbidden_keep(fake_repo: Path, tmp_path: Path) -> None:
    manifest = _manifest(fake_repo, "keep trainer/ct_trainer/run.py\n")
    with pytest.raises(starter.StarterError):
        starter.build_starter(fake_repo, manifest, tmp_path / "s")


def test_build_refuses_forbidden_keep_directory(fake_repo: Path, tmp_path: Path) -> None:
    manifest = _manifest(fake_repo, "keep trainer/\n")
    with pytest.raises(starter.StarterError):
        starter.build_starter(fake_repo, manifest, tmp_path / "s")


def test_build_refuses_forbidden_stub(fake_repo: Path, tmp_path: Path) -> None:
    manifest = _manifest(fake_repo, "stub .env\n")
    with pytest.raises(starter.StarterError):
        starter.build_starter(fake_repo, manifest, tmp_path / "s")


def test_build_refuses_missing_keep_source(fake_repo: Path, tmp_path: Path) -> None:
    manifest = _manifest(fake_repo, "keep does/not/exist.py\n")
    with pytest.raises(starter.StarterError):
        starter.build_starter(fake_repo, manifest, tmp_path / "s")


def test_build_refuses_non_empty_target(fake_repo: Path, tmp_path: Path) -> None:
    target = tmp_path / "s"
    _write(target, {"old.txt": "stale"})
    with pytest.raises(starter.StarterError):
        starter.build_starter(fake_repo, _manifest(fake_repo, GOOD_MANIFEST), target)


def test_build_allows_empty_existing_target(fake_repo: Path, tmp_path: Path) -> None:
    target = tmp_path / "s"
    target.mkdir()
    starter.build_starter(fake_repo, _manifest(fake_repo, GOOD_MANIFEST), target)
    assert (target / "LICENSE").is_file()


@pytest.mark.parametrize(
    ("source", "destination"),
    [("course/starter.Makefile", "Makefile"), ("course/starter.gitmodules", ".gitmodules")],
)
def test_learner_files_are_copied_under_their_starter_names(
    fake_repo: Path, tmp_path: Path, source: str, destination: str
) -> None:
    _write(fake_repo, {source: "learner file\n"})
    _track(fake_repo, source)
    manifest = _manifest(fake_repo, GOOD_MANIFEST + f"keep {source} {destination}\n")
    target = tmp_path / "starter"
    starter.build_starter(fake_repo, manifest, target)
    assert (target / destination).read_text(encoding="utf-8") == "learner file\n"


def test_redact_removes_matching_lines_from_the_copy_only(fake_repo: Path, tmp_path: Path) -> None:
    text = "# Title\nplanted cases are hidden\nkeep this line\n"
    _write(fake_repo, {"course/README.md": text})
    target = tmp_path / "starter"
    report = starter.build_starter(
        fake_repo, _manifest(fake_repo, GOOD_MANIFEST + "redact README.md planted\n"), target
    )
    assert (target / "README.md").read_text(encoding="utf-8") == "# Title\nkeep this line\n"
    assert (fake_repo / "course/README.md").read_text(encoding="utf-8") == text
    assert report.redacted == {"README.md": 1}


def test_redact_that_matches_no_line_is_an_error(fake_repo: Path, tmp_path: Path) -> None:
    manifest = _manifest(fake_repo, GOOD_MANIFEST + "redact README.md zzz-matches-nothing\n")
    with pytest.raises(starter.StarterError):
        starter.build_starter(fake_repo, manifest, tmp_path / "starter")


def test_redact_target_must_be_in_the_starter(fake_repo: Path, tmp_path: Path) -> None:
    manifest = _manifest(fake_repo, GOOD_MANIFEST + "redact nowhere.md planted\n")
    with pytest.raises(starter.StarterError):
        starter.build_starter(fake_repo, manifest, tmp_path / "starter")


def test_starter_cli_success_and_failure(fake_repo: Path, tmp_path: Path) -> None:
    manifest = _manifest(fake_repo, GOOD_MANIFEST)
    target = tmp_path / "cli-out"
    code = starter.main(
        ["--repo", str(fake_repo), "--manifest", str(manifest), "--target", str(target)]
    )
    assert code == 0 and (target / "LICENSE").is_file()
    bad = _manifest(fake_repo, "keep trainer/\n")
    assert (
        starter.main(
            ["--repo", str(fake_repo), "--manifest", str(bad), "--target", str(tmp_path / "x")]
        )
        == 1
    )


# --- check_course_pack: marking -------------------------------------------------------------------


MARKING_OK = """# Marking

## Weights

| Area | Points |
| --- | --- |
| Rules and models | 20 |
| Data and loader | 15 |
| Ontology design | 15 |
| Actions | 15 |
| Assistant | 15 |
| Engineering quality | 10 |
| Workbench | 10 |

**Cap rule:** any ERPNext write without an audit record caps the grade at 50 (capped at 50).
"""


def test_marking_passes_when_weights_sum_to_100(tmp_path: Path) -> None:
    _write(tmp_path, {"course/MARKING.md": MARKING_OK})
    assert checker.check_marking(tmp_path).status == "PASS"


def test_marking_fails_when_weights_do_not_sum_to_100(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {"course/MARKING.md": MARKING_OK.replace("| Workbench | 10 |", "| Workbench | 5 |")},
    )
    assert checker.check_marking(tmp_path).status == "FAIL"


def test_marking_fails_without_the_50_cap_rule(tmp_path: Path) -> None:
    _write(tmp_path, {"course/MARKING.md": MARKING_OK.replace("capped at 50", "reduced")})
    assert checker.check_marking(tmp_path).status == "FAIL"


def test_marking_fails_without_weights_section(tmp_path: Path) -> None:
    _write(tmp_path, {"course/MARKING.md": "# Marking only\n"})
    assert checker.check_marking(tmp_path).status == "FAIL"


def test_marking_fails_when_file_is_missing(tmp_path: Path) -> None:
    assert checker.check_marking(tmp_path).status == "FAIL"


# --- check_course_pack: data credits --------------------------------------------------------------

DATASETS_SNIPPET = """| # | Dataset | Licence |
| --- | --- | --- |
| 1 | BPI 2019 | CC BY 4.0 |
| 7 | GLEIF Level 1 | CC0 |
Source: https://data.4tu.nl/x (DOI 10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1)
Zenodo: https://zenodo.org/api/records/13879980 and DOI 10.5281/zenodo.8412920
"""

CREDITS_COMPLETE = """# Data credits
BPI 2019: CC BY 4.0. doi 10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1
Zenodo 13879980 and 10.5281/zenodo.8412920, CC BY 4.0. GLEIF, CC0.
"""


def test_credits_pass_when_every_source_is_covered(tmp_path: Path) -> None:
    _write(tmp_path, {"docs/DATASETS.md": DATASETS_SNIPPET, "DATA_CREDITS.md": CREDITS_COMPLETE})
    assert checker.check_data_credits(tmp_path).status == "PASS"


def test_credits_fail_when_a_zenodo_record_is_missing(tmp_path: Path) -> None:
    incomplete = CREDITS_COMPLETE.replace("13879980", "")
    _write(tmp_path, {"docs/DATASETS.md": DATASETS_SNIPPET, "DATA_CREDITS.md": incomplete})
    assert checker.check_data_credits(tmp_path).status == "FAIL"


def test_credits_fail_when_file_is_absent(tmp_path: Path) -> None:
    _write(tmp_path, {"docs/DATASETS.md": DATASETS_SNIPPET})
    assert checker.check_data_credits(tmp_path).status == "FAIL"


def test_credits_fail_when_datasets_file_is_missing(tmp_path: Path) -> None:
    _write(tmp_path, {"DATA_CREDITS.md": CREDITS_COMPLETE})
    assert checker.check_data_credits(tmp_path).status == "FAIL"


# --- check_course_pack: milestones ----------------------------------------------------------------

MAKEFILE_OK = "gate3: env py-install ## Gate 3\n\tuv run pytest -q\neval: ## Eval\n\techo\n"


def _milestones(phases: range = range(10), extra: str = "make gate3") -> str:
    rows = "\n".join(f"| Phase {n} | Gate {n} | evidence | `{extra}` |" for n in phases)
    header = "| Phase | Gate | Evidence | Command |\n| --- | --- | --- | --- |\n"
    return f"# Milestones\n\n{header}{rows}\n"


def test_milestones_pass_with_all_phases_and_existing_targets(tmp_path: Path) -> None:
    _write(tmp_path, {"Makefile": MAKEFILE_OK, "course/MILESTONES.md": _milestones()})
    findings = checker.check_milestones(tmp_path)
    assert _statuses(findings) == ["PASS", "PASS"]


def test_milestones_fail_on_unknown_make_target(tmp_path: Path) -> None:
    _write(
        tmp_path, {"Makefile": MAKEFILE_OK, "course/MILESTONES.md": _milestones(extra="make gate9")}
    )
    assert "FAIL" in _statuses(checker.check_milestones(tmp_path))


def test_milestones_fail_when_a_phase_is_missing(tmp_path: Path) -> None:
    _write(tmp_path, {"Makefile": MAKEFILE_OK, "course/MILESTONES.md": _milestones(range(9))})
    assert "FAIL" in _statuses(checker.check_milestones(tmp_path))


def test_milestones_fail_when_a_phase_row_has_no_command(tmp_path: Path) -> None:
    text = _milestones().replace(
        "| Phase 4 | Gate 4 | evidence | `make gate3` |", "| Phase 4 | Gate 4 | evidence | none |"
    )
    _write(tmp_path, {"Makefile": MAKEFILE_OK, "course/MILESTONES.md": text})
    assert "FAIL" in _statuses(checker.check_milestones(tmp_path))


def test_milestones_fail_when_file_is_missing(tmp_path: Path) -> None:
    assert _statuses(checker.check_milestones(tmp_path)) == ["FAIL", "FAIL"]


def test_milestones_fail_without_any_command(tmp_path: Path) -> None:
    text = "| Phase 0 | Gate 0 | e | none |\n" + "".join(
        f"| Phase {n} | Gate {n} | e | none |\n" for n in range(1, 10)
    )
    _write(tmp_path, {"Makefile": MAKEFILE_OK, "course/MILESTONES.md": text})
    assert "FAIL" in _statuses(checker.check_milestones(tmp_path))


# --- check_course_pack: secrets -------------------------------------------------------------------


def test_secret_scan_flags_real_looking_keys(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "a.md": "key AKIAABCDEFGHIJKLMNOP here\n",
            "b.md": "-----BEGIN RSA PRIVATE KEY-----\n",
            "c.md": "password = 'Zx9kQp2mWv7rTn4bYc8s'\n",
        },
    )
    hits = checker.scan_secrets(tmp_path)
    assert len(hits) == 3


def test_secret_scan_ignores_code_identifiers_and_fake_test_values(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "code.py": (
                "api_key = gateway.new_hash(API_HASH_LENGTH)\n"
                "password = config.passwords[user.username]\n"
                'TOKEN = "sentinel-actions-token-api-5-6"  # noqa: S105 (a test double)\n'
                'secret = "Zq9xTopSecretValue7"  # noqa: S105 - fake test value\n'
            ),
        },
    )
    assert checker.scan_secrets(tmp_path) == []


def test_secret_scan_ignores_placeholders(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "a.md": "ANTHROPIC_API_KEY=<redacted>\n",
            "b.md": 'password = "example-password-123456"\n',
            "c.md": "token = set-by-push-secrets-value-here\n",
        },
    )
    assert checker.scan_secrets(tmp_path) == []


def test_secret_scan_handles_missing_root_and_single_file(tmp_path: Path) -> None:
    assert checker.scan_secrets(tmp_path / "absent") == []
    single = tmp_path / "one.md"
    single.write_text("token = 'Zx9kQp2mWv7rTn4bYc8s'\n", encoding="utf-8")
    assert checker.scan_secrets(single) == ["one.md:1: generic-credential"]


def test_secret_scan_skips_binary_files(tmp_path: Path) -> None:
    (tmp_path / "blob.bin").write_bytes(b"\x00AKIAABCDEFGHIJKLMNOP")
    assert checker.scan_secrets(tmp_path) == []


# --- check_course_pack: manifest ------------------------------------------------------------------


def test_manifest_failure_modes(tmp_path: Path) -> None:
    assert checker.check_manifest(tmp_path).status == "FAIL"  # missing file
    _write(tmp_path, {"course/starter.manifest": "copy a b\n"})
    assert checker.check_manifest(tmp_path).status == "FAIL"  # unparseable
    _write(tmp_path, {"course/starter.manifest": "keep trainer/x.py\n"})
    assert checker.check_manifest(tmp_path).status == "FAIL"  # forbidden keep
    _write(tmp_path, {"course/starter.manifest": "keep nope/missing.md\n"})
    assert checker.check_manifest(tmp_path).status == "FAIL"  # missing source
    _write(tmp_path, {"course/starter.manifest": "stub .env\n", "x.txt": "x"})
    assert checker.check_manifest(tmp_path).status == "FAIL"  # forbidden stub
    _write(tmp_path, {"course/starter.manifest": "keep x.txt\n"})
    assert checker.check_manifest(tmp_path).status == "PASS"


def test_manifest_redact_must_target_a_kept_or_stubbed_path(tmp_path: Path) -> None:
    _write(tmp_path, {"x.txt": "x\n", "course/starter.manifest": "keep x.txt\nredact y.md a\n"})
    assert checker.check_manifest(tmp_path).status == "FAIL"
    _write(tmp_path, {"course/starter.manifest": "keep x.txt\nredact x.txt x\n"})
    assert checker.check_manifest(tmp_path).status == "PASS"


def test_manifest_warns_on_keep_sources_git_does_not_track(tmp_path: Path) -> None:
    _write(tmp_path, {"tracked.txt": "a\n", "draft.txt": "b\n"})
    _track(tmp_path, "tracked.txt")
    _write(tmp_path, {"course/starter.manifest": "keep tracked.txt\nkeep draft.txt\n"})
    finding = checker.check_manifest(tmp_path)
    assert finding.status == "WARN"
    assert "draft.txt" in finding.detail


# --- check_course_pack: learner Makefile ----------------------------------------------------------

LEARNER_MAKEFILE = """# Learner targets.
.PHONY: help env up down ps test lint gate py-install

env: ## Create .env from .env.example
\tbash infra/scripts/local_env.sh

up: env ## Start the local stack
\tdocker compose up -d

down: ## Stop the local stack
\tdocker compose down

py-install: ## Sync the workspace
\tuv sync --locked --all-packages

test: py-install ## Unit tests that need no stack
\tuv run pytest -q --no-cov -m "not live" dataplane/tests

lint: py-install ## Ruff and mypy
\tuv run ruff check .

gate: env py-install ## Gate suites on the live stack
\tuv run pytest -q --tb=short tests/gate2

ps: ## Show service status
\tdocker compose ps

help: ## List the learner targets
\t@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  %-16s %s\\n", $$1, $$2}' $(MAKEFILE_LIST)
"""  # noqa: E501 - the awk line is a Makefile recipe, kept verbatim


def _makefile_finding(tmp_path: Path, text: str) -> str:
    path = tmp_path / "Makefile"
    path.write_text(text, encoding="utf-8")
    return checker.check_learner_makefile(path).status


def test_learner_makefile_passes_with_required_targets_and_help(tmp_path: Path) -> None:
    assert _makefile_finding(tmp_path, LEARNER_MAKEFILE) == "PASS"


@pytest.mark.parametrize(
    "replacement",
    [
        ("test: py-install ## Unit tests", "test: py-install plant ## Unit tests"),
        ("\n\tdocker compose down", "\n\t$(MAKE) nowhere"),
        ("down: ## Stop the local stack", "down:"),
        ("gate: env py-install ## Gate suites on the live stack", "gate: env py-install"),
        ("ps: ## Show service status", "plant-seed: ## Trainer only\n\techo\n\nps: ## Show"),
    ],
)
def test_learner_makefile_fails_on_unresolved_forbidden_or_undocumented_targets(
    tmp_path: Path, replacement: tuple[str, str]
) -> None:
    old, new = replacement
    assert old in LEARNER_MAKEFILE, old
    assert _makefile_finding(tmp_path, LEARNER_MAKEFILE.replace(old, new, 1)) == "FAIL"


def test_learner_makefile_fails_when_a_required_target_is_missing(tmp_path: Path) -> None:
    text = LEARNER_MAKEFILE.replace(
        "gate: env py-install ## Gate suites on the live stack\n"
        "\tuv run pytest -q --tb=short tests/gate2\n",
        "",
    )
    assert _makefile_finding(tmp_path, text) == "FAIL"


def test_learner_makefile_fails_when_missing(tmp_path: Path) -> None:
    assert checker.check_learner_makefile(tmp_path / "absent").status == "FAIL"


# --- check_course_pack: .gitmodules pin and README note -------------------------------------------

STARTER_GITMODULES = """[submodule "platform/open-foundry"]
\tpath = platform/open-foundry
\turl = https://github.com/KanavjeetS/open-foundry.git
\t# Pinned to tag v0.4.1-ct.3. Fetch with: git submodule update --init
[submodule "erpnext/frappe_docker"]
\tpath = erpnext/frappe_docker
\turl = https://github.com/frappe/frappe_docker.git
"""


def test_gitmodules_text_must_point_at_the_public_fork_and_name_the_tag() -> None:
    assert checker.gitmodules_problems(STARTER_GITMODULES) == []
    assert checker.gitmodules_problems("") != []
    assert checker.gitmodules_problems(STARTER_GITMODULES.replace("v0.4.1-ct.3", "v0.4")) != []
    assert checker.gitmodules_problems(STARTER_GITMODULES.replace("KanavjeetS", "other")) != []


def test_real_starter_gitmodules_source_pins_the_fork() -> None:
    text = (REPO / "course" / "starter.gitmodules").read_text(encoding="utf-8")
    assert checker.gitmodules_problems(text) == []


def test_real_learner_makefile_source_targets_resolve() -> None:
    assert checker.check_learner_makefile(REPO / "course" / "starter.Makefile").status == "PASS"


def test_real_learner_catalog_variant_lists_only_learner_classes() -> None:
    text = (REPO / "course" / "starter.catalog.py").read_text(encoding="utf-8")
    assert "planted" not in text
    assert '{"observed", "derived", "assigned_for_teaching", "synthetic"}' in text


def test_real_starter_readme_explains_submodule_init() -> None:
    assert "git submodule update --init" in (REPO / "course" / "README.md").read_text(
        encoding="utf-8"
    )


# --- check_course_pack: starter -------------------------------------------------------------------


@pytest.fixture
def built_starter(tmp_path: Path) -> Iterator[Path]:
    target = tmp_path / "starter"
    _write(
        target,
        {
            "LICENSE": "GNU AFFERO GENERAL PUBLIC LICENSE\n   Version 3, 19 November 2007\n",
            "loader/src/ct_loader/land.py": "def land() -> None:\n    return None\n",
            "Makefile": LEARNER_MAKEFILE,
            ".gitmodules": STARTER_GITMODULES,
            "README.md": "# Learner\n\nRun `git submodule update --init` after cloning.\n",
        },
    )
    yield target


def test_starter_missing_is_a_failure(tmp_path: Path) -> None:
    findings = checker.check_starter(tmp_path, tmp_path / "absent")
    assert _statuses(findings) == ["FAIL"]


def test_starter_with_forbidden_path_fails(built_starter: Path, tmp_path: Path) -> None:
    _write(built_starter, {"trainer/answer_key.json": "{}"})
    findings = checker.check_starter(tmp_path, built_starter)
    assert _status(findings, "starter_paths") == "FAIL"


def test_starter_with_seed_value_in_kept_file_fails(built_starter: Path, tmp_path: Path) -> None:
    _write(built_starter, {"loader/src/ct_loader/land.py": "CT_PLANT_SEED_HIDDEN=918273645\n"})
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_spoilers") == "FAIL"


@pytest.mark.parametrize(
    "line",
    [
        "# the planted cases",
        "# join trainer.planted_value here",
        "# see the answer key",
        "# call plant_run()",
        "# log rows in MISS_LOG",
        "# PLANTING step",
        "# CT_PLANT_SEED_PUBLIC =",
        "# CT_SYNTH_SEED=abcdefgh1234",
    ],
)
def test_starter_spoiler_patterns_fail(built_starter: Path, tmp_path: Path, line: str) -> None:
    _write(built_starter, {"loader/src/ct_loader/land.py": f"{line}\n"})
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_spoilers") == "FAIL"


# --- protective exclusions: the deploy script's release filter names answer_key by design --------

DEPLOY_REL = "infra/deploy/deploy.sh"
DEPLOY_FILTER = "    grep -zEv '^(trainer|data)/|(^|/)\\.env$|answer_key' |\n"


def test_protective_exclusions_name_only_the_deploy_script_filter() -> None:
    assert {path for path, _, _ in checker.PROTECTIVE_EXCLUSIONS} == {DEPLOY_REL}
    assert {name for _, name, _ in checker.PROTECTIVE_EXCLUSIONS} == {"answer-key"}


def test_each_protective_exclusion_fragment_is_on_a_real_deploy_script_line() -> None:
    text = (REPO / DEPLOY_REL).read_text(encoding="utf-8")
    patterns = dict(checker.SPOILER_PATTERNS)
    for _path, name, fragment in checker.PROTECTIVE_EXCLUSIONS:
        matching = [line for line in text.splitlines() if fragment in line]
        assert len(matching) == 1, fragment
        assert patterns[name].search(matching[0]), fragment


def test_real_deploy_script_has_no_spoiler_hit_outside_the_allowlist(tmp_path: Path) -> None:
    _write(tmp_path, {DEPLOY_REL: (REPO / DEPLOY_REL).read_text(encoding="utf-8")})
    assert checker._spoiler_hits(tmp_path) == []


def test_protective_exclusion_is_excused_on_its_own_line_in_the_deploy_script(
    built_starter: Path, tmp_path: Path
) -> None:
    _write(built_starter, {DEPLOY_REL: DEPLOY_FILTER})
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_spoilers") == "PASS"


@pytest.mark.parametrize(
    ("rel", "line"),
    [
        ("loader/src/deploy.sh", DEPLOY_FILTER),  # same text in another file
        (DEPLOY_REL, "# see the answer key\n"),  # another line of the deploy script
        (DEPLOY_REL, "    grep -zEv 'planted|answer_key' |\n"),  # excused name, other spoiler
        (DEPLOY_REL, "    echo 'planted'  # grep -zEv answer_key\n"),  # planted is not excused
    ],
)
def test_protective_exclusion_does_not_excuse_anything_else(
    tmp_path: Path, rel: str, line: str
) -> None:
    _write(tmp_path, {rel: line})
    assert checker._spoiler_hits(tmp_path) != []


def test_starter_without_agpl_licence_fails(built_starter: Path, tmp_path: Path) -> None:
    _write(built_starter, {"LICENSE": "MIT License\n"})
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_licence") == "FAIL"


def test_starter_without_learner_makefile_fails(built_starter: Path, tmp_path: Path) -> None:
    (built_starter / "Makefile").unlink()
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_makefile") == "FAIL"


def test_starter_with_platform_tree_or_no_gitmodules_fails(
    built_starter: Path, tmp_path: Path
) -> None:
    _write(built_starter, {"platform/open-foundry/README.md": "copied tree\n"})
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_submodule") == "FAIL"
    (built_starter / ".gitmodules").unlink()
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_submodule") == "FAIL"


def test_starter_readme_must_explain_submodule_init(built_starter: Path, tmp_path: Path) -> None:
    _write(built_starter, {"README.md": "# Learner\n"})
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_readme") == "FAIL"


def test_clean_starter_passes_forbidden_checks(built_starter: Path, tmp_path: Path) -> None:
    findings = checker.check_starter(tmp_path, built_starter)
    assert "FAIL" not in _statuses(findings)


def test_starter_warns_on_missing_workspace_member_and_empty_dirs(tmp_path: Path) -> None:
    starter_dir = tmp_path / "starter"
    _write(
        starter_dir,
        {
            "LICENSE": "GNU AFFERO GENERAL PUBLIC LICENSE\n   Version 3, 19 November 2007\n",
            "pyproject.toml": 'members = [\n  "dataplane",\n  "webapi",\n]\n',
        },
    )
    (starter_dir / "dataplane").mkdir()
    (starter_dir / "dataplane" / "x.py").write_text("x = 1\n", encoding="utf-8")
    (starter_dir / "empty").mkdir()
    statuses = {f.name: f.status for f in checker.check_starter(tmp_path, starter_dir)}
    assert statuses["starter_workspace"] == "WARN"
    assert statuses["starter_empty_dirs"] == "WARN"


def test_starter_without_pyproject_warns(built_starter: Path, tmp_path: Path) -> None:
    statuses = {f.name: f.status for f in checker.check_starter(tmp_path, built_starter)}
    assert statuses["starter_workspace"] == "WARN"


def test_starter_doc_commands_missing_from_makefile_warn(
    built_starter: Path, tmp_path: Path
) -> None:
    # The builder copies course/MILESTONES.md to course/MILESTONES.md in the starter.
    _write(built_starter, {"course/MILESTONES.md": "| 1 | x | y | `make seed` |\n"})
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_doc_commands") == "WARN"


def test_workspace_members_absent_from_pyproject() -> None:
    assert checker._workspace_members("[project]\nname = 'x'\n") == []


# --- integration: the real repository ------------------------------------------------------------


def test_real_marking_sums_to_100() -> None:
    assert checker.check_marking(REPO).status == "PASS"


def test_real_data_credits_cover_every_dataset() -> None:
    assert checker.check_data_credits(REPO).status == "PASS"


def test_real_milestones_reference_existing_targets() -> None:
    assert "FAIL" not in _statuses(checker.check_milestones(REPO))


def test_real_manifest_is_safe_and_points_at_real_files() -> None:
    assert "FAIL" not in _statuses([checker.check_manifest(REPO)])


def test_real_course_docs_have_no_secrets() -> None:
    assert checker.scan_secrets(REPO / "course") == []
    assert checker.scan_secrets(REPO / "DATA_CREDITS.md") == []


def test_main_reports_failures_and_exit_status(tmp_path: Path) -> None:
    assert checker.main(["--repo", str(tmp_path), "--starter", str(tmp_path / "none")]) == 1


# --- branch coverage for the builder and the checker ------------------------------------------


@pytest.mark.parametrize(
    ("rel", "marker"),
    [
        ("x/config.json", '"todo"'),
        ("x/query.sql", "-- TODO(learner)"),
        ("x/view.ts", "// TODO(learner)"),
        ("x/notes.txt", "# TODO(learner)"),
        ("x/test_thing.py", "pytest.mark.skip"),
    ],
)
def test_stub_content_matches_file_type(rel: str, marker: str) -> None:
    assert marker in starter.stub_content(rel)


def test_a_python_stub_lets_kept_modules_type_check_their_imports(tmp_path: Path) -> None:
    # Kept code imports names from stubbed modules (synth/* from build_ont.types, the worker from
    # the catalogue). A typed module __getattr__ declares them to mypy without giving them away,
    # and the module still fails loudly when imported.
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "stubbed.py").write_text(starter.stub_content("pkg/stubbed.py"), encoding="utf-8")
    (pkg / "user.py").write_text(
        "from pkg.stubbed import TYPE_NAME\n\nVALUE = TYPE_NAME\n", encoding="utf-8"
    )
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--strict", "pkg"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    with pytest.raises(NotImplementedError):
        runpy.run_path(str(pkg / "stubbed.py"))


@pytest.mark.parametrize("path", ["/etc/passwd", "a/../b", ""])
def test_manifest_rejects_paths_outside_the_repo(path: str) -> None:
    with pytest.raises(starter.StarterError):
        starter.parse_manifest(f"keep {path}\n")


def test_starter_lists_pyproject_members_that_are_present(tmp_path: Path) -> None:
    starter_dir = tmp_path / "starter"
    _write(starter_dir, {"pyproject.toml": 'members = [\n  "dataplane",\n]\n'})
    (starter_dir / "dataplane").mkdir()
    statuses = {f.name: f.status for f in checker.check_starter(tmp_path, starter_dir)}
    assert statuses["starter_workspace"] == "PASS"


# --- day-one starter (lead decisions, 19 Dec 2026) ---------------------------------------------

STARTER_CONFTEST = REPO / "course" / "starter.conftest.py"
STARTER_SAMPLE = REPO / "course" / "starter.sample.py"
STARTER_MAKEFILE = REPO / "course" / "starter.Makefile"
MIGRATIONS = "infra/postgres/migrations/"
SHIPPED_MIGRATIONS = {
    "0002_dataplane.sql",
    "0003_security.sql",
    "0004_review_fixes.sql",
    "0005_app_login.sql",
    "0007_stg_bpi.sql",
}
BUILD_ARTIFACT_FILES = {
    ".venv/lib/site/planted_note.py": "# planted cases\n",
    "node_modules/pkg/answer_key.json": "{}\n",
    "__pycache__/planted.cpython-312.pyc": "bytes\n",
    "build/dq-report.html": "<p>planted</p>\n",
}


def test_starter_scan_skips_build_artifact_directories(built_starter: Path, tmp_path: Path) -> None:
    _write(built_starter, BUILD_ARTIFACT_FILES)
    findings = checker.check_starter(tmp_path, built_starter)
    assert _status(findings, "starter_paths") == "PASS"
    assert _status(findings, "starter_spoilers") == "PASS"
    assert _status(findings, "starter_secrets") == "PASS"


def test_starter_scan_still_flags_a_spoiler_beside_build_artifacts(
    built_starter: Path, tmp_path: Path
) -> None:
    _write(built_starter, BUILD_ARTIFACT_FILES)
    _write(built_starter, {"loader/src/ct_loader/land.py": "# planted cases\n"})
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_spoilers") == "FAIL"


def test_milestones_accept_targets_defined_only_in_the_starter_makefile(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "Makefile": MAKEFILE_OK,
            "course/starter.Makefile": "ingest-demo: ## Load the demo\n\techo\n",
            "course/MILESTONES.md": _milestones(extra="make ingest-demo"),
        },
    )
    assert _statuses(checker.check_milestones(tmp_path)) == ["PASS", "PASS"]


def test_milestones_reject_a_target_that_neither_makefile_defines(tmp_path: Path) -> None:
    _write(
        tmp_path,
        {
            "Makefile": MAKEFILE_OK,
            "course/starter.Makefile": "ingest-demo: ## Load the demo\n\techo\n",
            "course/MILESTONES.md": _milestones(extra="make nowhere"),
        },
    )
    assert "FAIL" in _statuses(checker.check_milestones(tmp_path))


def test_starter_migration_that_reads_the_ontology_fails(
    built_starter: Path, tmp_path: Path
) -> None:
    _write(
        built_starter,
        {
            "infra/postgres/migrations/0007_stg_bpi.sql": (
                "REVOKE INSERT ON ont.property FROM ct_loader;\n"
            )
        },
    )
    findings = checker.check_starter(tmp_path, built_starter)
    assert _status(findings, "starter_migrations") == "FAIL"


def test_starter_migration_comments_and_clean_sql_pass(built_starter: Path, tmp_path: Path) -> None:
    _write(
        built_starter,
        {
            "infra/postgres/migrations/0002_dataplane.sql": (
                "-- the ontology (ont.supplier) is learner work\nCREATE SCHEMA IF NOT EXISTS raw;\n"
            )
        },
    )
    assert _status(checker.check_starter(tmp_path, built_starter), "starter_migrations") == "PASS"


def test_starter_conftest_turns_learner_todo_into_a_skip(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_text(
        STARTER_CONFTEST.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "learner_stub.py").write_text(
        'raise NotImplementedError("TODO(learner): build me")\n', encoding="utf-8"
    )
    (tmp_path / "test_uses_stub.py").write_text(
        "from learner_stub import VALUE\n\n\ndef test_value() -> None:\n    assert VALUE\n",
        encoding="utf-8",
    )
    (tmp_path / "test_plain.py").write_text(
        "def test_plain() -> None:\n    assert True\n", encoding="utf-8"
    )
    run = subprocess.run(  # noqa: S603 - fixed argv, temporary directory only
        [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 passed, 1 skipped" in run.stdout
    assert "learner TODO" in run.stdout


def test_starter_conftest_deselects_the_learner_built_grant_test(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_text(
        STARTER_CONFTEST.read_text(encoding="utf-8"), encoding="utf-8"
    )
    infra = tmp_path / "tests" / "infra"
    infra.mkdir(parents=True)
    (infra / "test_foundry_auth.py").write_text(
        "def test_the_grant_list_is_the_35_bridged_pack_tables() -> None:\n"
        "    raise AssertionError('learner-built grants: must be deselected')\n\n\n"
        "def test_another_check_in_the_same_module() -> None:\n"
        "    assert True\n",
        encoding="utf-8",
    )
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--rootdir=.",
            "tests/infra/test_foundry_auth.py",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 passed, 1 deselected" in run.stdout


def test_starter_sample_is_learner_safe_and_imports(tmp_path: Path) -> None:
    text = STARTER_SAMPLE.read_text(encoding="utf-8")
    for name, pattern in checker.SPOILER_PATTERNS:
        assert pattern.search(text) is None, name
    spec = importlib.util.spec_from_file_location("starter_sample", STARTER_SAMPLE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up by name
    spec.loader.exec_module(module)
    assert module.PoFacts().grs == ()


def test_real_manifest_ships_only_migrations_without_ontology_dependencies() -> None:
    spec = starter.parse_manifest(
        (REPO / "course" / "starter.manifest").read_text(encoding="utf-8")
    )
    assert MIGRATIONS not in [src for src, _dst in spec.keep]
    shipped = {
        Path(src).name
        for src, _dst in spec.keep
        if src.startswith(MIGRATIONS) and src.endswith(".sql")
    }
    assert shipped == SHIPPED_MIGRATIONS
    assert any(rel == MIGRATIONS + "0007_stg_bpi.sql" for rel, _pattern in spec.redact)


RELEASED_BY_TRAINERS = (
    "0010_synth.sql",
    "0011_logic.sql",
    "0012_actions.sql",
    "0013_actions_hardening.sql",
    "0014_workbench.sql",
    "0015_assistant.sql",
    "0016_kl.sql",
    "0017_action_hold_writeback.sql",
)


def test_real_course_docs_say_trainers_release_migrations_10_to_17_after_week_2() -> None:
    readme = (REPO / "course" / "README.md").read_text(encoding="utf-8")
    trainers = " ".join(readme.split("## For trainers", 1)[1].replace("\\\n", " ").split())
    copy = " ".join(f"{MIGRATIONS}{name}" for name in RELEASED_BY_TRAINERS)
    assert f"cp {copy} <team-repo>/{MIGRATIONS}" in trainers
    assert "after its ontology milestone" in trainers

    week3 = (REPO / "course" / "MILESTONES.md").read_text(encoding="utf-8")
    week3 = week3.split("## Week 3", 1)[1].split("## Week 4", 1)[0]
    flat = " ".join(week3.split())
    assert "0010" in flat and "0017" in flat
    assert "trainer" in flat.lower() and "week 2" in flat.lower()


def test_real_manifest_wires_the_learner_sample_and_conftest() -> None:
    spec = starter.parse_manifest(
        (REPO / "course" / "starter.manifest").read_text(encoding="utf-8")
    )
    keeps = dict(spec.keep)
    assert keeps.get("course/starter.sample.py") == "loader/src/ct_loader/sample.py"
    assert keeps.get("course/starter.conftest.py") == "conftest.py"
    assert "loader/src/ct_loader/sample.py" in spec.drop


def test_real_manifest_marks_phase_6_to_9_provided_and_withholds_load_tests() -> None:
    spec = starter.parse_manifest(
        (REPO / "course" / "starter.manifest").read_text(encoding="utf-8")
    )
    kept = {src for src, _dst in spec.keep}  # parse_manifest strips trailing slashes
    for path in ("webapi", "web", "assistant", "knowledge", "infra/terraform", "infra/deploy"):
        assert path in kept, path
    assert "tests/load" in spec.drop


def test_real_starter_pyproject_lists_the_provided_webapi_member() -> None:
    text = (REPO / "course" / "starter.pyproject.toml").read_text(encoding="utf-8")
    assert "webapi" in checker._workspace_members(text)


def test_real_starter_makefile_has_the_day_one_and_eval_targets() -> None:
    targets = set(checker.TARGET_RE.findall(STARTER_MAKEFILE.read_text(encoding="utf-8")))
    for name in ("ingest-demo", "dq-report", "e2e", "eval-offline", "eval"):
        assert name in targets, name
    assert checker.check_learner_makefile(STARTER_MAKEFILE).status == "PASS"
