"""Gate 4, G4.7 and G4.8: boundaries of the logic layer (PHASE_4_PLAN section 9.1; task 4.21).

G4.7 (constraint: no ERPNext write outside actions/): an AST scan of logic/ for HTTP, ERPNext and
action imports, and has_table_privilege / has_column_privilege for the role ct_logic.
G4.8 (constraint: untrusted content is data): engine inputs are the keys of each JDM input list,
no free-text column is an engine input, reason strings are fixed literals, pm4py is imported only
in ct_conformance.

The suite also refuses any reference to the answer key or the trainer package (G4.1 and G4.2 are
scored in the trainer repository, PHASE_4_PLAN section 9.2).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest

from gate4.gate4_support import (
    LOGIC_DIR,
    REPO,
    RULE_IDS,
    SPECS_DIR,
    Conn,
    imported_modules,
    jdm_input_fields,
    jdm_table,
    matching_modules,
    one,
    rows,
    tracked_python_files,
)

# G4.7: no module under logic/ imports an HTTP client, the ERPNext code or the action service.
FORBIDDEN_LOGIC_IMPORTS: Final[tuple[str, ...]] = (
    "httpx",
    "requests",
    "urllib.request",
    "frappe",
    "ct_actions",
    "ct_dataplane.connectors.erpnext",
)
# G4.7: the only ont columns ct_logic may UPDATE besides ont.exception (catalog, migration 0011).
SUPPLIER_UPDATE_COLUMNS: Final[frozenset[str]] = frozenset(
    {"risk_score", "_ont_hash", "_load_id", "_loaded_at"}
)
# G4.8: columns whose text is untrusted (supplier and user free text).
FREE_TEXT_COLUMNS: Final[frozenset[str]] = frozenset(
    {"description", "notes", "name", "invoice_number"}
)
SPEC_RULE_IDS: Final[dict[str, str]] = {
    "r1": "R1",
    "r2": "R2",
    "r3": "R3",
    "r4": "R4",
    "r5": "R5",
    "r6": "R6",
    "r7": "R7",
    "r8": "R8",
    "dq1": "DQ1",
}
FIXED_REASON: Final = re.compile(r'^"[A-Z0-9_]+"$')
SUITE_DIR: Final[Path] = Path(__file__).resolve().parent
# Built from parts so that this file does not contain the strings it looks for.
ANSWER_KEY_PATTERN: Final = re.compile("answer" + "_key")
TRAINER_PACKAGE_PATTERN: Final = re.compile("ct" + "_trainer")
TRAINER_PATH_PATTERN: Final = re.compile("trainer" + r"[/\\]")


def _logic_sources() -> Iterator[Path]:
    for path in sorted(LOGIC_DIR.rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path


def _parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _engine_inputs(tree: ast.AST) -> tuple[set[str], set[str]]:
    """The keys of every `inputs={...}` dict literal of a spec module, and the free-text columns
    that a value of such a dict reads (row["name"] and the like)."""
    keys: set[str] = set()
    free_text: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.keyword) and node.arg == "inputs"):
            continue
        if not isinstance(node.value, ast.Dict):
            keys.add("<not a dict literal>")
            continue
        for key in node.value.keys:
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                keys.add(key.value)
            else:
                keys.add("<non-literal key>")
        for value in node.value.values:
            for sub in ast.walk(value):
                if (
                    isinstance(sub, ast.Subscript)
                    and isinstance(sub.slice, ast.Constant)
                    and sub.slice.value in FREE_TEXT_COLUMNS
                ):
                    free_text.add(str(sub.slice.value))
    return keys, free_text


# --- G4.7 ----------------------------------------------------------------------------------------


def test_g4_7_no_logic_module_imports_an_http_client_or_the_erp_path() -> None:
    """G4.7 passes when: "No module under logic/ imports httpx, requests, urllib.request, frappe,
    ct_actions or ct_dataplane.connectors.erpnext" (AST scan of every .py file under logic/)."""
    offenders: dict[str, list[str]] = {}
    for path in _logic_sources():
        found = matching_modules(imported_modules(_parse(path)), FORBIDDEN_LOGIC_IMPORTS)
        if found:
            offenders[path.relative_to(REPO).as_posix()] = sorted(found)
    assert offenders == {}


