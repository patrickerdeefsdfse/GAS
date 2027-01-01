"""Isolated background processing. Only a reviewed, confirmed batch is allowed to issue anything."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from flask import Flask

from bulk_jobs import authorized, counts_of, now
from core import Problem, audit, js, one, rows
from database import connect, postgres
import certification_bulk
import onboarding_actions

OWNER_LOCK = 27621301
CHUNK = 15


def _permitted(db, job):
    return authorized(db, job["actor"], job["actor_version"], job["kind"])


def _stop(db, job):
    from bulk_jobs import control
    control(db, job, "cancel", dict(revision=job["revision"], confirm=True))
    db.execute("update bulk_job set message=? where id=?", ("员工权限已变更，未执行部分已取消",job["id"]))


def _entries(db, job):
    stored = one(db, "select options,workbook from bulk_input where job=?", job["id"])
    opts = json.loads(stored["options"])
    if job["kind"] == "onboarding":
        yield from onboarding_actions.plan(db, **opts)
    else:
        yield from certification_bulk.preview(db, bytes(stored["workbook"]), opts["reason"],
                                              on_activation=opts.get("on_activation") is True)


def _preview(db, job):
    """Use a consistent snapshot and spool rows privately, outside the application's writer lock."""
    ident = job["id"]
    counts = counts_of(job)
    summary = dict(activate=0, contacts=0, multiple=0, addresses=0, shared=0, attention=0, reactivate=0, invitations=0)
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as spool:
        for entry in _entries(db, job):
            skipped = bool(entry.get("error")) or entry["action"] == "skip"
            state = "skipped" if skipped else "ready"
            counts[state] += 1
            reason = entry.get("reason") or entry.get("error") or entry.get("note") or ""
            if job["kind"] == "onboarding" and not skipped:
                addresses = entry.get("activation_emails") or entry["business_emails"]
                summary[entry["action"]] += 1
                summary["addresses"] += len(addresses)
                summary["invitations"] += len(entry.get("activation_emails", []))
                summary["multiple"] += int(len(addresses)>1)
                summary["shared"] += int(bool(entry.get("shared_emails")))
                summary["reactivate"] += int(bool(entry.get("reactivate_emails")))
                if entry.get("source_pending") or entry.get("reactivate_emails"):
                    summary["attention"] += 1
                    reason = "需核实 · " + reason
            key = " ".join(str(entry.get(k) or "") for k in ("line","supplier","name","item","brand","mpn","activation_email"))
            key += " " + " ".join(entry.get("business_emails",[]))
            # No receipt exists yet on a ready row. Its indexed result field
            # stores only the supplier gate until execution replaces it.
            gate = ""
            if not skipped and job["kind"]=="certification" and entry["plan"].get("after_activation"):
                gate=entry["supplier"]
                summary["deferred"]=summary.get("deferred",0)+1
            spool.write(js([ident,entry["line"],state,key.casefold(),js(entry),reason,gate]) + "\n")
        db.rollback()
        total = counts["ready"] + counts["skipped"]
        if not total:
            raise Problem("名单为空，未找到可预检的记录")
        pg = not isinstance(db,sqlite3.Connection)
        db.execute("set transaction isolation level read committed" if pg else "begin immediate")
        check = one(db,"select status,revision from bulk_job where id=?",ident)
        if check["status"] != "preparing" or check["revision"] != job["revision"]:
            db.rollback()
            return
        spool.seek(0)
        fields = "bulk_entry(job,line,state,search_key,details,reason,result)"
        if pg:
            with db.connection.cursor() as cursor, cursor.copy("COPY "+fields+" FROM STDIN") as stream:
                for line in spool:
                    stream.write_row(json.loads(line))
        else:
            db.executemany("insert into "+fields+" values(?,?,?,?,?,?,?)",(json.loads(line) for line in spool))
        changed = db.execute("""update bulk_job set status='preview',updated=?,revision=revision+1,total=?,
                 counts=?,summary=?,message=? where id=? and revision=? and status='preparing'""",
                 (now(),total,js(counts),js(summary),"预检完成，确认后才会执行",ident,job["revision"]))
        if changed.rowcount != 1:
            db.rollback()
            return
        db.execute("delete from bulk_input where job=?",(ident,))
        db.commit()


