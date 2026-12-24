"""Recover automatic SyncFlow applications after their dependencies arrive.

Activation takes a one-time inbox boundary under the same lock as ingestion.
The regular BOM/source reconciler remains a separate, non-dispatching job.
"""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

from auto_retry_erp import _checked, _qa
from core import Problem, audit, js, one, production_source_sql, require, rows
from database import connect, postgres
from erp_catalog import business_supplier_filter
from erp_legacy_mapping import project_row
from erp_legacy_source import MissingMapping, binary, planning_resolver, resolve_source, text
from erp_pending_review import _describe, _tokens
from erp_record_details import reference_key
from history import audit_timestamp, utc_now

ACTOR = "erp-flow-retry"
MAX_BATCHES = 100
MAX_CHECKS = 3000


def policy(db):
    return one(db, "select * from erp_flow_retry_policy where singleton=1")


def configure(db, enabled):
    """An existing boundary never moves on restart. Paused receipts stay on hold."""
    with db:
        db.execute("begin immediate")
        current = policy(db)
        if current and bool(current["enabled"]) == enabled:
            return current
        if enabled:
            floor = one(db, "select coalesce(max(id),0) n from erp_legacy_message")["n"]
            db.execute("""insert into erp_flow_retry_policy(singleton,enabled,after_id,enabled_at)
                values(1,1,?,?) on conflict(singleton) do update set enabled=1,
                after_id=excluded.after_id,enabled_at=excluded.enabled_at,last_archive=0,last_row=0""",
                (floor, utc_now()))
        elif current:
            db.execute("update erp_flow_retry_policy set enabled=0 where singleton=1")
        else:
            return None
        new = policy(db)
        audit(db, ACTOR, "ERP 自动认证补偿设置", new)
        return new


def _eligible(db, msg, cfg):
    if not cfg or not cfg["enabled"] or msg["kind"] != "syncflow" or msg["id"] <= cfg["after_id"]:
        return False
    # A revision of an old message cannot turn that backlog into a new request.
    versions = one(db, """select min(id) oldest,max(id) latest from erp_legacy_message
                          where kind='syncflow' and message_id=?""",msg["message_id"])
    return versions["oldest"] > cfg["after_id"] and versions["latest"] == msg["id"]


def later_task(db, native, received_at):
    """Check non-ERP closures too, including approvals without an ERP request ID."""
    received = audit_timestamp(received_at)
    if not received:
        return dict(status="PENDING",reason="无法核实原始申请时间，请人工核对。",task_id=None)
    for t in rows(db, """select t.id,coalesce(nullif(t.mpn,''),c.mpn) mpn,
              coalesce(nullif(t.brand,''),c.brand) brand,c.approved_at,f.closed_at
        from task t left join task_certification c on c.task_id=t.id
          and c.item=t.item and c.supplier=t.supplier
        left join task_final_material_checks f on f.task_id=t.id
        where t.item=? and t.supplier=? and t.kind<>'环保调查' and t.state='CLOSED'
        order by t.id desc""", native["item"], native["supplier"]):
        if any(t[k] and t[k]!=native[k] for k in ("mpn","brand")):
            continue
        times = [audit_timestamp(t[k]) for k in ("approved_at","closed_at") if t[k]]
        if not times or None in times:
            return dict(status="PENDING",reason="有已结案记录缺少准确时间，请人工核对。",task_id=t["id"])
        if max(times).replace(microsecond=0) < received.replace(microsecond=0):
            continue
        if not t["mpn"] or not t["brand"]:
            return dict(status="PENDING",reason="后续结案记录未明确供货来源，请人工核对。",task_id=t["id"])
        return dict(status="SKIPPED",reason="申请到达后该供货来源已完成认证，未重复下发。",task_id=t["id"])
    return None


def _assess(db, row, stamp, resolve=None):
    """Return UI state, operator guidance and exact source. Never project here."""
    if not isinstance(row,dict):
        return "manual","申请格式不完整。",None
    rec={k:str(v) if k in ("ID","PART_ID","MPN_ID","MPN_MODEL_ID") and type(v) is int and v>=0 else v
         for k,v in row.items()}
    try:
        if not binary(rec, "TYPE"):
            return "manual","ERP 人工申请不自动补发。",None
        if not text(rec, "ID"):
            return "manual","申请缺少作业 ID。",None
        if any(_qa(x) for x in (*_tokens("syncflow",rec),rec.get("MPN_MODEL"))):
            return "manual","演练数据不自动补发。",None
        native,rel,cat = resolve(rec,flow=True) if resolve else resolve_source(db,rec,flow=True)
    except (MissingMapping,Problem) as exc:
        return ("waiting" if _describe(exc) in ("item","supplier","supply") else "manual"),str(exc)[:220],None
    if not rel:
        return "waiting","尚未匹配到该料号、分销商、制造商及型号的供货关系。",None
    if not rel["active"] or cat.get("active") is False or rel["exempt"]:
        return "manual","厂家型号或来源停用，或已设置免认证。",None
    identity = tuple(native[k] for k in ("item","supplier","mpn","brand"))
    if any(_qa(x) for x in identity) or not one(db, f"""select 1 from relation r
        join supplier_master s on s.code=r.supplier
        where r.item=? and r.supplier=? and r.mpn=? and r.brand=?
          and {business_supplier_filter('s',db)} and {production_source_sql('r')}""", *identity):
        return "manual","供应商或供货来源不在正式业务范围内。",None
    later = later_task(db,native,stamp)
    if later and later["status"]=="PENDING":
        return "manual",later["reason"],None
    if later:
        return "ready",later["reason"],identity
    return "ready","当前来源唯一，执行时将再次核对在办流程和有效认证。",identity


