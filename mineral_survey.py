"""Supplier-level conflict mineral investigations. All business rows belong to this module."""
from calendar import monthrange
from datetime import date, datetime, timezone
from hashlib import sha256
import io
import json
import re
import sqlite3
from tempfile import SpooledTemporaryFile
from uuid import uuid4
from zipfile import ZipFile, ZIP_STORED
from zoneinfo import ZoneInfo

from flask import abort, g, jsonify, request, send_file

from core import Problem, audit, business_mail_contacts_for, hide_internal_actors, js, one, require, rows
from erp_catalog import business_supplier_filter, literal_search
from mineral_excel import parse_report, parse_reference, parse_supplier_codes, export_rows, validate_template, validate_guide
from mineral_recipients import add_addresses, add_candidates, search_factories, validate_target
from mineral_iqc import iqc_status
import mineral_followup as followup
from mineral_resources import (iqc_recipients, preview, read_mineral_upload, register_mineral_resources,
                               active_resources, current_list_id, resource_visible_to_supplier)

KINDS = ("CMRT", "EMRT")
RESOURCE_KINDS = (*KINDS, "GUIDE", "RMAP")
DEFAULT_MAP = {"Conformant": "compliant", "Active": "pending", "Non-Conformant": "noncompliant"}
STATES = ("OPEN", "REMEDIATION", "SUBMITTED", "COMPLETE")
VERDICT_TEXT = {"compliant":"合规","noncompliant":"不合规","pending":"待核对","unlisted":"未收录","not_applicable":"不检查"}
STATE_TEXT = {"OPEN":"待填报","REMEDIATION":"整改中","SUBMITTED":"待审核","COMPLETE":"已完成"}
RETURN_SNAPSHOT = "退回资料指纹"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def _month(day):
    year, m = divmod(day.year * 12 + day.month, 12)
    return date(year, m + 1, min(day.day, monthrange(year, m + 1)[1]))


def _text(value, label, limit=1000, *, optional=False):
    require(isinstance(value, str) and (optional or value.strip()) and len(value.strip()) <= limit, "请检查" + label)
    return value.strip()


def _policy(db):
    rec = one(db, "select mapping,exception_enabled from mineral_policy where id=1")
    return (json.loads(rec["mapping"]), bool(rec["exception_enabled"])) if rec else (DEFAULT_MAP.copy(), False)


def _ref(db):
    row = one(db, """select evaluated,version from mineral_file where task is null and active=1 and kind='RMAP'
                     order by created desc,id limit 1""")
    if row is None:
        return {}, ""
    return {r["cid"]: r["status"] for r in json.loads(row["evaluated"])}, row["version"]


def _eval(data, kind, ref, version, mapping):
    normalized = {key.strip().casefold(): val for key, val in mapping.items()}
    result = []
    for source in data:
        record = dict(source)
        reported = record.get("reported_status", record.get("status", ""))
        if kind=="EMRT":
            record.update(reported_status=reported,status="",verdict="not_applicable",list_version="")
            result.append(record)
            continue
        status = ref.get(record["cid"], "")
        if not version:
            verdict = "pending"
        elif record["cid"] not in ref:
            verdict = "unlisted"
        else:
            verdict = normalized.get(status.strip().casefold(), "pending")
        record.update(reported_status=reported, status=status, verdict=verdict, list_version=version)
        result.append(record)
    return result


def _report_decoder(db):
    """Read historical EMRT as declarations only, without changing the stored originals."""
    def decode(kind,raw):
        entries=json.loads(raw)
        return _eval(entries,kind,{},"",{}) if kind=="EMRT" else entries
    return decode


def _snapshot_submission(db, task, event_id):
    # The approval path has just published its complete file set. Preserve the
    # exact verdicts and dates here, before later RMAP refreshes or corrections.
    # Never reconstruct an earlier round from mutable present-day fields.
    inserted=db.execute("""insert into mineral_submission_snapshot
          (event_id,file_id,task,sha,factory,kind,version,filename,submitted_plan,submitted_due,
           plan_scope,list_version,evaluated,dispute_state,auto_passed)
        select ?,id,task,sha,factory,kind,version,filename,submitted_plan,submitted_due,
               plan_scope,list_version,evaluated,?,?
        from mineral_file where task=? and submitted=1 and kind in ('CMRT','EMRT')""",
        (event_id,task["dispute_state"],int(task["auto"]),task["id"]))
    require(inserted.rowcount>0,"未找到可归档的送审资料，请刷新后重试")


def _event(db, task, action, note="", mail=None, *, update_progress=True, submission=False):
    ident, stamp = uuid4().hex, _now()
    db.execute("insert into mineral_event(id,task,at,actor,action,note) values(?,?,?,?,?,?)",
               (ident, task["id"], stamp, g.user["name"], action, note))
    if submission:
        _snapshot_submission(db,task,ident)
    if update_progress:
        db.execute("update mineral_task set updated=? where id=?", (stamp, task["id"]))
    if mail:
        from mineral_mail import notify_task
        notify_task(db,mail,task["id"],ident,task["supplier"])
    return stamp


def _insert_file(db, *, task, factory, kind, version, filename, data, parsed=None, list_version="", replaces="", declared_empty=False):
    ident, digest = uuid4().hex, sha256(data).hexdigest()
    db.execute("insert into mineral_blob(sha,data) values(?,?) on conflict(sha) do nothing", (digest, data))
    db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,evaluated,list_version,replaces,declared_empty)
                  values(?,?,?,?,?,?,?,?,1,?,?,?,?)""",
               (ident, task, factory, kind, version, filename, digest, _now(), js(parsed) if parsed is not None else "", list_version,replaces,int(declared_empty)))
    return ident


def _evidence(db, task, kind, upload):
    if not upload:
        return ""
    return _insert_file(db, task=task, factory="", kind=kind, version="", filename=upload[0], data=upload[1])


def _plan_scope(entries):
    # Preserve duplicate-free scope including any records without an identifier.
    targets = sorted({tuple(row.get(k) or "" for k in ("cid","metal","name","country"))
                      for row in entries if row["verdict"]=="unlisted"})
    return sha256(js(targets).encode("utf8")).hexdigest() if targets else ""


def _valid_plan(text):
    return (isinstance(text,str) and 10 <= len(text.strip()) <= 4000 and "\x00" not in text
            and sum(c.isalnum() for c in text)>=8 and len({c.casefold() for c in text if c.isalpha()})>=4)


def _current_plan(entries, text, saved_scope, due):
    scope = _plan_scope(entries)
    if not scope:
        return "", False
    if scope != saved_scope or not _valid_plan(text) or not due:
        return "", True
    return text, due<_today().isoformat()


def _needs_plan(factories):
    return any(r["needs_plan"] for f in factories for r in f["reports"])


def _supplier_progress(task, factories):
    """Count unresolved smelters across the supplier's own active reports, not report rows."""
    unresolved = set()
    counts = {kind:0 for kind in KINDS}
    for factory in factories:
        for r in factory["reports"]:
            counts[r["kind"]] += 1
            if r["needs_plan"] or task.get("resume_required"):
                unresolved.update(r["unresolved"])
    task["unlisted_count"] = len(unresolved)
    task["report_counts"] = counts


# plan_scope is set only for unlisted CMRT entries and invalidated on a list
# change. Use the official deadline for a closed task, not an edited draft.
_SUBMITTED_DUE = """(select min(nullif(mp.submitted_due,'')) from mineral_file mp
    where mp.task=t.id and mp.kind='CMRT' and mp.submitted=1
    and mp.submitted_plan<>'' and mp.plan_scope<>'')"""
_DRAFT_DUE = """(select min(nullif(mp.plan_due,'')) from mineral_file mp
    where mp.task=t.id and mp.kind='CMRT' and mp.active=1
    and mp.removal_plan<>'' and mp.plan_scope<>'')"""
_FOLLOWUP = f"(t.state='COMPLETE' and {_SUBMITTED_DUE} is not null)"
_SUPPLIER_PENDING = f"""(t.state='OPEN' or (t.state='REMEDIATION' and not {followup.WAITING})
    or {_FOLLOWUP}) and t.dispute_state<>'PENDING'"""


def pending_mineral_count(db, supplier):
    return one(db, f"select count(*) n from mineral_task t where t.supplier=? and {_SUPPLIER_PENDING}",
               supplier)["n"]


def _display_plan_progress(task, today):
    # Do not mutate an approval or create a new round on a read. The supplier
    # explicitly resumes the specific report before the next editable draft.
    due = task.get("plan_due")
    if due and due < today:
        task["plan_overdue"] = True
    if due and task["state"] == "COMPLETE":
        task.update(state="REMEDIATION", resume_required=True, plan_tracking=True, needs_plan=due<today)


