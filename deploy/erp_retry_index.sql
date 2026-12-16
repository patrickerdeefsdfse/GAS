-- PostgreSQL: apply outside a transaction, without blocking incoming ERP writes.
CREATE INDEX CONCURRENTLY IF NOT EXISTS erp_auto_retry_pending
ON erp_legacy_message(id)
WHERE kind IN ('syncpartsupplierrel','syncbom','syncflow')
  AND (result::jsonb->>'pending')::int > 0;
