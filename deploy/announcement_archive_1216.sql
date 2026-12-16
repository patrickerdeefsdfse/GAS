CREATE TABLE IF NOT EXISTS announcement_archive(
    id TEXT PRIMARY KEY, announcement_id BIGINT NOT NULL, revision TEXT NOT NULL,
    title TEXT NOT NULL, content TEXT NOT NULL, author TEXT NOT NULL, published_at TEXT NOT NULL,
    archived_at TEXT NOT NULL, archived_by TEXT NOT NULL, reason TEXT NOT NULL, UNIQUE(announcement_id,revision));
CREATE INDEX IF NOT EXISTS announcement_archive_chronology ON announcement_archive(archived_at,id);
CREATE TABLE IF NOT EXISTS announcement_archive_blob(
    sha TEXT PRIMARY KEY, content BYTEA NOT NULL);
CREATE TABLE IF NOT EXISTS announcement_archive_attachment(
    archive_id TEXT NOT NULL REFERENCES announcement_archive(id),
    sha TEXT NOT NULL REFERENCES announcement_archive_blob(sha), filename TEXT NOT NULL,
    byte_size BIGINT NOT NULL, PRIMARY KEY(archive_id,sha));
CREATE TABLE IF NOT EXISTS announcement_archive_receipt(
    archive_id TEXT NOT NULL REFERENCES announcement_archive(id), account_name TEXT NOT NULL,
    PRIMARY KEY(archive_id,account_name));