def _old_task(db, record, resolve):
    """Pre-upgrade receipts have no task ID. Only link an exact recorded request."""
    if not isinstance(record,dict):
        return None
    rec={k:str(v) if type(v) is int and k in ("ID","PART_ID","MPN_ID","MPN_MODEL_ID") else v
         for k,v in record.items()}
    try:
        native,rel,cat=resolve(rec,flow=True)
        if not rel:
            return None
        incoming=text(rec,"MPN_MODEL_ID")
        model=(cat.get("model_id") or incoming) if incoming else text(rec,"MPN_MODEL")
        key=[text(rec,"ID"),native["item"],native["supplier"],text(rec,"MPN"),model]
        previous=one(db,"select result from erp_v2_cert_request where request_id=?",
                     "legacy-flow-"+reference_key(key))
        if previous:
            result=json.loads(previous["result"])
            if all(result.get(k)==native[k] for k in ("item","supplier","mpn","brand")):
                return result.get("task_id")
    except (MissingMapping,Problem,ValueError):
        return None


def _delivery(db, outcomes):
    ids=sorted({r["task_id"] for r in outcomes if type(r.get("task_id")) is int})
    hints={}
    held=set()
    for start in range(0,len(ids),400):
        part=ids[start:start+400]
        marks=",".join("?" for _ in part)
        statuses=defaultdict(set)
        for n in rows(db,f"select ref,status from notice where kind='任务下发' and ref in ({marks})",
                      *map(str,part)):
            statuses[n["ref"]].add(n["status"])
        for t in rows(db,f"""select t.id,t.account_hold, count(a.name) accounts,max(a.enabled) enabled from task t
                left join account a on a.supplier=t.supplier and a.role='supplier'
                where t.id in ({marks}) group by t.id,t.account_hold""",*part):
            if t["account_hold"]:
                held.add(t["id"])
                hints[t["id"]]="待开通或激活账号 · 暂未计时"
                continue
            account=("账号已启用" if t["enabled"] else "账号已停用" if t["accounts"] else "未开通供应商账号")
            mail="、".join(sorted(statuses[str(t["id"])])) or "暂无下发邮件记录"
            hints[t["id"]]=account+" · "+mail
    for r in outcomes:
        if r.get("task_id") in hints:
            r["delivery_hint"]=hints[r["task_id"]]
            if r["task_id"] in held:
                r["account_hold"]=True


def annotate(db, msg, entry):
    """Only the staff console gets these annotations. ERP's public receipt is unchanged."""
    eligible = _eligible(db,msg,policy(db))
    entry["auto_retry_eligible"] = eligible
    original = one(db,"select raw_payload from erp_legacy_message where id=?",msg["id"])
    try:
        records,_ = _checked({**msg,**original})
    except (Problem,ValueError,KeyError,TypeError,AttributeError):
        entry["auto_retry_eligible"]=False
        return
    resolve = planning_resolver(db)
    for r,record in zip(entry["rows"],records):
        if r["status"]=="PENDING":
            state,reason,_ = _assess(db,record,msg["received_at"],resolve)
            if not eligible:
                if state=="ready":
                    reason="目前资料已齐，请先核对已有流程及最新报文，本批不会自动补发。"
                state="manual"
            r.update(auto_retry=state,auto_retry_reason=reason)
        elif r["status"] in ("APPLIED","SKIPPED","REUSED") and "task_id" not in r:
            task=_old_task(db,record,resolve)
            if task:
                r["task_id"]=task
    _delivery(db,entry["rows"])


def _plan(db, cfg, counts, limit):
    start,offset = cfg["last_archive"], cfg["last_row"]
    pending = ("json_extract(result,'$.pending')" if isinstance(db, sqlite3.Connection)
               else "(result::jsonb->>'pending')::int")
    messages = rows(db,f"""select id from erp_legacy_message
        where id>? and id>=? and kind='syncflow' and {pending}>0
        order by id limit ?""",cfg["after_id"],start,MAX_BATCHES+1)
    resolve=planning_resolver(db)
    work=[]
    for msg in messages[:MAX_BATCHES]:
        m=one(db,"select * from erp_legacy_message where id=?",msg["id"])
        if not _eligible(db,m,cfg):
            counts["superseded"]+=1
            continue
        try:
            records,result=_checked(m)
        except (Problem,ValueError,TypeError,KeyError,AttributeError):
            counts["errors"]+=1
            continue
        for i,r in enumerate(result["rows"],1):
            if r["status"]!="PENDING" or (m["id"]==start and i<=offset):
                continue
            state,_,identity=_assess(db,records[i-1],m["received_at"],resolve)
            counts["checked"]+=1
            counts[state]+=1
            if state=="ready":
                work.append((m["id"],m["digest"],i,identity))
            if len(work)>=limit or counts["checked"]>=MAX_CHECKS:
                return work,(m["id"],i)
    return work,((messages[-1]["id"],0) if len(messages)>MAX_BATCHES else (0,0))


