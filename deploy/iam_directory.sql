CREATE TABLE IF NOT EXISTS iam_directory_account (
    account_no TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    status INTEGER NOT NULL,
    source_created_at TEXT,
    source_updated_at TEXT
);
CREATE INDEX IF NOT EXISTS iam_directory_status ON iam_directory_account(status,account_no);
CREATE TABLE IF NOT EXISTS iam_directory_checkpoint (
    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
    watermark_ms BIGINT NOT NULL,
    last_sync_at TEXT
);
INSERT INTO iam_directory_checkpoint(singleton,watermark_ms) VALUES (1,0)
    ON CONFLICT(singleton) DO NOTHING;