def _task_factories(db, tasks, *, details=False, submitted=False):
    """Suppliers work on active files. Reviewers see only the most recent explicit submission."""
    groups = {task["id"]:{} for task in tasks}
    if not groups:
        return groups
    marks = ",".join("?" for _ in groups)
    visible="submitted=1" if submitted else "active=1"
    decode=_report_decoder(db)
    for factory in rows(db,f"""select f.task,f.name,f.reason,f.note,f.proof_id,t.state
                        from mineral_factory f join mineral_task t on t.id=f.task
                        where f.task in ({marks}) order by f.name""",*groups):
        factories=groups[factory.pop("task")]
        if factory.pop("state") not in ("SUBMITTED","COMPLETE") and submitted:
            factory.update(reason="",note="",proof_id="")
        factory["reports"]=[]
        factories[factory["name"]]=factory
    if submitted and not details:
        # The employee ledger only shows factory names, not supplier submission eligibility.
        return {key:list(factories.values()) for key,factories in groups.items()}
    editable={task["id"] for task in tasks if task["state"] in ("OPEN","REMEDIATION")}
    # A retired list still belongs to the historical submission. Project the
    # pause onto open drafts and pending reviews without rewriting that evidence.
    paused=set()
    if not one(db,"select 1 from mineral_file where task is null and kind='RMAP' and active=1"):
        paused={task["id"] for task in tasks if task["state"]!="COMPLETE"}
    if not details:
        if isinstance(db,sqlite3.Connection):
            entries="json_each(evaluated) entry"
            verdict="json_extract(entry.value,'$.verdict')"
        else:
            entries="jsonb_array_elements(evaluated::jsonb) entry"
            verdict="entry->>'verdict'"
        # Only unlisted entries and saved plans need full identity checks for the ledger.
        for report in db.execute(f"""select id,task,factory,kind,filename,removal_plan,plan_scope,plan_due,
            declared_empty=1 and evaluated='[]' as not_applicable,
            case when kind='CMRT' and (plan_scope<>'' or exists(select 1 from {entries} where {verdict}='unlisted'))
                then evaluated else '' end assessed,
            kind='CMRT' and exists(select 1 from {entries} where {verdict}='unlisted') unlisted,
            kind='CMRT' and (not exists(select 1 from {entries}) or exists(select 1 from {entries}
                where coalesce({verdict},'') not in ('compliant','unlisted','noncompliant'))) pending,
            kind='CMRT' and exists(select 1 from {entries} where {verdict}='noncompliant') bad
            from mineral_file where task in ({marks}) and {visible} and kind in ('CMRT','EMRT')""",tuple(groups)):
            unresolved=set()
            if report["not_applicable"] or report["kind"]=="EMRT":
                needs_plan,flags=False,[]
            elif report["task"] in paused:
                needs_plan,flags=False,[{"verdict":"pending"}]
            elif report["assessed"]:
                assessed=decode(report["kind"],report["assessed"])
                _, needs_plan=_current_plan(assessed,report["removal_plan"],report["plan_scope"],report["plan_due"])
                if needs_plan:
                    for i, entry in enumerate(assessed):
                        if entry.get("verdict")!="unlisted":
                            continue
                        cid=(entry.get("cid") or "").strip().upper()
                        name=(entry.get("name") or "").strip().casefold()
                        country=(entry.get("country") or "").strip().casefold()
                        unresolved.add(("cid",cid) if cid else ("name",name,country) if name else ("row",report["id"],i))
                flags=[{"verdict":v} for v in {r["verdict"] for r in assessed}]
            else:
                needs_plan=bool(report["unlisted"])
                flags=[{"verdict":v} for key,v in (("pending","pending"),("bad","noncompliant")) if report[key]]
            groups[report["task"]][report["factory"]]["reports"].append({
                "kind":report["kind"],"rows":flags,"has_plan":bool(report["unlisted"]),
                "filename":report["filename"],"not_applicable":bool(report["not_applicable"]),
                "plan_due":report["plan_due"],"unresolved":unresolved,
                "needs_plan":needs_plan and report["task"] in editable})
        return {key:list(factories.values()) for key,factories in groups.items()}
    plan_columns=("submitted_plan as removal_plan,submitted_due as plan_due,plan_scope" if submitted
                  else "removal_plan,plan_scope,submitted_plan,plan_due,submitted_due")
    for report in rows(db, f"""select task,id,factory,kind,version,filename,created,submitted,replaces,evaluated,list_version,declared_empty,{plan_columns},
                       (select length(b.data) from mineral_blob b where b.sha=mineral_file.sha) byte_size
                       from mineral_file where task in ({marks}) and {visible}
                       and kind in ('CMRT','EMRT') order by created,id""", *groups):
        draft=not report.pop("submitted")
        undo=bool(report.pop("replaces"))
        if not submitted:
            can_remove=draft and report["task"] in editable
            report.update(draft=draft,can_remove=can_remove,can_restore=can_remove and undo,
                          can_detach=not draft and report["task"] in editable)
        report["rows"]=decode(report["kind"],report.pop("evaluated"))
        report["not_applicable"]=bool(report.pop("declared_empty")) and not report["rows"]
        report["smelter_count"]=len(report["rows"])
        if report["kind"]=="CMRT" and report["task"] in paused:
            report["rows"]=_eval(report["rows"],"CMRT",{},"",{})
        report["needs_plan"]=False
        scope=report.pop("plan_scope")
        if submitted:
            # Recheck the scope against current policy without replacing the
            # submitted text with a supplier draft or erasing the prior plan.
            _,report["needs_plan"]=_current_plan(report["rows"],report["removal_plan"],scope,report["plan_due"])
        else:
            sent=report.pop("submitted_plan")
            delivered_due=report.pop("submitted_due")
            if report["task"] in editable:
                report["unlisted_scope"]=_plan_scope(report["rows"])
                report["removal_plan"],report["needs_plan"]=_current_plan(report["rows"],report["removal_plan"],scope,report["plan_due"])
            else:
                report["removal_plan"]=sent
                report["plan_due"]=delivered_due
        if report["kind"]=="EMRT" or not report["removal_plan"]:
            report.update(removal_plan="",plan_due="")
        factories=groups[report.pop("task")]
        if report["rows"]:
            report["list_version"]=report["rows"][0].get("list_version",report["list_version"])
        factories[report["factory"]]["reports"].append(report)
    return {key:list(factories.values()) for key,factories in groups.items()}


def _factory_counts(factories):
    missing = sum(1 for f in factories if {r["kind"] for r in f["reports"]} != set(KINDS))
    bad = sum(1 for f in factories for r in f["reports"] for row in r["rows"] if row["verdict"] == "noncompliant")
    pending = any(r.get("smelter_count")==0 and r["kind"]=="CMRT" and not r.get("not_applicable")
                  or any(row["verdict"]=="pending" for row in r["rows"])
                  for f in factories for r in f["reports"])
    return factories, missing, bad, pending


def _aggregate(db,task):
    return _factory_counts(_task_factories(db,[task],details=True)[task["id"]])


def _eligible(factories, dispute, temporary):
    factories, missing, bad, pending = _factory_counts(factories)
    allowed = (bool(factories) and not missing and not pending and not _needs_plan(factories)
               and (not bad or dispute == "ACCEPTED" or (temporary and dispute=="PENDING")))
    return factories, missing, bad, allowed


def _evaluate_task(db,task,*,submitted=False):
    factories=_task_factories(db,[task],details=True,submitted=submitted)[task["id"]]
    return _eligible(factories,task["dispute_state"],_policy(db)[1])


def _response_digests(db, ids):
    """Fingerprint the submitted supplier data, independent of version IDs, download time or staff assessments."""
    marks = ",".join("?" for _ in ids)
    parts = {ident: [] for ident in ids}
    for row in rows(db, f"""select f.task,f.name,f.reason,f.note,coalesce(p.sha,'') proof,
            t.dispute_note,coalesce(d.sha,'') dispute_proof from mineral_factory f
            join mineral_task t on t.id=f.task left join mineral_file p on p.id=f.proof_id
            left join mineral_file d on d.id=t.dispute_proof where f.task in ({marks}) order by f.task,f.name""", *ids):
        parts[row["task"]].append([row[k] for k in ("name","reason","note","proof","dispute_note","dispute_proof")])
    for row in rows(db, f"""select task,factory,kind,sha,removal_plan,plan_due from mineral_file where task in ({marks})
            and active=1 and kind in ('CMRT','EMRT') order by task,factory,kind,sha""", *ids):
        part=[row[k] for k in ("factory","kind","sha")]
        if row["removal_plan"]:
            part.append(row["removal_plan"])
            if row["plan_due"]:
                part.append(row["plan_due"])
        parts[row["task"]].append(part)
    return {ident: sha256(js(data).encode("utf8")).hexdigest() for ident,data in parts.items()}


def _unchanged_returns(db, tasks, blocked):
    ids = [task["id"] for task in tasks if task["state"]=="REMEDIATION"]
    if not ids:
        return set()
    marks = ",".join("?" for _ in ids)
    rounds = rows(db, f"""select task, max(case when action='退回供应商' then at end) returned,
             max(case when action in ('供应商送审','整改资料复验后送审') then at end) submitted,
             max(case when action in ('上传调查报告','提出异议','登记无法获取','更新无法获取资料','保存冶炼厂移除计划') then at end) revised,
             max(case when action in ('上传调查报告','提出异议','更新无法获取资料','保存冶炼厂移除计划') then at end) legacy_revision
             from mineral_event where task in ({marks}) group by task""", *ids)
    pending = {r["task"]:r for r in rounds if r["returned"] and r["returned"]>(r["submitted"] or "")}
    if not pending:
        return set()
    # Baselines share the return event's timestamp. Old tasks may only have evidence in their history.
    marks = ",".join("?" for _ in pending)
    details = {r["task"]:_return_snapshot(r["note"]) for r in rows(db, f"""select task,at,note from mineral_event
        where task in ({marks}) and action=?""", *pending, RETURN_SNAPSHOT) if r["at"]==pending[r["task"]]["returned"]}
    snapshots={ident:s["digest"] for ident,s in details.items()}
    targeted={ident:s["file_id"] for ident,s in details.items() if s.get("file_id")}
    if targeted:
        marks=",".join("?" for _ in targeted)
        changed={r["task"] for r in db.execute(f"""select old.task from mineral_file old
            where old.id in ({marks}) and old.submitted=1 and (
            (old.active=1 and old.removal_plan<>'' and
              (old.removal_plan<>old.submitted_plan or old.plan_due<>old.submitted_due))
            or (old.active=0 and exists(select 1 from mineral_file n
                where n.task=old.task and n.kind=old.kind and n.factory=old.factory
                and n.active=1 and n.id<>old.id and n.sha<>old.sha)))""",tuple(targeted.values()))}
        for ident in targeted.keys()-changed:
            blocked[ident]="请更新指定退回报告或对应的移除计划后再送审"
    current = _response_digests(db, list(snapshots)) if snapshots else {}
    unchanged=set()
    for ident,r in pending.items():
        if ident in snapshots:
            if (r["revised"] or "")<=r["returned"] or snapshots[ident]==current[ident]:
                unchanged.add(ident)
        elif (r["legacy_revision"] or "")<=r["returned"]:
            # Historical "登记无法获取" could be a repeat save of identical data.
            unchanged.add(ident)
    return unchanged


