CREATE TABLE IF NOT EXISTS supplier_reference_contact(
    supplier TEXT NOT NULL, supplier_name TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL,
    batch TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '', origin TEXT NOT NULL DEFAULT '旧系统',
    PRIMARY KEY(supplier,email), CHECK(email<>'' OR phone<>''), CHECK(origin IN ('旧系统','ISP'))
);
CREATE UNIQUE INDEX IF NOT EXISTS supplier_reference_mail ON supplier_reference_contact(lower(email)) WHERE email<>'';
CREATE UNIQUE INDEX IF NOT EXISTS supplier_reference_phone ON supplier_reference_contact(phone) WHERE phone<>'';
ALTER TABLE mineral_file ADD COLUMN IF NOT EXISTS plan_due TEXT NOT NULL DEFAULT '';
ALTER TABLE mineral_file ADD COLUMN IF NOT EXISTS submitted_due TEXT NOT NULL DEFAULT '';
INSERT INTO workbench_migration(name) VALUES ('mineral_plan_dates_v1') ON CONFLICT DO NOTHING;
