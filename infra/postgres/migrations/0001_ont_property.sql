-- Phase 0, task 0.7: the provenance catalog for the ontology (DESIGN.md section 4).
-- Applied by `make db-migrate` after every `make up`. Idempotent: safe to run again.
--
-- One row per ontology property. Every column in schema ont (except this table) needs a row;
-- tests/smoke/test_catalog_live.py fails when one is missing. provenance_class is one of the five
-- classes; a property has exactly one.

-- The init script creates schema ont on a fresh volume only; this makes the migration self-contained.
CREATE SCHEMA IF NOT EXISTS ont;

CREATE TABLE IF NOT EXISTS ont.property (
    object_type      text NOT NULL,
    name             text NOT NULL,
    datatype         text NOT NULL,
    provenance_class text NOT NULL
        CHECK (provenance_class IN ('observed', 'derived', 'assigned_for_teaching', 'synthetic', 'planted')),
    source_system    text,
    source_field     text,
    transform_ref    text,
    PRIMARY KEY (object_type, name)
);

COMMENT ON TABLE ont.property IS
    'Provenance catalog: one row per ontology property (DESIGN.md section 4). Checked by CI.';
COMMENT ON COLUMN ont.property.provenance_class IS
    'observed | derived | assigned_for_teaching | synthetic | planted (trainer only).';
