"""Check the *currently owned* SyncBom snapshots against their exact receipts.

Preview by default. --apply creates an audited revision for old MAX quantities.
--masters-only revisits just the sparse list of deferred R31 codes. Neither
mode replays a message, changes its receipt, creates a task or sends a notice.
"""
import argparse
from collections import defaultdict
from contextlib import closing
import json
import os
from pathlib import Path

from core import Problem, audit, one, require, rows
from database import connect, postgres
import erp_legacy_bom as bom
from erp_record_details import reference_key


def _positions(db,mode,parent):
    kind=bom.WAIT_KIND if mode=="master" else bom.OWNER_KIND
    key=reference_key((bom.PROJECT,parent)) if parent else None
    cursor=""
    while True:
        page=rows(db,"""select record_key,payload from erp_reference
                    where kind=? and record_key>? """+("and record_key=? " if key else "")+
                  "order by record_key limit 400",kind,cursor,*([key] if key else []))
        if not page:
            return
        cursor=page[-1]["record_key"]
        records=[(r["record_key"],json.loads(r["payload"])) for r in page]
        found=set()
        if mode=="master":
            codes={code for _,r in records for code in r["items"]}
            for chunk in bom._chunks(codes):
                marks=",".join("?" for _ in chunk)
                found.update(x["code"] for x in rows(db,f"select code from item where code in ({marks})",*chunk))
        for token,r in records:
            if mode=="master":
                if not found.intersection(r["items"]):
                    continue
            elif r.get("sum_lines"):
                continue
            archive,line=divmod(r.get("sequence",0),1<<32)
            if archive and line:
                yield archive,line,token


def _row(db,message,records,receipt,line,token):
    require(1<=line<=len(records) and receipt["rows"][line-1]["status"] in ("APPLIED","SKIPPED"),
            "原始接收行不可用")
    row=records[line-1]
    parent,_,components=bom._prepare(db,row)
    require(parent and not parent.upper().startswith("QA-")
            and reference_key((bom.PROJECT,parent))==token,"母件不匹配或为测试数据")
    require(all(not code.upper().startswith("QA-") for c in components
                for code in (c["item"],*c.get("replacement_list",()))),"包含测试子件或替代料")
    return row,message["id"]*(1<<32)+line


def _message(db,archive):
    message=one(db,"select * from erp_legacy_message where id=? and kind='syncbom'",archive)
    require(message,"未找到原始 BOM 报文")
    return message


def _plan(db,mode,parent,limit,report):
    from auto_retry_erp import _checked
    by_archive=defaultdict(list)
    for archive,line,token in _positions(db,mode,parent):
        by_archive[archive].append((line,token))
    for archive,positions in sorted(by_archive.items()):
        message=_message(db,archive)
        if mode=="quantity":
            # Filter the common no-duplicate case before validating the archive
            # digest. No write or repair decision uses this preliminary parse.
            records=json.loads(message["raw_payload"].lstrip("\ufeff"))["REQUESTS"]
            candidates=[]
            for line,token in positions:
                children=records[line-1]["ITEMS"]
                codes=[str(c.get("PART") or "").strip() for c in children]
                if len(set(codes))<len(codes) or not all(codes):
                    candidates.append((line,token))
            positions=candidates
        if not positions:
            continue
        records,receipt=_checked(message)
        for line,token in positions:
            if report["ready"]>=limit:
                report["truncated"]=True
                return
            report["checked"]+=1
            try:
                row,seq=_row(db,message,records,receipt,line,token)
                bom._apply_bom(db,row,{},seq,repair=mode,preview=True)
            except (Problem,bom.NeedMaster):
                report["held"]+=1
                continue
            report["ready"]+=1
            yield archive,line,token,message["digest"]


def run(db, *, actor="erp-bom-repair", apply=False, limit=400, parent=None, masters_only=False):
    from auto_retry_erp import _checked
    require(type(limit) is int and 1<=limit<=5000 and type(apply) is bool,"修复参数无效")
    mode="master" if masters_only else "quantity"
    report=dict(mode=mode,apply=apply,checked=0,ready=0,applied=0,held=0,errors=0,truncated=False)
    with db:
        db.execute("begin")
        plan=list(_plan(db,mode,parent,limit,report))
    if not apply:
        return report
    for archive,line,token,digest in plan:
        try:
            with db:
                db.execute("begin immediate")
                message=_message(db,archive)
                require(message["digest"]==digest,"原报文已变更")
                row,sequence=_row(db,message,*_checked(message),line,token)
                result=bom._apply_bom(db,row,{"name":actor,"role":"integration"},sequence,repair=mode)
                require(result["status"]=="APPLIED","当前版本已变化")
                audit(db,actor,"ERP BOM 明细修复",{"mode":mode,"archive_id":archive,"row":line,
                      "parent":result["bom"],"revision":result["revision"],"digest":digest})
            report["applied"]+=1
        except (Problem,bom.NeedMaster):
            report["held"]+=1
        except Exception:
            report["errors"]+=1
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",default=os.environ.get("ENV_DATABASE_URL"))
    parser.add_argument("--parent")
    parser.add_argument("--limit",type=int,default=400)
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--masters-only",action="store_true")
    args=parser.parse_args()
    if not args.db or not (postgres(args.db) or Path(args.db).is_file()):
        parser.error("请指定已有数据库")
    with closing(connect(args.db)) as db:
        report=run(db,apply=args.apply,limit=args.limit,parent=args.parent,masters_only=args.masters_only)
    print(json.dumps(report,sort_keys=True))
    if report["errors"]:
        raise SystemExit(1)


if __name__=="__main__":
    main()
