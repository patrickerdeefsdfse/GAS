CREATE TABLE IF NOT EXISTS mineral_notice_target(
 task TEXT PRIMARY KEY REFERENCES mineral_task(id) ON DELETE CASCADE,
 supplier TEXT NOT NULL, supplier_name TEXT NOT NULL, email TEXT NOT NULL);
