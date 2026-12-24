ALTER TABLE task ADD COLUMN IF NOT EXISTS account_hold INTEGER NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS erp_account_gate(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    enabled_at TEXT NOT NULL
);
