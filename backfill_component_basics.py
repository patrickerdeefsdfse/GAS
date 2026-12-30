"""Preview missing child names from the immutable product archive.

Use --apply --expect-sha256 DIGEST to confirm that exact preview. Re-run
--verify afterwards. No ERP events, BOMs, suppliers or tasks are replayed.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal, InvalidOperation
import hashlib
import json
import sqlite3

import product_bom as bom
from auto_retry_erp import _checked
from backfill_bom_basics import _missing, _unambiguous, verify
from core import audit, connect, js, one, rows
from erp_item_profile import _references
from erp_legacy_bom import _chunks, replacements, WAIT_KIND


def _real(code, name):
    placeholders = {"", "-", "/", "0", "NA", "N/A", "NONE", "NULL", "UNKNOWN",
                    "DUMMY", "PLACEHOLDER", "替代料丢失", "此物料丢失", "物料丢失", "待补充"}
    return (code and bom._CODE.fullmatch(code) and not code.startswith(("QA-", "TEST-"))
            and code not in placeholders and code.strip("0.-_") and name
            and name.upper() not in placeholders and name != code
            and not name.upper().startswith(("QA-", "TEST-")))


def _archive():
    if not bom.ARCHIVE or not bom.ARCHIVE.is_file():
        raise ValueError("未找到已核实的产品 BOM 库")
    f = bom.ARCHIVE.stat()
    return f.st_dev, f.st_ino, f.st_size, f.st_mtime_ns


def _pending(db, after=0):
    """Hold back any item under pending certification or distributor replay.

    The archive id boundary is rechecked while holding the application's
    writer lock. A receipt may be resolved in the meantime but cannot create
    new pending rows without a fresh archive id.
    """
    through = one(db, "select coalesce(max(id),0) n from erp_legacy_message")["n"]
    codes, ids = set(), set()
    # A child can belong to both a still-used archived assembly and a
    # deferred ERP assembly. Leave that child to the separate ERP repair.
    for row in db.execute("select payload from erp_reference where kind=?", (WAIT_KIND,)):
        codes.update(json.loads(row["payload"])["items"])
    if through > after:
        pending = ("json_extract(m.result,'$.pending')" if isinstance(db, sqlite3.Connection)
                   else "(m.result::jsonb->>'pending')::int")
        messages = rows(db, f"""select m.id from erp_legacy_message m where m.id>? and m.id<=?
                and m.kind in ('syncpart','syncpartmpnrel','syncflow','syncpartsupplierrel','syncbom')
                and {pending}>0 order by m.id""", after, through)
        for message in messages:
            msg = one(db,"select * from erp_legacy_message where id=?",message["id"])
            records, result = _checked(msg)
            for record, outcome in zip(records, result["rows"]):
                if outcome["status"] != "PENDING":
                    continue
                if msg["kind"] == "syncbom":
                    codes.add(str(record.get("PARENT_PART") or "").strip())
                    ids.add(str(record.get("PARENT_PART_ID") or "").strip())
                    for child in record.get("ITEMS") or []:
                        codes.add(str(child.get("PART") or "").strip())
                        ids.add(str(child.get("PART_ID") or "").strip())
                        alternatives = replacements(child.get("REPLACE"))
                        codes.update(alternatives)
                        ids.update(alternatives)
                    continue
                code_key, id_key = {"syncpart": ("CODE","ID"), "syncpartmpnrel": ("PART_CODE","PART_ID")}.get(
                    msg["kind"], ("PART","PART_ID"))
                codes.add(str(record.get(code_key) or "").strip().upper())
                ids.add(str(record.get(id_key) or "").strip())
    return through, codes, ids


def _identity(src, group):
    """Require one actual main record, no conflicting aliases, and a real id."""
    marks = ",".join("?" for _ in group)
    by_code = defaultdict(list)
    for row in src.execute(f"""select p.code, p.part_id, p.company_id, p.is_main, p.erp_id, p.status,
            p.name as description from parts p where p.code in ({marks})""", group):
        by_code[row["code"]].append(dict(row))
    for code, records in by_code.items():
        main = [r for r in records if r["is_main"] == 1]
        if len(main) != 1:
            continue
        product = main[0]
        name, ident = bom._basic_name(product), str(product["erp_id"] or "")
        if not (_real(code,name) and product["company_id"] and ident.isascii() and ident.isdecimal()
                and ident.strip("0")):
            continue
        if any(str(r["erp_id"]) != ident or (r["description"] or "").strip() != name for r in records):
            continue
        if src.execute("select 1 from parts where erp_id=? and code<>? limit 1", (ident,code)).fetchone():
            continue
        yield code, dict(code=code, part_id=product["part_id"], company=product["company_id"],
                         erp_id=ident, description=name, status=1)


def _uses(src, products):
    """Keep a reproducible link to an actual direct line, never a substitute."""
    index = {p["part_id"]:p for p in products.values()}
    for group in _chunks(index):
        marks = ",".join("?" for _ in group)
        for r in src.execute(f"""select l.child_part_id,l.line_id,l.qty,h.bom_id,h.code,h.company_id,
                p.name parent_name from lines l join headers h on h.bom_id=l.bom_id
                join parts p on p.part_id=h.part_id
                where l.child_part_id in ({marks}) and h.bom_type='1' and h.is_procurement=0
                    and h.disabled is null and h.status=1 and p.is_main=1 and p.status=1
                    and h.code=p.code and h.company_id=p.company_id""", group):
            child = index[r["child_part_id"]]
            if (r["company_id"] != child["company"] or child["code"] == r["code"]
                    or not _real(r["code"], (r["parent_name"] or "").strip())):
                continue
            try:
                qty = Decimal(str(r["qty"]))
                if not qty.is_finite() or qty <= 0:
                    continue
            except InvalidOperation:
                continue
            yield child["code"], (r["code"],r["bom_id"],r["line_id"])


def _parents(db, group):
    # supplements excludes overwritten, deliberately empty and withdrawn ERP
    # snapshots, including named project BOMs whose explicit parent matches.
    marks = ",".join("?" for _ in group)
    existing = [r["code"] for r in rows(db, f"""select i.code from item i where i.code in ({marks})
                and not exists (select 1 from qa_fixture_source q where q.item=i.code)""", *group)]
    return {k:p["bom_id"] for k,p in bom.supplements(db,existing,"formal").items()}


def _conflicts(db, products, pending):
    """Check current identities in both directions without inventing any."""
    _, waiting, identifiers = pending
    held = {}
    sqlite = isinstance(db, sqlite3.Connection)
    expr = ("json_extract(payload,'$.details.erp_id')" if sqlite else "(payload::jsonb #>> '{details,erp_id}')")
    maker = ("json_extract(payload,'$.item')" if sqlite else "(payload::jsonb->>'item')")
    for group in _chunks(products):
        marks = ",".join("?" for _ in group)
        ids = [products[k]["erp_id"] for k in group]
        claimed = {str(r["erp_id"]) for r in rows(db, f"""select {expr} erp_id from erp_reference
                where kind='items' and {expr} in ({marks})
                union select erp_id from bom_item_basic where erp_id in ({marks})""", *ids, *ids)}
        official = _references(db,"items",group)
        known = set(group) - set(_missing(db,group))
        qa = {r["item"] for r in rows(db,f"select item from qa_fixture_source where item in ({marks})", *group)}
        for k in group:
            ident = products[k]["erp_id"]
            if k in known or k in official:
                held[k] = "existing"
            elif k in qa:
                held[k] = "qa"
            elif k in waiting or ident in identifiers:
                held[k] = "pending"
            elif ident in claimed:
                held[k] = "id_conflict"
        for r in rows(db,f"""select payload from erp_reference where kind='manufacturers'
                          and {maker} in ({marks})""", *group):
            ref = json.loads(r["payload"])
            if ref.get("part_id") and str(ref["part_id"]) != products[ref["item"]]["erp_id"]:
                held.setdefault(ref["item"],"model_conflict")
    return held


def preview(db):
    archive = _archive()
    with closing(bom._open()) as src:
        codes = sorted({r["code"] for r in src.execute("""select p.code from parts p
            where p.is_main=1 and p.status=1 and p.code is not null and exists
            (select 1 from lines l where l.child_part_id=p.part_id)""")})
        with db:
            db.execute("begin")
            missing = [k for group in _chunks(codes) for k in _missing(db, group)]
        products = dict(pair for group in _chunks(missing) for pair in _identity(src, group))
        uses = defaultdict(list)
        parents = set()
        for child, use in _uses(src,products):
            uses[child].append(use)
            parents.add(use[0])
        allowed = {}
        for group in _chunks(sorted(parents)):
            eligible = _unambiguous(src,group)
            if eligible:
                with db:
                    db.execute("begin")
                    allowed.update(_parents(db,eligible))
    ready = {}
    for k, options in uses.items():
        for parent, header, line in sorted(options):
            if allowed.get(parent) == header:
                ready[k] = dict(products[k],parent=parent,bom_id=header,line_id=line)
                break
    held = Counter(archive_identity=len(missing)-len(products), no_active_line=len(products)-len(uses),
                   parent_unavailable=len(uses)-len(ready))
    with db:
        db.execute("begin")
        conflicts = _conflicts(db,ready,_pending(db))
    for code, reason in conflicts.items():
        del ready[code]
        held[reason] += 1
    if archive != _archive():
        raise ValueError("归档已变化，请重新预览")
    summary = dict(referenced_active_codes=len(codes),missing=len(missing),ready=len(ready),
                   held=held,sha256=_digest(ready),sample=sorted(ready)[:5])
    return summary, ready


def _digest(ready):
    return hashlib.sha256(js(ready).encode()).hexdigest()


def apply_batches(db, ready, expected, batch_size=50):
    if not expected or _digest(ready) != expected:
        raise ValueError("核对摘要与候选清单不一致，请重新预览")
    if not 1 <= batch_size <= 100:
        raise ValueError("每批应为 1 至 100 条")
    archive = _archive()
    inserted = 0
    with db:
        db.execute("begin")
        boundary, waiting, identifiers = _pending(db)
    codes = sorted(ready)
    with closing(bom._open()) as src:
        for pos in range(0,len(codes),batch_size):
            group = codes[pos:pos+batch_size]
            # Recheck the immutable file outside the short writer lock.
            products = dict(_identity(src,group))
            uses = set(_uses(src,products))
            possible = {ready[k]["parent"] for k in group}
            parents = _unambiguous(src,sorted(possible))
            with db:
                db.execute("begin immediate")
                if archive != _archive():
                    raise ValueError("归档已变化，请重新预览")
                boundary, newer, newer_ids = _pending(db,boundary)
                waiting.update(newer)
                identifiers.update(newer_ids)
                conflicts = _conflicts(db,products,(boundary,waiting,identifiers))
                allowed = _parents(db,parents) if parents else {}
                added = []
                for k, p in products.items():
                    e = ready[k]
                    ref = e["parent"], e["bom_id"], e["line_id"]
                    if (k in conflicts or (k,ref) not in uses or allowed.get(ref[0]) != ref[1]
                            or any(e[key]!=value for key,value in p.items())):
                        continue
                    if bom._insert_basic(db,k,e):
                        added.append({key:e[key] for key in ("code","part_id","parent","bom_id","line_id")})
                if added:
                    audit(db,"系统","bom_component_basic_backfill",dict(sha256=expected,rows=added))
                inserted += len(added)
    return inserted


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--verify", action="store_true")
    modes.add_argument("--dry-run", action="store_true")
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--expect-sha256")
    args = parser.parse_args()
    if args.apply and not args.expect_sha256:
        parser.error("写入前须提供 --expect-sha256 及预览摘要")
    with closing(connect(args.db)) as db:
        summary,ready = preview(db)
        if args.apply:
            summary["inserted"] = apply_batches(db,ready,args.expect_sha256,args.batch_size)
        summary.update(verify(db))
        print(json.dumps(summary, ensure_ascii=False))
        if summary["inconsistent"] or (args.verify and ready) or (args.apply and summary["inserted"] != len(ready)):
            raise SystemExit(1)


if __name__ == "__main__":
    main()