def test_g4_7_scanner_flags_a_forbidden_import_and_passes_a_clean_one() -> None:
    """The G4.7 scanner is not vacuous: it flags each forbidden form and passes ordinary imports."""
    dirty = ast.parse(
        "import httpx\nfrom ct_dataplane.connectors import erpnext\nfrom urllib import request\n"
    )
    assert matching_modules(imported_modules(dirty), FORBIDDEN_LOGIC_IMPORTS) == {
        "httpx",
        "ct_dataplane.connectors.erpnext",
        "urllib.request",
    }
    clean = ast.parse("import json\nfrom ct_logic import clock\nfrom urllib import parse\n")
    assert matching_modules(imported_modules(clean), FORBIDDEN_LOGIC_IMPORTS) == set()


@pytest.fixture
def logic_role(owner: Conn) -> Conn:
    if not one(owner, "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ct_logic')"):
        pytest.skip("role ct_logic does not exist: run make db-migrate")
    return owner


def test_g4_7_ct_logic_has_no_grant_on_raw_stg_or_trainer(logic_role: Conn) -> None:
    """G4.7 passes when: "ct_logic holds no grant on raw/stg/trainer" (catalog query)."""
    tables = rows(
        logic_role,
        "SELECT n.nspname || '.' || c.relname FROM pg_class AS c "
        "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
        "WHERE n.nspname IN ('raw', 'stg', 'trainer') AND c.relkind IN ('r', 'p', 'v', 'm', 'f') "
        "AND (has_table_privilege('ct_logic', c.oid, "
        "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
        "OR has_any_column_privilege('ct_logic', c.oid, 'SELECT,INSERT,UPDATE,REFERENCES')) "
        "ORDER BY 1",
    )
    schemas = rows(
        logic_role,
        "SELECT nspname FROM pg_namespace WHERE nspname IN ('raw', 'stg', 'trainer') "
        "AND has_schema_privilege('ct_logic', nspname, 'USAGE') ORDER BY 1",
    )
    assert tables == []
    assert schemas == []


def test_g4_7_ct_logic_writes_only_exception_and_four_supplier_columns(logic_role: Conn) -> None:
    """G4.7 passes when: "no write on ont except exception and the four supplier columns"."""
    table_writes = rows(
        logic_role,
        "SELECT n.nspname || '.' || c.relname, p.priv FROM pg_class AS c "
        "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
        "CROSS JOIN unnest(ARRAY['INSERT', 'UPDATE', 'DELETE', 'TRUNCATE']) AS p(priv) "
        "WHERE n.nspname = 'ont' AND c.relkind IN ('r', 'p') "
        "AND has_table_privilege('ct_logic', c.oid, p.priv) ORDER BY 1, 2",
    )
    allowed_table_writes = {("ont.exception", "INSERT"), ("ont.exception", "UPDATE")}
    assert set(table_writes) <= allowed_table_writes, f"unexpected writes: {table_writes}"
    # Positive control: the grants the logic needs (migration 0011) are visible to the query.
    assert allowed_table_writes <= set(table_writes), "ct_logic cannot write ont.exception"

    column_updates = rows(
        logic_role,
        "SELECT n.nspname || '.' || c.relname, a.attname FROM pg_attribute AS a "
        "JOIN pg_class AS c ON c.oid = a.attrelid "
        "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'ont' AND c.relkind IN ('r', 'p') AND a.attnum > 0 "
        "AND NOT a.attisdropped "
        "AND has_column_privilege('ct_logic', c.oid, a.attnum, 'UPDATE') ORDER BY 1, 2",
    )
    unexpected = [
        f"{table}.{column}"
        for table, column in column_updates
        if table != "ont.exception"
        and not (table == "ont.supplier" and column in SUPPLIER_UPDATE_COLUMNS)
    ]
    assert unexpected == []
    granted = {f"{table}.{column}" for table, column in column_updates}
    assert "ont.supplier.risk_score" in granted, "ct_logic cannot update the supplier risk score"


