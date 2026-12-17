"""Unit tests of the ont reader (Phase 2, task 2.17; spec section 2.3, U33). No database.

A fake psycopg connection records each statement and answers the reader's keyset queries from
in-memory rows, so the SQL shape, the snapshot setup and the paging rules are checked offline.
The live read-only check is L11/L12 in tests/smoke/test_ont_live.py.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from psycopg import IsolationLevel, sql

import ct_dataplane.bridge.reader as reader_module
from ct_dataplane.bridge.reader import OntAccessError, OntReader


class FakeCursor:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn
        self._rows: list[tuple[object, ...]] = []
        self._one: tuple[object, ...] | None = None

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, query: Any, params: Sequence[object] | None = None) -> None:
        if isinstance(query, sql.Composable):
            text = query.as_string(None)
            recorded: object = dict(params) if isinstance(params, Mapping) else tuple(params or ())
            self._conn.queries.append((query, recorded))
        else:
            text = str(query)
            self._conn.statements.append(text)
        if text == "SELECT current_user":
            self._one = (self._conn.current_user,)
            return
        match = re.search(r'^SELECT (.*?) FROM "?ont"?\."?(\w+)"?', text)
        if match is None:
            self._rows = []
            return
        columns = [c.strip().strip('"') for c in match.group(1).split(",")]
        rows = list(self._conn.tables.get(match.group(2), []))
        fk = re.search(r'"?(\w+)"? IS NOT NULL', text)
        if fk is not None:
            rows = [row for row in rows if row.get(fk.group(1)) is not None]
        if isinstance(params, Mapping):
            after_value = params.get("after")
            limit_value = params.get("limit")
        else:
            values = list(params or ())
            after_value = values.pop(0) if re.search(r'"?id"? > %s', text) else None
            limit_value = values[-1] if values else None
        if after_value is not None:
            rows = [row for row in rows if str(row["id"]) > str(after_value)]
        rows.sort(key=lambda row: str(row["id"]))
        if limit_value is not None:
            rows = rows[: int(str(limit_value))]
        self._rows = [tuple(row.get(column) for column in columns) for row in rows]

    def fetchone(self) -> tuple[object, ...] | None:
        return self._one

    def fetchall(self) -> list[tuple[object, ...]]:
        return list(self._rows)


class FakeConnection:
    def __init__(
        self,
        tables: Mapping[str, list[dict[str, object]]] | None = None,
        current_user: str = "ct_bridge",
    ) -> None:
        self.tables = dict(tables or {})
        self.current_user = current_user
        self.isolation_level: IsolationLevel | None = None
        self.read_only = False
        self.statements: list[str] = []
        self.queries: list[tuple[Any, tuple[object, ...]]] = []
        self.rolled_back = False
        self.closed = False

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


def _po_items(count: int) -> list[dict[str, object]]:
    return [
        {
            "id": f"poi.fixture.{n:06d}",
            "purchase_order_id": f"po.fixture.{(n % 3) + 1:06d}",
            "material_id": None if n % 2 else f"mat.fixture.{n:06d}",
        }
        for n in range(count, 0, -1)  # deliberately unsorted
    ]


def _patch_connect(monkeypatch: pytest.MonkeyPatch, conn: FakeConnection) -> None:
    monkeypatch.setattr(reader_module, "connect_app", lambda values: conn)


def test_open_sets_the_snapshot_then_assumes_the_bridge_role(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = FakeConnection()
    _patch_connect(monkeypatch, conn)
    OntReader.open({"PG_APP_PASSWORD": "not-used-by-the-fake"})
    assert conn.isolation_level == IsolationLevel.REPEATABLE_READ
    assert conn.read_only is True
    assert conn.statements[0] == "SET LOCAL ROLE ct_bridge"
    assert conn.statements[1] == "SELECT current_user"


def test_a_login_that_cannot_assume_the_role_is_an_access_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = FakeConnection(current_user="ct_app")
    _patch_connect(monkeypatch, conn)
    with pytest.raises(OntAccessError, match="make db-migrate"):
        OntReader.open({})
    assert conn.closed is True


def test_the_context_manager_rolls_back_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = FakeConnection()
    _patch_connect(monkeypatch, conn)
    with OntReader.open({}) as reader:
        assert reader is not None
    assert conn.rolled_back is True
    assert conn.closed is True


def test_objects_page_by_key_with_order_limit_and_no_offset() -> None:
    conn = FakeConnection({"po_item": _po_items(5)})
    rows = list(OntReader(conn, page_size=2).objects("po_item"))  # type: ignore[arg-type]
    assert [row["id"] for row in rows] == [f"poi.fixture.{n:06d}" for n in range(1, 6)]
    texts = [query.as_string(None) for query, _ in conn.queries]
    assert len(texts) == 3
    assert all("ORDER BY" in text and "LIMIT" in text for text in texts)
    assert not any("OFFSET" in text for text in texts)
    assert "WHERE" not in texts[0]  # the first page has no key bound
    assert "WHERE" in texts[1] and "> %(after)s" in texts[1]


def test_identifiers_are_quoted_identifiers_and_values_are_parameters() -> None:
    conn = FakeConnection({"po_item": _po_items(3)})
    list(OntReader(conn, page_size=2).objects("po_item"))  # type: ignore[arg-type]
    query, params = conn.queries[1]
    assert isinstance(query, sql.Composed)
    assert any(isinstance(part, sql.Identifier) for part in query)
    assert params == {"after": "poi.fixture.000002", "limit": 2}


def test_paging_stops_on_a_short_page() -> None:
    conn = FakeConnection({"po_item": _po_items(1)})
    assert len(list(OntReader(conn, page_size=2).objects("po_item"))) == 1  # type: ignore[arg-type]
    assert len(conn.queries) == 1

    conn = FakeConnection({"po_item": _po_items(4)})
    assert len(list(OntReader(conn, page_size=2).objects("po_item"))) == 4  # type: ignore[arg-type]
    assert len(conn.queries) == 3  # full, full, then an empty page


def test_links_read_the_fk_column_where_it_is_set() -> None:
    conn = FakeConnection({"po_item": _po_items(6)})
    pairs = list(OntReader(conn, page_size=4).links("po_item", "material_id"))  # type: ignore[arg-type]
    assert pairs
    assert all(fk is not None for _, fk in pairs)
    assert [pid for pid, _ in pairs] == sorted(pid for pid, _ in pairs)
    text = conn.queries[0][0].as_string(None)
    assert "IS NOT NULL" in text and "material_id" in text
    assert "OFFSET" not in text


def test_a_table_or_column_outside_the_mapping_is_refused() -> None:
    reader = OntReader(FakeConnection(), page_size=2)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        list(reader.objects("invoice; drop table ont.invoice"))
    with pytest.raises(ValueError):
        list(reader.objects("process_event"))
    with pytest.raises(ValueError):
        list(reader.links("po_item", "purchase_order_id; drop"))


def test_organizations_are_read_as_ids() -> None:
    conn = FakeConnection({"organization": [{"id": "org.ct.fixture", "name": "Fixture Org"}]})
    assert OntReader(conn, page_size=2).organizations() == ("org.ct.fixture",)  # type: ignore[arg-type]
