"""Static checks of the builder's SQL text (Phase 3, task 3.8; spec section 7.7).

The statements run against Postgres in the live tests. These tests check the shape that the builder
depends on: the select lists match the columns, every select orders by id, ties in the context
tables break on event_id, and no value is formatted into SQL.
"""

from __future__ import annotations

import re

from ct_loader.build_ont.links import EVENT_OBJECT_SQL
from ct_loader.build_ont.sql import CTX_SQL, SELECT_SQL
from ct_loader.build_ont.types import COLUMNS, FLOW_TYPE, TABLE_ORDER

BOOKKEEPING = frozenset({"_ont_hash", "_load_id", "_loaded_at"})
# Tables with a SELECT: organization (ensure_org) and event_object (links.py) have none.
OBJECT_TABLES = tuple(name for name in TABLE_ORDER if name not in ("organization", "event_object"))


def _top_level(sql: str) -> list[tuple[int, str]]:
    """(depth, char) for each character outside single quotes; double-quoted identifiers stay."""
    out: list[tuple[int, str]] = []
    depth = 0
    quoted = False
    for char in sql:
        if quoted:
            if char == "'":
                quoted = False
            continue
        if char == "'":
            quoted = True
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        out.append((depth, char))
    return out


def _select_items(sql: str) -> list[str]:
    """The select-list items of the outer SELECT, split on commas at depth 0."""
    flat = "".join(char for _, char in _top_level(sql))
    depths = [depth for depth, _ in _top_level(sql)]
    match = re.search(r"\bSELECT\b", flat)
    assert match is not None, sql
    select_at = None
    for index in range(len(flat)):
        if depths[index] == 0 and flat.startswith("SELECT", index):
            select_at = index
            break
    assert select_at is not None, sql
    start = select_at + len("SELECT")
    end = None
    for index in range(start, len(flat)):
        if depths[index] == 0 and re.match(r"FROM\b", flat[index:]):
            end = index
            break
    assert end is not None, sql
    body = flat[start:end]
    items: list[str] = []
    current = ""
    for index, char in enumerate(body):
        if char == "," and depths[start + index] == 0:
            items.append(current.strip())
            current = ""
        else:
            current += char
    items.append(current.strip())
    return items


def _alias(item: str) -> str:
    match = re.search(r'\bAS\s+("?)(\w+)\1\s*$', item)
    assert match is not None, f"select item without an AS alias: {item!r}"
    return match.group(2)


def test_every_object_table_has_a_select() -> None:
    assert set(SELECT_SQL) == set(OBJECT_TABLES)


def test_select_lists_match_the_columns() -> None:
    for table in OBJECT_TABLES:
        aliases = [_alias(item) for item in _select_items(SELECT_SQL[table])]
        expected = [column for column in COLUMNS[table] if column not in BOOKKEEPING]
        assert sorted(aliases) == sorted(expected), table
        assert len(aliases) == len(set(aliases)), table


def test_every_select_orders_by_id() -> None:
    for table, sql in SELECT_SQL.items():
        assert re.search(r"ORDER BY id\s*$", sql.strip()), table


def test_no_value_is_formatted_into_sql() -> None:
    # A LIKE wildcard is allowed; Python-style formatting of a value is not.
    for table, sql in SELECT_SQL.items():
        assert "%s" not in sql and "%(" not in sql, table
        assert "{" not in sql and "}" not in sql, table
    for sql in (*CTX_SQL, EVENT_OBJECT_SQL):
        assert "{" not in sql and "}" not in sql
        assert re.sub(r"%\(\w+\)s", "", sql).count("%") == 0


def test_event_object_takes_named_parameters_only() -> None:
    assert "%(load_id)s" in EVENT_OBJECT_SQL
    assert "%(loaded_at)s" in EVENT_OBJECT_SQL
    assert "ON CONFLICT DO NOTHING" in EVENT_OBJECT_SQL


def test_context_tables_are_all_created() -> None:
    text = "\n".join(CTX_SQL)
    for name in ("ctx_case", "ctx_po", "ctx_invoice", "ctx_payment"):
        assert f"CREATE TEMP TABLE {name} " in text, name


def test_context_ties_break_on_event_id() -> None:
    for statement in CTX_SQL:
        for clause in re.findall(r"ORDER BY ([^)\n;]*)", statement):
            if "occurred_at" in clause:
                assert "event_id" in clause, clause


def test_flow_type_case_covers_every_mapped_category() -> None:
    text = "\n".join(SELECT_SQL.values()) + "\n".join(CTX_SQL)
    for category, flow in FLOW_TYPE.items():
        assert f"WHEN '{category}' THEN '{flow}'" in text, category


def test_loader_writes_organization_key_as_a_literal() -> None:
    assert "'org.ct.main' AS org_id" in SELECT_SQL["supplier"]


def test_employee_system_actor_uses_the_batch_prefix() -> None:
    assert r"LIKE 'batch\_%'" in SELECT_SQL["employee"]
