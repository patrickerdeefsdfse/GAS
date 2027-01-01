"""Supplier workspace, environmental surveys and employee administration."""
import calendar
import hashlib
import math
from decimal import Decimal
import json
import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode

from core import COMPANY, UNITS, number, js, _link_usage, _weight_total, active_reports_due, audit, catalog_links, control, day, hide_internal_actors, notify, one, other_component_lines, pending_source_task, require, rows, string, task_new
from history import audit_timestamp, capture_link, read_object, utc_now
from reports import effective_expiry
import flow_review


TASK_QUERY = """select t.*,n.flow_no,i.description as item_name,v.name as supplier_name,
                       case when t.kind='环保调查' then coalesce(nullif(trim(b.title),''),nullif(trim(t.reason),'')) end as survey_title,
                       b.prompt as survey_prompt,
                       case when t.kind='环保调查' then coalesce(s.survey_response,reply.response) end as survey_response,
                       coalesce(s.review_note,sub.review_note) as review_note,
                       sub.feedback as supplier_feedback,
                       case when t.kind='环保调查' then
                           case when t.state<>'OPEN' or nullif(s.review_note,'') is not null then reply.submitted_at end
                           else nullif(sub.submitted_at,'') end as submitted_at,
                       st.round_token,{review_fields},
                       coalesce(cert.approved_at,final.closed_at) as structure_approved_at
                from task t left join supplier_master v on v.code=t.supplier left join item i on i.code=t.item left join survey_task s on s.task_id=t.id
                left join task_flow_number n on n.task_id=t.id
                left join survey_batch b on b.id=s.batch_id
                left join survey_reply_submission reply on reply.task_id=s.task_id and reply.round_number=(
                    select max(rs.round_number) from survey_reply_submission rs where rs.task_id=s.task_id)
                left join task_submission sub on sub.task_id=t.id
                left join task_certification cert on cert.task_id=t.id and t.state='CLOSED'
                left join task_final_material_checks final on final.task_id=t.id and t.state='CLOSED'
                left join flow_review_stage st on st.subject='task' and st.ref=cast(t.id as text)
                {review_joins}"""


def task_query(supplier_view):
    if supplier_view:
        return TASK_QUERY.format(review_fields="(st.started_at is not null) as under_review",review_joins="")
    return TASK_QUERY.format(
        review_fields="st.reviewer as current_reviewer,person.display_name as reviewer_name,false as can_reassign",
        review_joins="left join employee_display person on person.account_name=st.reviewer")


def iam_admins():
    return frozenset("iam:" + name.removeprefix("iam:") for part in os.environ.get("ENV_IAM_ADMIN_NAMES", "").split(",")
                     if (name := part.strip()))


def employee_administrator(db, name):
    """An IAM application grant permits business work. Administration is opt-in."""
    return name in iam_admins() or bool(one(db, "select 1 from employee_administrator where account_name=?", name))


def text_field(data, key, limit):
    value = data.get(key)
    require(isinstance(value, str) and 0 < len(value.strip()) <= limit,
            f"{key} 不能为空，最多 {limit} 字")
    return value.strip()


def local_minute(value):
    if value and len(value)==10:
        return value
    stamp=audit_timestamp(value)
    return stamp.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") if stamp else ""


def task_list(db, supplier=None):
    args=(supplier,) if supplier is not None else ()
    tasks=rows(db,task_query(supplier is not None)+(" where t.supplier=? and t.account_hold=0" if args else "")+" order by t.id desc",*args)
    if supplier is None:
        flow_review.fill_reviewers(db,tasks)
    for task in tasks:
        task["submitted_at_local"]=local_minute(task.get("submitted_at"))
        if args:
            task["under_review"]=bool(task["under_review"])
    return tasks


def task_for(db, task_id, user):
    if user["role"] == "supplier":
        task=one(db, task_query(True) + " where t.id=? and t.supplier=? and t.account_hold=0", task_id, user["supplier"])
        if task:
            task["under_review"]=bool(task["under_review"])
        return task
    require(user["role"] in ("reader", "reviewer"), "仅业务账号可查看任务")
    task = one(db, task_query(False) + " where t.id=?", task_id)
    if task:
        flow_review.fill_reviewers(db,[task])
    return task


def record_activity(db, task, action, user):
    if user["role"] == "supplier":
        db.execute("""insert into task_activity(task_id,action,actor,occurred_at)
                      values(?,?,?,?) on conflict(task_id,action) do nothing""",
                   (task["id"], action, user["name"], utc_now()))


def record_activities(db, task_ids, action, user):
    if user["role"] == "supplier" and task_ids:
        now = utc_now()
        db.executemany("""insert into task_activity(task_id,action,actor,occurred_at)
                          values(?,?,?,?) on conflict(task_id,action) do nothing""",
                       [(tid, action, user["name"], now) for tid in task_ids])

def _audit_field(db, key):
    return (f"json_extract(a.detail,'$.{key}')" if isinstance(db, sqlite3.Connection)
            else f"(a.detail::jsonb ->> '{key}')")


def material_submission_id(db, material, revision):
    key, rev = _audit_field(db,"material"), _audit_field(db,"revision")
    submitted = one(db,f"""select a.id from audit a where a.action='submit' and {key}=?
                           and ({rev} is null or cast({rev} as text)=?) order by a.id desc limit 1""",
                    material,str(revision))
    return submitted["id"] if submitted else None


def reconfirmable_submissions(db, materials):
    """Return only unclaimed, previously submitted revisions without a saved event.

    The supplier list, employee guidance and write path must agree. Group lookups so
    opening the library does not load every supplier's evidence or repeat audit scans.
    """
    keyed = {flow_review.subject(m)[1]:m for m in materials}
    result = {}
    keys = list(keyed)
    for offset in range(0,len(keys),400):
        refs = keys[offset:offset+400]
        marks = ",".join("?" for _ in refs)
        pending = {keyed[r["ref"]]["id"]:(keyed[r["ref"]],r["round_token"]) for r in
                   rows(db,f"""select s.ref,s.round_token from flow_review_stage s
                        where s.subject='material' and s.ref in ({marks}) and s.started_at is null
                          and s.round_token<>'' and not exists(select 1 from flow_rectification f
                              where f.subject=s.subject and f.ref=s.ref)""",*refs)}
        if not pending:
            continue
        marks = ",".join("?" for _ in pending)
        key,rev = _audit_field(db,"material"),_audit_field(db,"revision")
        for r in rows(db,f"""select m.id,m.revision,m.supplier,max(a.id) as submitted
              from material m join audit a on {key}=m.id
              where m.id in ({marks}) and m.state='REVIEW'
              and a.action in ('submit','approve','reject','撤回材料审核')
              and (cast({rev} as text)=cast(m.revision as text) or {rev} is null)
              and not exists(select 1 from material_draft_form d where d.material=m.id and d.revision=m.revision)
              and not exists(select 1 from flow_review_archive h where h.subject='material'
                             and h.ref=m.id and h.supplier=m.supplier and h.revision=m.revision)
              and not exists(select 1 from gate g where g.supplier=m.supplier and g.frozen=1)
              and not exists(select 1 from supplier_master v where v.code=m.supplier and v.active=0)
              group by m.id,m.revision,m.supplier
              having count(case when a.action in ('reject','approve') then 1 end)=0
                 and max(case when a.action='submit' and ({rev} is not null or m.revision=1)
                              then a.id end)=max(a.id)""",*pending):
            m,token = pending[r["id"]]
            if m["supplier"]==r["supplier"] and m["revision"]==r["revision"]:
                result[r["id"]] = (token,r["submitted"])
    return result


def material_review_events(db, material_id):
    labels = {"submit":"提交审核", "approve":"审核通过", "reject":"审核退回", "revise":"发起更新","撤回材料审核":"撤回材料审核"}
    key = _audit_field(db,"material")
    events = rows(db, f"""select a.created,a.actor,a.action,a.detail from audit a
                        where a.action in ('submit','approve','reject','revise','撤回材料审核') and {key}=? order by a.id""",material_id)
    result = []
    for event in events:
        fields = json.loads(event["detail"])
        occurred = audit_timestamp(event["created"])
        result.append({**({"automatic":True} if event["action"]=="approve" and event["actor"]=="GPM自动审核" else {}),
                       "occurred_at":occurred.isoformat() if occurred else None,"actor":event["actor"],
                       "action":labels[event["action"]],"note":fields.get("reason") or fields.get("correction_note",""),
                       "revision":fields.get("revision"),"versions":fields.get("approval_versions")})
    return result


def material_returned(material, events):
    last_review = next((event for event in reversed(events) if event["action"] != "提交审核"), None)
    return bool(material["state"] == "DRAFT" and last_review and last_review["action"] == "审核退回")


