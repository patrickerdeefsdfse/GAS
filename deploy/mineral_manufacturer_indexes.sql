-- PostgreSQL only. Run with psql outside a transaction, before deploying the
-- survey lookup. Bounded keys leave unusually large ERP fields ingestible.
CREATE INDEX CONCURRENTLY IF NOT EXISTS erp_survey_manufacturer_identity
ON erp_reference (
    (payload::jsonb ->> 'manufacturer_code'),
    (payload::jsonb ->> 'manufacturer_id'),
    (left(trim(payload::jsonb ->> 'manufacturer_name'),181)),
    (payload::jsonb ->> 'active')
)
WHERE kind='manufacturers'
  AND octet_length(payload::jsonb ->> 'manufacturer_code')<=512
  AND octet_length(payload::jsonb ->> 'manufacturer_id')<=512;

CREATE INDEX CONCURRENTLY IF NOT EXISTS erp_survey_source_supplier
ON erp_reference ((payload::jsonb ->> 'supplier'),updated_at)
WHERE kind='sources' AND (payload::jsonb ->> 'active')='true'
  AND octet_length(payload::jsonb ->> 'supplier')<=512;
