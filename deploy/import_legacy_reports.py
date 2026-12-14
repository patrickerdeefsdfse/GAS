"""Offline, restartable archival import. Writes only dedicated GPCM history tables."""
import argparse
import hashlib
import json
import os
import re
import sys
import uuid
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from database import connect, postgres


def packed(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def guid(value):
    return str(uuid.UUID(str(value)))


def archive_schema(db, database):
    path = ROOT / ("schema.postgres.sql" if postgres(database) else "schema.sql")
    statements = [s.strip() for s in path.read_text(encoding="utf8").split(";")
                  if re.match(r"^CREATE (?:TABLE|INDEX) IF NOT EXISTS legacy_report(?:\b|_)", s.strip(), re.I)]
    if len(statements) != 6:
        raise ValueError("Expected the dedicated report archive schema")
    for statement in statements:
        db.execute(statement)


def import_catalog(db, snapshot):
    if snapshot.get("format_version") != 1:
        raise ValueError("Unrecognized legacy catalog format")
    details = {guid(d["report_id"]): d for d in snapshot["details"]}
    indexed = enhanced = 0
    seen = set()
    for row in snapshot["catalog"]:
        identifier = guid(row["report_id"])
        if identifier in seen:
            raise ValueError("Duplicate report identifier: " + identifier)
        seen.add(identifier)
        original = packed(row)
        current = db.execute("select source_json,detail_json from legacy_report where id=?",
                             (identifier,)).fetchone()
        if current and current["source_json"] != original:
            raise ValueError("Source index changed; retain the original and review this revision: " + identifier)
        if not current:
            db.execute("""insert into legacy_report(
                    id,category,owner_code,owner_name,expiry,old_status,captured_at,source_json)
                    values(?,?,?,?,?,?,?,?)""", (identifier, row.get("report_category"), row.get("owner_code"),
                    row.get("owner_name"), row.get("expiry_date"), row.get("original_status"),
                    snapshot["as_of_server_time"], original))
            parts = sorted({str(p["part_code"]).strip() for p in row.get("associations") or []
                            if p.get("part_code") and str(p["part_code"]).strip()})
            db.executemany("insert into legacy_report_part(report_id,part_code) values(?,?)",
                           [(identifier, part) for part in parts])
            indexed += 1
        detail = details.get(identifier)
        if detail:
            extra = packed(detail)
            if current and current["detail_json"] and current["detail_json"] != extra:
                raise ValueError("Source details changed; review the revision: " + identifier)
            if not current or not current["detail_json"]:
                db.execute("""update legacy_report set detail_json=?,report_number=?,registration=?,
                             sample=?,filename=? where id=?""", (extra, detail.get("report_code"),
                            detail.get("report_number"), detail.get("report_sample_name"),
                            detail.get("attachment_name"), identifier))
                enhanced += 1
    if not set(details) <= seen:
        raise ValueError("Details without a report index")
    return {"new_indexes": indexed, "new_details": enhanced}


def source_sha(path, identifier):
    raw = path.read_bytes()
    text = raw.decode("utf-16") if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else raw.decode("utf-8", "replace")
    lines = text.splitlines()
    hashes = [line.strip().lower() for line in lines if re.fullmatch(r"\s*[0-9a-fA-F]{64}\s*", line)]
    if len(hashes) != 1 or not any(identifier in line.lower() for line in lines):
        raise ValueError("Missing or ambiguous source hash for " + identifier)
    return hashes[0]


def attach(db, path, expected):
    identifier = guid(path.stem)
    report = db.execute("select source_json,original_sha,filename from legacy_report where id=?",
                        (identifier,)).fetchone()
    if not report:
        raise ValueError("Archive index missing")
    if not path.stat().st_size:
        raise ValueError("Empty original")
    content = path.read_bytes()
    if not content or hashlib.sha256(content).hexdigest() != expected:
        raise ValueError("Original differs from source SHA-256")
    is_pdf = content[:1024].lstrip().startswith(b"%PDF-") and b"%%EOF" in content[-8192:]
    if (str(json.loads(report["source_json"]).get("pdf_named", 0)) in ("1", "True")
            or (report["filename"] or "").lower().endswith(".pdf")) and not is_pdf:
        raise ValueError("PDF structure markers do not match the source file type")
    if report["original_sha"]:
        if report["original_sha"] != expected:
            raise ValueError("A different original is already archived; compare revisions")
        return 0
    db.execute("""insert into legacy_report_blob(sha,byte_size,content) values(?,?,?)
               on conflict(sha) do nothing""", (expected, len(content), content))
    db.execute("""update legacy_report set original_sha=?,media_type=? where id=? and original_sha is null""",
               (expected, "application/pdf" if is_pdf else "application/octet-stream", identifier))
    verified = db.execute("select original_sha from legacy_report where id=?", (identifier,)).fetchone()
    if verified["original_sha"] != expected:
        raise ValueError("A concurrent import identified a different source revision")
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default=os.environ.get("ENV_DATABASE_URL"))
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--originals", type=Path, help="Batch directory with files or pdf, and sha")
    parser.add_argument("--init-archive", action="store_true", help="Create the six dedicated archive objects")
    args = parser.parse_args()
    if not args.database or not (args.init_archive or args.catalog or args.originals):
        parser.error("A database and archive action are required")
    result = {"new_originals": 0, "already_archived": 0, "awaiting_pair": 0, "rejected": []}
    with closing(connect(args.database)) as db:
        if args.init_archive or args.catalog:
            with db:
                if args.init_archive:
                    archive_schema(db, args.database)
                if args.catalog:
                    result.update(import_catalog(db, json.loads(args.catalog.read_text(encoding="utf-8-sig"))))
        if args.originals:
            directory = args.originals / "files"
            extension = ".bin"
            if not directory.is_dir():
                directory = args.originals / "pdf"
                extension = ".pdf"
            hash_directory = args.originals / "sha"
            if not directory.is_dir() or not hash_directory.is_dir():
                raise ValueError("Original and source-hash directories are required")
            for path in sorted(directory.glob("*"+extension)):
                name = path.stem
                try:
                    identifier = guid(name)
                    if name.lower() != identifier:
                        raise ValueError("Expected a UUID filename")
                    hash_path = hash_directory / (name + ".txt")
                    if not hash_path.is_file():
                        result["awaiting_pair"] += 1
                        continue
                    expected = source_sha(hash_path, identifier)
                    with db:
                        inserted = attach(db, path, expected)
                    result["new_originals" if inserted else "already_archived"] += 1
                except (ValueError, OSError) as exc:
                    result["rejected"].append({"id":name, "error":str(exc)})
    print(json.dumps(result, ensure_ascii=True))
    return 1 if result["rejected"] else 0


if __name__ == "__main__":
    sys.exit(main())