def material_return_context(db, materials):
    drafts = {material["id"]: material for material in materials if material["state"] == "DRAFT"}
    ids = list(drafts)
    key = _audit_field(db, "material")
    for start in range(0, len(ids), 400):
        group = ids[start:start + 400]
        placeholders = ",".join("?" for _ in group)
        for row in rows(db, f"""select latest.id,event.detail from (select m.id,max(a.id) as event_id from audit a join material m on {key}=m.id
                      where a.action in ('approve','reject','revise','撤回材料审核') and m.id in ({placeholders})
                      group by m.id having max(a.id)=max(case when a.action='reject' then a.id end)) latest
                      join audit event on event.id=latest.event_id""", *group):
            drafts[row["id"]]["returned"] = True
            drafts[row["id"]]["review_note"] = read_object(row["detail"]).get("reason","")


def material_flow_context(db, materials, supplier=None):
    by_id = {r["id"]:r for r in materials}
    if not by_id:
        return
    scope = " where m.supplier=?" if supplier is not None else ""
    args = (supplier,) if supplier is not None else ()
    for row in rows(db,"""select distinct l.material,l.item,i.description from link l join material m on l.material=m.id
                          join item i on i.code=l.item""" + scope + " order by l.material,l.item",*args):
        entry = by_id.get(row["material"])
        if entry is not None:
            entry.setdefault("linked_items",[]).append({"code":row["item"],"description":row["description"]})
    if isinstance(db,sqlite3.Connection):
        history_fields = """json_extract(r.snapshot,'$.material.name') as name,
            json_extract(r.snapshot,'$.material.model') as model,
            (select json_group_array(json_extract(value,'$.item')) from json_each(r.snapshot,'$.links')) as items"""
    else:
        history_fields = """r.snapshot::jsonb #>> '{material,name}' as name,
            r.snapshot::jsonb #>> '{material,model}' as model,
            jsonb_path_query_array(r.snapshot::jsonb,'$.links[*].item')::text as items"""
    archived = rows(db,f"""select r.material,r.revision,{history_fields} from material_revision r join material m
                        on m.id=r.material and r.revision<m.revision""" + scope + " order by r.revision desc",*args)
    for old in archived:
        entry = by_id.get(old["material"])
        if entry is None:
            continue
        entry.setdefault("published_flows",[]).append({
            "revision":old["revision"], "name":old["name"], "model":old["model"],
            "items":sorted({item for item in json.loads(old["items"]) if item})})
    material_return_context(db, materials)
    waiting={flow_review.subject(m)[1]:m for m in materials if m["state"]=="REVIEW"}
    references=list(waiting)
    if supplier is not None and waiting:
        for mid in reconfirmable_submissions(db,waiting.values()):
            by_id[mid]["archive_gap"]=True
    for start in range(0,len(references),400):
        group=references[start:start+400]
        placeholders=",".join("?" for _ in group)
        if supplier is not None:
            for stage in rows(db,f"""select ref, round_token, (started_at is not null) as under_review
                                     from flow_review_stage where subject='material' and ref in ({placeholders})""",*group):
                waiting[stage["ref"]].update(review_round=stage["round_token"],under_review=bool(stage["under_review"]))
            continue
        for stage in rows(db,f"""select s.ref,s.round_token,s.reviewer,d.display_name
                                  from flow_review_stage s
                                  left join employee_display d on d.account_name=s.reviewer
                                  where s.subject='material' and s.ref in ({placeholders})""",*group):
            entry=waiting[stage["ref"]]
            entry["review_round"]=stage["round_token"]
            if stage["reviewer"]:
                entry.update(current_reviewer=stage["reviewer"],reviewer_name=stage["display_name"])
    if supplier is None:
        flow_review.fill_reviewers(db,waiting.values())
    if waiting:
        key = _audit_field(db,"material")
        revision = _audit_field(db, "revision")
        for row in rows(db,f"""select m.id,a.created from audit a join (
                      select m.id,max(a.id) as audit_id from audit a join material m on {key}=m.id
                      where a.action in ('submit','approve','reject','revise') and m.state='REVIEW'
                      and (a.action<>'submit' or {revision} is null or cast({revision} as text)=cast(m.revision as text))"""
                    + (" and m.supplier=?" if supplier is not None else "")
                    + " group by m.id) m on m.audit_id=a.id where a.action='submit'", *args):
            if row["id"] in by_id and (stamp := audit_timestamp(row["created"])):
                by_id[row["id"]]["submitted_at"] = stamp.isoformat()
    policy = one(db,"select enabled,lead_days from reminder_policy where kind='report'")
    if policy and policy["enabled"]:
        today = date.today()
        cutoff = (today+timedelta(days=policy["lead_days"])).isoformat()
        due = {}
        for report in active_reports_due(db, today.isoformat(), cutoff, supplier=supplier):
            label = {"TEST":"RoHS","ROHS":"RoHS","MSDS":"MSDS"}.get(report["kind"])
            if label:
                due.setdefault(report["material"],set()).add(label)
        for row in materials:
            row["report_updates_due"] = [kind for kind in ("RoHS","MSDS") if kind in due.get(row["id"],())]


def task_flow_events(db, task):
    transitions = {
        "receive": ("供应商签收", None, None),
        "提交调查反馈": ("提交调查审核", "供应商填写", "提交"),
        "提交认证审核": ("提交认证审核", "供应商填写", "提交"),
        "撤回认证审核": ("撤回认证审核", "供应商填写", "撤回"),
        "撤回调查审核": ("撤回调查审核", "供应商填写", "撤回"),
        "退回认证任务": ("认证审核退回", "环保审核", "驳回"),
        "close": ("认证审核通过", "环保审核", "通过"),
        "审核环保调查": ("调查审核", "环保审核", None),
    }
    key, alt = _audit_field(db,"task_id"), _audit_field(db,"task")
    events = rows(db,f"""select a.actor,a.action,a.created,a.detail from audit a where
                       a.action in ('手动补发认证','receive','提交调查反馈','提交认证审核','撤回认证审核','撤回调查审核','退回认证任务','close','审核环保调查')
                       and cast(coalesce({key},{alt}) as text)=? order by a.id""", str(task["id"]))
    order_triggered = task["order_no"] and task["line"] and task["reason"] == "订单触发"
    timeline = [dict(occurred_at=task["issued"],action="下发任务",actor="系统自动下发" if order_triggered else None,note=task["reason"],
                     node="下发任务",result="发起")]
    if task.get("account_hold"):
        timeline[0].update(action="暂存任务",node="账号待开通或激活",result="暂未计时",actor="系统")
    last_submission = next((event for event in reversed(events)
                            if event["action"] in ("提交调查反馈", "提交认证审核")), None)
    latest_feedback = task.get("survey_response") if task["kind"] == "环保调查" else task.get("supplier_feedback")
    survey_times={}
    if task["kind"] == "环保调查":
        batch = one(db, """select b.author,b.created_at from survey_task s join survey_batch b on b.id=s.batch_id
                           where s.task_id=?""",task["id"])
        survey_times={row["round_number"]:row["submitted_at"] for row in rows(db,
            "select round_number,submitted_at from survey_reply_submission where task_id=?",task["id"])}
        if batch:
            issued = audit_timestamp(batch["created_at"])
            timeline[0].update(actor=batch["author"],occurred_at=issued.isoformat() if issued else task["issued"])
    for event in events:
        data = read_object(event["detail"])
        submitted=survey_times.get(data.get("round")) if event["action"]=="提交调查反馈" and type(data.get("round")) is int else None
        occurred = audit_timestamp(submitted) or audit_timestamp(event["created"])
        if event["action"] == "手动补发认证":
            timeline[0].update(actor=event["actor"],occurred_at=occurred.isoformat() if occurred else task["issued"],
                               note=data.get("reason",task["reason"]))
            continue
        label, node, result = transitions[event["action"]]
        if event["action"] == "审核环保调查" and type(data.get("approved")) is bool:
            label, result = ("调查审核通过", "通过") if data["approved"] else ("调查审核退回", "驳回")
        note = data.get("reason", "")
        if result == "提交":
            note = data.get("submission_note")
            if not isinstance(note, str):
                # Older events preserve only the latest feedback. Do not attach it to a prior submission.
                note = (latest_feedback or "") if event is last_submission else ""
        timeline.append(dict(occurred_at=occurred.isoformat() if occurred else None,action=label,
                             **({"automatic":True} if event["action"]=="close" and event["actor"]=="GPM自动审核" else {}),
                             actor=event["actor"],note=note,node=node,result=result,versions=data.get("approval_versions")))
    if not any(e["action"]=="receive" for e in events) and task.get("received"):
        receipt = one(db, "select actor,occurred_at from task_activity where task_id=? and action='确认收到需求'", task["id"])
        if receipt:
            occurred = audit_timestamp(receipt["occurred_at"])
            timeline.insert(1, dict(occurred_at=occurred.isoformat() if occurred else task["received"],
                                    action="供应商签收", actor=receipt["actor"], note="", node=None, result=None, versions=None))
    return timeline


