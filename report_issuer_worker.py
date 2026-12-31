"""Bounded issuer lookups for new supplier submissions. No historical backfill."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
import re
import sys

from core import connect, js, one, rows
from report_issuer import run_check


ACTOR = "系统 · 机构验真"
MAX_REPORTS = 3
RETRY_AFTER = timedelta(minutes=30)

# The release watermark applies to both the evidence ID and the bytes. Renewing
# only the MSDS can copy an older TEST into a new evidence row with a new ID.
# Use core.latest's issue-date ordering and never read the binary column here.
_SCOPE = """select e.id,e.sha,e.material,e.revision,e.number,e.filename,
        m.name,m.maker,m.model,m.supplier,s.name as vendor,
        (select checked_at from evidence_issuer_lookup h
         where h.evidence_id=e.id and h.sha=e.sha order by h.attempt desc limit 1) as checked_at
    from evidence e join material m on m.id=e.material and m.revision=e.revision
    join supplier_master s on s.code=m.supplier and s.active=1 and s.source in ('ERP','业务补录')
    where e.id>? and m.state='REVIEW' and e.kind in ('TEST','ROHS') and length(e.sha)=64
    and not exists (select 1 from supplier_issuer_target t where t.evidence_id=e.id)
    and e.id=(select n.id from evidence n where n.material=e.material and n.revision=e.revision
              and n.kind in ('TEST','ROHS') order by n.issued desc nulls last,n.id desc limit 1)
    and not exists (select 1 from evidence old where old.sha=e.sha and
                   (old.id<=? or (old.material=e.material and old.revision<e.revision)))
    and not exists (select 1 from discarded_material_revision d
                    where d.material=e.material and d.revision=e.revision)
    and not exists (select 1 from material_revision d
                    where d.material=e.material and d.revision=e.revision)
    and not exists (select 1 from material_file_version f
                    where f.material=e.material and f.revision=e.revision and f.kind=e.kind
                    and f.slot='primary' and f.sha=e.sha and e.sha<>(
                        select n.sha from material_file_version n where n.material=f.material
                        and n.revision=f.revision and n.kind=f.kind and n.slot=f.slot
                        order by n.version desc limit 1))
    and not exists (select 1 from link l where l.material=m.id and
                   (upper(substr(l.item,1,3))='QA-' or exists (
                       select 1 from qa_fixture_source q where q.item=l.item and q.supplier=m.supplier)))
    and (select a.action from flow_review_archive a
         where a.subject='material' and a.ref=m.id and a.supplier=m.supplier and a.revision=m.revision
         order by a.id desc limit 1)='submit'
    and not exists (select 1 from evidence_verification v where v.evidence_id=e.id and v.sha=e.sha)
    and not exists (select 1 from evidence_pdf_comparison c where c.evidence_id=e.id and c.sha=e.sha)
    and not exists (select 1 from evidence_official_pending p where p.evidence_id=e.id and p.sha=e.sha)
    and not exists (select 1 from evidence_issuer_lookup v where v.evidence_id=e.id and v.sha=e.sha
                    and (v.status<>'UNAVAILABLE' or v.attempt not in (1,2)))"""


def _eligible(db, row, now):
    if any((row[k] or "").strip().upper().startswith(("QA-", "TEST-")) for k in
           ("material","supplier","vendor","number","filename","name","maker","model")):
        return False
    if not re.fullmatch(r"[0-9a-f]{64}",row["sha"]):
        return False
    if row["checked_at"] is not None:
        try:
            last=datetime.fromisoformat(row["checked_at"])
            if last.tzinfo is None or now-last<RETRY_AFTER:
                return False
        except (ValueError,OverflowError):
            return False
    # A withdrawal clears this row. Match the exact material AND revision.
    return bool(one(db,"select 1 from flow_review_stage where subject='material' and ref=?",
                    js([row["material"],row["revision"]])))


def _candidates(db, after_id):
    now=datetime.now(timezone.utc)
    cursor=after_id
    selected=[]
    while True:
        page=rows(db,_SCOPE+" order by e.id limit 50",cursor,after_id)
        for row in page:
            if _eligible(db,row,now):
                selected.append((row["id"],row["sha"]))
                if len(selected)==MAX_REPORTS:
                    return selected
        if len(page)<50:
            return selected
        cursor=page[-1]["id"]


def run(db, after_id, *, preview=False):
    if type(after_id) is not int or not 0<after_id<2**63:
        raise ValueError("请提供启用时的报告编号上限")
    with db:
        db.execute("begin")
        selected=_candidates(db,after_id)
    stats=dict(selected=len(selected),processed=0,skipped=0,errors=0)
    if preview:
        return stats
    for report_id,sha in selected:
        try:
            # Other reports may be withdrawn or reviewed while waiting for
            # a site. Give each report a fresh snapshot and its own commit.
            with db:
                db.execute("begin")
                row=one(db,_SCOPE+" and e.id=? and e.sha=?",after_id,after_id,report_id,sha)
                if not row or not _eligible(db,row,datetime.now(timezone.utc)):
                    stats["skipped"]+=1
                    continue
                _,status=run_check(db,report_id,sha,0,ACTOR,background=True)
                if status not in (200,409):
                    raise ValueError("机构查询未完成")
            stats["processed" if status==200 else "skipped"]+=1
        except Exception:
            # Never include QR tokens, external response bodies or filenames in logs.
            stats["errors"]+=1
    return stats


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--after-id",required=True,type=int,help="max(evidence.id) at activation")
    parser.add_argument("--preview",action="store_true",help="count candidates only")
    args=parser.parse_args(argv)
    if not 0<args.after_id<2**63 or not os.environ.get("ENV_DATABASE_URL"):
        print("缺少数据库配置或启用时的报告编号上限。",file=sys.stderr)
        return 2
    try:
        with closing(connect(os.environ["ENV_DATABASE_URL"])) as db:
            from supplier_issuer import process
            uploads = 0 if args.preview else process(db)
            result=run(db,args.after_id,preview=args.preview)
            result["uploads"]=uploads
    except Exception:
        print("未能检查机构验真队列，请核对数据库及版本。",file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 1 if result["errors"] else 0


if __name__=="__main__":
    raise SystemExit(main())
