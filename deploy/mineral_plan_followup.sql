CREATE TABLE IF NOT EXISTS mineral_plan_followup(
 task TEXT NOT NULL REFERENCES mineral_task(id) ON DELETE CASCADE,
 file_id TEXT NOT NULL, due TEXT NOT NULL, revision TEXT NOT NULL,
 phase TEXT NOT NULL CHECK(phase IN ('ACTIVE','CONFIRMED','PAUSED')),
 reminder TEXT NOT NULL DEFAULT '', PRIMARY KEY(task,file_id));
CREATE INDEX IF NOT EXISTS mineral_plan_next ON mineral_plan_followup(phase,due,task);