def task_evidence_context(db, task):
    if not task["item"]:
        return dict(links=[],reports=[],item_weight_g=None,links_caption="",report_caption="",evidence_source="current")
    certified = (one(db,"select snapshot from task_certification where task_id=?",task["id"])
                 if task["state"]=="CLOSED" else None)
    if task["state"]=="CLOSED":
        from flow_review_archive import closed_links
        snapshot = (json.loads(certified["snapshot"]).get("basis",{}).get("links",[])
                    if certified else closed_links(db,task))
        if snapshot is not None:
            links = []
            files = {}
            for stored in snapshot:
                link = {key:stored.get(key) for key in (
                    "id","item","material","path","quantity","weight","unit","valid_revision",
                    "name","class","state","revision","supplier","model","maker")}
                path, grams = _link_usage(link)
                link["path"] = link["path"] if path is not None else None
                link["grams"] = grams
                links.append(link)
                for report in stored.get("reports",{}).values():
                    files[report["id"]] = {key:report.get(key) for key in (
                        "id","number","filename","kind","issued","expires")}
                    files[report["id"]].update(material=link["material"],revision=link["revision"])
            total = _weight_total([link["grams"] for link in links])
            for link in links:
                link["percent"] = round(100 * (link["grams"] / total),4) if total else None
            return dict(links=links,reports=list(files.values()),item_weight_g=total,
                        links_caption="认证结案时的关联材料及使用重量",
                        report_caption="认证结案时的报告",evidence_source="certification_snapshot")
    files = rows(db,"""select e.id,e.material,e.revision,e.kind,e.number,e.filename,e.issued,e.expires
                  from evidence e join material m on m.id=e.material and m.revision=e.revision
                  where m.supplier=? and exists(select 1 from link l where l.item=? and l.material=e.material)
                  order by e.material,e.kind,e.id""",task["supplier"],task["item"])
    for report in files:
        report["expires"] = effective_expiry(report)
    catalog = catalog_links(db,task["item"],task["supplier"])
    links, total = catalog["links"], catalog["total_g"]
    if task["state"]=="CLOSED":
        return dict(links=links,reports=files,item_weight_g=total,
                    links_caption="当前关联材料及使用重量（历史结案未保存快照）",
                    report_caption="当前关联报告（历史结案未保存快照）",evidence_source="legacy_current")
    return dict(links=links,reports=files,item_weight_g=total,links_caption="关联均质材料及使用重量",
                report_caption="当前关联材料的报告",evidence_source="current")


def material_approval_blockers(db, task, links=None):
    """Hard prerequisites, independent of the employee's A18 judgement."""
    from flow_review_archive import submitted_material_versions
    from core import Problem
    item = task["item"] or "未填写"
    if links is None:
        links = catalog_links(db, task["item"], task["supplier"])["links"]
    blockers = []
    submitted = None
    # Old local fixtures can close an OPEN task without a submission. Real
    # reviews must still match the placements and revisions originally sent.
    if task["state"] == "REVIEW":
        try:
            submitted = submitted_material_versions(db, task)
        except (Problem, KeyError, TypeError, json.JSONDecodeError):
            blockers.append(f"料号 {item} 无法核实本轮均质材料送审归档，请退回供应商重新送审")
    if not links and not submitted:
        blockers.append(f"料号 {item} 缺少本供应商的均质材料关联，请退回供应商补充")
    for link in links:
        mid, rev = link["material"], link["revision"]
        prefix = f"料号 {item} 的均质材料 {mid}"
        label = f"{prefix}（第 {rev} 版）"
        if submitted is not None:
            sent = submitted.pop((link["id"], mid), None)
            if sent is None:
                blockers.append(label+"不在本轮送审关联中，请退回供应商重新送审")
                continue
            if sent != rev:
                blockers.append(f"{prefix}（送审第 {sent} 版，当前第 {rev} 版）版本已变化，请退回供应商重新送审")
                continue
        if link["state"] == "REVIEW":
            blockers.append(label+"待审核，请先审核通过该均质材料")
        elif link["state"] != "PUBLISHED":
            blockers.append(label+"尚未提交或已被驳回，请供应商补正并重新送审")
        elif rev <= 0 or link["valid_revision"] != rev:
            blockers.append(label+"的关联版本未确认或不一致，请先复核使用位置和材料版本")
    for (_, mid), rev in (submitted or {}).items():
        blockers.append(f"料号 {item} 本轮的均质材料 {mid}（第 {rev} 版）关联缺失或供应商不符，请退回重新送审")
    return list(dict.fromkeys(blockers))


def require_material_approval(blockers):
    require(not blockers, "请先审核通过本轮全部均质材料。"+"；".join(blockers[:3]))


def first_stage_basis(db, task, customer):
    import hashlib
    from core import certification_basis, valid_certification_reports
    source=[task[k] or "" for k in ("item","supplier","mpn","brand")]
    basis=certification_basis(db,source,customer)
    if not basis or not valid_certification_reports(db,basis,{}):
        return None
    relations=rows(db,"select mpn,brand from relation where item=? and supplier=? and active=1 order by mpn,brand",*source[:2])
    master=one(db,"select active from supplier_master where code=?",source[1])
    return hashlib.sha256(js([basis,relations,master]).encode()).hexdigest()


