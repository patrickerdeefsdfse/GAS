ALTER TABLE mineral_file ADD COLUMN IF NOT EXISTS removal_plan TEXT NOT NULL DEFAULT '';
ALTER TABLE mineral_file ADD COLUMN IF NOT EXISTS submitted_plan TEXT NOT NULL DEFAULT '';
ALTER TABLE mineral_file ADD COLUMN IF NOT EXISTS plan_scope TEXT NOT NULL DEFAULT '';
INSERT INTO workbench_migration(name) VALUES ('mineral_removal_plan_v1') ON CONFLICT DO NOTHING;
