-- Introduce immutable wire identity. NULL means a pre-0019 pending reservation whose
-- first HTTP bytes cannot be reconstructed reliably (JSONB has reordered keys). Never
-- backfill guessed hashes and never retry those intents automatically.
ALTER TABLE ops.assistant_dispatch
    ADD COLUMN IF NOT EXISTS wire_sha256 text
    CHECK (wire_sha256 IS NULL OR wire_sha256 ~ '^[0-9a-f]{64}$');
-- 0018 guard compares all columns except state/attempt/lease/reason, so the digest
-- is immutable. The existing table-level INSERT grant permits initial insertion.
-- Transactional first reservation and every new retry check canonical bytes.