def task_material_checks(db, task, customer, assessment=None, *, report_analysis=False):
    import hashlib
    from communications import SHANGHAI
    from core import assess, latest, verdict_for
    from reports import ROHS_KEYS
    from engineer_report import declared_readings
    require(task["kind"]!="环保调查","环保调查没有物料认证判据")
    require(isinstance(customer,str) and len(customer)<=200,"客户名称无效")
    if task["state"]=="REVIEW" and customer!=COMPANY:
        require(not one(db,"select 1 from standard where customer=? and version='A18' and active=1",COMPANY),
                "本轮物料认证仅适用公司 A18 规范")
    closed=one(db,"select approved_at,snapshot from task_certification where task_id=?",task["id"]) if task["state"]=="CLOSED" else None
    if task["state"]=="CLOSED" and not closed:
        archived=one(db,"select result from task_final_material_checks where task_id=?",task["id"])
        if archived:
            return json.loads(archived["result"])
    today=datetime.now(SHANGHAI).date().isoformat()
    stage=flow_review.stage(db,task) or {}
    round_token=stage.get("round_token")
    active_round=(task["id"],round_token) if task["state"]=="REVIEW" and round_token else None
    if closed:
        snapshot=json.loads(closed["snapshot"])
        links=snapshot["basis"]["links"]
        assessment=snapshot["assessment"]
        if assessment.get("first_stage_checks"):
            return assessment["first_stage_checks"]
        today=datetime.fromisoformat(closed["approved_at"]).astimezone(SHANGHAI).date().isoformat()
    else:
        links=catalog_links(db,task["item"],task["supplier"])["links"]
        assessment=assessment or assess(db,task["item"],customer,supplier=task["supplier"],review_round=active_round)
    from a17_bounds import cr6_nd_unit, nd_applications, nd_substances
    from a18_policy import CONTROLLED_VERSIONS, review_requirements
    from core import standards_for
    version=assessment["versions"].get(COMPANY)
    scoped=active_round and version in CONTROLLED_VERSIONS and not report_analysis
    rules=standards_for(db,customer)[0] if scoped else ()
    reviews={r["material"]:r for r in rows(db,"select * from task_a17_review where task_id=? and round_token=? and customer=? and standard_version=?",
            *active_round,customer,version)} if scoped else {}
    manual=assessment.get("material_decisions",{}) if closed else {row["material"]:row for row in rows(db,
        "select material,basis,decision,note,actor,decided_at from task_material_decision where task_id=? and round_token=? and customer=?",
        task["id"],round_token or "",customer)}
    by_material={}
    for link in links:
        mid=link["material"]
        if mid in by_material:
            continue
        revision=link["revision"]
        current_reports=link["reports"] if closed else latest(db,mid,revision)
        report=current_reports.get("TEST") or {}
        readings=declared_readings(report) or {}
        matches=[entry for entry in assessment["details"] if entry["material"]==mid]
        issues=[gap for gap in assessment["gaps"] if gap.startswith(mid+"：") or gap.startswith(mid+" 第 ")
                or gap.startswith("缺少已批准的标准版本")]
        state=("缺项" if not report.get("issued") or not report.get("expires") else "过期" if report["expires"]<today
               else "尚未生效" if report["issued"]>today else "有效")
        row={"material":mid,"revision":revision,"readings":{key:readings.get(key) for key in ROHS_KEYS},
            "number":report.get("number"),"expires":report.get("expires"),"evidence":report.get("id"),
            "details":matches,"gaps":issues,"report_state":state,"verdict":verdict_for(matches,issues)}
        if report_analysis:
            row.update(name=link["name"] or mid,material_class=link["class"])
        if (active_round or report_analysis) and assessment["versions"].get(COMPANY)=="A18":
            from engineer_report import TITLES, review_report
            report_reviews=[review_report(db,current_reports[kind],today) for kind in TITLES if kind in current_reports]
            row["engineer_reports"]=report_reviews
            for review_entry in report_reviews:
                for blocker in review_entry["blockers"]:
                    issues.append(f"{mid}：{TITLES[review_entry['kind']]} {review_entry['number'] or ''} · {blocker}")
            row["verdict"]=verdict_for(matches,issues)
        if scoped:
            review=reviews.get(mid)
            if review and (review["revision"]!=revision or review["report_sha"]!=report.get("sha")):
                review=None
            record={**review,"nd_bounds":json.loads(review["nd_bounds"])} if review else None
            if record:
                record.pop("standard_version",None)  # Already carried by the card; retain signed A17 basis shape.
                if version=="A18":
                    record["scope_checks"]=json.loads(record["scope_checks"])
                else:
                    record.pop("scope_checks",None)
            row["a17_review"]=dict(required=True,version=version,record=record,nd_substances=nd_substances(readings),
                                   requirements=review_requirements(version,link["class"]))
        basis_data=[row,assessment["versions"]]
        if report_analysis:
            basis_data.extend([current_reports,rows(db,
                "select cas,ppm from composition where material=? and revision=? order by cas",mid,revision),
                other_component_lines(db,mid,revision)])
        basis=json.dumps(basis_data,sort_keys=True,ensure_ascii=False)
        row["basis"]=hashlib.sha256(basis.encode()).hexdigest()
        if scoped:
            # Form options are derived display data, not part of a previously signed basis.
            unit=cr6_nd_unit(db,report,readings)
            applicable,notes=nd_applications(rules,link["class"],readings,unit)
            row["a17_review"].update(nd_by_application=applicable,cr6_nd_unit=unit,nd_unit_notes=notes)
            if version=="A18":
                from a18_policy import composition_checks, required_scopes
                composition={part["cas"]:part["ppm"] for part in rows(db,
                             "select cas,ppm from composition where material=? and revision=?",mid,revision)}
                row["a17_review"]["scope_by_application"]={purpose:required_scopes(
                    composition_checks(composition,link["class"],purpose,{},mid,revision)) for purpose in applicable}
        review=manual.get(mid)
        row["manual"]=review if review and (closed or review["basis"]==row["basis"]) else None
        by_material[mid]=row
    complete=bool(by_material) and all(row["manual"] and row["manual"]["decision"]=="确认" for row in by_material.values())
    outcome="PENDING" if task["state"]=="REVIEW" and not complete and assessment["verdict"]=="PASS" else assessment["verdict"]
    result={"materials":list(by_material.values()),"verdict":outcome,"gaps":assessment["gaps"],
            "customer":assessment["customer"],"versions":assessment["versions"],"snapshot":bool(closed),"round_token":round_token}
    if task["state"]=="REVIEW":
        result["material_blockers"]=material_approval_blockers(db,task,links)
        if result["material_blockers"] and result["verdict"]=="PASS":
            result["verdict"]="PENDING"
    if report_analysis:
        from review_insights import material_progress
        result["material_progress"]=material_progress(links)
        result["structure_basis"]=hashlib.sha256(js(links).encode()).hexdigest()
    return result


def save_material_decision(db,task,customer,user,data):
    require(task["state"]=="REVIEW","仅可核对待审核流程")
    active=flow_review.check_round(db,task,data,user["name"])
    require(active.get("reviewer")==user["name"] and active.get("round_token")==data.get("expected_round"),
            "请先开始审核并刷新材料判据")
    checks=task_material_checks(db,task,customer)
    card=next((row for row in checks["materials"] if row["material"]==data.get("material")),None)
    require(card and card["basis"]==data.get("basis"),"材料或规则已变化，请刷新后重新核对")
    decision=data.get("decision")
    require(decision in ("确认","需补正"),"请选择材料核对结论")
    if decision=="确认":
        require_material_approval(checks["material_blockers"])
    note=data.get("note","")
    require(isinstance(note,str) and len(note)<=2000 and (decision=="确认" or note.strip()),"请填写补正说明（不超过 2000 字）")
    require(decision!="确认" or card["verdict"]=="PASS","本材料仍有缺项或不符合标准，请核对或记录需补正")
    if decision=="确认" and any(r["needs_note"] for r in card.get("engineer_reports",[])):
        require(note.strip(),"请记录如何核实报告差异及对应原件页码，再确认本材料")
    db.execute("""insert into task_material_decision(task_id,round_token,customer,material,basis,decision,note,actor,decided_at)
                  values(?,?,?,?,?,?,?,?,?) on conflict(task_id,round_token,customer,material) do update set
                  basis=excluded.basis,decision=excluded.decision,note=excluded.note,actor=excluded.actor,decided_at=excluded.decided_at""",
               (task["id"],active["round_token"],customer,card["material"],card["basis"],decision,note.strip(),user["name"],utc_now()))
    audit(db,user["name"],"逐项核对认证材料",{"task_id":task["id"],"material":card["material"],"decision":decision,"note":note.strip()})
    from a18_policy import CONTROLLED_VERSIONS
    from core import assess
    if checks["versions"].get(COMPANY) not in CONTROLLED_VERSIONS:
        return task_material_checks(db,task,customer)
    key=(task["id"],active["round_token"],customer)
    db.execute("delete from task_first_stage_approval where task_id=? and round_token=? and customer=?",key)
    assessment=assess(db,task["item"],customer,supplier=task["supplier"],review_round=key[:2])
    result=task_material_checks(db,task,customer,assessment)
    if result["verdict"]=="PASS":
        fingerprint=first_stage_basis(db,task,customer)
        require(fingerprint,"认证资料已变化，请刷新后重新确认")
        db.execute("insert into task_first_stage_approval(task_id,round_token,customer,fingerprint,assessment,checks) values(?,?,?,?,?,?)",
                   (*key,fingerprint,js(assessment),js(result)))
    return result


