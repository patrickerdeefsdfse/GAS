CREATE TABLE IF NOT EXISTS flow_review_archive(
  id BIGSERIAL PRIMARY KEY, subject TEXT NOT NULL, ref TEXT NOT NULL, supplier TEXT NOT NULL,
  revision INTEGER, action TEXT NOT NULL, actor TEXT NOT NULL, captured_at TEXT NOT NULL,
  digest TEXT NOT NULL, snapshot TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS flow_review_archive_lookup ON flow_review_archive(subject,ref,supplier,id DESC);