def _prepare(db, job):
    try:
        _preview(db,job)
    except Exception as exc:
        db.rollback()
        db.execute("begin immediate")
        reason = str(exc)[:300] if isinstance(exc,Problem) else "预检未完成，请检查清单或联系管理员后重新预检"
        changed = db.execute("""update bulk_job set status='error',revision=revision+1,updated=?,error=?,message=''
                         where id=? and status='preparing' and revision=?""",
                         (now(),reason,job["id"],job["revision"]))
        if changed.rowcount:
            db.execute("delete from bulk_input where job=?",(job["id"],))
            audit(db,job["actor"],"批量预检失败",dict(batch=job["id"],error=type(exc).__name__))
        db.commit()


def _transition(db, row, counts, state, reason, result="", updated=None):
    changed = db.execute("""update bulk_entry set state=?,reason=?,result=?,details=?
                 where job=? and line=? and state=?""",
                 (state,reason,result,js(updated) if updated else row["details"],row["job"],row["line"],row["state"]))
    if changed.rowcount != 1:
        raise RuntimeError("批次明细已变化")
    counts["queued" if row["state"]=="ready" else row["state"]] -= 1
    counts[state] += 1


def _progress(db, job, c, message="", available=0):
    status = job["status"]
    if status in ("paused","cancelled"):
        message = job["message"]
    if status in ("running","paused") and not c["queued"] and not c["processing"]:
        status = "done"
        message = "本批次已处理完毕，请查看明细"
        audit(db,job["actor"],"批量处理结束",dict(batch=job["id"],counts=c))
    db.execute("""update bulk_job set status=?,updated=?,available=?,counts=?,message=?,revision=revision+?
                  where id=?""",(status,now(),available,js(c),message or "正在分批执行",int(status!=job["status"]),job["id"]))


def _execute(db, job, row):
    """Roll back partial writes by an individual line before recording its error."""
    db.execute("savepoint bulk_line")
    try:
        entry = json.loads(row["details"])
        if job["kind"]=="certification":
            number = certification_bulk.execute(db,entry,job["actor"])
            outcome = dict(status="done", message="已下发认证任务", result=number)
        else:
            outcome = onboarding_actions.prepare(db,entry,job["actor"])
            if outcome["status"] in ("skipped","wait","failed"):
                db.execute("rollback to savepoint bulk_line")
    except Exception as exc:
        db.execute("rollback to savepoint bulk_line")
        if isinstance(exc, Problem):
            outcome = dict(status="skipped",message=str(exc)[:300])
        else:
            audit(db,job["actor"],"批量处理异常",dict(batch=job["id"],line=row["line"],error=type(exc).__name__))
            outcome = dict(status="failed",message="本条已回滚，可稍后重试")
    finally:
        db.execute("release savepoint bulk_line")
    return outcome


def _send(db, ident, line, delivery):
    # SMTP is not transactional. A crash here leaves 'processing', never a ready-to-resend entry.
    outcome = onboarding_actions.deliver(delivery)
    db.execute("begin immediate")
    job = one(db,"select * from bulk_job where id=?",ident)
    row = one(db,"select * from bulk_entry where job=? and line=?",ident,line)
    if row["state"] != "processing":
        db.rollback()
        return
    c = counts_of(job)
    info = onboarding_actions.finish(db,delivery,outcome,job["actor"])
    state = {"done":"success","failed":"failed","uncertain":"uncertain"}[info["status"]]
    _transition(db,row,c,state,info["message"],info.get("result",""))
    if info.get("transport"):
        _progress(db,job,c,"邮件通道繁忙或连接中断，15 分钟后继续其余供应商，请核对失败记录",now()+900)
    else:
        _progress(db,job,c)
    db.commit()


def _ready_rows(db, job):
    from erp_account_dispatch import READY
    ident=job["id"]
    if job["kind"]!="certification" or not json.loads(job["summary"]).get("deferred"):
        return rows(db,"select * from bulk_entry where job=? and state='ready' order by line limit ?",ident,CHUNK)
    queue="select * from bulk_entry where job=? and state='ready' and result=? order by line limit ?"
    pending=rows(db,queue,ident,"",CHUNK)
    if pending:
        return pending
    # Seek by company, not spreadsheet order. An inactive, frozen, or pending-review
    # supplier must stay safely queued rather than being permanently mass-skipped.
    company=one(db,f"""select t.supplier from account t
        where t.role='supplier' and t.enabled=1
        and exists(select 1 from supplier_master m where m.code=t.supplier and m.active=1)
        and not exists(select 1 from gate g where g.supplier=t.supplier and g.frozen=1)
        and not exists(select 1 from supplier_onboarding_pending p where p.supplier=t.supplier)
        and exists(select 1 from bulk_entry e where e.job=? and e.state='ready' and e.result=t.supplier)
        and {READY} order by t.supplier limit 1""",ident)
    return rows(db,queue,ident,company["supplier"],CHUNK) if company else []


