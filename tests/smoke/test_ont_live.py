"""Live checks of the ontology tables (Phase 2, task 2.11; migration 0006_ont.sql; ADR-16).

Needs `make up-core` and `make db-migrate`. The owner login (PG_USER) builds rows and checks the
constraints; the application login (ct_app) checks what it may do. Every test runs in one
transaction that is rolled back, so the database keeps no probe rows.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg
import psycopg.errors
import pytest

Conn = psycopg.Connection[tuple[object, ...]]

ONT_TABLES = {
    "organization",
    "legal_entity",
    "supplier",
    "employee",
    "material",
    "purchase_order",
    "po_item",
    "purchase_requisition",
    "goods_receipt",
    "invoice",
    "payment",
    "email",
    "process_event",
    "event_object",
    "exception",
    "action",
    "audit_record",
    "external_id",
}
MIGRATION = "infra/postgres/migrations/0006_ont.sql"
HASH = "a" * 64
LOADED_AT = "2026-12-09T00:00:00Z"
ORG = "org.ct.probe"


@pytest.fixture
def owner(settings: dict[str, str]) -> Iterator[Conn]:
    conn: Conn = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=settings["PG_DB"],
        user=settings["PG_USER"],
        password=settings["PG_PASSWORD"],
        connect_timeout=10,
    )
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def app(settings: dict[str, str]) -> Iterator[Conn]:
    password = settings.get("PG_APP_PASSWORD", "")
    if not password:
        pytest.fail("PG_APP_PASSWORD is empty: run `make env` and then `make db-migrate`")
    conn: Conn = psycopg.connect(
        host=settings["PG_HOST"],
        port=int(settings["PG_PORT"]),
        dbname=settings["PG_DB"],
        user=settings.get("PG_APP_USER", "ct_app"),
        password=password,
        connect_timeout=10,
    )
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _one(conn: Conn, sql: str, params: tuple[object, ...] = ()) -> object:
    with conn.cursor() as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
    assert row is not None
    return row[0]


def _insert(conn: Conn, table: str, values: dict[str, object]) -> None:
    columns = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    conn.execute(f"INSERT INTO ont.{table} ({columns}) VALUES ({marks})", tuple(values.values()))  # noqa: S608


def _org(conn: Conn, org_id: str = ORG) -> None:
    _insert(
        conn,
        "organization",
        {
            "id": org_id,
            "_src_system": "probe",
            "_src_record_id": org_id,
            "_load_id": "probe-load",
            "_loaded_at": LOADED_AT,
            "_ont_hash": HASH,
            "name": "Probe Org",
        },
    )


def _base(object_id: str, org_id: str = ORG) -> dict[str, object]:
    return {
        "id": object_id,
        "_src_system": "probe",
        "_src_record_id": object_id,
        "_load_id": "probe-load",
        "_loaded_at": LOADED_AT,
        "_ont_hash": HASH,
        "org_id": org_id,
    }


def _org_row(object_id: str) -> dict[str, object]:
    """An organization row: _base without org_id, because organization has no org_id column."""
    row = _base(object_id)
    del row["org_id"]
    return row


def _rejected(
    conn: Conn, error: type[psycopg.Error], table: str, values: dict[str, object]
) -> None:
    with pytest.raises(error), conn.transaction():
        _insert(conn, table, values)


def _denied(conn: Conn, sql: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        conn.execute(sql)


# 1. Tables and catalog ---------------------------------------------------------------------------


def test_all_18_ont_tables_exist(owner: Conn) -> None:
    names = _one(
        owner,
        "SELECT array_agg(table_name::text) FROM information_schema.tables "
        "WHERE table_schema = 'ont' AND table_name <> 'property'",
    )
    assert isinstance(names, list)
    assert set(names) == ONT_TABLES


def test_every_catalog_row_names_a_real_column(owner: Conn) -> None:
    orphans = _one(
        owner,
        "SELECT count(*) FROM ont.property AS p WHERE NOT EXISTS ("
        "SELECT 1 FROM information_schema.columns AS c WHERE c.table_schema = 'ont' "
        "AND c.table_name = p.object_type AND c.column_name = p.name)",
    )
    assert orphans == 0


# 2. Constraints ----------------------------------------------------------------------------------


def test_a_bad_key_prefix_is_rejected(owner: Conn) -> None:
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "organization",
        {**_org_row("xyz.ct.probe"), "name": "x"},
    )


def test_an_id_with_a_space_is_rejected(owner: Conn) -> None:
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "organization",
        {**_org_row("org.ct.pro be"), "name": "x"},
    )


def test_an_old_style_colon_key_is_rejected_because_openfga_rejects_colons(owner: Conn) -> None:
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "organization",
        {**_org_row("org:ct:probe"), "name": "x"},
    )
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "invoice",
        {
            **_base("inv:probe:colon"),
            "erp_name": "x",
            "amount_eur": 1,
            "outstanding_eur": 1,
            "status": "SUBMITTED",
            "is_return": False,
            "on_hold": False,
            "posted_at": LOADED_AT,
            "po_item_id": "poi.probe.1",
            "supplier_id": "sup.probe.1",
        },
    )


def test_paid_with_an_outstanding_amount_is_rejected(owner: Conn) -> None:
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "invoice",
        {
            **_base("inv.probe.1"),
            "erp_name": "ACC-PINV-probe-1",
            "amount_eur": "10.00",
            "outstanding_eur": "10.00",
            "status": "PAID",
            "is_return": False,
            "on_hold": False,
            "posted_at": LOADED_AT,
            "po_item_id": "poi.probe.1",
            "supplier_id": "sup.probe.1",
        },
    )


def test_an_unknown_enum_value_is_rejected(owner: Conn) -> None:
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "purchase_order",
        {
            **_base("po.probe.1"),
            "document_no": "D1",
            "company": "1000",
            "doc_type": "EC",
            "status": "BOGUS",
            "grand_total_eur": "0.00",
            "supplier_id": "sup.probe.1",
        },
    )


def test_an_exception_with_two_subjects_is_rejected(owner: Conn) -> None:
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "exception",
        {
            **_base("exc.probe.1"),
            "rule_id": "R1",
            "rule_version": "1",
            "status": "OPEN",
            "severity": "HIGH",
            "subject_key": "inv.probe.1",
            "invoice_id": "inv.probe.1",
            "supplier_id": "sup.probe.1",
        },
    )


def test_a_dangling_foreign_key_is_rejected(owner: Conn) -> None:
    _org(owner)
    _rejected(
        owner,
        psycopg.errors.ForeignKeyViolation,
        "supplier",
        {
            **_base("sup.probe.1"),
            "vendor_code": "V-PROBE-1",
            "name": "Probe Supplier",
            "blocked_for_invoices": False,
            "legal_entity_id": "le.probe.missing",
        },
    )


def test_a_duplicate_source_record_is_rejected(owner: Conn) -> None:
    _org(owner)
    values = {
        **_base("sup.probe.1"),
        "vendor_code": "V-PROBE-1",
        "name": "Probe Supplier",
        "blocked_for_invoices": False,
    }
    _insert(owner, "supplier", values)
    _rejected(
        owner,
        psycopg.errors.UniqueViolation,
        "supplier",
        {**values, "id": "sup.probe.2"},
    )


def test_an_ont_hash_that_is_not_64_hex_is_rejected(owner: Conn) -> None:
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "organization",
        {**_org_row("org.ct.probe2"), "_ont_hash": "XYZ", "name": "x"},
    )


def test_a_rejected_requisition_has_no_order_item(owner: Conn) -> None:
    """Addendum: po_item_id is nullable, so a REJECTED requisition is storable."""
    _org(owner)
    _insert(
        owner,
        "purchase_requisition",
        {
            **_base("pr.probe.1"),
            "created_at": LOADED_AT,
            "status": "REJECTED",
            "total_amount_eur": "120.00",
            "priority": "Standard",
            "department": "Finance",
        },
    )


def test_a_requisition_status_outside_the_enum_is_rejected(owner: Conn) -> None:
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "purchase_requisition",
        {**_base("pr.probe.2"), "created_at": LOADED_AT, "status": "DONE"},
    )


def test_a_negative_requisition_total_is_rejected(owner: Conn) -> None:
    _rejected(
        owner,
        psycopg.errors.CheckViolation,
        "purchase_requisition",
        {
            **_base("pr.probe.3"),
            "created_at": LOADED_AT,
            "status": "CREATED",
            "total_amount_eur": "-1.00",
        },
    )


# 3. Grants: the application login and ct_bridge --------------------------------------------------


def test_the_app_login_cannot_read_ont_without_set_role(app: Conn) -> None:
    _denied(app, "SELECT count(*) FROM ont.invoice")


def test_ct_bridge_reads_ont_after_set_role(app: Conn) -> None:
    app.execute("SET ROLE ct_bridge")
    count = _one(app, "SELECT count(*) FROM ont.invoice")
    assert isinstance(count, int)


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO ont.invoice (id) VALUES ('inv.probe.9')",
        "UPDATE ont.invoice SET id = id WHERE false",
        "DELETE FROM ont.invoice WHERE false",
        "TRUNCATE ont.invoice",
        "INSERT INTO ont.property (object_type, name, datatype, provenance_class) "
        "VALUES ('x', 'y', 'String', 'derived')",
        "UPDATE ont.property SET datatype = datatype WHERE false",
        "DELETE FROM ont.property WHERE false",
        "TRUNCATE ont.property",
        "CREATE TABLE ont.probe_x (x text)",
        "CREATE TABLE public.probe_x (x text)",
    ],
)
def test_ct_bridge_cannot_write_anywhere(app: Conn, sql: str) -> None:
    app.execute("SET ROLE ct_bridge")
    _denied(app, sql)


@pytest.mark.parametrize("role", ["ct", "ct_writer"])
def test_the_app_login_cannot_set_role_to_the_owner_or_the_writer(app: Conn, role: str) -> None:
    _denied(app, f"SET ROLE {role}")


def test_ct_bridge_cannot_log_in(owner: Conn) -> None:
    row = owner.execute(
        "SELECT rolcanlogin, rolbypassrls FROM pg_roles WHERE rolname = 'ct_bridge'"
    ).fetchone()
    assert row == (False, False)


# 4. Migration idempotence ------------------------------------------------------------------------


def test_the_migration_can_run_twice_in_one_session(owner: Conn, repo_root: Path) -> None:
    sql = (repo_root / MIGRATION).read_text(encoding="utf-8")
    before = _one(owner, "SELECT count(*) FROM ont.property")
    owner.execute(sql)
    owner.execute(sql)
    after = _one(owner, "SELECT count(*) FROM ont.property")
    assert after == before