def _apply_one(db, archive, digest, index, planned):
    # One short app write transaction covers task, notification, request key,
    # receipt and audit. Two invocations racing each other cannot dispatch twice.
    with db:
        db.execute("begin immediate")
        msg=one(db,"select * from erp_legacy_message where id=?",archive)
        if not msg or msg["digest"]!=digest or not _eligible(db,msg,policy(db)):
            return "changed"
        records,result=_checked(msg)
        r=result["rows"][index-1]
        if r["status"]!="PENDING":
            return "changed"
        record=records[index-1]
        state,_,current=_assess(db,record,msg["received_at"])
        if state!="ready" or planned!=current:
            return "changed"
        actor={"name":ACTOR,"role":"integration","erp_legacy_archive_id":archive,
               "erp_replay_received_at":msg["received_at"]}
        outcome=project_row(db,"syncflow",record,actor)
        require(outcome.get("status") in ("APPLIED","REUSED","SKIPPED"),
                "实际处理结果与复核不一致，已保留待处理行。")
        task_id=outcome.get("task_id")
        applied=outcome["status"]=="APPLIED"
        if applied:
            require(task_id and one(db,"""select 1 from task where id=? and item=?
                and supplier=? and mpn=? and brand=?""",task_id,*planned),"补发任务与复核来源不符")
        action="applied" if applied else "skipped"
        approval=outcome.get("reason","")[:240]
        r.update(status="APPLIED" if applied else "SKIPPED",auto_retry=action,
                 auto_retry_reason=approval,reason=approval,task_id=task_id)
        result["pending"]-=1
        result["applied"]+=1
        db.execute("update erp_legacy_message set result=? where id=?",(js(result),archive))
        audit(db, ACTOR, "ERP 认证申请自动复核", {
            "kind":"syncflow","archive_id":archive,"row":index,"task_id":task_id,
            "status":r["status"],"pending_after":result["pending"]})
    return action


def run(db, *, apply=False, limit=50):
    require(type(apply) is bool and type(limit) is int and 1<=limit<=200,"请指定 1 至 200 行复核上限")
    counts=Counter({k:0 for k in ("checked","waiting","ready","manual","applied","skipped","changed","errors")})
    with db:
        db.execute("begin")
        cfg=policy(db)
        if not cfg or not cfg["enabled"]:
            return dict(counts,enabled=False,apply=apply)
        work,cursor=_plan(db,cfg,counts,limit)
    if apply:
        for args in work:
            try:
                counts[_apply_one(db,*args)]+=1
            except Exception:
                # Never emit ERP payloads or database exception text to journal.
                counts["errors"]+=1
        # Resume after a bounded page, including when one source is persistently
        # blocked. Compare-and-swap prevents a concurrent invocation rewinding it.
        if cursor!=(cfg["last_archive"],cfg["last_row"]):
            with db:
                db.execute("begin immediate")
                db.execute("""update erp_flow_retry_policy set last_archive=?,last_row=?
                    where singleton=1 and enabled=1 and enabled_at=? and last_archive=? and last_row=?""",
                    (*cursor,cfg["enabled_at"],cfg["last_archive"],cfg["last_row"]))
    return dict(counts,enabled=True,apply=apply,more=bool(cursor[0]))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",default=os.environ.get("ENV_DATABASE_URL"))
    flags=p.add_mutually_exclusive_group()
    flags.add_argument("--enable",action="store_true",help="从当前归档末尾开始自动复核，排除已收历史批次")
    flags.add_argument("--pause",action="store_true",help="停止复核，重新启用时从新的归档末尾开始")
    flags.add_argument("--apply",action="store_true",help="执行已启用范围内的自动申请，默认只预览")
    p.add_argument("--limit",type=int,default=50)
    args=p.parse_args()
    if not args.db or not (postgres(args.db) or Path(args.db).is_file()):
        p.error("请指定已有数据库")
    try:
        with closing(connect(args.db)) as db:
            if args.enable or args.pause:
                report=configure(db,args.enable) or {"enabled":False}
            else:
                report=run(db,apply=args.apply,limit=args.limit)
                if args.apply and report["enabled"]:
                    from erp_account_dispatch import release
                    report["released"]=release(db)
    except Exception as exc:
        p.exit(1,type(exc).__name__+"\n")
    print(json.dumps(report,sort_keys=True))
    if report.get("errors"):
        raise SystemExit(1)


if __name__=="__main__":
    main()
