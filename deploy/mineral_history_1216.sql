CREATE TABLE IF NOT EXISTS mineral_submission_snapshot(
    event_id TEXT NOT NULL REFERENCES mineral_event(id), file_id TEXT NOT NULL REFERENCES mineral_file(id),
    task TEXT NOT NULL REFERENCES mineral_task(id), sha TEXT NOT NULL REFERENCES mineral_blob(sha),
    factory TEXT NOT NULL, kind TEXT NOT NULL, version TEXT NOT NULL, filename TEXT NOT NULL,
    submitted_plan TEXT NOT NULL, submitted_due TEXT NOT NULL, plan_scope TEXT NOT NULL,
    list_version TEXT NOT NULL, evaluated TEXT NOT NULL, dispute_state TEXT NOT NULL,
    auto_passed INTEGER NOT NULL CHECK(auto_passed IN (0,1)), PRIMARY KEY(event_id,file_id));
CREATE INDEX IF NOT EXISTS mineral_snapshot_task ON mineral_submission_snapshot(task,event_id);
CREATE INDEX IF NOT EXISTS mineral_snapshot_file ON mineral_submission_snapshot(file_id);
CREATE INDEX IF NOT EXISTS mineral_snapshot_sha ON mineral_submission_snapshot(sha);
