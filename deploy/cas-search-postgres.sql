-- Run in psql as the workbench database owner without --single-transaction.
-- PostgreSQL installs pg_trgm as a trusted extension when its server module is available.
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;
CREATE INDEX CONCURRENTLY IF NOT EXISTS chemical_cas_trigram
    ON chemical USING gin (cas public.gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS chemical_name_trigram
    ON chemical USING gin (lower(name) public.gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS alias_term_trigram
    ON alias USING gin (lower(term) public.gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS chemical_labels_zh_trigram
    ON chemical_labels USING gin (lower(name_zh) public.gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS chemical_labels_en_trigram
    ON chemical_labels USING gin (lower(name_en) public.gin_trgm_ops);
-- Short Chinese substrings can use the small set of non-ASCII names and aliases.
CREATE INDEX CONCURRENTLY IF NOT EXISTS chemical_non_ascii_names
    ON chemical (name,cas) WHERE octet_length(name)>length(name);
CREATE INDEX CONCURRENTLY IF NOT EXISTS alias_non_ascii_terms
    ON alias (term,cas) WHERE octet_length(term)>length(term);
ANALYZE chemical;
ANALYZE alias;
ANALYZE chemical_labels;