def task_detail(db, task, user):
    from supplier_learning import first_order_training_required
    task["submitted_at_local"]=local_minute(task.get("submitted_at"))
    info = one(db, "select description from item where code=?", task["item"])
    evidence = task_evidence_context(db,task)
    editable_links = can_unlink(db,task,user)
    if editable_links:
        _tag_weight_rows(evidence["links"])
    controls = {}
    if task["kind"] != "环保调查":
        from weighing_photo import photo
        evidence.update(weighing_photo=photo(db,task["id"]),weighing_photo_required=task["state"]=="OPEN")
        master = one(db,"select active from supplier_master where code=?",task["supplier"])
        today_iso = date.today().isoformat()
        from core import production_source_sql
        counts = one(db, f"""select
            sum(case when nullif(trim(t.due),'')<? then 1 else 0 end) as overdue,
            sum(case when nullif(trim(t.due),'') is null then 1 else 0 end) as unknown_due
            from task t where t.supplier=? and t.state in ('OPEN','REVIEW') and t.kind<>'环保调查'
            and t.account_hold=0 and {production_source_sql('t')}""", today_iso, task["supplier"]) or {}
        overdue_n = counts.get("overdue") or 0
        unknown_n = counts.get("unknown_due") or 0
        frozen = bool(one(db, "select 1 from gate where supplier=? and frozen=1", task["supplier"]))
        grants = {r["action"]: r["until_day"] for r in rows(db, """select action, max(until_day) as until_day
            from exception_grant where supplier=? and action in ('purchase','promise') and until_day>=?
            group by action""", task["supplier"], today_iso)}
        for action in ("purchase","promise"):
            until = grants.get(action)
            gate_allowed = bool(until) or not (overdue_n or unknown_n or frozen)
            controls[action] = {"allowed":bool(master and master["active"] and gate_allowed),
                                "supplier_status":"停用" if master and not master["active"] else "" if master else "尚未同步",
                                "frozen":frozen,
                                "overdue":overdue_n,"unknown_due":unknown_n,
                                "exception_until":until}
    nodes = task_flow_events(db,task)
    if user["role"]=="supplier":
        hide_internal_actors(nodes,user)
    flow_records = [{key:entry[key] for key in ("occurred_at","node","result","actor","note")}
                    for entry in nodes if entry["result"]]
    for shown, source in zip(flow_records,(entry for entry in nodes if entry["result"])):
        shown["occurred_at_local"]=local_minute(shown["occurred_at"])
        if source.get("automatic"):
            shown["automatic"]=True
        if source.get("versions"):
            shown["versions"]=source["versions"]
    if user["role"] in ("reviewer","reader") and not user.get("supplier"):
        from iam_auth import attach_actor_names
        attach_actor_names(db,nodes,flow_records)
    attachments = []
    reply_files = []
    reply_rounds = []
    if task["kind"] == "环保调查":
        for entry in rows(db, """select f.filename,f.sha,f.byte_size from survey_attachment f
                                join survey_task s on s.batch_id=f.batch_id where s.task_id=?
                                order by f.filename,f.sha""", task["id"]):
            query = urlencode({"name":entry["filename"]})
            attachments.append({"filename":entry["filename"],"size":entry["byte_size"],
                                "url":f"/api/tasks/{task['id']}/files/{entry['sha']}?{query}"})
        reply_rounds=rows(db,"""select round_number as round,submitted_at,actor,response,correction_note
                              from survey_reply_submission where task_id=? order by round_number desc""", task["id"])
        for entry in reply_rounds:
            entry["submitted_at_local"]=local_minute(entry["submitted_at"])
        rounds={entry["round"]:entry for entry in reply_rounds}
        for f in rows(db,"""select round_number as round,sha,filename,byte_size as size from survey_reply_attachment
                            where task_id=? order by round_number desc,filename,sha""", task["id"]):
            submission=rounds[f["round"]]
            query=urlencode({"name":f["filename"]})
            reply_files.append({**f,"submitted_at":submission["submitted_at"],"submitted_at_local":submission["submitted_at_local"],
                              "current":f["round"]==reply_rounds[0]["round"],
                              "url":f"/api/tasks/{task['id']}/replies/{f['round']}/files/{f['sha']}?{query}"})
    return dict(task=task, description=info["description"] if info else "", **evidence,
                training_required=bool(task["kind"]!="环保调查" and task["state"]=="OPEN" and user["role"]=="supplier"
                                       and first_order_training_required(db,user)),
                rectification=flow_review.case_info(db,task,internal=user["role"]!="supplier"),review_stage=flow_review.stage(db,task,internal=user["role"]!="supplier"),
                survey_attachments=attachments,survey_reply_attachments=reply_files,survey_reply_rounds=reply_rounds,
                nodes=nodes, flow_records=flow_records, controls=controls, can_unlink=editable_links,
                activity=rows(db, """select action,actor,occurred_at from task_activity
                                    where task_id=? order by occurred_at,action""", task["id"]))


def active_announcements(db, all_status=False, supplier_account=None):
    from communications import announcement_deadline, announcement_months, attachment_metadata
    condition = (""" where not exists(select 1 from announcement_archive a
                     where a.announcement_id=announcement.id and a.revision=announcement.updated_at)"""
                 if all_status else " where published_at is not null")
    entries = rows(db, "select * from announcement" + condition + " order by updated_at desc,id desc")
    months = announcement_months(db)
    now = datetime.now(timezone.utc)
    receipts = {row["announcement_id"]: row["revision"] for row in rows(db,
        "select announcement_id,revision from announcement_receipt where account_name=?", supplier_account)} if supplier_account else {}
    result = []
    for note in entries:
        deadline = announcement_deadline(note["published_at"], months)
        if deadline and deadline <= now:
            continue
        note["expires_at"] = deadline.isoformat() if deadline else None
        if supplier_account:
            note.pop("author",None)
            note["unread"] = receipts.get(note["id"]) != note["updated_at"]
        result.append(note)
    attachment_metadata(db, result)
    return result


def contact_confirmation(db, supplier, today=None, *, account_name=None):
    from communications import SHANGHAI, SUPPLIER_ROLES, contact_fields
    from core import Problem
    today = today or datetime.now(SHANGHAI).date()
    saved=set()
    for contact in rows(db,"select role,name,email,phone from supplier_role_contact where supplier=?",supplier):
        try:
            contact_fields(contact)
        except Problem:
            continue
        saved.add(contact["role"])
    latest=one(db,"select actor,peer,at_time from contact_confirmation_event where supplier=? order by at_time desc,id desc limit 1",supplier) or {}
    policy=one(db,"select first_contacts from supplier_password_policy where name=?",account_name or supplier)
    status={"missing_roles":[role for role in SUPPLIER_ROLES if role not in saved],"actor":latest.get("actor"),"peer":latest.get("peer"),
            "first_required":bool(policy and policy["first_contacts"])}
    check = one(db, "select confirmed_on from supplier_contact_check where supplier=?", supplier)
    if not check:
        return {**status,"last_confirmed_at": latest.get("at_time"), "next_due_on": today.isoformat(), "due": True}
    last = (datetime.fromisoformat(latest["at_time"]).astimezone(SHANGHAI).date()
            if latest.get("at_time") else date.fromisoformat(check["confirmed_on"]))
    year, month = divmod(last.year * 12 + last.month - 1 + 3, 12)
    month += 1
    next_due = date(year, month, min(last.day, calendar.monthrange(year, month)[1]))
    return {**status,"last_confirmed_at": latest.get("at_time") or last.isoformat(), "next_due_on": next_due.isoformat(), "due": today >= next_due or bool(status["missing_roles"])}


def confirm_contact(db, user, peer=""):
    from communications import SHANGHAI
    require(user["role"] == "supplier", "仅供应商可确认联系方式")
    supplier = user["supplier"]
    now=utc_now()
    local_day=datetime.fromisoformat(now).astimezone(SHANGHAI).date()
    missing=contact_confirmation(db,supplier,local_day)["missing_roles"]
    require(not missing,"请先保存三组负责人资料，还缺："+"、".join("环保部门负责人" if role=="公司负责人" else role for role in missing))
    db.execute("""insert into supplier_contact_check(supplier,confirmed_on) values(?,?)
                  on conflict(supplier) do update set confirmed_on=excluded.confirmed_on""",
               (supplier, local_day.isoformat()))
    import secrets
    db.execute("insert into contact_confirmation_event(id,supplier,actor,at_time,peer) values(?,?,?,?,?)",
               (secrets.token_hex(12),supplier,user["name"],now,peer))
    audit(db, user["name"], "确认供应商联系方式", {"supplier": supplier,"ip":peer})
    db.execute("update supplier_password_policy set first_contacts=0 where name=?",(user["name"],))
    pending = one(db, "select addresses from supplier_onboarding_pending where supplier=?", supplier)
    if pending:
        try:
            state = json.loads(pending["addresses"]).get("state")
        except (TypeError, ValueError):
            state = None
        if state in ("sent", "retry", "uncertain"):
            db.execute("delete from supplier_onboarding_pending where supplier=?", (supplier,))
    return contact_confirmation(db, supplier,local_day,account_name=user["name"])


def reply(db, data, user):
    from communications import attachment_uploads
    require(user["role"] == "supplier", "请由供应商反馈调查")
    task = task_for(db, int(data["task_id"]), user)
    require(task and task["kind"] == "环保调查" and task["state"] in ("OPEN","REVIEW") and task["received"],
            "请先签收待反馈的调查任务")
    response=data.get("response","")
    note=data.get("correction_note","")
    require(isinstance(response,str) and len(response)<=12000,"调查反馈最多 12000 字")
    require(isinstance(note,str) and len(note)<=4000,"整改说明最多 4000 字")
    response=response.strip()
    uploads={(name,sha):content for name,sha,content in attachment_uploads(data.get("attachments",[]),"调查反馈")}
    require(all(uploads.values()),"调查反馈附件不能为空文件")
    require(response or uploads,"请填写调查反馈或上传反馈附件")
    previous=one(db,"""select round_number,response,correction_note from survey_reply_submission where task_id=?
                       order by round_number desc limit 1""",task["id"])
    if task["state"]=="REVIEW":
        require(previous and previous["response"]==response and previous["correction_note"]==note.strip(),
                "本轮调查已送审，请刷新任务查看反馈")
        saved=rows(db,"select filename,sha from survey_reply_attachment where task_id=? and round_number=?",task["id"],previous["round_number"])
        require(set(uploads)=={(r["filename"],r["sha"]) for r in saved},"本轮调查附件已送审，请刷新任务查看反馈")
        return {"task_id":task["id"],"state":"REVIEW","round":previous["round_number"]}
    # Include historical text-only submissions recorded before attachment support.
    number=previous["round_number"]+1 if previous else 1+sum(
        e["action"]=="提交调查审核" for e in task_flow_events(db,task))
    db.execute("insert into survey_reply_submission(task_id,round_number,response,correction_note,actor,submitted_at) values(?,?,?,?,?,?)",
               (task["id"],number,response,note.strip(),user["name"],utc_now()))
    if uploads:
        db.executemany("insert into survey_reply_attachment(task_id,round_number,sha,filename,byte_size,content) values(?,?,?,?,?,?)",
                       [(task["id"],number,sha,name,len(content),content) for (name,sha),content in uploads.items()])
    db.execute("update survey_task set survey_response=? where task_id=?", (response, task["id"]))
    flow_review.resubmit(db,{**task,"survey_response":response},data,legacy_return=bool(user.get("require_rohs10") and task.get("review_note")))
    db.execute("update task set state='REVIEW' where id=?", (task["id"],))
    record_activity(db, task, "提交调查反馈", user)
    audit(db, user["name"], "提交调查反馈", {"task_id": task["id"], "submission_note": note or response or f"提交 {len(uploads)} 个反馈附件",
                                       "round":number,"attachment_count":len(uploads)})
    return {"task_id": task["id"], "state": "REVIEW","round":number}