def _return_snapshot(note):
    # Old records carry only the fingerprint of the returned whole submission.
    return json.loads(note) if note.startswith("{") else {"digest":note}


def _return_details(db, task, factories):
    task.update(return_reason="",return_filename="",report_return_reason="",return_report_kind="")
    if task["state"]!="REMEDIATION":
        return
    event=one(db,"""select e.action,e.note,s.note snapshot from mineral_event e
        left join mineral_event s on s.task=e.task and s.at=e.at and s.action=?
        where e.task=? and e.action in ('退回供应商','供应商送审','整改资料复验后送审')
        order by e.at desc,e.id desc limit 1""",RETURN_SNAPSHOT,task["id"])
    if not event or event["action"]!="退回供应商":
        return
    snapshot=_return_snapshot(event["snapshot"] or "")
    if not snapshot.get("file_id"):
        task["return_reason"]=event["note"]
        return
    task.update(return_filename=snapshot["filename"],report_return_reason=snapshot["reason"])
    for f in factories:
        for report in f["reports"]:
            if report["id"]==snapshot["file_id"]:
                report["return_reason"]=snapshot["reason"]
                task["return_report_kind"]=report["kind"]
    if not task["return_report_kind"]:
        rec=one(db,"select kind from mineral_file where id=?",snapshot["file_id"])
        if rec:
            task["return_report_kind"]=rec["kind"]


def _invalidate_dispute(db, task):
    if task["dispute_state"]:
        _event(db,task,"资料或判定已更新，异议需重新核对",task["dispute_note"])
        db.execute("update mineral_task set dispute_state='',dispute_note='',dispute_proof='' where id=?", (task["id"],))
        task.update(dispute_state="", dispute_note="", dispute_proof="")


def _rectify(db, task, reason):
    due = _month(_today()).isoformat()
    followup.pause(db,task["id"])
    db.execute("update mineral_task set state='REMEDIATION',correction_due=? where id=?", (due, task["id"]))
    _event(db, task, "生成整改要求", reason, "矿产调查整改")
    task.update(state="REMEDIATION", correction_due=due)


def latest_submissions(year=None):
    """A return, edited draft or RMAP refresh must not reorder official submissions."""
    return """with submitted_batches as (
         select distinct t.id,t.supplier,t.year,f.factory,
            coalesce((select max(e.at) from mineral_event e where e.task=t.id
                and e.action in ('供应商送审','整改资料复验后送审')),t.created) sent_at
         from mineral_task t join mineral_file f on f.task=t.id
         where f.submitted=1 and f.kind in ('CMRT','EMRT')""" + (" and t.year=?" if year else "") + """
    ), ranked as (
         select *,row_number() over(partition by supplier,factory order by sent_at desc,id desc) position_no
         from submitted_batches
    ), latest as (select * from ranked where position_no=1) """


def _refresh_report(db, file_id, result, version, *, restore=False):
    # A changed set of unlisted smelters requires a fresh plan. Never edit the submitted snapshot here.
    scope=_plan_scope(result)
    db.execute("""update mineral_file set evaluated=?,list_version=?,
               removal_plan=case when plan_scope=? then removal_plan else '' end,
               plan_due=case when plan_scope=? then plan_due else '' end,
               plan_scope=case when plan_scope=? then plan_scope else '' end,
               active=case when ?=1 then 1 else active end where id=?""",
               (js(result),version,scope,scope,scope,int(restore),file_id))


def _recalculate(db, *, new_list=False):
    """Refresh both views, but only formally submitted reports can trigger supplier notices."""
    ref, version = _ref(db)
    if not version:
        return {"reports":0,"suppliers":0,"factories":0}
    mapping, _ = _policy(db)
    changed, added, dispute_changes = set(), set(), set()
    reports_changed, manufacturers, suppliers = 0, set(), set()
    latest={(r["id"],r["factory"]) for r in db.execute(latest_submissions()+"select id,factory from latest")}
    after = ""
    while True:
        files=rows(db,"""select f.id,f.task,f.factory,f.kind,f.evaluated,f.active,f.submitted,t.supplier,t.dispute_state,t.state
                  from mineral_file f join mineral_task t on t.id=f.task where f.id>? and (f.submitted=1 or f.active=1)
                  and f.kind='CMRT' order by f.id limit 64""",after)
        if not files:
            break
        after=files[-1]["id"]
        for file in files:
            current_batch=(file["task"],file["factory"]) in latest
            if not new_list and file["state"]=="COMPLETE" and not current_batch:
                continue  # Changing a mapping must not rewrite superseded closed surveys.
            old=json.loads(file["evaluated"])
            new=_eval(old,file["kind"],ref,version,mapping)
            if old==new:
                continue
            _refresh_report(db,file["id"],new,version)
            if all(a["verdict"]==b["verdict"] for a,b in zip(old,new)):
                continue
            previous={r["cid"] for r in old if r["verdict"] in ("noncompliant","unlisted")}
            current={r["cid"] for r in new if r["verdict"] in ("noncompliant","unlisted")}
            plan_changed=_plan_scope(old)!=_plan_scope(new)
            if file["active"] and file["dispute_state"] and (previous!=current or plan_changed) and (not file["submitted"] or current_batch):
                dispute_changes.add(file["task"])
            if not file["submitted"] or not current_batch:
                continue
            reports_changed+=1
            suppliers.add(file["supplier"])
            manufacturers.add((file["supplier"],file["factory"]))
            changed.add(file["task"])
            if current-previous or (plan_changed and _plan_scope(new)) or any(b["verdict"]=="noncompliant" and a["verdict"]!="noncompliant" for a,b in zip(old,new)):
                added.add(file["task"])

    for ident in sorted(changed | dispute_changes):
        task=one(db,"select * from mineral_task where id=?",ident)
        if ident in dispute_changes or ident in added:
            _invalidate_dispute(db,task)
        if ident not in changed:
            continue
        _event(db,task,"重算冶炼厂判定","清单版本 "+version)
        if new_list and ident in added:
            reason="合规清单 "+version+" 新增不合规冶炼厂，请核对整改明细并更新报告"
            if task["state"]=="REMEDIATION":
                followup.pause(db,ident)
                # Keep the original deadline, returned response fingerprint and employee instructions.
                last=one(db,"""select action,note from mineral_event where task=?
                    and action in ('退回供应商','供应商送审','整改资料复验后送审') order by at desc,id desc limit 1""",ident)
                if last and last["action"]=="退回供应商":
                    reason+="。原退回意见："+last["note"]
                _event(db,task,"生成整改要求",reason,"矿产调查整改")
            else:
                _rectify(db,task,reason)
        elif task["state"]=="COMPLETE" and not _evaluate_task(db,task,submitted=True)[3]:
            db.execute("update mineral_task set state='SUBMITTED' where id=?", (ident,))
    return {"suppliers":len(suppliers),"reports":reports_changed,"factories":len(manufacturers)}


def save_resource(db,actor,kind,version,filename,data,parsed,*,keep_active=False):
    require(not one(db,"select id from mineral_file where task is null and kind=? and version=?",kind,version),
            "同类资料已使用该版本号")
    if not keep_active:
        db.execute("update mineral_file set active=0 where task is null and kind=? and active=1",(kind,))
    ident=_insert_file(db,task=None,factory="",kind=kind,version=version,filename=filename,data=data,parsed=parsed)
    impact=_recalculate(db,new_list=True) if kind=="RMAP" else {"reports":0,"suppliers":0,"factories":0}
    audit(db,actor,"发布矿产调查资料",{"kind":kind,"version":version,"impact":impact})
    return {"id":ident,"impact":impact}