def _run_chunk(db, ident):
    pg = not isinstance(db, sqlite3.Connection)
    if pg:
        db.execute("set local lock_timeout='2500ms'")
    try:
        db.execute("begin immediate")
    except Exception:
        db.rollback()
        return
    job = one(db,"select * from bulk_job where id=? and status='running' and available<=?",ident,now())
    if not job:
        db.rollback()
        return
    if not _permitted(db,job):
        _stop(db,job)
        db.commit()
        return
    c = counts_of(job)
    start = time.monotonic()
    selected=_ready_rows(db,job)
    if not selected and c["queued"] and json.loads(job["summary"]).get("deferred"):
        _progress(db,job,c,"等待供应商激活，系统每 5 分钟复查一次。实际下发后起算办理期限。",now()+300)
        db.commit()
        return
    for row in selected:
        info = _execute(db,job,row)
        if info["status"]=="wait":
            _progress(db,job,c,info["message"],int(info["retry_at"])+1)
            db.commit()
            return
        state = {"done":"success","failed":"failed","skipped":"skipped","sent_pending":"processing"}[info["status"]]
        _transition(db,row,c,state,info["message"],info.get("result",""),info.get("revised_row"))
        if state=="processing":
            _progress(db,job,c,"正在发送激活邮件")
            db.commit()
            _send(db,ident,row["line"],info["delivery"])
            return
        if info.get("transport"):
            _progress(db,job,c,"请检查邮件通道，15 分钟后继续其余供应商",now()+900)
            db.commit()
            return
        if time.monotonic()-start >= .35:
            break
    _progress(db,job,c)
    db.commit()


def step(db):
    db.execute("begin")
    job = one(db,"""select * from bulk_job where status in ('preparing','running') and available<=?
                   order by case status when 'preparing' then 0 else 1 end, updated,id limit 1""",now())
    if not job:
        db.rollback()
        return False
    if job["status"]=="preparing":
        if _permitted(db,job):
            _prepare(db,job)
        else:
            db.rollback()
            db.execute("begin immediate")
            current = one(db,"select * from bulk_job where id=? and status='preparing'",job["id"])
            if current:
                _stop(db,current)
            db.commit()
    else:
        db.rollback()
        _run_chunk(db,job["id"])
    return True


def recover(db):
    """Called only when holding exclusive worker ownership, never retry ambiguous mail."""
    db.execute("begin")
    pending = rows(db,"select job,line from bulk_entry where state='processing'")
    db.rollback()
    for p in pending:
        db.execute("begin immediate")
        row = one(db,"select * from bulk_entry where job=? and line=? and state='processing'",p["job"],p["line"])
        if row:
            job = one(db,"select * from bulk_job where id=?",row["job"])
            c = counts_of(job)
            _transition(db,row,c,"uncertain","投递中断，请核实发送记录，系统不会自动重发")
            _progress(db,job,c)
        db.commit()


def work(path, seconds=70):
    key = (Path(os.environ.get("ENV_SECRET_FILE",Path(__file__).parent / "data" / "session.key"))
           if postgres(path) else Path(path).with_suffix(".session-key"))
    app = Flask(__name__)
    app.secret_key = key.read_bytes()
    if not app.secret_key or len(app.secret_key)!=32:
        raise RuntimeError("请核对服务密钥")
    with app.app_context(), closing(connect(path)) as db:
        if postgres(path):
            acquired = one(db,"select pg_try_advisory_lock(?) ok",OWNER_LOCK)["ok"]
            db.commit()
            if not acquired:
                return
        try:
            recover(db)
            limit = time.monotonic()+seconds
            while time.monotonic()<limit and step(db):
                time.sleep(.15)
        finally:
            db.rollback()
            if postgres(path):
                db.execute("select pg_advisory_unlock(?)",(OWNER_LOCK,))
                db.commit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", action="store_true",help="Process preview requests and confirmed jobs only")
    args = parser.parse_args()
    if args.work:
        work(os.environ["ENV_DATABASE_URL"])
    else:
        parser.print_help()
