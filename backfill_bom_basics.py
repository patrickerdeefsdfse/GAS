"""Fill absent product names from the verified BOM file. Preview unless --apply.

Only item and its provisional marker are populated. A real item update owns the
code thereafter. No ERP events, sources, certification tasks or mail are replayed.
"""
import argparse
from contextlib import closing
import hashlib
import json
import sqlite3

import product_bom as bom
from core import audit, connect, js, rows
from erp_item_profile import _references
from erp_legacy_bom import _chunks


def _codes(src):
    # Retain the same archive constraints as the on-demand BOM lookup. Also
    # reject ambiguous main records even if just one of them has a BOM.
    found = src.execute("""select h.code from headers h join parts p on p.part_id=h.part_id
        where h.bom_type='1' and h.is_procurement=0 and h.disabled is null
            and p.is_main=1 and h.code=p.code and h.company_id=p.company_id
        group by h.code having count(*)=1 and min(h.status)=1 and min(p.status)=1""")
    return [code for code, in found if code and bom._CODE.fullmatch(code)
            and not code.startswith(("QA-", "TEST-"))]


def _missing(db, group):
    marks = ",".join("?" for _ in group)
    known = {r["code"] for r in rows(db, f"""select code from item where code in ({marks})
        union select code from bom_item_basic where code in ({marks})""", *group, *group)}
    return [code for code in group if code not in known]


def _unambiguous(src, group):
    marks = ",".join("?" for _ in group)
    return [r["code"] for r in src.execute(f"""select p.code from parts p
        where p.is_main=1 and p.code in ({marks})
        group by p.code having count(*)=1 and not exists (
            select 1 from parts other where other.erp_id=p.erp_id and p.erp_id<>''
            and other.is_main=1 and other.code<>p.code and other.status=1)
        and not exists (
            select 1 from headers h join lines l on l.bom_id=h.bom_id
            left join parts c on c.part_id=l.child_part_id
            where h.part_id=p.part_id and h.bom_type='1' and h.is_procurement=0
            and h.disabled is null and (c.code is null or c.code='' or c.code like 'QA-%'))""", group)]


def _eligible(db, group):
    products = bom.supplements(db, group, "formal")
    for code in _references(db, "items", products):
        products.pop(code)
    # A different item may already own this ERP ID. Never create a second
    # candidate under its obsolete code, or claim an ERP ID for this record.
    ids = {p["erp_id"] for p in products.values() if p["erp_id"]}
    claimed = set()
    if ids:
        expr = ("json_extract(payload,'$.details.erp_id')" if isinstance(db, sqlite3.Connection)
                else "(payload::jsonb #>> '{details,erp_id}')")
        marks = ",".join("?" for _ in ids)
        claimed = {r["erp_id"] for r in rows(db, f"""select {expr} as erp_id from erp_reference
            where kind='items' and {expr} in ({marks})""", *ids)}
    return {code: p for code, p in products.items()
            if bom._basic_name(p) and p["erp_id"] not in claimed}


def preview(db):
    if not bom.ARCHIVE or not bom.ARCHIVE.is_file():
        raise ValueError("未找到已校验的产品 BOM 库")
    ready = {}
    missing = 0
    with closing(bom._open()) as src:
        codes = _codes(src)
        for group in _chunks(codes):
            with db:
                db.execute("begin")
                absent = _missing(db, group)
            missing += len(absent)
            if absent:
                candidates = _unambiguous(src, absent)
                with db:
                    db.execute("begin")
                    ready.update(_eligible(db, candidates))
    summary = dict(active_unique_headers=len(codes), missing=missing,
                   held=missing-len(ready), ready=len(ready),
                   sha256=hashlib.sha256(js(ready).encode()).hexdigest(),
                   sample=sorted(ready)[:5], R07051077=ready.get("R07051077"))
    return summary, ready


def apply_batches(db, ready, batch_size=50):
    if not 1 <= batch_size <= 100:
        raise ValueError("每批应为 1 至 100 条")
    inserted = 0
    codes = sorted(ready)
    for start in range(0, len(codes), batch_size):
        group = codes[start:start + batch_size]
        with db:
            db.execute("begin immediate")
            # Check again inside the normal writer lock. ERP or manual edits
            # arriving after preview always take priority.
            current = _eligible(db, _missing(db, group))
            added = [code for code, product in current.items()
                     if ready[code] == product and bom._insert_basic(db, code, product)]
            if added:
                audit(db, "系统", "bom_item_basic_backfill", {"codes": added})
            inserted += len(added)
    return inserted


def verify(db):
    with db:
        db.execute("begin")
        markers = rows(db, """select b.*, i.description as actual from bom_item_basic b
            left join item i on i.code=b.code order by b.code""")
        bad = {m["code"] for m in markers if not m["description"] or m["description"] != m["actual"]}
        for group in _chunks([m["code"] for m in markers]):
            bad.update(_references(db, "items", group))
    return dict(provisional=len(markers), inconsistent=len(bad), examples=sorted(bad)[:5])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--verify", action="store_true")
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--expect-sha256", help="Abort if the preview has changed")
    args = parser.parse_args()
    with closing(connect(args.db)) as db:
        summary, ready = preview(db)
        if args.expect_sha256 and args.expect_sha256 != summary["sha256"]:
            parser.error("候选清单已变化，请重新预览")
        if args.apply:
            summary["inserted"] = apply_batches(db, ready, args.batch_size)
        summary.update(verify(db))
        print(json.dumps(summary, ensure_ascii=False))
        if summary["inconsistent"] or args.verify and ready:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