def register_minerals(app, employee, authorize_account):
    prefix = "/api/minerals"

    def manage():
        return employee() and g.user["role"]=="reviewer"

    def staff(write=False):
        if not (manage() if write else employee()):
            abort(403)

    def supplier():
        if g.user["role"] != "supplier" or not g.user["supplier"]:
            abort(403)
        return g.user["supplier"]

    def audience():
        if not employee():
            supplier()

    def lookup(ident, *, edit=False):
        audience()
        task = one(g.db, """select t.*,s.name supplier_name from mineral_task t
                           join supplier_master s on s.code=t.supplier where t.id=?""",ident)
        if not task or (not employee() and task["supplier"]!=supplier()):
            abort(404)
        if edit:
            supplier()
            require(task["state"] in ("OPEN","REMEDIATION"),"当前进度不允许修改，请刷新调查")
            if task["state"]=="REMEDIATION":
                require(not one(g.db,f"select 1 from mineral_task t where t.id=? and {followup.WAITING}",ident),
                        "整改报告已确认清零，等待移除计划到期")
        return task

    def begin_write():
        # File checks run without holding the database writer lock.
        g.db.execute("begin immediate")
        return authorize_account()

    def factory_for(task_id, name):
        row = one(g.db,"select * from mineral_factory where task=? and name=?",task_id,name)
        require(row,"请选择本次调查中的原厂")
        return row

    def selected_suppliers(codes, *, include_manufacturers=True, include_contacts=True):
        info = {}
        # A QA recipient must be selected explicitly, never as part of a live batch.
        explicit_test = len(codes)==1 and codes[0].upper().startswith("QA-")
        eligible = business_supplier_filter("x",g.db,include_test=explicit_test)
        for i in range(0,len(codes),300):
            part = codes[i:i+300]
            marks = ",".join("?" for _ in part)
            entries = rows(g.db,f"""select x.code,x.name,case when exists(
                                   select 1 from account a where a.role='supplier' and a.supplier=x.code and a.enabled=1
                                   ) then '' else '未找到启用的供应商账号，请在供应商管理中核实' end pending
                                   from supplier_master x
                                   where x.code in ({marks}) and {eligible}""",*part)
            available=[r["code"] for r in entries]
            for r in entries:
                info[r["code"]] = {**r,"factories":[],"erp_factories":[],"iqc_factories":[]}
            if include_contacts and available:
                add_addresses(g.db,info,business_mail_contacts_for(g.db,available),available)
            if include_manufacturers:
                add_candidates(g.db,_today(),info,available)
        absent = [c for c in codes if c not in info]
        require(not absent,"以下厂商不在当前可下发的业务供应商名录中："+"、".join(absent[:12]))
        return [info[c] for c in codes]

    register_mineral_resources(app,staff,selected_suppliers,authorize_account,recalculate=_recalculate)
    from mineral_statistics import register_mineral_statistics
    register_mineral_statistics(app,staff)

    @app.get(prefix+"/suppliers")
    def mineral_suppliers():
        staff(True)
        q = request.args.get("q","").strip()[:150]
        if request.args.get("by")=="factory":
            require(q,"请输入要查找的原厂名称")
            matched=search_factories(g.db,_today(),q)
        else:
            if q.upper().startswith("QA-"):
                matched = rows(g.db,f"""select x.code from supplier_master x where upper(x.code)=?
                           and {business_supplier_filter("x",g.db,include_test=True)}""",q.upper())
            else:
                matched = rows(g.db,f"""select x.code from supplier_master x where {business_supplier_filter("x",g.db)}
                               and (lower(x.code) like ? escape '!' or lower(x.name) like ? escape '!') order by x.code limit 50""",
                               literal_search(q),literal_search(q))
        return jsonify(items=selected_suppliers([r["code"] for r in matched]),iqc=iqc_status(g.db))

    @app.post(prefix+"/import-suppliers")
    def mineral_import_suppliers():
        staff(True)
        g.db.commit()
        _, data = read_mineral_upload(request.files.get("file"))
        codes = list(dict.fromkeys(parse_supplier_codes(data)))
        require(0 < len(codes) <= 2000,"每次最多导入 2000 家供应商")
        g.db.execute("begin")
        refusal = authorize_account()
        if refusal is not None: return refusal
        staff(True)
        entries=[dict(code=c,row=n,reason="") for n,c in enumerate(codes,2)]
        return jsonify(**preview(g.db,entries,selected_suppliers,iqc_only=True),iqc=iqc_status(g.db))

    @app.post(prefix+"/tasks")
    def mineral_issue():
        staff(True)
        d = request.get_json()
        if "template_ids" in d:
            grouped={}
            for r in active_resources(g.db):
                if r["kind"] in KINDS:
                    grouped.setdefault(r["kind"],[]).append(r["id"])
            current={k:ids[0] if len(ids)==1 else ids for k,ids in grouped.items()}
            require(d["template_ids"]==current,"调查模板已变化，请更新默认文案并核对版本后再下发。")
        title = _text(d.get("title"),"调查主题",200)
        requirements = _text(d.get("requirements",""),"调查要求",4000,optional=True)
        today = _today()
        year = d.get("year",today.year)
        require(type(year) is int and 2000<=year<=2100,"调查年度无效")
        due = date.fromisoformat(_text(d.get("due") or _month(today).isoformat(),"截止日期",10))
        require(due>=today,"截止日期不能早于今天")
        targets = d.get("suppliers")
        require(isinstance(targets,list) and 0<len(targets)<=2000,"请选择供应商，每次最多 2000 家")
        groups = {}
        imported = {}
        for entry in targets:
            require(isinstance(entry,dict),"厂商信息无效")
            code = _text(entry.get("code"),"厂商编码",120)
            require(code not in groups,"同一批次厂商重复")
            if "iqc_name" in entry:
                imported[code]=entry["iqc_name"]
            makers = entry.get("factories",[])
            require(isinstance(makers,list) and makers,f"请为厂商 {code} 选择或填写本次调查的原厂名称")
            names = {}
            for maker in makers:
                name=_text(maker,"原厂名称",180)
                names.setdefault(name.casefold(),name)
            groups[code]=list(names.values())
        require(sum(map(len,groups.values()))<=2000,"每批最多下发 2000 条原厂调查，请分批下发")
        current_iqc=iqc_recipients(g.db,list(imported),today)
        for code,name in imported.items():
            record=current_iqc.get(code)
            require(record and not record["pending"] and name==record["name"],
                    f"厂商 {code} 的 MES 收件身份未确认或已变更，请重新导入并核实。")
        ids = []
        stamp = _now()
        batch_id=uuid4().hex
        entries={entry["code"].strip():entry for entry in targets}
        for s in selected_suppliers(list(groups),include_manufacturers=False,include_contacts=False):
            require(not s["pending"],s["code"]+" "+s["pending"])
            entry=entries[s["code"]]
            contacts=business_mail_contacts_for(g.db,[s["code"]]).get(s["code"],[]) if "contact" in entry else []
            emails=validate_target(g.db,entry,s,contacts)
            if s["code"] in imported:
                require(s["name"].strip()==imported[s["code"]],"供应商名称已变化，请重新导入。")
            for name in groups[s["code"]]:
                ident = uuid4().hex
                g.db.execute("""insert into mineral_task(id,supplier,title,year,requirements,due,created,creator,updated)
                             values(?,?,?,?,?,?,?,?,?)""",(ident,s["code"],title,year,requirements,due.isoformat(),stamp,g.user["name"],stamp))
                g.db.execute("insert into mineral_factory(task,name) values(?,?)",(ident,name))
                g.db.execute("insert into mineral_issue_member(task,batch_id) values(?,?)",(ident,batch_id))
                if emails:
                    g.db.execute("insert into mineral_notice_target(task,supplier,supplier_name,email) values(?,?,?,?)",
                                 (ident,s["code"],s["name"],emails[0]))
                    for email in emails[1:]:
                        g.db.execute("insert into mineral_notice_extra(task,email) values(?,?)",(ident,email))
                    audit(g.db,g.user["name"],"核实矿产调查收件邮箱",dict(task=ident,supplier=s["code"],recipients=len(emails)))
                _event(g.db,{"id":ident,"supplier":s["code"]},"下发调查",requirements,"矿产调查下发")
                ids.append(ident)
        return jsonify(ids=ids,count=len(ids),batch_id=batch_id)

    def query_filters(*, all_states=False):
        clauses, args = [], []
        if not employee():
            clauses.append("t.supplier=?")
            args.append(supplier())
        key = request.args.get("q","").strip()[:150]
        if key:
            clauses.append("""(lower(t.title) like ? escape '!' or lower(t.supplier) like ? escape '!' or lower(s.name) like ? escape '!'
                            or exists(select 1 from mineral_factory mf where mf.task=t.id and lower(mf.name) like ? escape '!'))""")
            args.extend([literal_search(key)]*4)
        state = None if all_states else request.args.get("state")
        if state=="PENDING" and not employee():
            clauses.append(_SUPPLIER_PENDING)
        elif state=="REMEDIATION":
            clauses.append(f"(t.state='REMEDIATION' or {_FOLLOWUP})")
        elif state=="COMPLETE":
            clauses.append(f"(t.state='COMPLETE' and not {_FOLLOWUP})")
        elif state in ("REVIEW","SUBMITTED") and employee():
            clauses.append("(t.state='SUBMITTED' or t.dispute_state='PENDING')")
        elif state and state!="all":
            require(state in STATES,"调查状态无效")
            clauses.append("t.state=?"); args.append(state)
        deadline = request.args.get("due")
        if deadline:
            clauses.append(f"case when {_FOLLOWUP} then {_SUBMITTED_DUE} else coalesce(nullif(t.correction_due,''),t.due) end<=?")
            args.append(date.fromisoformat(deadline).isoformat())
        ident = request.args.get("task")
        if ident:
            clauses.append("t.id=?"); args.append(ident)
        return (" where "+" and ".join(clauses) if clauses else ""), args

    def list_sql():
        due = _SUBMITTED_DUE if employee() else _DRAFT_DUE
        return f"""select {due} plan_due,
                  t.id,t.title,t.year,t.supplier,s.name supplier_name,t.due,t.correction_due,t.state,t.updated,
                  t.dispute_state,b.batch_id,
                  (select e.note from mineral_event e where e.task=t.id and e.action='整改资料复验后送审'
                   order by e.at desc,e.id desc limit 1) correction_note from mineral_task t join supplier_master s on s.code=t.supplier
                  left join mineral_issue_member b on b.task=t.id"""

    @app.get(prefix+"/tasks")
    def mineral_tasks():
        audience()
        where,args = query_filters()
        raw_page=request.args.get("page","1")
        require(raw_page.isascii() and raw_page.isdecimal() and len(raw_page)<=9,"请填写有效的页码")
        page = max(1,min(1_000_000,int(raw_page)))
        today=_today().isoformat()
        data=rows(g.db,list_sql()+where+f""" order by case when {_FOLLOWUP} or (t.state in ('OPEN','REMEDIATION')
                  and coalesce(nullif(t.correction_due,''),t.due) < ?) then 0 else 1 end,t.updated desc,t.id limit 50 offset ?""",
                  *args,today,(page-1)*50)
        total=one(g.db,"select count(*) n from mineral_task t join supplier_master s on s.code=t.supplier"+where,*args)["n"]
        reviewing=employee()
        groups=_task_factories(g.db,data,submitted=reviewing)
        temporary=False if reviewing else _policy(g.db)[1]
        followup.annotate(g.db,data)
        if reviewing:
            from mineral_mail import annotate_issuance
            annotate_issuance(g.db,data)
        blocked={} if reviewing else followup.cannot_submit(g.db,data)
        unchanged=set() if reviewing else _unchanged_returns(g.db,data,blocked)
        for task in data:
            factories=groups[task["id"]]
            dispute=task.pop("dispute_state")
            task["factories"]=[f["name"] for f in factories]
            task["needs_plan"]=_needs_plan(factories)
            eligible=(not reviewing and task["id"] not in blocked and task["state"] in ("OPEN","REMEDIATION")
                      and _eligible(factories,dispute,temporary)[3])
            task["needs_correction_note"]=task["id"] in unchanged and task["id"] not in blocked
            task["can_submit_with_note"]=eligible and task["needs_correction_note"]
            task["can_submit"]=eligible and not task["needs_correction_note"]
            _display_plan_progress(task,today)
            if not reviewing:
                _supplier_progress(task,factories)
        counts={}
        if not reviewing:
            scope,params=query_filters(all_states=True)
            counts={"all":0,"PENDING":0}
            for group in rows(g.db,f"""select case when {_FOLLOWUP} then 'REMEDIATION' else t.state end progress,
                    sum(case when {_SUPPLIER_PENDING} then 1 else 0 end) pending,count(*) n
                    from mineral_task t join supplier_master s on s.code=t.supplier {scope} group by 1""",
                    *params):
                counts[group["progress"]]=group["n"]
                counts["all"]+=group["n"]
                counts["PENDING"]+=group["pending"]
        return jsonify(items=data,total=total,page=page,can_manage=manage(),server_today=today,state_counts=counts)

    @app.get(prefix+"/tasks/<ident>")
    def mineral_detail(ident):
        task=lookup(ident)
        reviewing=employee()
        factories,missing,bad,allowed=_evaluate_task(g.db,task,submitted=reviewing)
        # Even the old upload and download events contain file names. Never expose draft activity to staff.
        public_events=""" and action not in ('上传调查报告','删除报告草稿','撤销报告替换','下载调查附件',
                         '登记无法获取','更新无法获取资料','保存冶炼厂移除计划')""" if reviewing else ""
        history=rows(g.db,"select at,actor,action,note from mineral_event where task=? and action<>?"+
                     public_events+" order by at desc,id",ident,RETURN_SNAPSHOT)
        blocked={} if reviewing else followup.cannot_submit(g.db,[task])
        needs_note=not reviewing and bool(_unchanged_returns(g.db,[task],blocked)) and not blocked
        pending_review=_factory_counts(factories)[3]
        task["plan_due"]=min((r["plan_due"] for f in factories for r in f["reports"]
                              if r["plan_due"] and _plan_scope(r["rows"])),default="")
        followup.annotate(g.db,[task])
        _return_details(g.db,task,factories)
        if not reviewing:
            task.pop("creator",None)
            hide_internal_actors(history,g.user)
        from mineral_mail import annotate_issuance, notification_history
        if reviewing:
            annotate_issuance(g.db,[task])
        notices=notification_history(g.db,ident) if reviewing else []
        if not reviewing:
            # Do not send the parsed reports to a browser belonging to a supplier.
            # Only the identifiers needed to resolve missing CMRT entries are visible.
            for factory in factories:
                for report in factory["reports"]:
                    entries=report.pop("rows")
                    report.pop("list_version",None)
                    if report["kind"]=="CMRT" and report["removal_plan"] and _plan_scope(entries):
                        task["can_resume_plan"]=task["state"] in ("COMPLETE","SUBMITTED")
                        report["can_resume_plan"]=task["can_resume_plan"]
                    if report["kind"]=="CMRT" and task["state"] in ("OPEN","REMEDIATION"):
                        report["unlisted_cids"]=[e.get("cid") or "" for e in entries if e["verdict"]=="unlisted"]
        dispute = {"state":task["dispute_state"],"note":task["dispute_note"],"proof_id":task["dispute_proof"]} if task["dispute_state"] else None
        editable=not reviewing and task["state"] in ("OPEN","REMEDIATION") and not blocked
        task["needs_plan"]=_needs_plan(factories)
        _display_plan_progress(task,_today().isoformat())
        return jsonify(**task,factories=factories,remaining=missing,pending_review=pending_review,bad_count=bad if reviewing else int(bool(bad)),can_submit=allowed and editable and not needs_note,
                       needs_correction_note=needs_note,can_submit_with_note=allowed and editable and needs_note,
                       submit_block_reason=blocked.get(task["id"],""),
                       server_today=_today().isoformat(),can_manage=manage(), history=history,notices=notices,dispute=dispute,exception_enabled=_policy(g.db)[1])

    @app.post(prefix+"/tasks/<ident>/resume-plan")
    def mineral_resume_plan(ident):
        supplier()
        task=lookup(ident)
        payload=request.get_json()
        require(isinstance(payload,dict),"请选择待更新的报告")
        report_id=_text(payload.get("file_id",""),"报告编号",80,optional=True)
        followup.annotate(g.db,[task])
        require((task["state"] in ("COMPLETE","SUBMITTED") or task.get("plan_tracking")) and one(g.db,
                """select id from mineral_file where task=? and kind='CMRT' and active=1
                and submitted=1 and submitted_plan<>'' and plan_scope<>'' and (?='' or id=?)""",ident,report_id,report_id),
                "当前调查没有待完成的移除计划")
        if task["state"]=="COMPLETE":
            followup.backfill(g.db,ident)
            return jsonify(ok=True)
        if task.get("plan_tracking"):
            return jsonify(ok=True)
        # Start a new draft. Employee exports continue using the last official submission.
        g.db.execute("update mineral_task set state='REMEDIATION',correction_due=? where id=?",
                     (_month(_today()).isoformat(),ident))
        _event(g.db,task,"按移除计划更新报告")
        return jsonify(ok=True)

    @app.post(prefix+"/tasks/<ident>/upload")
    def mineral_upload(ident):
        lookup(ident,edit=True)
        g.db.commit()
        name=_text(request.form.get("factory"),"原厂名称",180)
        kind=request.form.get("kind")
        require(kind in KINDS,"请选择 CMRT 或 EMRT")
        filename,data=read_mineral_upload(request.files.get("file"),report=True)
        readings=parse_report(data,kind)
        refusal=begin_write()
        if refusal is not None: return refusal
        task=lookup(ident,edit=True)
        factory_for(ident,name)
        ref,version=_ref(g.db)
        result=_eval(readings,kind,ref,version,_policy(g.db)[0])
        outcome=dict(not_applicable=not result,smelter_count=len(result),
                     unlisted_cids=[e.get("cid") or "" for e in result if e["verdict"]=="unlisted"])
        current=rows(g.db,"""select id,filename,sha,submitted,replaces,removal_plan,plan_scope,plan_due from mineral_file where task=? and factory=? and kind=? and active=1
                         order by created,id""",ident,name,kind)
        replacing=request.form.get("replace_id")
        if replacing:
            require(any(r["id"]==replacing for r in current),"报告版本已更新，请刷新")
        else:
            same=next((r for r in current if r["filename"]==filename),None)
            if same:
                require(request.form.get("mode")!="append" or same["sha"]==sha256(data).hexdigest(),
                        "已有同名报告。请先修改新文件名，或删除旧报告后再上传。")
                replacing=same["id"]
            elif request.form.get("mode")!="append":
                require(len(current)<=1,"请选择要替换的报告，或追加报告")
                replacing=current[0]["id"] if current else None
        duplicate=next((r for r in current if r["sha"]==sha256(data).hexdigest()),None)
        if duplicate and (not replacing or duplicate["id"]==replacing):
            plan,needed=_current_plan(result,duplicate["removal_plan"],duplicate["plan_scope"],duplicate["plan_due"])
            return jsonify(id=duplicate["id"],duplicate=True,needs_plan=needed,**outcome)
        require(duplicate is None,"文件已在该原厂当前版本中")
        restore=""
        if replacing:
            previous=next(r for r in current if r["id"]==replacing)
            restore=replacing
            if not previous["submitted"] and previous["replaces"] and one(g.db,
                    """select id from mineral_file where id=? and task=? and factory=? and kind=? and submitted=1""",
                    previous["replaces"],ident,name,kind):
                # Multiple edits in one correction round must not lose the last submitted original.
                restore=previous["replaces"]
            g.db.execute("update mineral_file set active=0 where id=?", (replacing,))
        _invalidate_dispute(g.db,task)
        revision=one(g.db,"""select coalesce(max(cast(nullif(version,'') as integer)),0) n
                     from mineral_file where task=? and factory=? and kind=?""",ident,name,kind)["n"]+1
        file_id=_insert_file(g.db, task=ident,factory=name,kind=kind,version=str(revision),filename=filename,data=data,
                             parsed=result,list_version=version if result else "",replaces=restore,declared_empty=not result)
        _event(g.db,task,"上传调查报告",name+" · "+kind+" · "+filename,update_progress=False)
        return jsonify(id=file_id,draft=True,can_remove=True,can_restore=bool(restore),
                       removal_plan="",needs_plan=bool(_plan_scope(result)),**outcome)

    @app.post(prefix+"/tasks/<ident>/removal-plan")
    def mineral_removal_plan(ident):
        task=lookup(ident,edit=True)
        payload=request.get_json()
        require(isinstance(payload,dict),"请选择需要填写移除计划的报告")
        file_id=_text(payload.get("file_id"),"报告编号",80)
        plan=payload.get("plan")
        require(_valid_plan(plan),"请填写 10 至 4000 字的书面移除计划，说明移除措施和预计完成时间")
        report=one(g.db,"""select factory,kind,evaluated,removal_plan,plan_scope,plan_due from mineral_file
                   where id=? and task=? and active=1 and kind in ('CMRT','EMRT')""",file_id,ident)
        require(report,"请选择当前调查中有效的报告，请刷新后重试")
        scope=_plan_scope(_report_decoder(g.db)(report["kind"],report["evaluated"]))
        require(payload.get("unlisted_scope")==scope,"冶炼厂清单已变化，请刷新页面核对最新未收录项后再填写计划。")
        require(scope,"本报告没有未收录的冶炼厂，无需填写移除计划")
        raw_due=payload.get("plan_due")
        require(isinstance(raw_due,str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",raw_due),
                "请填写整改完成时间（年月日）")
        try:
            due=date.fromisoformat(raw_due)
        except ValueError:
            raise Problem("请填写有效的整改完成时间")
        require(due>=_today(),"整改完成时间不能早于今天")
        plan=plan.strip()
        if report["removal_plan"]!=plan or report["plan_scope"]!=scope or report["plan_due"]!=raw_due:
            g.db.execute("update mineral_file set removal_plan=?,plan_scope=?,plan_due=? where id=? and task=? and active=1",
                         (plan,scope,raw_due,file_id,ident))
            _event(g.db,task,"保存冶炼厂移除计划",report["factory"]+" · "+report["kind"]+" · "+file_id,update_progress=False)
        return jsonify(ok=True)

    @app.post(prefix+"/tasks/<ident>/remove-report")
    def mineral_remove_report(ident):
        task=lookup(ident,edit=True)
        payload=request.get_json()
        require(isinstance(payload,dict),"请选择本轮上传的报告")
        file_id=_text(payload.get("file_id"),"报告编号",80)
        # Only detach the prior submission from a new correction draft. Reviewers
        # and exports must keep seeing the submitted file until the next submission.
        if payload.get("mode")=="detach":
            require(task["state"]=="REMEDIATION","仅整改期间可从新草稿中移除已提交报告")
            previous=one(g.db,"""select factory,kind,filename from mineral_file where id=? and task=?
                and active=1 and submitted=1 and kind in ('CMRT','EMRT')""",file_id,ident)
            require(previous,"该报告已变更，请刷新后重试")
            _invalidate_dispute(g.db,task)
            g.db.execute("update mineral_file set active=0 where id=? and task=? and submitted=1",(file_id,ident))
            _event(g.db,task,"删除报告草稿",previous["factory"]+" · "+previous["kind"]+" · "+previous["filename"],
                   update_progress=False)
            return jsonify(ok=True,restored_id=None)
        current=one(g.db,"""select id,factory,kind,replaces,filename,sha from mineral_file
                where id=? and task=? and kind in ('CMRT','EMRT') and active=1 and submitted=0""",file_id,ident)
        require(current,"只能移除本轮尚未送审的报告，请刷新后重试")
        original="" if payload.get("mode")=="delete" else current["replaces"]
        if original:
            prior=one(g.db,"""select sha,evaluated from mineral_file where id=? and task=? and factory=? and kind=? and active=0""",
                      original,ident,current["factory"],current["kind"])
            require(prior,"原报告状态已变更，请刷新后重试")
            require(not one(g.db,"""select id from mineral_file where task=? and factory=? and kind=?
                    and active=1 and id<>? and sha=?""",ident,current["factory"],current["kind"],file_id,prior["sha"]),
                    "原报告已另行上传，请先移除重复文件")
            # An inactive draft may have missed a quarterly list or policy change.
            ref,version=_ref(g.db)
            result=_eval(json.loads(prior["evaluated"]),current["kind"],ref,version,_policy(g.db)[0])
            _refresh_report(g.db,original,result,version,restore=True)
        _invalidate_dispute(g.db,task)
        removed=g.db.execute("""delete from mineral_file where task=? and id=? and active=1 and submitted=0
                 and not exists(select 1 from mineral_submission_snapshot where file_id=?)""",(ident,file_id,file_id))
        require(removed.rowcount==1,"已归档的调查报告不可移除，请刷新后重试")
        g.db.execute("""delete from mineral_blob where sha=? and not exists(select 1 from mineral_file where sha=?)
                     and not exists(select 1 from mineral_submission_snapshot where sha=?)""",(current["sha"],)*3)
        _event(g.db,task,"撤销报告替换" if original else "删除报告草稿",
               current["factory"]+" · "+current["kind"]+" · "+current["filename"],update_progress=False)
        return jsonify(ok=True,restored_id=original or None)

    @app.post(prefix+"/tasks/<ident>/unavailable")
    def mineral_unavailable(ident):
        lookup(ident,edit=True)
        raise Problem("请分别上传 CMRT 和 EMRT 报告后再提交")

    @app.post(prefix+"/tasks/<ident>/dispute")
    def mineral_dispute(ident):
        lookup(ident,edit=True)
        g.db.commit()
        note=_text(request.form.get("note"),"异议说明",2000)
        upload=read_mineral_upload(request.files.get("file"),allow_pdf=True)
        refusal=begin_write()
        if refusal is not None: return refusal
        task=lookup(ident,edit=True)
        require(_aggregate(g.db,task)[2]>0,"当前没有不合规结果")
        proof_id=_evidence(g.db,ident,"DISPUTE",upload)
        g.db.execute("update mineral_task set dispute_state='PENDING',dispute_note=?,dispute_proof=? where id=?", (note,proof_id,ident))
        _event(g.db,task,"提出异议",note)
        return jsonify(ok=True)

    def submit_tasks(ids,note="",*,batch=False):
        code=supplier()
        marks=",".join("?" for _ in ids)
        tasks=rows(g.db,f"select id,supplier,state,dispute_state from mineral_task where supplier=? and id in ({marks})",code,*ids)
        if len(tasks)!=len(ids):
            abort(404)
        groups=_task_factories(g.db,tasks)
        temporary=_policy(g.db)[1]
        blocked=followup.cannot_submit(g.db,tasks)
        unchanged=_unchanged_returns(g.db,tasks,blocked)
        tracked={r["task"] for r in g.db.execute(
            f"select distinct task from mineral_plan_followup where task in ({marks})",tuple(ids))}
        for task in tasks:
            require(task["state"] in ("OPEN","REMEDIATION"),"所选调查的进度已改变，请刷新后重新选择")
            if task["id"] in blocked:
                raise Problem(blocked[task["id"]])
            factories,missing,_,allowed=_eligible(groups[task["id"]],task["dispute_state"],temporary)
            names="、".join(f["name"] for f in factories)
            for factory in factories:
                for report in factory["reports"]:
                    if report["needs_plan"]:
                        cids=sorted(row[1] for row in report["unresolved"] if row[0]=="cid")
                        if any(row[0]!="cid" for row in report["unresolved"]):
                            cids.append("未填 CID")
                        expired="整改完成时间已过，" if report["plan_due"] and report["plan_due"]<_today().isoformat() else ""
                        raise Problem(f'{factory["name"]} · {report["filename"]} 未收录冶炼厂（{"、".join(cids[:10])}'
                                      +("等" if len(cids)>10 else "")+f"）。{expired}请填写移除计划或重新上传报告。")
            require(not missing,f"{names} 还有 {missing} 个原厂资料待补齐")
            require(allowed,f"{names} 请核对待定结果、完成不合规整改或申请异议复核")
            require(task["id"] not in unchanged or note,f"{names} 的资料与退回时相同，请更新报告或移除计划后再送审")
            cmrt=[r for f in factories for r in f["reports"] if r["kind"]=="CMRT"]
            # No facilities to screen is not an automated RMAP verdict. Route
            # declarations with no smelters to the reviewer for confirmation.
            declaration=any(r["not_applicable"] for f in factories for r in f["reports"])
            task["auto"]=not declaration and task["id"] not in tracked and bool(cmrt) and not task["dispute_state"] and not any(
                r["has_plan"] or r["rows"] for r in cmrt)
        for task in tasks:
            result=g.db.execute("update mineral_task set state=? where id=? and supplier=? and state in ('OPEN','REMEDIATION')",
                                ("COMPLETE" if task["auto"] else "SUBMITTED",task["id"],code))
            require(result.rowcount==1,"调查状态已变化，请刷新后重新选择")
            # Publish the entire validated set atomically, including for batch submissions.
            g.db.execute("""update mineral_file set submitted=active,
                         replaces=case when ?=1 and active=1 then replaces else '' end,
                         submitted_due=case when active=1 then plan_due else submitted_due end,
                         submitted_plan=case when active=1 then removal_plan else submitted_plan end where task=?
                         and kind in ('CMRT','EMRT') and (active=1 or submitted=1)""",
                         (int(task["id"] in tracked),task["id"]))
            g.db.execute("""update mineral_factory set reason='',note='',proof_id=''
                         where task=? and reason<>''""",(task["id"],))
            if task["state"]=="REMEDIATION":
                _event(g.db,task,"整改资料复验后送审",note,submission=True)
            else:
                _event(g.db,task,"供应商送审","" if batch else note,submission=True)
            if task["auto"]:
                g.db.execute("insert into mineral_event(id,task,at,actor,action,note) values(?,?,?,'system','CMRT 自动通过','')",
                             (uuid4().hex,task["id"],_now()))
        return sum(t["auto"] for t in tasks)

    @app.post(prefix+"/tasks/batch-submit")
    def mineral_batch_submit():
        supplier()
        data=request.get_json()
        require(isinstance(data,dict),"请选择需要送审的调查")
        ids=data.get("ids")
        require(isinstance(ids,list) and 0<len(ids)<=500 and all(isinstance(i,str) and 0<len(i)<=80 for i in ids),
                "请选择 1 至 500 条调查送审")
        require(len(ids)==len(set(ids)),"所选调查重复，请刷新后重新选择")
        note=_text(data.get("note",""),"整改说明",2000,optional=True)
        passed=submit_tasks(ids,note,batch=True)
        return jsonify(ok=True,count=len(ids),ids=ids,approved=passed)

    @app.post(prefix+"/tasks/<ident>/decision")
    def mineral_decision(ident):
        task=lookup(ident)
        d=request.get_json()
        require(isinstance(d,dict),"请选择办理操作")
        action=d.get("action")
        note=_text(d.get("note",""),"处理意见",2000,optional=action not in ("return","reject_dispute"))
        if action=="submit":
            return jsonify(ok=True,approved=bool(submit_tasks([ident],note)))
        else:
            staff(True)
            if action in ("accept_dispute","reject_dispute"):
                require(task["dispute_state"]=="PENDING","暂无待处理异议")
                accepted=action=="accept_dispute"
                g.db.execute("update mineral_task set dispute_state=? where id=?", ("ACCEPTED" if accepted else "REJECTED",ident))
                _event(g.db,task,"异议通过" if accepted else "异议驳回",note)
                if not accepted and task["state"]!="REMEDIATION":
                    _rectify(g.db,task,note)
            elif action=="approve":
                require(task["state"]=="SUBMITTED","请先由供应商提交审核")
                factories,_,_,allowed=_evaluate_task(g.db,task,submitted=True)
                require(not _needs_plan(factories),"当前未收录的冶炼厂缺少有效移除计划，请退回供应商补交或更新报告")
                require(allowed and task["dispute_state"]!="PENDING","请先处理待核对结果和异议")
                state,message=followup.approve(g.db,ident,factories,_today())
                _event(g.db,task,message,note)
                return jsonify(ok=True,state=state)
            elif action=="return":
                require(task["state"]=="SUBMITTED","只有待审核调查可退回")
                file_id=_text(d.get("file_id",""),"报告编号",80,optional=True)
                snapshot={"digest":_response_digests(g.db,[ident])[ident]}
                if file_id:
                    report=one(g.db,"""select filename,kind,factory from mineral_file where id=? and task=?
                        and submitted=1 and kind in ('CMRT','EMRT')""",file_id,ident)
                    require(report,"请从本次送审报告中选择退回文件")
                    snapshot.update(file_id=file_id,filename=report["filename"],reason=note)
                    note=f"{report['factory']} · {report['kind']} · {report['filename']}：{note}"
                followup.pause(g.db,ident)
                g.db.execute("update mineral_task set state='REMEDIATION',correction_due=? where id=?",(_month(_today()).isoformat(),ident))
                stamp=_event(g.db,task,"退回供应商",note,"矿产调查退回")
                g.db.execute("insert into mineral_event(id,task,at,actor,action,note) values(?,?,?,?,?,?)",
                             (uuid4().hex,ident,stamp,
                              g.user["name"],RETURN_SNAPSHOT,js(snapshot)))
            else:
                raise Problem("处理动作无效")
        return jsonify(ok=True)

    @app.get(prefix+"/resources")
    def mineral_resources():
        audience()
        from mineral_mail import issue_defaults
        mapping,exception_enabled=_policy(g.db)
        data=rows(g.db,"select id,kind,version,filename,created,active from mineral_file where task is null"+
                  (" and active>=0" if employee() else " and active=1")+" order by created desc,id")
        return jsonify(items=data,mapping=mapping,exception_enabled=exception_enabled,can_manage=manage(),
                       defaults=issue_defaults(data) if employee() else None)

    @app.post(prefix+"/resources")
    def mineral_resource_upload():
        staff(True)
        g.db.commit()
        # A gateway-compatible multipart body can contain just the file. Keep
        # accepting older forms, but don't merge or override their metadata.
        keys=("kind","version")
        sources=[s for s in (request.args,request.form) if any(key in s for key in keys)]
        require(len(sources)==1 and all(len(sources[0].getlist(key))==1 for key in keys),
                "请指定唯一的资料类型和版本")
        fields=sources[0]
        kind=fields.get("kind")
        require(kind in RESOURCE_KINDS,"资料类型无效")
        version=_text(fields.get("version"),"资料版本",80)
        keep_active=fields.get("keep_active","0")
        require(keep_active in ("0","1") and len(fields.getlist("keep_active"))<=1,"请确认是否保留其他生效版本")
        filename,data=read_mineral_upload(request.files.get("file"),allow_pdf=kind=="GUIDE",report=kind in KINDS)
        if kind in KINDS:
            validate_template(data,kind)
        elif kind=="GUIDE":
            validate_guide(data,filename)
        parsed=parse_reference(data) if kind=="RMAP" else None
        refusal=begin_write()
        if refusal is not None: return refusal
        staff(True)
        return jsonify(save_resource(g.db,g.user["name"],kind,version,filename,data,parsed,keep_active=keep_active=="1"))

    @app.post(prefix+"/resources/activation")
    def mineral_resource_activation():
        staff(True)
        payload=request.get_json()
        require(isinstance(payload,dict),"请选择资料版本")
        ids,active=payload.get("ids"),payload.get("active")
        require(type(active) is bool and isinstance(ids,list) and 1<=len(ids)<=200
                and all(isinstance(i,str) and 0<len(i)<=80 for i in ids)
                and len(set(ids))==len(ids),"每次请选择 1 至 200 个不同版本")
        before=current_list_id(g.db)
        changed=[]
        for ident in ids:
            doc=one(g.db,"""select id,kind,version,active,filename,sha from mineral_file
                            where id=? and task is null and active>=0""",ident)
            require(doc,"所选版本已删除或不存在，请刷新列表")
            if doc["active"]==int(active):
                continue
            if active:
                blob=one(g.db,"select data from mineral_blob where sha=?",doc["sha"])
                require(blob and sha256(blob["data"]).hexdigest()==doc["sha"],"原件不可用，无法启用此版本")
                if doc["kind"]=="GUIDE":
                    validate_guide(bytes(blob["data"]),doc["filename"])
            g.db.execute("update mineral_file set active=? where task is null and id=?",(int(active),ident))
            changed.append(ident)
        after=current_list_id(g.db)
        if before!=after:
            require(payload.get("confirm_list") is True,"请确认变更 CMRT 判定清单")
        impact=_recalculate(g.db,new_list=True) if after and before!=after else None
        if changed:
            audit(g.db,g.user["name"],"启用矿产调查资料" if active else "停用矿产调查资料",
                  {"ids":changed,"previous_list":before,"current_list":after,"impact":impact})
        return jsonify(ok=True,changed=len(changed),impact=impact)

    @app.post(prefix+"/policy")
    def mineral_policy():
        staff(True)
        data=request.get_json()
        mapping=data.get("mapping")
        require(isinstance(mapping,dict) and set(mapping)==set(DEFAULT_MAP) and
                all(v in ("compliant","noncompliant","unlisted","pending") for v in mapping.values()),"RMAP 状态映射无效")
        enabled=data.get("exception_enabled")
        require(type(enabled) is bool,"异议临时放行设置无效")
        g.db.execute("""insert into mineral_policy(id,mapping,exception_enabled) values(1,?,?)
                     on conflict(id) do update set mapping=excluded.mapping,exception_enabled=excluded.exception_enabled""",
                     (js(mapping),int(enabled)))
        impact=_recalculate(g.db)
        audit(g.db,g.user["name"],"变更矿产判定规则",{"mapping":mapping,"exception_enabled":enabled,"impact":impact})
        return jsonify(ok=True,impact=impact)

    def archive_page():
        raw=request.args.get("page","1")
        require(re.fullmatch("[1-9][0-9]{0,7}",raw),"页码无效")
        return int(raw)

    @app.get(prefix+"/tasks/<ident>/submission-history")
    def mineral_history(ident):
        staff(write=True)
        lookup(ident)
        page=archive_page()
        total=one(g.db,"select count(*) n from mineral_submission_snapshot where task=?",ident)["n"]
        records=rows(g.db,"""select h.event_id,h.file_id,h.factory,h.kind,h.version,h.filename,h.sha,
            h.submitted_due,h.auto_passed,h.dispute_state,e.at,e.action,e.actor,
            case when h.kind='CMRT' then h.list_version else '' end list_version
            from mineral_submission_snapshot h join mineral_event e on e.id=h.event_id
            where h.task=? order by e.at desc,e.id desc,h.factory,h.kind,h.file_id limit 20 offset ?""",
            ident,(page-1)*20)
        return jsonify(rows=records,total=total,page=page)

    archive_path=prefix+"/tasks/<ident>/submission-history/<event_id>/<file_id>"

    @app.get(archive_path)
    def mineral_snapshot(ident,event_id,file_id):
        staff(write=True)
        page=archive_page()
        record=one(g.db,"""select h.*,e.at,e.actor,e.action,e.note from mineral_submission_snapshot h
            join mineral_event e on e.id=h.event_id where h.task=? and h.event_id=? and h.file_id=?""",
            ident,event_id,file_id)
        if not record: abort(404)
        entries=_report_decoder(g.db)(record["kind"],record.pop("evaluated"))
        # Existing EMRT rows can pre-date the rule that EMRT is declaration-only.
        if record["kind"]=="EMRT":
            record.update(submitted_due="",submitted_plan="",list_version="",plan_scope="")
        return jsonify(**record,rows=entries[(page-1)*50:page*50],page=page,total=len(entries))

    @app.get(archive_path+"/original")
    def mineral_snapshot_original(ident,event_id,file_id):
        staff(write=True)
        record=one(g.db,"""select h.sha,h.filename,b.data from mineral_submission_snapshot h
            join mineral_blob b on b.sha=h.sha where h.task=? and h.event_id=? and h.file_id=?""",
            ident,event_id,file_id)
        if not record: abort(404)
        data=bytes(record["data"])
        require(sha256(data).hexdigest()==record["sha"],"归档报告校验失败，请联系管理员")
        return send_file(io.BytesIO(data),as_attachment=True,download_name=record["filename"])

    def visible_file(ident):
        audience()
        meta=one(g.db,"select task,filename,active,submitted,sha,kind,version from mineral_file where id=?",ident)
        if not meta: abort(404)
        if meta["task"] is None:
            if not employee() and not resource_visible_to_supplier(g.db,ident,supplier()):
                abort(404)
            return meta,None
        task=lookup(meta["task"])
        if meta["kind"] in KINDS:
            visible=meta["submitted"] if employee() else meta["active"]
        elif meta["kind"]=="DISPUTE":
            visible=task["dispute_proof"]==ident
        elif meta["kind"]=="REASON":
            visible=(not employee() or task["state"] in ("SUBMITTED","COMPLETE")) and one(g.db,
                "select task from mineral_factory where task=? and proof_id=?",meta["task"],ident)
        else:
            visible=False
        if not visible: abort(404)
        return meta,task

    def resource_download_name(doc):
        # Keep the original extension and derive the prefix only from the
        # published resource, never from a filename supplied in the URL.
        stem,dot,ext=doc["filename"].rpartition(".")
        if not stem or not re.fullmatch("[A-Za-z0-9]{1,12}",ext):
            stem,dot,ext=doc["filename"],"",""
        name=f'{doc["kind"]}-{doc["version"]}-{stem}'
        name=re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]',"_",name)
        return name.encode("utf-8")[:205].decode("utf-8","ignore")+dot+ext

    @app.get(prefix+"/files/<ident>")
    def mineral_download(ident):
        meta,task=visible_file(ident)
        blob=one(g.db,"select data from mineral_blob where sha=?",meta["sha"])
        if not blob: abort(404)
        require(sha256(blob["data"]).hexdigest()==meta["sha"],"调查资料校验失败，请联系管理员")
        if request.method=="GET":
            g.db.commit()
            refusal=begin_write()
            if refusal is not None: return refusal
            meta,task=visible_file(ident)
            if task:
                _event(g.db,task,"下载调查附件",meta["filename"],update_progress=False)
            else:
                audit(g.db,g.user["name"],"下载矿产调查资料",{"file":ident})
        named=not task and employee() and request.args.get("named")=="1"
        return send_file(io.BytesIO(bytes(blob["data"])),as_attachment=True,
                         download_name=resource_download_name(meta) if named else meta["filename"])

    @app.get(prefix+"/tasks/<ident>/reports.zip")
    def mineral_submitted_reports(ident):
        staff()
        task=lookup(ident)
        raw=request.args.getlist("ids")
        requested=raw[0].split(",") if raw else []
        require(len(raw)<=1 and all(re.fullmatch(r"[A-Za-z0-9_-]{1,80}",v) for v in requested)
                and len(set(requested))==len(requested),"请重新勾选报告")
        wanted=set(requested)

        def selected():
            docs=rows(g.db,"""select id,filename,factory,sha,kind from mineral_file
                where task=? and submitted=1 and kind in ('CMRT','EMRT') order by factory,kind,created,id""",ident)
            if wanted:
                docs=[doc for doc in docs if doc["id"] in wanted]
                require(len(docs)==len(wanted),"所选报告已变化，请刷新调查详情后重新勾选")
            require(docs,"本次调查还没有已提交的报告")
            return docs

        def safe_name(value):
            value=re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]',"_",value).strip(" .")
            return value.encode("utf-8")[:108].decode("utf-8","ignore").strip(" .") or "报告"

        docs=selected()
        buf=SpooledTemporaryFile(max_size=8*1024*1024)
        try:
            used=set()
            with ZipFile(buf,"w",compression=ZIP_STORED) as package:
                for doc in docs:
                    blob=one(g.db,"select data from mineral_blob where sha=?",doc["sha"])
                    require(blob and sha256(blob["data"]).hexdigest()==doc["sha"],"报告原件校验失败，请联系管理员")
                    directory=safe_name(task["supplier_name"] or task["supplier"])+"-"+safe_name(doc["factory"])
                    stem,_,suffix=doc["filename"].rpartition(".")
                    require(suffix.lower() in ("xlsx","xls"),"报告文件类型异常，请联系管理员")
                    stem=safe_name(stem)
                    if re.match(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)",stem,re.I):
                        stem="_"+stem
                    path=f"{directory}/{stem}.{suffix}"
                    serial=1
                    while path.casefold() in used:
                        serial+=1
                        path=f"{directory}/{stem} ({serial}).{suffix}"
                    used.add(path.casefold())
                    package.writestr(path,bytes(blob["data"]))
            if request.method=="GET":
                g.db.commit()
                refusal=begin_write()
                if refusal is not None:
                    buf.close()
                    return refusal
                staff()
                current=lookup(ident)
                require(current["supplier"]==task["supplier"] and selected()==docs,"报告版本已更新，请重新下载")
                _event(g.db,current,"批量下载已提交报告",f"共 {len(docs)} 份",update_progress=False)
            buf.seek(0)
            response=send_file(buf,mimetype="application/zip",as_attachment=True,conditional=False,
                               download_name=safe_name(task["supplier"])+"-矿产调查报告.zip")
            response.cache_control.no_store=True
            return response
        except Exception:
            buf.close()
            raise

    @app.get(prefix+"/resources-index")
    @app.get(prefix+"/tasks/<ident>/resources-index")
    def mineral_resource_index(ident=None):
        lookup(ident) if ident else supplier()
        items=[{key:doc[key] for key in ("id","kind","version","filename")}
               for doc in active_resources(g.db)]
        if employee():
            names=[doc["filename"].casefold() for doc in items]
            for doc,name in zip(items,names):
                if names.count(name)>1:
                    doc["download_name"]=resource_download_name(doc)
        response=jsonify(items=items)
        response.cache_control.no_store=True
        return response

    @app.get(prefix+"/resources.zip")
    @app.get(prefix+"/tasks/<ident>/resources.zip")
    def mineral_resource_zip(ident=None):
        lookup(ident) if ident else supplier()
        docs=active_resources(g.db)
        require(docs,"尚未发布调查资料")
        buf=io.BytesIO()
        used=set()
        with ZipFile(buf,"w",compression=ZIP_STORED) as dest:
            for doc in docs:
                file=one(g.db,"select data from mineral_blob where sha=?",doc["sha"])
                require(file and sha256(file["data"]).hexdigest()==doc["sha"],"调查资料校验失败，请联系管理员")
                name=re.split(r"[\\/]",doc["filename"])[-1]
                path=doc["kind"]+"/"+name
                if path.casefold() in used:
                    path=doc["kind"]+"/"+resource_download_name(doc)
                if path.casefold() in used:
                    path=doc["kind"]+"/"+doc["id"]+"-"+name
                require(path.casefold() not in used,"同类资料文件名冲突，请改为逐份下载")
                used.add(path.casefold())
                dest.writestr(path,bytes(file["data"]))
        with ZipFile(buf,"r") as package:
            require(len(package.infolist())==len(docs) and package.testzip() is None,
                    "调查资料打包失败，请改为逐份下载")
        if request.method=="GET":
            g.db.commit()
            refusal=begin_write()
            if refusal is not None: return refusal
            require(docs==active_resources(g.db),"资料版本已变更，请重新下载")
            if ident:
                task=lookup(ident)
                _event(g.db,task,"下载整套调查资料","、".join(doc["kind"]+" "+doc["version"] for doc in docs),update_progress=False)
            else:
                audit(g.db,g.user["name"],"下载矿产调查资料包",{"supplier":supplier(),"files":[d["id"] for d in docs]})
        buf.seek(0)
        # Each request generates a new ZIP. A partial resume could splice two
        # different archives together if the active resources changed in between.
        response=send_file(buf,mimetype="application/zip",as_attachment=True,
                           download_name="矿产调查填报资料.zip",conditional=False)
        response.cache_control.no_store=True
        return response

    @app.get(prefix+"/export.xlsx")
    def mineral_export():
        staff()
        where,args=query_filters()
        mode=request.args.get("mode","ledger")
        require(mode in ("ledger","detail"),"请选择台账或冶炼厂明细")
        if mode=="ledger":
            tasks=rows(g.db,list_sql()+where+" order by t.supplier,t.created desc,t.id",*args)
            followup.annotate(g.db,tasks)
            labels=[("title","调查主题"),("year","年度"),("supplier","厂商编码"),("supplier_name","供应商"),
                    ("state","进度"),("due","调查截止日"),("correction_due","整改截止日"),("overdue","逾期天数"),
                    ("correction_note","最近整改说明"),("plan_due","移除计划完成日期")]
            for task in tasks:
                _display_plan_progress(task,_today().isoformat())
                if task.get("resume_required"):
                    task["correction_due"]=task["plan_due"]
                duration=(_today()-date.fromisoformat(task["correction_due"] or task["due"])).days
                task["overdue"]=max(0,duration) if task["state"] in ("OPEN","REMEDIATION") else 0
                task["state"]=STATE_TEXT[task["state"]]
            title,items="冲突矿产调查台账",tasks
        else:
            labels=[("supplier","厂商编码"),("supplier_name","供应商"),("year","调查年度"),("title","调查主题"),
                    ("factory","原厂"),("kind","报告类型"),("filename","报告"),("metal","金属"),("cid","CID"),
                    ("name","冶炼厂"),("country","国家"),("status","RMAP状态"),("verdict","判定"),("list_version","清单版本")]
            files=g.db.execute("""select t.supplier,s.name supplier_name,t.year,t.title,f.factory,f.kind,f.filename,f.evaluated
                       from mineral_task t join supplier_master s on s.code=t.supplier
                       join mineral_file f on f.task=t.id and f.submitted=1 and f.kind in ('CMRT','EMRT')"""+where+
                       " order by t.supplier,t.id,f.factory,f.kind,f.created",args)
            def detail_rows():
                decode=_report_decoder(g.db)
                for record in files:
                    file=dict(record)
                    for entry in decode(file["kind"],file.pop("evaluated")):
                        yield {**file,**entry,"verdict":VERDICT_TEXT[entry["verdict"]]}
            title,items="冲突矿产冶炼厂明细",detail_rows()
        return send_file(io.BytesIO(export_rows(title,labels,items)),as_attachment=True,download_name=title+".xlsx")