def submit_certification(db, data, user):
    require(user["role"] == "supplier", "请由供应商提交认证")
    task = task_for(db, int(data["task_id"]), user)
    require(task and task["kind"] != "环保调查" and task["received"],
            "请先签收待提交的认证任务")
    feedback = data.get("response", "")
    require(isinstance(feedback,str) and len(feedback) <= 12000, "反馈说明最多 12000 字")
    feedback = feedback.strip()
    if task["state"] == "REVIEW":
        submitted = one(db, "select feedback from task_submission where task_id=?", task["id"])
        require(submitted is not None and submitted["feedback"] == feedback,
                "该任务已提交审核。如需修改反馈，请联系审核员退回后补充。")
        return {"task_id": task["id"], "state": "REVIEW"}
    require(task["state"] == "OPEN", "该任务已办理，请查看任务状态")
    links = catalog_links(db, task["item"], task["supplier"])["links"]
    require(links, "请先从均质库关联本物料使用的均质材料")
    missing_weights = list(dict.fromkeys(link["material"] for link in links if not link["grams"]))
    pending = list(dict.fromkeys(link["material"] for link in links if link["state"] not in ("REVIEW","PUBLISHED")))
    issues = []
    if missing_weights:
        issues.append("请核对以下均质材料的重量、单位、数量和子部件用量：" + "、".join(missing_weights[:10]))
    if pending:
        issues.append("以下均质材料尚未提交审核或已被驳回，请先在均质库提交或补正后重提：" + "、".join(pending[:10]))
    require(not issues, "。".join(issues))
    flow_review.resubmit(db,{**task,"supplier_feedback":feedback},data,legacy_return=bool(user.get("require_rohs10") and task.get("review_note")))
    from supplier_learning import require_first_order_training
    require_first_order_training(db,user)
    from weighing_photo import require_photo
    current_photo=require_photo(db,task["id"])
    if "weighing_photo_sha" in data:
        require(data["weighing_photo_sha"]==current_photo["sha"],"物料称重照片已更新，请刷新页面后核对。")
    db.execute("""insert into task_submission(task_id,feedback,submitted_at) values(?,?,?)
                  on conflict(task_id) do update set feedback=excluded.feedback,submitted_at=excluded.submitted_at""",
               (task["id"], feedback, utc_now()))
    db.execute("update task set state='REVIEW' where id=?", (task["id"],))
    flow_review.align_certification_reviews(db,task["supplier"])
    flow_review.capture(db,task,"submit",user["name"],note=data.get("correction_note"))
    record_activity(db, task, "提交认证审核", user)
    audit(db, user["name"], "提交认证审核", {"task_id": task["id"], "submission_note": data.get("correction_note") or feedback})
    return {"task_id": task["id"], "state": "REVIEW"}


def association_review_open(db, item, supplier, except_task_id=None):
    # Associations belong to the item and supplier across product variants.
    return one(db, """select 1 from task where item=? and supplier=? and state='REVIEW'
                      and kind<>'环保调查' and id<>? limit 1""",item,supplier,except_task_id or 0) is not None


def edit_certification(db, data, user):
    require(user["role"] == "supplier", "仅供应商可编辑本厂认证任务")
    task_id = data.get("task_id")
    require(type(task_id) is int and 0 < task_id < 2**63, "任务编号无效")
    task = task_for(db, task_id, user)
    require(task and task["item"] and task["kind"] != "环保调查" and task["received"]
            and task["state"] in ("OPEN", "REVIEW"), "该认证任务当前不可编辑")
    require(not association_review_open(db, task["item"], task["supplier"], task_id),
            "此物料的另一条认证流程正在审核，请先处理该流程再调整关联")
    if task["state"] == "REVIEW":
        flow_review.withdraw(db,task,data,user)
    return {"task_id":task_id,"state":"OPEN"}


def can_unlink(db, task, user):
    if not (user["role"] == "supplier" and task and task["item"] and task["kind"] != "环保调查"
            and task["state"] == "OPEN" and task["received"]):
        return False
    return not association_review_open(db,task["item"],task["supplier"])


def _tag_weight_rows(links):
    # Bind each edit to the exact position, units and revision the supplier saw.
    for link in links:
        if link["unit"] in UNITS and link["valid_revision"] >= 0:
            shape = [link[k] for k in ("id","item","material","path","quantity","unit","weight",
                                       "valid_revision","revision","state")]
            link["weight_version"] = hashlib.sha256(js(shape).encode()).hexdigest()


def save_task_weights(db, data, user):
    """Change only usage weights. The material itself may already be in review."""
    require(user["role"] == "supplier", "仅供应商可修改本厂任务的使用重量")
    task_id = data.get("task_id")
    require(type(task_id) is int and 0 < task_id < 2**63, "任务编号无效")
    task = task_for(db,task_id,user)
    require(can_unlink(db,task,user), "请从本厂已签收、可办理且无并行审核的认证任务修改重量")
    changes = data.get("changes")
    catalog = catalog_links(db,task["item"],task["supplier"])
    _tag_weight_rows(catalog["links"])
    available = {r["id"]:r for r in catalog["links"]}
    require(isinstance(changes,list) and 0 < len(changes) <= len(available), "请核对待修改的材料关联")
    updates = []
    for change in changes:
        require(isinstance(change,dict) and set(change)=={"link_id","weight_version","total"},
                "请只填写本次使用总重量")
        key = change["link_id"]
        row = available.pop(key,None) if type(key) is int else None
        require(row and row.get("weight_version") and row["weight_version"] == change["weight_version"],
                "材料关联已变化，请刷新后重新核对重量。")
        total = number(change["total"],True)
        # Existing multi-level links store unit weight, not the total displayed.
        # Never flatten the path or count the component multipliers a second time.
        _, factor = _link_usage({**row, "weight":1, "unit":"g"})
        require(factor, "请检查关联位置的部件数量")
        unit_weight = number(float(Decimal(str(total))/Decimal(str(factor))),True)
        grams = _link_usage({**row,"weight":unit_weight})[1]
        require(grams and math.isclose(grams/UNITS[row["unit"]], total, rel_tol=1e-14),
                "重量超出可保存范围，请核对数值和单位。")
        if row["weight"] is not None and math.isclose(row["weight"],unit_weight,rel_tol=1e-15):
            continue
        approval = 0 if row["state"]=="PUBLISHED" else row["valid_revision"]
        updates.append((key,unit_weight,approval))
    for key,weight,approval in updates:
        previous = one(db,"select * from link where id=?",key)
        db.execute("update link set weight=?,valid_revision=? where id=?", (weight,approval,key))
        capture_link(db,key,previous,user["name"],"修改使用重量")
    if updates:
        if task.get("supplier") and any(approval==0 for _,_,approval in updates):
            # Changed usage of a published revision is no longer an approved
            # supplier reference until its link is confirmed again.
            flow_review.align_certification_reviews(db,task["supplier"])
        audit(db,user["name"],"修改任务使用重量",
              {"task_id":task_id,"item":task["item"],"link_ids":[u[0] for u in updates]})
        catalog = catalog_links(db,task["item"],task["supplier"])
        _tag_weight_rows(catalog["links"])
    return dict(updated=len(updates),links=catalog["links"],item_weight_g=catalog["total_g"])


