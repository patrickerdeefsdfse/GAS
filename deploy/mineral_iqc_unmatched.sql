CREATE TABLE IF NOT EXISTS mineral_iqc_unmatched(
 day TEXT NOT NULL, supplier TEXT NOT NULL, supplier_name TEXT NOT NULL, factory TEXT NOT NULL,
 reason TEXT NOT NULL, synced_at TEXT NOT NULL,
 PRIMARY KEY(day,supplier,supplier_name,factory));
CREATE INDEX IF NOT EXISTS mineral_iqc_unmatched_supplier ON mineral_iqc_unmatched(supplier,day);