# --- G4.8 ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("module", sorted(SPEC_RULE_IDS))
def test_g4_8_engine_inputs_are_the_keys_of_the_jdm_input_list(module: str) -> None:
    """G4.8 passes when: "Engine inputs are only the keys declared in each JDM input list" (the
    inputs dict literals of each spec module, checked against logic/rules/<rule>.json)."""
    rule = SPEC_RULE_IDS[module]
    keys, _ = _engine_inputs(_parse(SPECS_DIR / f"{module}.py"))
    assert keys, f"{rule}: no inputs dict found in specs/{module}.py"
    declared = set(jdm_input_fields(rule))
    assert keys <= declared, f"{rule}: inputs not declared in the JDM: {sorted(keys - declared)}"


def test_g4_8_no_free_text_column_is_an_engine_input() -> None:
    """G4.8 passes when: "no free-text column (description, notes, name, invoice_number) is an
    engine input" (both the JDM input lists and the values of the spec inputs dicts)."""
    declared_free = {
        rule: sorted(FREE_TEXT_COLUMNS & set(jdm_input_fields(rule))) for rule in RULE_IDS
    }
    assert {rule: found for rule, found in declared_free.items() if found} == {}
    read_free: dict[str, list[str]] = {}
    for module in sorted(SPEC_RULE_IDS):
        _, free_text = _engine_inputs(_parse(SPECS_DIR / f"{module}.py"))
        if free_text:
            read_free[SPEC_RULE_IDS[module]] = sorted(free_text)
    assert read_free == {}


def test_g4_8_reason_cells_are_fixed_strings_and_never_inputs() -> None:
    """G4.8 passes when: "reason comes only from the tables' fixed strings" (every reason cell of
    every decision table is a quoted upper-case literal; reason is never an engine input)."""
    bad: list[str] = []
    for rule in RULE_IDS:
        table = jdm_table(rule)
        if "reason" in jdm_input_fields(rule):
            bad.append(f"{rule}: reason is an input")
        for row in table["rules"]:
            cell = str(row.get("reason", ""))
            if not FIXED_REASON.match(cell):
                bad.append(f"{rule}: reason cell {cell!r} is not a fixed string")
    assert bad == []


def test_g4_8_pm4py_is_imported_only_by_ct_conformance() -> None:
    """G4.8 passes when: "pm4py imported only in ct_conformance" (every tracked .py file)."""
    files = tracked_python_files()
    if files is None:
        pytest.skip("this is not a git checkout: the tracked Python files cannot be listed")
    offenders: list[str] = []
    for path in files:
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith("logic/conformance/") or not path.is_file():
            continue
        try:
            tree = _parse(path)
        except (SyntaxError, UnicodeDecodeError):
            continue
        if matching_modules(imported_modules(tree), ("pm4py",)):
            offenders.append(rel)
    assert offenders == []


# --- Suite hygiene (G4.1 and G4.2 are scored in the trainer repository) --------------------------


def test_g4_suite_never_refers_to_the_scoring_key_or_the_trainer_package() -> None:
    """The public suite must not read the answer key or import the trainer package. The scorer of
    G4.1 and G4.2 lives in the trainer repository (PHASE_4_PLAN section 9.2)."""
    hits: list[str] = []
    for path in sorted(SUITE_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for pattern in (ANSWER_KEY_PATTERN, TRAINER_PACKAGE_PATTERN, TRAINER_PATH_PATTERN):
            if pattern.search(text):
                hits.append(path.name)
                break
    assert hits == []
