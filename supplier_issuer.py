"""Queue issuer checks on supplier uploads and attach results to the same supplier's exact bytes."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from flask import g, jsonify, request

from core import audit, js, one, require, rows
from files import stored_file_bytes
from material_intake import staged_pdf
from report_authenticity import save_comparison, verification_result
from report_comparison import compare_pdfs, ComparisonUnavailable

ACTOR = "系统 · 上传扫码验真"
_JOB = "select * from supplier_issuer_job where supplier=? and sha=?"
PREVIEW_PER_SUPPLIER = 12
PREVIEW_GLOBAL = 512


def _now():
    return datetime.now(timezone.utc)


def _public(job):
    from report_authenticity import NO_CODE_LABEL, NO_CODE_NOTE
    state=job["state"]
    if state!="COMPLETE":
        return dict(status=state,label="等待自动重试" if job["outcome"] else "自动验真中",
                    note=job["message"] or "已收到原件，核验结果会随报告显示。")
    kind=json.loads(job["comparison"] or "{}").get("status")
    label={"IDENTICAL":"与机构原件完全一致","DIFFERENT":"原件存在差异，需人工核对"}.get(kind,"需人工核验")
    code=job["outcome"]
    if code=="PREVIEW_MATCH":
        label="机构在线预览一致"
    if code=="PREVIEW_DIFFERENT":
        label="在线预览有差异，需人工核对"
    return dict(status=state,label=NO_CODE_LABEL if code=="NO_CODE" else label,reason_code=code,
                note=NO_CODE_NOTE if code=="NO_CODE" else job["message"],checked_at=job["checked_at"])


def _preview_full(db, supplier):
    # The POST runs in the application's short write transaction. Bound the
    # scan, and never count submitted reports or the permanent result history.
    unbound = """select 1 from supplier_issuer_job j where j.state<>'COMPLETE'
                 and not exists (select 1 from supplier_issuer_target t
                                 where t.supplier=j.supplier and t.sha=j.sha)"""
    return (one(db, unbound+" and j.supplier=? limit 1 offset ?", supplier, PREVIEW_PER_SUPPLIER-1)
            or one(db, unbound+" limit 1 offset ?", PREVIEW_GLOBAL-1))


def _queue(db, supplier, sha, *, preview=False):
    if preview:
        existing=one(db,_JOB,supplier,sha)
        if existing:
            return existing
        if _preview_full(db,supplier):
            return None
    now=_now().isoformat()
    db.execute("""insert into supplier_issuer_job(supplier,sha,state,created_at,available_at)
               values(?,?,'QUEUED',?,?) on conflict(supplier,sha) do nothing""",(supplier,sha,now,now))
    return one(db,_JOB,supplier,sha)


def register(app):
    @app.route("/api/supplier/issuer-check", methods=["POST","GET"])
    def supplier_issuer_check():
        supplier=g.user.get("supplier")
        if not supplier or g.user["role"]!="supplier":
            return jsonify(error="仅供应商可以核验本厂上传的原件。"),403
        if request.method=="POST":
            upload=staged_pdf(g.db,g.user["name"],request.get_json())
            job=_queue(g.db,supplier,upload["sha"],preview=True)
            if job is None:
                return jsonify(error="预览核验繁忙，请稍后重试。可继续填报，提交后仍会自动核验。"),429,{"Retry-After":"60"}
            return jsonify(_public(job))
        sha=request.args.get("sha","")
        job=one(g.db,_JOB,supplier,sha) if re.fullmatch("[0-9a-f]{64}",sha) else None
        if not job:
            return jsonify(error="未找到本厂原件的核验记录。"),404
        return jsonify(_public(job))


def bind(db, supplier, sha, evidence_id):
    """Also cover submissions from a stale browser. Never reassign a job by filename or report number."""
    job=_queue(db,supplier,sha)
    db.execute("insert into supplier_issuer_target(evidence_id,supplier,sha) values(?,?,?)",
               (evidence_id,supplier,sha))
    if job["state"]=="COMPLETE":
        _attach(db,job,evidence_id)


def _attach(db,job,ident):
    key=(ident,job["sha"])
    # The official and manual review paths always win a race against a background job.
    if not one(db,"""select 1 from evidence e join material m on m.id=e.material
                where e.id=? and e.sha=? and m.supplier=? and e.kind in ('TEST','ROHS','REACH','HALOGEN') and m.state<>'DELETED'
                  and not exists(select 1 from discarded_material_revision d where d.material=e.material and d.revision=e.revision)
                  and not exists(select 1 from evidence_verification v where v.evidence_id=e.id and v.sha=e.sha)
                  and not exists(select 1 from evidence_pdf_comparison c where c.evidence_id=e.id and c.sha=e.sha)
                  and not exists(select 1 from evidence_official_pending p where p.evidence_id=e.id and p.sha=e.sha)
                  and not exists(select 1 from evidence_issuer_lookup l where l.evidence_id=e.id and l.sha=e.sha)""",
               *key,job["supplier"]):
        return
    import issuer_preview
    comparison=json.loads(job["comparison"] or "{}")
    proof=comparison.get("preview")
    outcome,message=issuer_preview.bind(db,*key,job["outcome"],job["message"],proof)
    db.execute("""insert into evidence_issuer_lookup(evidence_id,sha,attempt,status,message,issuer,checked_at,actor,link_digest)
                  values(?,?,1,?,?,?,?,?,?)""",(*key,outcome,message,job["issuer"],job["checked_at"],ACTOR,job["link_digest"]))
    if comparison and not proof:
        _,status=save_comparison(db,*key,0,comparison,job["official_sha"],
                                 job["issuer"]+" 官方二维码原件",ACTOR)
        require(status==200,"机构比对版本已变化")
    audit(db,ACTOR,"上传报告自动验真",dict(evidence_id=ident,status=outcome,issuer=job["issuer"],preview=proof))


def badge(db,ident,sha=None):
    if not ident:
        return None
    if not sha:
        sha=(one(db,"select sha from evidence where id=?",ident) or {}).get("sha")
    if not sha:
        return None
    result=verification_result(db,{"id":ident,"sha":sha})
    if result["status"]=="NOT_CHECKED":
        job=one(db,"""select j.* from supplier_issuer_job j join supplier_issuer_target t
                    on j.supplier=t.supplier and j.sha=t.sha where t.evidence_id=? and t.sha=?""",ident,sha)
        if job and job["state"]!="COMPLETE":
            return _public(job)
    return {k:result[k] for k in ("status","label","note","reason_code","can_open") if k in result}


def _inspect(db,sha):
    from report_issuer import _lookup
    try:
        raw=stored_file_bytes(db,sha)
        db.commit()
        status,message,issuer,digest,official=_lookup(raw)
        if isinstance(official,dict):
            return status,message,issuer,digest,None,dict(preview=official)
        details=compare_pdfs(raw,official) if official else None
        return status,message,issuer,digest,official,details
    except (ComparisonUnavailable,ValueError,OSError):
        return "UNAVAILABLE","暂时无法读取原件或完成机构比对，请稍后核对。","","",None,None


def _next_job(db, now):
    # The oldest eligible supplier goes next. Each completed attempt, including
    # a delayed retry, moves that supplier behind all others already waiting.
    # Persisted timestamps keep the order across workers and timer invocations.
    return one(db, """with ready as (
                select supplier,min(available_at) as waiting_since from supplier_issuer_job
                where state<>'COMPLETE' and available_at<=? group by supplier
            ), turn as (
                select r.supplier from ready r join supplier_issuer_job h on h.supplier=r.supplier
                group by r.supplier,r.waiting_since
                having max(case when h.state='RUNNING' and h.available_at>? then 1 else 0 end)=0
                order by case when max(h.checked_at)>r.waiting_since then max(h.checked_at)
                              else r.waiting_since end,r.supplier limit 1
            )
            select j.supplier,j.sha,j.attempts from supplier_issuer_job j join turn on turn.supplier=j.supplier
            where j.state<>'COMPLETE' and j.available_at<=?
            order by case when exists (select 1 from supplier_issuer_target t
                                      where t.supplier=j.supplier and t.sha=j.sha) then 0 else 1 end,
                     j.available_at,j.created_at,j.sha limit 1""", now,now,now)


def process(db,limit=4):
    # One short lease per job. No database transaction while decoding or contacting an issuer.
    done=0
    for _ in range(limit):
        now=_now()
        with db:
            db.execute("begin")
            job=_next_job(db,now.isoformat())
        if not job:
            break
        key=job["supplier"],job["sha"]
        attempt=job["attempts"]+1
        with db:
            db.execute("begin immediate")
            now=_now()
            claimed=db.execute("""update supplier_issuer_job set state='RUNNING',attempts=?,available_at=?
                            where supplier=? and sha=? and attempts=? and state<>'COMPLETE' and available_at<=?
                            and not exists (select 1 from supplier_issuer_job busy
                                where busy.supplier=? and busy.state='RUNNING' and busy.available_at>?)""",
                        (attempt,(now+timedelta(minutes=8)).isoformat(),*key,attempt-1,now.isoformat(),
                         job["supplier"],now.isoformat()))
            if claimed.rowcount!=1:
                continue
        outcome,message,issuer,digest,official,details=_inspect(db,job["sha"])
        retry=outcome=="UNAVAILABLE" and attempt<3
        stamp=_now()
        official_sha=hashlib.sha256(official).hexdigest() if details and official else None
        with db:
            db.execute("begin immediate")
            changed=db.execute("""update supplier_issuer_job set state=?,available_at=?,checked_at=?,outcome=?,message=?,
                        issuer=?,link_digest=?,official_sha=?,comparison=?
                        where supplier=? and sha=? and attempts=? and state='RUNNING'""",
                    ("QUEUED" if retry else "COMPLETE",(stamp+timedelta(minutes=30)).isoformat(),stamp.isoformat(),
                     outcome,message,issuer,digest,official_sha,js(details) if details else None,*key,attempt))
            if changed.rowcount!=1 or retry:
                continue
            if official_sha:
                db.execute("insert into evidence_issuer_pdf(official_sha,data) values(?,?) on conflict(official_sha) do nothing",
                           (official_sha,official))
            result=one(db,_JOB,*key)
            for row in rows(db,"select evidence_id from supplier_issuer_target where supplier=? and sha=?",*key):
                _attach(db,result,row["evidence_id"])
            done+=1
    return done
