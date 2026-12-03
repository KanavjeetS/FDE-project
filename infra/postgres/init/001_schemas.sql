-- Phase 0, task 0.7: schemas and extensions for the control tower database (ADR-6).
-- Runs once on the first start of the pg_data volume (docker-entrypoint-initdb.d).
--   raw   source payloads as received (immutable)
--   stg   staged, typed rows after de-duplication
--   ont   the ontology: system of record for objects, links and provenance (ADR-6)
--   feat  features for decision and model code
--   ops   operational state (loads, runs, audit of our own writes)
--   kl    knowledge layer: documents, chunks and embeddings (pgvector)

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS stg;
CREATE SCHEMA IF NOT EXISTS ont;
CREATE SCHEMA IF NOT EXISTS feat;
CREATE SCHEMA IF NOT EXISTS ops;
CREATE SCHEMA IF NOT EXISTS kl;
