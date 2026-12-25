CREATE TABLE IF NOT EXISTS mineral_notice_extra(
 task TEXT NOT NULL REFERENCES mineral_notice_target(task) ON DELETE CASCADE,
 email TEXT NOT NULL, PRIMARY KEY(task,email));
CREATE INDEX IF NOT EXISTS mineral_notice_extra_email ON mineral_notice_extra(lower(email));
