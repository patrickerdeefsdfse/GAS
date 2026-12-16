-- PostgreSQL 18. Run in the deployment transaction before accepting new reports.
ALTER TABLE mineral_file ADD COLUMN IF NOT EXISTS submitted INTEGER NOT NULL DEFAULT 0;
ALTER TABLE mineral_file ADD COLUMN IF NOT EXISTS replaces TEXT NOT NULL DEFAULT '';
ALTER TABLE mineral_file ADD COLUMN IF NOT EXISTS retired_at TEXT NOT NULL DEFAULT '';

-- Templates, withdrawn files and unsubmitted drafts must never become visible to reviewers.
-- The old application locked submissions during review. After a return, only
-- recover still-active reports that predate the last explicit submission.
UPDATE mineral_file AS f
SET submitted=1
FROM mineral_task AS t
WHERE t.id=f.task AND f.kind IN ('CMRT','EMRT') AND f.active=1 AND f.submitted=0
  AND NOT EXISTS (SELECT 1 FROM workbench_migration WHERE name='mineral_submitted_reports_v1')
  AND f.replaces=''
  AND (t.state IN ('SUBMITTED','COMPLETE')
       OR (t.state='REMEDIATION' AND EXISTS (
            SELECT 1 FROM mineral_event e WHERE e.task=t.id
             AND e.action IN ('供应商送审','整改资料复验后送审') AND e.at>f.created
       )));
CREATE INDEX IF NOT EXISTS mineral_file_submitted ON mineral_file(task,factory,kind) WHERE submitted=1;
INSERT INTO workbench_migration(name) VALUES ('mineral_submitted_reports_v1') ON CONFLICT DO NOTHING;