def detach_task_material(db, data, user):
    require(user["role"] == "supplier", "仅供应商可删除本厂任务的材料关联")
    task_id, link_id = data.get("task_id"), data.get("link_id")
    require(type(task_id) is int and type(link_id) is int and 0 < task_id < 2**63 and 0 < link_id < 2**63,
            "任务编号或关联编号无效")
    task = task_for(db, task_id, user)
    require(can_unlink(db, task, user), "请从本厂已签收、可办理且无并行审核的认证任务删除关联")
    link = one(db, """select l.* from link l join material m on m.id=l.material
                      where l.id=? and l.item=? and m.supplier=?""", link_id, task["item"], task["supplier"])
    if link is None:
        return {"removed": False}
    db.execute("delete from link where id=?", (link_id,))
    material = one(db,"select id,revision,state,supplier from material where id=?",link["material"])
    flow_review.sync_linked_reviewers(db,[material])
    capture_link(db, link_id, link, user["name"], "删除材料关联")
    audit(db, user["name"], "删除任务材料关联",
          {"task_id":task_id, "link_id":link_id, "item":link["item"], "material":link["material"]})
    return {"removed": True}


def workspace(db, manage, manage_users, section=None, *, paged=False):
    from communications import announcement_months
    require(section in (None,"home","settings","notices","suppliers","surveys"), "管理栏目无效")
    result = dict(
        can_manage=manage_users if section in ("settings","notices") else manage,
        can_manage_users=manage_users, can_manage_accounts=manage_users,
        announcements=active_announcements(db, all_status=manage_users and section!="home") if section in (None,"home","notices") else [],
        announcement_retention_months=announcement_months(db) if section in (None,"settings") else None,
        reminder_policies=rows(db, "select * from reminder_policy order by kind") if section in (None,"settings") else [],
        survey_batches=rows(db, """select b.id,b.title,b.prompt,b.due,b.created_at,
                  count(t.id) as task_count,
                  sum(case when t.state='OPEN' then 1 else 0 end) as open_count,
                  sum(case when t.state='REVIEW' then 1 else 0 end) as review_count,
                  sum(case when t.state='CLOSED' then 1 else 0 end) as closed_count
                  from survey_batch b left join survey_task s on s.batch_id=b.id
                  left join task t on t.id=s.task_id
                  group by b.id,b.title,b.prompt,b.due,b.created_at order by b.id desc""") if section in (None,"surveys") else [],
        users=rows(db, """select a.name,a.role,a.enabled,n.display_name,n.name_source,
                                 exists(select 1 from employee_administrator g where g.account_name=a.name) as granted,
                                 d.display_name directory_name from account a
                          left join employee_display n on n.account_name=a.name
                          left join iam_directory_account d on d.account_no=substr(a.name,5)
                          where a.name like 'iam:%' and a.role in ('reader','reviewer') and a.supplier='' order by a.name""") if manage_users and section in (None,"settings") else [],
        supplier_accounts=rows(db, """select a.name,a.supplier,a.enabled,r.email as recovery_email from account a
                                     left join supplier_recovery_mailbox r on r.supplier=a.supplier
                                     where a.role='supplier' and a.name=a.supplier order by a.name""") if manage_users and not paged and section in (None,"suppliers") else [],
        supplier_confirmations=rows(db, "select supplier,confirmed_on from supplier_contact_check") if manage and not paged and section in (None,"suppliers") else [],
    )
    protected_accounts=iam_admins() if result["users"] else ()
    for user in result["users"]:
        user["can_edit"]=user["name"] not in protected_accounts
        user["is_admin"]=bool(user.pop("granted") or not user["can_edit"])
        directory_name=(user.pop("directory_name") or "").strip()
        if directory_name and directory_name.casefold() not in (user["name"].casefold(),user["name"][4:].casefold()):
            user.update(display_name=directory_name,name_source="iam")
    return result


def create_survey(db, data, actor):
    from communications import attachment_uploads
    from core import business_mail_contacts_for

    title = text_field(data, "title", 150)
    prompt = text_field(data, "prompt", 12000)
    due = day(string(data, "due"))
    today = date.today().isoformat()
    require(due >= today, "调查截止日期不可早于今天")
    suppliers = data.get("suppliers")
    require(isinstance(suppliers, list) and suppliers and
            all(isinstance(code, str) and code for code in suppliers), "请选择有效供应商")
    suppliers = list(dict.fromkeys(suppliers))
    from erp_catalog import business_supplier_filter
    # An internal test recipient may only be selected by itself, never alongside real firms.
    single_test = len(suppliers)==1 and suppliers[0].upper().startswith("QA-")
    rule = business_supplier_filter("s", db, include_test=single_test)
    active = {row["code"] for row in rows(db, f"select s.code from supplier_master s where {rule}")}
    for code in suppliers:
        require(code in active, f"供应商 {code} 无效或已停用，或不在业务供应商名录内，请重新选择")
    batch_id = db.execute("insert into survey_batch(title,prompt,due,created_at,author) values(?,?,?,?,?)",
                          (title, prompt, due, utc_now(), actor)).lastrowid
    for filename, sha, content in attachment_uploads(data.get("new_attachments", []), "调查"):
        db.execute("""insert into survey_attachment(batch_id,sha,filename,byte_size,content)
                      values(?,?,?,?,?) on conflict(batch_id,sha,filename) do nothing""",
                   (batch_id,sha,filename,len(content),content))
    for start in range(0,len(suppliers),200):
        group=suppliers[start:start+200]
        values=",".join(["(?,'环保调查',?,?,?)"]*len(group))
        tasks=rows(db,"insert into task(supplier,kind,reason,issued,due) values "+values+" returning id,supplier",
                   *(value for code in group for value in (code,title,today,due)))
        db.executemany("insert into survey_task(task_id,batch_id) values(?,?)",[(t["id"],batch_id) for t in tasks])
        contacts=business_mail_contacts_for(db,group)
        notices=[]
        for task in tasks:
            entries=contacts.get(task["supplier"],[])
            recipients=[c["email"] for c in entries if c["enabled"]]
            status="待投递" if recipients else "已关闭邮件推送" if entries else "缺联系人"
            notices.extend((str(task["id"]),email,status) for email in recipients or [""])
        db.executemany("insert into notice(kind,ref,recipient,status) values('任务下发',?,?,?)",notices)
    audit(db, actor, "下发环保调查", {"batch_id": batch_id, "suppliers": suppliers})
    return {"id": batch_id, "task_count": len(suppliers)}


def manual_issue(db, data, actor):
    item, supplier, mpn, brand, reason = (string(data, key) for key in ("item", "supplier", "mpn", "brand", "reason"))
    source = one(db, """select r.active,r.exempt,s.active as supplier_active
                        from relation r left join supplier_master s on s.code=r.supplier
                        where r.item=? and r.supplier=? and r.mpn=? and r.brand=?""", item, supplier, mpn, brand)
    require(source and source["active"] and source["supplier_active"] != 0, "请先选择有效的物料、厂家型号和供应商关系")
    require(not source["exempt"], "该供货来源免认证，不能补发")
    require(not one(db,"select 1 from gate where supplier=? and frozen=1",supplier), "供应商已冻结，不能补发")
    previous = pending_source_task(db, (item, supplier, mpn, brand))
    if previous:
        return {"task_id": previous["id"], "existing": True}
    task_id = task_new(db, item, supplier, "首次认证", reason, {"mpn": mpn, "brand": brand})
    db.execute("update task set issue_source='manual' where id=?", (task_id,))
    audit(db, actor, "手动补发认证", {"task_id": task_id, "item": item, "supplier": supplier, "reason": reason})
    return {"task_id": task_id, "existing": False}


