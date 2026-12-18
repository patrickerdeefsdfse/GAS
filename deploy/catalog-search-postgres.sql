-- PG18, run with psql -v ON_ERROR_STOP=1 outside a transaction.
-- All builds are concurrent, so ERP ingestion can continue.
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE INDEX CONCURRENTLY IF NOT EXISTS item_code_trgm ON item USING gin(lower(code) gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS item_description_trgm ON item USING gin(lower(description) gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS supplier_code_trgm ON supplier_master USING gin(lower(code) gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS supplier_name_trgm ON supplier_master USING gin(lower(name) gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS supplier_address_trgm ON supplier_master USING gin(lower(address) gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS supplier_source_trgm ON supplier_master USING gin(lower(source) gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS erp_survey_name_trgm ON erp_reference
    USING gin(lower(trim(payload::jsonb ->> 'manufacturer_name')) gin_trgm_ops) WHERE kind='manufacturers';
