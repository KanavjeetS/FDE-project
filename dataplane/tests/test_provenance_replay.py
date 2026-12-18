"""Replay of the ont.property catalog across the migrations (Phase 3, task 3.13).

The live catalog is the 0006 rows plus each later migration's INSERT ... ON CONFLICT rows, applied
in file-name order. The exporter reads the files, never a database, so these tests pin the replay
offline with small migrations written inline.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ct_dataplane.bridge.provenance import (
    BASE_MIGRATION,
    Migration,
    export_text,
    read_migrations,
    replay_catalog,
)

_COLUMNS = (
    "INSERT INTO ont.property (object_type, name, datatype, provenance_class, source_system, "
    "source_field, transform_ref) VALUES"
)
_CONFLICT = """\
ON CONFLICT (object_type, name) DO UPDATE SET
    datatype = EXCLUDED.datatype,
    provenance_class = EXCLUDED.provenance_class,
    source_system = EXCLUDED.source_system,
    source_field = EXCLUDED.source_field,
    transform_ref = EXCLUDED.transform_ref;
"""


def _row(name: str, datatype: str, cls: str, transform: str | None = None) -> str:
    """One VALUES row of purchase_order, in the 0006 format (source_field is always NULL)."""
    ref = "NULL" if transform is None else f"'{transform}'"
    return f"    ('purchase_order', '{name}', '{datatype}', '{cls}', 'bpi', NULL, {ref})"


def _insert(*rows: str) -> str:
    return f"{_COLUMNS}\n" + ",\n".join(rows) + "\n" + _CONFLICT


BASE_SQL = (
    "CREATE TABLE IF NOT EXISTS ont.purchase_order (\n"
    "    id text NOT NULL,\n"
    "    status text,\n"
    "    approved_by_id text\n"
    ");\n\n"
    + _insert(
        _row("id", "ID", "derived"),
        _row("status", "String", "observed"),
        _row("approved_by_id", "link:ApprovedBy", "observed"),
    )
)

# Same shape as 0010: one row overrides the class of an existing link, one a datatype.
OVERRIDE_SQL = _insert(
    _row("approved_by_id", "link:ApprovedBy", "assigned_for_teaching", "ct_loader.synth.authority"),
    _row("status", "enum:PoStatus", "synthetic"),
)

# A new column: a row whose (object_type, name) is not in 0006 is added.
ADD_SQL = _insert(_row("grand_total_eur", "Float", "synthetic", "ct_loader.synth.totals"))

# An UPDATE that changes only source_system: the pack does not carry it, so the replay ignores it.
UPDATE_SOURCE_ONLY_SQL = """\
UPDATE ont.property SET source_system = 'synthetic'
WHERE object_type = 'purchase_order' AND name = 'status';
"""


def _class_of(migrations: list[Migration], name: str) -> tuple[str, str]:
    """(datatype, provenance_class) of purchase_order.<name> after the replay."""
    for row in replay_catalog(migrations):
        if row.object_type == "purchase_order" and row.name == name:
            return row.datatype, row.provenance_class
    raise AssertionError(f"no catalog row for purchase_order.{name}")


def test_base_rows_are_the_catalog_before_any_later_migration() -> None:
    base = [Migration(BASE_MIGRATION, BASE_SQL)]
    assert _class_of(base, "approved_by_id") == ("link:ApprovedBy", "observed")
    assert _class_of(base, "status") == ("String", "observed")


def test_a_later_insert_overrides_the_class_and_datatype_of_an_existing_row() -> None:
    migrations = [Migration(BASE_MIGRATION, BASE_SQL), Migration("0008_x.sql", OVERRIDE_SQL)]
    assert _class_of(migrations, "approved_by_id") == ("link:ApprovedBy", "assigned_for_teaching")
    assert _class_of(migrations, "status") == ("enum:PoStatus", "synthetic")


def test_a_later_insert_adds_a_property_the_base_does_not_have() -> None:
    migrations = [Migration(BASE_MIGRATION, BASE_SQL), Migration("0010_x.sql", ADD_SQL)]
    assert _class_of(migrations, "grand_total_eur") == ("Float", "synthetic")
    assert len(replay_catalog(migrations)) == 4


def test_later_files_win_in_file_name_order() -> None:
    later = Migration("0010_x.sql", _insert(_row("approved_by_id", "link:ApprovedBy", "synthetic")))
    migrations = [Migration(BASE_MIGRATION, BASE_SQL), Migration("0008_x.sql", OVERRIDE_SQL), later]
    assert _class_of(migrations, "approved_by_id") == ("link:ApprovedBy", "synthetic")


def test_an_update_that_changes_only_source_system_is_ignored() -> None:
    base = [Migration(BASE_MIGRATION, BASE_SQL)]
    with_update = [*base, Migration("0010_x.sql", UPDATE_SOURCE_ONLY_SQL)]
    assert replay_catalog(with_update) == replay_catalog(base)
    # The header names every migration read, so only the body is compared.
    assert export_text(with_update).split("\n", 1)[1] == export_text(base).split("\n", 1)[1]


def test_an_update_of_a_class_or_datatype_is_refused_not_guessed() -> None:
    update = "UPDATE ont.property SET provenance_class = 'derived'\nWHERE object_type = 'x';\n"
    with pytest.raises(ValueError, match="provenance_class"):
        replay_catalog([Migration(BASE_MIGRATION, BASE_SQL), Migration("0010_x.sql", update)])


def test_an_insert_the_row_pattern_cannot_read_is_refused() -> None:
    unreadable = (
        f"{_COLUMNS}\n"
        "    ('purchase_order', 'status', 'String', 'observed', 'bpi', 'erp:Status', NULL)\n"
        "ON CONFLICT (object_type, name) DO UPDATE SET\n"
        "    provenance_class = EXCLUDED.provenance_class;\n"
    )
    with pytest.raises(ValueError, match="could not read"):
        replay_catalog([Migration(BASE_MIGRATION, BASE_SQL), Migration("0010_x.sql", unreadable)])


def test_a_row_for_a_table_outside_the_pack_is_refused() -> None:
    ghost = _insert("    ('ghost', 'x', 'String', 'synthetic', 'bpi', NULL, NULL)")
    with pytest.raises(ValueError, match="ghost"):
        export_text([Migration(BASE_MIGRATION, BASE_SQL), Migration("0010_x.sql", ghost)])


def test_the_export_names_every_migration_it_was_generated_from() -> None:
    migrations = [Migration(BASE_MIGRATION, BASE_SQL), Migration("0010_x.sql", OVERRIDE_SQL)]
    assert export_text(migrations).splitlines()[0] == (
        "# Generated from infra/postgres/migrations/0006_ont.sql, 0010_x.sql. Do not edit."
    )


def test_the_export_shows_the_overridden_class_and_the_added_property() -> None:
    text = export_text(
        [
            Migration(BASE_MIGRATION, BASE_SQL),
            Migration("0008_x.sql", OVERRIDE_SQL),
            Migration("0010_x.sql", ADD_SQL),
        ]
    )
    assert "      ApprovedBy: {column: approved_by_id, class: assigned_for_teaching}" in text
    assert "      status: {column: status, datatype: enum:PoStatus, class: synthetic}" in text
    assert "grandTotalEur: {column: grand_total_eur, datatype: Float, class: synthetic}" in text


def test_read_migrations_takes_the_base_and_later_catalog_files_only(tmp_path: Path) -> None:
    (tmp_path / BASE_MIGRATION).write_text(BASE_SQL, encoding="utf-8")
    (tmp_path / "0005_earlier.sql").write_text(OVERRIDE_SQL, encoding="utf-8")
    (tmp_path / "0007_no_catalog.sql").write_text(
        "REVOKE INSERT, UPDATE ON ont.property FROM ct_loader;\n", encoding="utf-8"
    )
    (tmp_path / "0008_catalog.sql").write_text(OVERRIDE_SQL, encoding="utf-8")
    names = [migration.name for migration in read_migrations(tmp_path)]
    assert names == [BASE_MIGRATION, "0008_catalog.sql"]
