"""G7.9: answer-key separation (PHASE_7_PLAN section 2 and stop rules, section 6). Static only.

Only the trainer's own code may read the answer key, and the assistant never learns which exceptions
are planted. So no file under assistant/ or tests/gate7/ may name the key or refer to the trainer's
schema by its qualified name, or by its quoted name. The search words are spelled in pieces below,
so this file does not match its own search.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCANNED = (REPO / "assistant", REPO / "tests" / "gate7")
SKIPPED_DIRS = frozenset(
    {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "node_modules"}
)
PATTERNS = (
    re.compile("answer" + "_key"),
    re.compile(r"\btrainer\.[A-Za-z_]"),
    re.compile(r"""['"]trainer['"]"""),
)


def _scanned_files() -> Iterator[Path]:
    for root in SCANNED:
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix in {".pyc", ".gz", ".whl"}:
                continue
            if SKIPPED_DIRS.intersection(path.relative_to(REPO).parts):
                continue
            yield path


def _hits(text: str) -> list[str]:
    return [pattern.pattern for pattern in PATTERNS if pattern.search(text)]


def test_no_file_under_assistant_or_the_gate7_suite_names_the_key_or_the_trainer_schema() -> None:
    files = list(_scanned_files())
    assert len(files) > 50, "the scan reaches the assistant package and this suite"
    offending: dict[str, list[str]] = {}
    for path in files:
        found = _hits(path.read_text(encoding="utf-8", errors="replace"))
        if found:
            offending[str(path.relative_to(REPO))] = found
    assert offending == {}


def test_the_scan_flags_a_reference_it_is_meant_to_catch() -> None:
    """A control: the patterns do catch the key word, a qualified schema name and a quoted name."""
    assert _hits("x = 'answer" + "_key.json'")
    assert _hits("the tr" + "ainer.planted_case table")
    assert _hits("schema = 'tra" + "iner'")


def test_the_scan_does_not_flag_the_trainer_package_or_prose() -> None:
    """Words that are not references: the trainer's package path, and a sentence ending in the
    word. The assistant may say that the trainer scores its answers."""
    assert _hits("trainer/ct_trainer/eval_manifest.py") == []
    assert _hits("The trainer's scorer prints counts only. The trainer.") == []
