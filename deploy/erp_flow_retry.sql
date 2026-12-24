CREATE TABLE IF NOT EXISTS erp_flow_retry_policy(
    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    after_id BIGINT NOT NULL CHECK(after_id>=0),
    enabled_at TEXT NOT NULL,
    last_archive BIGINT NOT NULL DEFAULT 0,
    last_row INTEGER NOT NULL DEFAULT 0
);