def admin_action(db, action, data, user, password_hash, manage_users=False, protected_users=()):
    actor = user["name"]
    if action == "announcement_retention":
        from communications import save_announcement_retention
        return save_announcement_retention(db, data, actor)
    if action == "company_contact":
        from communications import save_company_contact
        return save_company_contact(db,data,actor)
    if action == "survey":
        return create_survey(db, data, actor)
    if action == "manual_issue":
        return manual_issue(db, data, actor)
    if action == "announcement":
        title, content = text_field(data, "title", 150), text_field(data, "content", 12000)
        published = data.get("published")
        require(type(published) is bool, "请选择公告发布状态")
        email_requested=data.get("email_suppliers",False)
        require(type(email_requested) is bool and (published or not email_requested), "邮件提醒仅可在发布时选择")
        was_published=False
        stamp = utc_now()
        if data.get("id"):
            ident = int(data["id"])
            from communications import archive_announcement, announcement_deadline, announcement_months
            previous=one(db,"""select published_at,updated_at from announcement where id=? and not exists(
                select 1 from announcement_archive a where a.announcement_id=announcement.id
                and a.revision=announcement.updated_at)""",ident)
            require(previous, "公告不存在或已归档，请刷新列表")
            # Writers and receipts hold the same transaction lock. Keep each
            # revision distinct even on clock rollback or a coarse host clock.
            require("revision" not in data or data["revision"]==previous["updated_at"],"公告已变更，请重新打开后再编辑")
            prior=audit_timestamp(previous["updated_at"])
            if prior and datetime.fromisoformat(stamp)<=prior:
                stamp=(prior+timedelta(microseconds=1)).isoformat(timespec="microseconds")
            was_published=bool(previous["published_at"])
            if was_published:
                now=datetime.now(timezone.utc)
                require(announcement_deadline(previous["published_at"],announcement_months(db))>now,
                        "公告已到期，请新建公告")
                archive_announcement(db,ident,"修订" if published else "撤下",actor,now)
            require(db.execute("""update announcement set title=?,content=?,author=?,updated_at=?,
                               published_at=case when ?=1 then coalesce(published_at,?) else null end where id=?""",
                               (title, content, actor, stamp, int(published), stamp, ident)).rowcount, "公告不存在")
        else:
            ident = db.execute("""insert into announcement(title,content,author,updated_at,published_at)
                                  values(?,?,?,?,?)""", (title, content, actor, stamp, stamp if published else None)).lastrowid
        from communications import queue_new_announcement, update_attachments
        update_attachments(db,ident,data)
        if published and email_requested and not was_published:
            queue_new_announcement(db,ident)
        audit(db, actor, "更新系统公告", {"id": ident, "published": published})
        return {"id": ident}
    if action == "reminder_policy":
        kind, lead, interval, enabled = (data.get(key) for key in ("kind", "lead_days", "interval_days", "enabled"))
        require(kind in ("task", "report") and type(lead) is int and 0 <= lead <= 365
                and type(interval) is int and 1 <= interval <= 365 and type(enabled) is bool, "提醒周期格式无效")
        db.execute("update reminder_policy set lead_days=?,interval_days=?,enabled=? where kind=?",
                   (lead, interval, int(enabled), kind))
        audit(db, actor, "设置提醒规则", {"kind": kind, "lead_days": lead, "interval_days": interval, "enabled": enabled})
        return {"saved": True}
    if action == "supplier_account":
        supplier, enabled = string(data, "supplier"), data.get("enabled")
        require(type(enabled) is bool, "请选择账号状态")
        master = one(db, "select active from supplier_master where code=?", supplier)
        require(master and not supplier.startswith("iam:"), "厂商代码未登记或不可用")
        account = one(db, "select name,role,supplier,enabled from account where name=?", supplier)
        require(not account or account["role"] == "supplier" and account["supplier"] == supplier, "厂商代码已被其他账号使用")
        require(master["active"] or (account and not enabled), "供应商已停用，不能开通或启用账号")
        password = data.get("password")
        from supplier_access import manage_recovery_mailbox
        manage_recovery_mailbox(db,supplier,data.get("recovery_email"))
        if not account and data.get("email_activation") is True:
            import secrets
            require(enabled and data.get("recovery_email"),"请先登记供应商的激活邮箱并启用账号")
            password=secrets.token_urlsafe(32)
        if not account or password:
            salt, digest = password_hash(password)
            db.execute("""insert into account(name,role,supplier,salt,digest,enabled)
                          values(?,'supplier',?,?,?,?) on conflict(name) do update
                          set salt=excluded.salt,digest=excluded.digest,enabled=excluded.enabled,
                          credential_version=account.credential_version+1""",
                       (supplier, supplier, salt, digest, int(enabled)))
        elif bool(account["enabled"]) != enabled:
            db.execute("update account set enabled=?,credential_version=credential_version+1 where name=?",
                       (int(enabled), supplier))
        if not enabled:
            db.execute("delete from auth_session where name in (select name from account where supplier=? and role='supplier')",(supplier,))
        audit(db, actor, "管理供应商账号", {"supplier": supplier, "enabled": enabled})
        return {"saved": True, "supplier": supplier}
    if action == "user_display":
        require(manage_users,"需要员工权限管理员补录姓名")
        name,display,expected=(data.get(k) for k in ("name","display_name","expected_name"))
        require(isinstance(name,str) and name.startswith("iam:") and
                one(db,"select 1 from account where name=? and supplier='' and role in ('reviewer','reader')",name),
                "请选择已登记的 IAM 员工账号")
        require(isinstance(display,str) and 0<len(display.strip())<=120 and display.strip().isprintable()
                and display.strip().casefold() not in (name.casefold(),name[4:].casefold()),"请填写员工的实际姓名")
        previous=one(db,"select display_name,name_source from employee_display where account_name=?",name) or {}
        directory=one(db,"select display_name from iam_directory_account where account_no=?",name[4:]) or {}
        directory_name=directory.get("display_name","").strip().casefold()
        require(not directory_name or directory_name in (name.casefold(),name[4:].casefold()),
                "此姓名由 IAM 同步，请通过 IAM 更新")
        require(previous.get("name_source")!="iam" or previous.get("display_name","").casefold() in (name.casefold(),name[4:].casefold()),
                "此姓名由 IAM 同步，请通过 IAM 更新")
        require(expected==previous.get("display_name"),"姓名已变更，请刷新后重新核对")
        db.execute("""insert into employee_display(account_name,display_name,name_source) values(?,?,'manual')
                   on conflict(account_name) do update set display_name=excluded.display_name,name_source='manual'""",
                   (name,display.strip()))
        audit(db,actor,"补录员工显示姓名",{"account":name,"previous_name":expected,"display_name":display.strip()})
        return {"saved":True}
    if action == "user_role":
        require(manage_users, "需要管理员权限")
        name, role, enabled = (data.get(key) for key in ("name", "role", "enabled"))
        require(isinstance(name, str) and name.startswith("iam:") and name != actor and name not in protected_users
                and role=="reviewer" and type(enabled) is bool, "请选择其他可管理的员工账号")
        was_admin=employee_administrator(db,name)
        # Older clients only change enabled. A stale editor must not undo a newer grant.
        grant=data.get("is_admin",was_admin)
        require(type(grant) is bool, "请选择员工权限")
        if "is_admin" in data:
            require(data.get("expected_admin") is was_admin, "员工权限已更新，请刷新后再操作")
        changed = db.execute("""update account set role=?,enabled=?,credential_version=credential_version+1
                               where name=? and supplier='' and role in ('reviewer','reader')""", (role, int(enabled), name)).rowcount
        require(changed == 1, "员工账号尚未登记")
        if enabled:
            from iam_auth import active_employee
            require(active_employee(db,name),"该员工尚未获 IAM 应用授权或已停用")
        if grant and not was_admin:
            require(enabled, "请先启用员工账号再授予管理员权限")
            db.execute("insert into employee_administrator(account_name) values(?)",(name,))
        elif was_admin and not grant:
            db.execute("delete from employee_administrator where account_name=?",(name,))
        db.execute("delete from auth_session where name=?",(name,))
        audit(db, actor, "管理员工权限", {"name": name, "role": role, "enabled": enabled,
                                     "previous_admin":was_admin, "is_admin":grant})
        return {"saved": True}
    if action == "survey_review":
        task = task_for(db, int(data["task_id"]), user)
        approved = data.get("approve")
        require(type(approved) is bool and task and task["kind"] == "环保调查" and task["state"] == "REVIEW",
                "调查任务当前不可审核")
        note = "" if approved and not data.get("reason") else text_field(data, "reason", 2000)
        if approved:
            flow_review.check_round(db,task,data,actor)
            flow_review.clear_stage(db,task)
        else:
            flow_review.return_case(db,task,data,user)
        state = "CLOSED" if approved else "OPEN"
        db.execute("update task set state=? where id=?", (state, task["id"]))
        db.execute("update survey_task set review_note=? where task_id=?", (note, task["id"]))
        if not approved:
            notify(db,"任务退回",f"{task['id']}@{utc_now()}",task["supplier"])
        audit(db, actor, "审核环保调查", {"task_id": task["id"], "approved": approved, "reason": note})
        return {"state": state}
    if action == "task_return":
        task = task_for(db, int(data["task_id"]), user)
        require(task and task["kind"]!="环保调查" and task["state"]=="REVIEW", "认证任务当前不可退回")
        if "expected_submission" in data:
            require(data["expected_submission"]==task["submitted_at"], "供应商已重新提交，请刷新流程后再审核")
        reason = text_field(data,"reason",2000)
        flow_review.return_case(db,task,data,user)
        # A legacy review can lack a submission timestamp. Retain the return note without inventing one.
        db.execute("""insert into task_submission(task_id,review_note,submitted_at) values(?,?,'')
                      on conflict(task_id) do update set review_note=excluded.review_note""",(task["id"],reason))
        db.execute("update task set state='OPEN' where id=?",(task["id"],))
        if task.get("supplier"):
            flow_review.align_certification_reviews(db,task["supplier"])
        notify(db,"任务退回",f"{task['id']}@{utc_now()}",task["supplier"])
        audit(db,actor,"退回认证任务",{"task_id":task["id"],"reason":reason})
        return {"state":"OPEN"}
    require(False, "未知管理操作")
