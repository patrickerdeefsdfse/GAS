import hashlib
import json
import math
import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from itertools import groupby
from pathlib import Path
from display_labels import display_label
from files import evidence_bytes, stored_file_bytes
from reports import effective_expiry, rohs_not_detected, test_key
from a18_policy import CONTROLLED_VERSIONS, applies_to as controlled_rule_applies
from a17_bounds import cr6_nd_unit, resolve_a17_nd

ROOT = Path(__file__).resolve().parent
COMPANY = "公司"
UNITS = {"mg": .001, "g": 1., "kg": 1000.}


class Problem(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise Problem(message)


def string(data, key):
    value = data.get(key)
    require(isinstance(value, str) and "\x00" not in value and 0 < len(value.strip()) <= 1000, "请填写有效的 " + key)
    return value.strip()


def number(value, positive=False, ceiling=1e12):
    require(isinstance(value, (int, float, str)) and not isinstance(value, bool), "数值格式无效")
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise Problem("数值格式无效") from exc
    require(math.isfinite(value) and 0 <= value <= ceiling and (not positive or value > 0), "数值超出允许范围")
    return value


def day(value):
    return date.fromisoformat(value).isoformat()


def js(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


from database import connect, initialize


def rows(db, sql, *params):
    return [dict(r) for r in db.execute(sql, params)]


def one(db, sql, *params):
    row = db.execute(sql, params).fetchone()
    return dict(row) if row else None


def audit(db, actor, action, detail):
    db.execute("insert into audit(actor,action,detail) values(?,?,?)", (actor, action, js(detail)))


def hide_internal_actors(records, user):
    visible={user["name"],user["supplier"],"系统自动下发"}
    for row in records:
        if row.get("actor") not in visible:
            row["actor"]=None


def business_mail_contacts(db, supplier):
    return business_mail_contacts_for(db, [supplier]).get(supplier, [])


def business_mail_contacts_for(db, suppliers):
    """Respect saved preferences. Only active accounts without contacts need a fallback."""
    from communications import supplier_email_valid
    from supplier_onboarding import _parts
    from erp_account_dispatch import READY
    codes = list(dict.fromkeys(suppliers))
    result = {}
    for start in range(0,len(codes),400):
        part = codes[start:start+400]
        result.update(registered_mail_contacts_for(db,part))
        missing = [s for s in part if not result.get(s)]
        if not missing:
            continue
        marks = ",".join("?" for _ in missing)
        # A saved contact list, including a disabled list, always overrides the roster.
        # Do not expose the account mailbox to callers for a different supplier or an unactivated account.
        candidates = rows(db,f"""select t.supplier,r.emails,t.email from (
            select m.code supplier,b.email from supplier_master m
            left join supplier_recovery_mailbox b on b.supplier=m.code
            left join gate g on g.supplier=m.code
            where m.code in ({marks}) and m.active=1 and coalesce(g.frozen,0)=0
            and not exists(select 1 from supplier_onboarding_pending p where p.supplier=m.code)
            ) t left join supplier_onboarding_reference r on r.code=t.supplier
            where {READY}""",*missing)
        for entry in candidates:
            addresses = {}
            for address in _parts(entry["emails"] or "") + [(entry["email"] or "").strip()]:
                if address and len(address)<=254 and supplier_email_valid(address):
                    addresses.setdefault(address.casefold(),{"email":address,"enabled":1})
            if addresses:
                result[entry["supplier"]] = list(addresses.values())
    return result


def registered_mail_contacts_for(db, suppliers):
    if not suppliers:
        return {}
    marks = ",".join("?" for _ in suppliers)
    contacts = rows(db,f"""select supplier,coalesce(min(case when enabled=1 then trim(email) end),min(trim(email))) email,max(enabled) enabled from (
        select c.supplier,c.email,coalesce(p.mail_enabled,1) enabled from contact c
        left join contact_preference p on p.contact_id=c.id where c.supplier in ({marks})
        union all
        select c.supplier,c.email,coalesce(p.mail_enabled,case when c.role='环保负责人' then 1 else 0 end) enabled
        from supplier_role_contact c left join supplier_role_contact_preference p on (p.supplier=c.supplier and p.role=c.role)
        where c.supplier in ({marks})) entries where email is not null and trim(email)<>''
        group by supplier,lower(trim(email))""", *suppliers, *suppliers)
    result = {}
    for contact in contacts:
        result.setdefault(contact["supplier"], []).append({"email":contact["email"], "enabled":contact["enabled"]})
    return result


def notify(db, kind, ref, supplier, *, contacts=None):
    contacts=business_mail_contacts(db,supplier) if contacts is None else contacts
    recipients=[c["email"] for c in contacts if c["enabled"]]
    empty_status="已关闭邮件推送" if contacts else "缺联系人"
    ref_text=str(ref)
    existing={r["recipient"].lower():(r["recipient"],r["status"]) for r in rows(db,
              "select recipient,status from notice where kind=? and ref=? order by id desc",kind,ref_text)}
    updatable=("已补联系人","联系人已变更","已关闭邮件推送","缺联系人")
    for email in recipients or [""]:
        target_status="待投递" if email else empty_status
        found=existing.get(email.lower())
        if found is not None:
            stored_recipient,stored_status=found
            if stored_status==target_status or stored_status not in updatable:
                continue
            db.execute("""update notice set status=? where kind=? and ref=? and recipient=?
                          and status in ('已补联系人','联系人已变更','已关闭邮件推送','缺联系人')""",
                       (target_status,kind,ref_text,stored_recipient))
            continue
        db.execute("""insert into notice(kind,ref,recipient,status) values(?,?,?,?)
                      on conflict(kind,ref,recipient) do update set status=excluded.status
                      where notice.status in ('已补联系人','联系人已变更','已关闭邮件推送','缺联系人')""",
                   (kind, ref_text, email, target_status))


def reminder_policy(db, kind):
    return one(db, "select lead_days,interval_days,enabled from reminder_policy where kind=?", kind)


def schedule_reminder(db, policy, kind, reference, supplier, today, *, contacts=None):
    reference = str(reference)
    last = one(db, "select created_on from reminder_schedule where kind=? and ref=?", kind, reference)
    if last and date.fromisoformat(last["created_on"]) + timedelta(days=policy["interval_days"]) > today:
        return
    if one(db, "select id from notice where kind=? and ref like ? and status in ('待重试','投递中')",
           kind, reference+"@%"):
        return
    notify(db, kind, f"{reference}@{today.isoformat()}", supplier,contacts=contacts)
    db.execute("""insert into reminder_schedule(kind,ref,created_on) values(?,?,?)
                  on conflict(kind,ref) do update set created_on=excluded.created_on""", (kind,reference,today.isoformat()))


def active_reports_due(db, today, cutoff, *, supplier=None, report_id=None, report_ids=None):
    """Use the last published revision while the supplier prepares an update."""
    where = ["e.issued <> ''", "e.issued <= ?", "(e.expires is not null or e.kind in ('TEST','MSDS','HALOGEN','REACH'))"]
    params = [today]
    if supplier is not None:
        where.append("m.supplier=?")
        params.append(supplier)
    if report_id is not None:
        where.append("e.id=?")
        params.append(report_id)
    if report_ids is not None:
        if not report_ids:
            return []
        where.append("e.id in (" + ",".join("?" for _ in report_ids) + ")")
        params.extend(report_ids)
    selected = rows(db, """select e.id,e.material,e.revision,e.kind,e.number,e.issued,e.expires,m.supplier
                        from evidence e join material m on m.id=e.material and e.revision=case
                            when m.state='PUBLISHED' then m.revision
                            else (select max(r.revision) from material_revision r
                                  where r.material=m.id and r.revision<m.revision) end
                        where not exists(select 1 from supplier_master s where s.code=m.supplier and s.active=0)
                        and not exists(select 1 from evidence n where n.material=e.material and n.kind=e.kind
                        and n.revision=e.revision and (n.issued>e.issued or n.issued=e.issued and n.id>e.id))
                        and """ + " and ".join(where), *params)
    result = []
    for report in selected:
        expiry = effective_expiry(report)
        if expiry and expiry <= cutoff:
            result.append({**report, "expires": expiry})
    return result


def certification_reminder_day(due, today):
    """One reminder on the deadline and then on Mondays, China calendar dates."""
    day = today.isoformat()
    return bool(due and (due == day or due < day and today.weekday()==0))


def task_reminder_page(db, today, after=0, size=250):
    """The timer commits after each page, releasing the application writer lock."""
    task_policy = reminder_policy(db,"task")
    if task_policy["enabled"]:
        day = today.isoformat()
        cutoff = (today + timedelta(days=task_policy["lead_days"])).isoformat()
        # Avoid scanning all overdue tasks on non-Mondays. A deadline on Monday matches once.
        deadline = "t.due<=?" if today.weekday()==0 else "t.due=?"
        tasks = rows(db, f"""select t.id,t.supplier,t.kind,t.due from task t
                         where t.id>? and t.state='OPEN' and t.account_hold=0
                         and ((t.kind='环保调查' and t.due<=?) or (t.kind<>'环保调查' and {deadline}))
                         and (t.issued is null or t.issued<?) and not exists(
                         select 1 from supplier_master s where s.code=t.supplier and s.active=0)
                         and not exists(select 1 from reminder_schedule r where r.ref=cast(t.id as text)
                         and r.kind=case when t.kind='环保调查' then '调查催办' else '认证催办' end
                         and r.created_on>case when t.kind='环保调查' then ? else ? end)
                         order by t.id limit ?""",
                     after,cutoff,day,day,(today-timedelta(days=task_policy["interval_days"])).isoformat(),
                     (today-timedelta(days=1)).isoformat(),size)
        mail = business_mail_contacts_for(db, [task["supplier"] for task in tasks])
        for task in tasks:
            contacts = mail.get(task["supplier"],[])
            if task["kind"]=="环保调查":
                schedule_reminder(db,task_policy,"调查催办",task["id"],task["supplier"],today,contacts=contacts)
            elif certification_reminder_day(task["due"],today):
                schedule_reminder(db,{"interval_days":1},"认证催办",task["id"],task["supplier"],today,contacts=contacts)
        if len(tasks)==size:
            return tasks[-1]["id"]
    return None


def generate_reminders(db, today=None, *, include_tasks=True):
    today = today or date.today()
    if include_tasks:
        after = 0
        while after is not None:
            after = task_reminder_page(db,today,after)
    report_policy = reminder_policy(db,"report")
    if report_policy["enabled"]:
        cutoff = (today + timedelta(days=report_policy["lead_days"])).isoformat()
        for report in active_reports_due(db, today.isoformat(), cutoff):
            schedule_reminder(db,report_policy,"报告更新",report["id"],report["supplier"],today)


def task_new(db, item, supplier, kind, reason, d, *, automatic=False):
    require(one(db, "select code from item where code=?", item), "料号不存在")
    policy = one(db,"select days from sla where kind=?",kind)
    require(policy,"未配置此类认证任务的时限")
    issued = date.today()
    due = issued + timedelta(days=policy["days"])
    mpn,brand=d.get("mpn"),d.get("brand")
    if not mpn or not brand:
        sources=rows(db,"""select mpn,brand from relation where item=? and supplier=? and active=1
                    and (?='' or mpn=?) and (?='' or brand=?) limit 2""",
                     item,supplier,mpn or "",mpn or "",brand or "",brand or "")
        if len(sources)==1:
            mpn,brand=sources[0]["mpn"],sources[0]["brand"]
    task_id = db.execute("""insert into task(item,supplier,kind,mpn,brand,order_no,line,reason,issued,due)
                            values(?,?,?,?,?,?,?,?,?,?)""", (item, supplier, kind, mpn, brand,
                            d.get("order_no"), d.get("line"), reason,issued.isoformat(),due.isoformat())).lastrowid
    if kind != "环保调查":
        from task_number import assign_task_number
        assign_task_number(db, task_id)
    if automatic:
        from erp_account_dispatch import defer_if_needed
        if defer_if_needed(db,task_id):
            return task_id
    notify(db, "任务下发", task_id, supplier)
    return task_id


def production_source_sql(alias):
    # Only internal SQL aliases are passed here. Other QA-prefixed ERP codes can be genuine.
    return f"""upper(substr(coalesce({alias}.item,''),1,9)) <> 'QA-PILOT-'
               and upper(substr(coalesce({alias}.item,''),1,8)) <> 'QA-TEST-'
               and not exists(select 1 from qa_fixture_source q
                              where q.item={alias}.item and q.supplier={alias}.supplier)"""


def control(db, supplier, action, today=None):
    require(action in ("purchase", "promise"), "未知采购动作")
    today = today or date.today().isoformat()
    # Invitations use real supplier codes. Pilot tasks must never block their actual purchases or commitments.
    gate_tasks = f""" from task t where supplier=? and state in ('OPEN','REVIEW') and kind<>'环保调查'
                      and t.account_hold=0 and {production_source_sql('t')}"""
    overdue = rows(db, "select id,due"+gate_tasks+" and nullif(trim(due),'')<?", supplier, today)
    unknown = rows(db, "select id,issued"+gate_tasks+" and nullif(trim(due),'') is null", supplier)
    frozen = one(db, "select * from gate where supplier=? and frozen=1", supplier)
    grant = one(db, """select * from exception_grant where supplier=? and action=? and until_day>=?
                       order by id desc limit 1""", supplier, action, today)
    return dict(allowed=bool(grant) or not (overdue or unknown or frozen), overdue=overdue,
                unknown_due=unknown,freeze=frozen, exception=grant)


def other_component_lines(db, material, revision):
    return rows(db,"""select line_no,name,ppm,remark from composition_other_line
                      where material=? and revision=? order by line_no""",material,revision)


def certification_basis(db, source, customer, *, legacy=False):
    item, supplier, mpn, brand = source
    links = rows(db,"""select l.*,m.name,m.class,m.model,m.maker,m.supplier,m.state,m.revision
                       from link l join material m on m.id=l.material
                       where l.item=? and m.supplier=? order by l.id""",item,supplier)
    if not links or any(_link_usage(link)[1] is None for link in links):
        return None
    for link in links:
        link["history_id"] = one(db,"select max(id) as id from link_history where link_id=?",link["id"])["id"]
        link["reports"] = latest(db,link["material"],link["revision"])
        link["composition"] = rows(db,"""select cas,ppm from composition where material=? and revision=?
                                          order by cas""",link["material"],link["revision"])
        if any(part["cas"]=="/" for part in link["composition"]):
            if other:=other_component_lines(db,link["material"],link["revision"]):
                link["other_components"]=other
        link["surveys"] = rows(db,"select name from survey where material=? and revision=? order by name",
                               link["material"],link["revision"])
    customers = [COMPANY] if customer==COMPANY else [COMPANY,customer]
    standards = [one(db,"select customer,version,anchor,rules from standard where customer=? and active=1",name)
                 for name in customers]
    basis=dict(source=dict(item=item,supplier=supplier,mpn=mpn,brand=brand),customer=customer,
               links=links,standards=standards)
    if standards[0] and standards[0]["version"]=="A18":
        from engineer_report import verify_fingerprint
        from a18_policy import documented_exemptions
        if not legacy:
            basis["report_review_version"]=2
        basis["report_review_fingerprint"]=verify_fingerprint(db,links,legacy=legacy)
        for link in links:
            approved=documented_exemptions(db,link["reports"].get("TEST",{}),link["class"],customer)
            if approved:
                link["approved_exemptions"]=approved
    return basis


def record_certification(db, task, assessment):
    require(assessment["verdict"]=="PASS", "只有通过的认证可以保存复用快照")
    mpn, brand = (task["mpn"] or "").strip(), (task["brand"] or "").strip()
    if mpn and brand:
        relation = one(db,"""select item,supplier,mpn,brand from relation
                            where item=? and supplier=? and mpn=? and brand=? and active=1""",
                       task["item"],task["supplier"],mpn,brand)
    else:
        sources = rows(db,"select item,supplier,mpn,brand from relation where item=? and supplier=? and active=1",
                       task["item"],task["supplier"])
        relation = sources[0] if len(sources)==1 else None
        if relation and ((mpn and mpn!=relation["mpn"])
                         or (brand and brand!=relation["brand"])):
            relation = None
    if not relation:
        return False
    source = [relation[key] for key in ("item","supplier","mpn","brand")]
    basis = certification_basis(db,source,assessment["customer"])
    if basis is None:
        return False
    fingerprint = hashlib.sha256(js(basis).encode()).hexdigest()
    snapshot = js(dict(basis=basis,assessment=assessment))
    db.execute("""insert into task_certification(task_id,item,supplier,mpn,brand,approved_at,fingerprint,snapshot)
                  values(?,?,?,?,?,?,?,?)""", (task["id"],*source,
                  datetime.now(timezone.utc).isoformat(timespec="seconds"),fingerprint,snapshot))
    return True


def current_certificates(db, source, customer_filter=None, checked=None):
    active=one(db,"""select 1 from relation r left join supplier_master m on m.code=r.supplier
                  where r.item=? and r.supplier=? and r.mpn=? and r.brand=? and r.active=1 and coalesce(m.active,1)=1""",*source)
    if not active:
        return
    candidates = rows(db,"""select c.* from task_certification c join task t on t.id=c.task_id
                           where c.item=? and c.supplier=? and c.mpn=? and c.brand=? and t.state='CLOSED'
                           order by c.approved_at desc,c.task_id desc""",*source)
    bases = {}
    checked = {} if checked is None else checked
    for certificate in candidates:
        snapshot = json.loads(certificate["snapshot"])
        customer = snapshot["basis"]["customer"]
        if customer_filter is not None and customer != customer_filter:
            continue
        # Closed A18 certificates keep the basis they were originally signed on.
        saved = snapshot["basis"]
        legacy = "report_review_fingerprint" in saved and "report_review_version" not in saved
        key = customer, legacy
        if key not in bases:
            bases[key] = certification_basis(db,source,customer,legacy=legacy)
        basis = bases[key]
        if basis is None or hashlib.sha256(js(basis).encode()).hexdigest()!=certificate["fingerprint"]:
            continue
        if snapshot["assessment"].get("verdict")!="PASS" or not valid_certification_reports(db,basis,checked):
            continue
        yield certificate,snapshot["assessment"]


def valid_certification_reports(db, basis, checked):
    supplemental=any(s and s["customer"]==COMPANY and s["version"]=="A18" for s in basis["standards"])
    return all(link["state"]=="PUBLISHED" and link["revision"]==link["valid_revision"]
               and not checked_reports(db,link["material"],link["revision"],checked,review_supplemental=supplemental)[1]
               for link in basis["links"])


def reusable_certification(db, source, *, checked=None):
    if checked is None:
        checked = {}
    for certificate,approved in current_certificates(db,source,checked=checked):
        if approved.get("versions",{}).get(COMPANY) in CONTROLLED_VERSIONS or assess(db,source[0],approved["customer"],supplier=source[1],checked=checked)["verdict"]=="PASS":
            return dict(status="REUSED",task=certificate["task_id"],reason="复用同来源仍有效的已审核认证",
                        approved_at=certificate["approved_at"],fingerprint=certificate["fingerprint"],
                        assessment=approved.get("assessment"),versions=approved["versions"])
    return None


def pending_source_task(db, source):
    # A partial source in a legacy or item-level recertification may match
    # only if each known manufacturer field agrees with this order's source.
    return one(db,"""select id,state,issued,received,due from task
                     where item=? and supplier=? and kind<>'环保调查' and state in ('OPEN','REVIEW')
                     and (nullif(trim(mpn),'') is null or trim(mpn)=?)
                     and (nullif(trim(brand),'') is null or trim(brand)=?)
                     order by id desc limit 1""",*source)


def order(db, d):
    keys = [string(d, k) for k in ("item", "supplier", "mpn", "brand")]
    order_no, line = string(d, "order_no"), string(d, "line")
    existing = one(db, "select * from order_line where order_no=? and line=?", order_no, line)
    if existing:
        require(existing["payload"] == js(keys), "订单行上下文冲突")
        return json.loads(existing["result"])
    rel = one(db, """select r.* from relation r left join supplier_master s on s.code=r.supplier
                     where r.item=? and r.supplier=? and r.mpn=? and r.brand=? and coalesce(s.active,1)=1""", *keys)
    if not rel or not rel["active"]:
        result = {"status": "SKIPPED", "reason": "无有效交易关系"}
    elif rel["exempt"]:
        result = {"status": "SKIPPED", "reason": rel["exempt"]}
    else:
        pending = pending_source_task(db, keys)
        if pending:
            result = dict(status="OPEN",task=pending["id"],reason="此来源已有待处理认证任务")
        else:
            result = reusable_certification(db,keys)
            if result is None:
                context = {**d,"mpn":keys[2],"brand":keys[3],"order_no":order_no,"line":line}
                result = {"status": "OPEN", "task": task_new(db, keys[0], keys[1], "首次认证", "订单触发", context, automatic=True)}
    db.execute("insert into order_line values(?,?,?,?)", (order_no, line, js(keys), js(result)))
    return result


def change(db, d, actor="系统接口"):
    from history import capture_link
    item = string(d, "item")
    before, after = d.get("before"), d.get("after")
    require(isinstance(before, dict) and isinstance(after, dict) and before != after, "请提供不同的变更前后数据")
    suppliers = rows(db, """select q.supplier from (
                             select supplier from relation where item=? and active=1
                             union select m.supplier from link l join material m on m.id=l.material where l.item=?
                             ) q where not exists (select 1 from supplier_master s
                               where s.code=q.supplier and s.active=0)""", item, item)
    require(suppliers, "变更无适用供应商，请先维护料号来源")
    # Negative revision records the earliest material revision that must be superseded.
    previous = rows(db, "select * from link where item=?", item)
    db.execute("""update link set valid_revision=-(select revision from material where id=link.material)
                  where item=?""", (item,))
    for link in previous:
        capture_link(db,link["id"],link,actor,"物料变更待重认")
    tasks = [task_new(db, item, s["supplier"], "变更重认证", string(d, "reason"), d) for s in suppliers]
    return dict(tasks=tasks, diff=[dict(field=k, before=before.get(k), after=after.get(k))
                   for k in sorted(before.keys() | after.keys()) if before.get(k) != after.get(k)])


def update_bom_members(db, project, bom, current, target):
    """Remove only deleted members so their dependent selections can cascade safely."""
    db.executemany("delete from bom where project=? and bom=? and item=?",
                   [(project,bom,item) for item in sorted(current-target)])
    db.executemany("insert into bom(project,bom,item) values(?,?,?)",
                   [(project,bom,item) for item in sorted(target-current)])


def event(db, d, kind, actor="系统接口", *, order_source=None):
    from history import record_event
    eid = string(d, "event_id")
    require(not eid.startswith("material-revision:"), "事件号不可使用材料修订保留前缀")
    digest = hashlib.sha256((kind + js(d)).encode()).hexdigest()
    existing = one(db, "select * from event where id=?", eid)
    if existing:
        require(existing["fingerprint"] == digest, "相同事件号对应不同内容")
        return json.loads(existing["result"])
    if kind == "change" and d.get("type") == "bom":
        project, bom = string(d,"project"), string(d,"bom")
        before, after = d.get("before"), d.get("after")
        require(isinstance(before,list) and isinstance(after,list) and all(isinstance(v,str) and v.strip() for v in before+after), "BOM 前后需提供完整料号列表")
        require(len(set(after))==len(after) and len(set(before))==len(before), "BOM 料号重复")
        current = {r["item"] for r in rows(db,"select item from bom where project=? and bom=?",project,bom)}
        target = set(after)
        require(current == set(before) and current != target, "BOM 基线冲突或无变更")
        changed = sorted(current ^ target)
        tasks = []
        for code in changed:
            result = change(db,{**d,"item":code,"before":{"member":code in current},"after":{"member":code in target}},actor)
            tasks.extend(result["tasks"])
        update_bom_members(db,project,bom,current,target)
        result = dict(tasks=tasks,diff=[dict(field=code,before=code in current,after=code in target) for code in changed])
    else:
        # Retain the ERP event verbatim for replay checks. A legacy source may
        # use internal display keys which differ from the incoming order.
        result = order(db,{**d,**(order_source or {})}) if kind == "order" else change(db,d,actor)
    db.execute("insert into event values(?,?,?,?)", (eid, digest, js(result), js(d)))
    record_event(db,eid)
    return result


def receive(db, task_id, supplier=None):
    t = one(db, "select * from task where id=?", task_id)
    require(t and not t["account_hold"] and (supplier is None or supplier == t["supplier"]), "任务不存在")
    if not t["received"]:
        require(t["state"] == "OPEN", "任务已结束或正在审核，无法补签收")
        db.execute("update task set received=? where id=?", (date.today().isoformat(),task_id))
    return one(db, "select * from task where id=?", task_id)


def _source_options(db, *, item=None, supplier=None, project=None, bom=None):
    """Return active source choices, with bounded examples for ambiguous choices."""
    if item is None:
        scope = "join bom b on b.item=r.item where b.project=? and b.bom=?"
        params = [project, bom]
    else:
        scope = "where r.item=?"
        params = [item]
    if supplier is not None:
        scope += " and r.supplier=?"
        params.append(supplier)
    choices = db.execute("""select item,supplier,name,relation_count,brand,mpn from (
            select r.item,r.supplier,coalesce(m.name,r.supplier) as name,r.brand,r.mpn,
                   count(*) over (partition by r.item,r.supplier) as relation_count,
                   row_number() over (partition by r.item,r.supplier order by r.brand,r.mpn) as position
              from relation r left join supplier_master m on m.code=r.supplier """ + scope + """
               and r.active=1 and coalesce(m.active,1)=1) choices
             where position<=4 order by item,supplier,position""", tuple(params))
    def label(value):
        value = display_label(value) or "未登记"
        return value if len(value)<=64 else value[:40] + "…" + value[-16:]
    for (code, vendor), examples in groupby(choices,key=lambda row:(row["item"],row["supplier"])):
        entries = list(examples)
        count = entries[0]["relation_count"]
        issue = ""
        if count>1:
            models = "、".join(f"品牌 {label(r['brand'])} / 型号 {label(r['mpn'])}" for r in entries)
            more = f"（仅列前 {len(entries)} 组）" if count>len(entries) else ""
            issue = (f"供应商 {vendor} 有多个有效型号或品牌，共 {count} 组{more}：{models}。"
                     "请确认 BOM 行实际使用的品牌和型号，以及该型号对应的均质材料拆分和用量。")
        yield dict(item=code,supplier=vendor,name=entries[0]["name"],relation_count=count,source_issue=issue)


def bom_sources(db, project, bom):
    items = rows(db,"""select b.item,i.description,s.supplier,s.actor,s.selected_at
                       from bom b join item i on i.code=b.item left join bom_source s
                       on s.project=b.project and s.bom=b.bom and s.item=b.item
                       where b.project=? and b.bom=? order by b.item""",project,bom)
    from erp_legacy_bom import PROJECT, WAIT_KIND, reference
    if project==PROJECT and reference(db,WAIT_KIND,(project,bom)):
        snapshot=reference(db,"bom",(project,bom))
        components={c["item"]:c for c in snapshot["components"]}
        for code,c in components.items():
            if c.get("pending_master"):
                items.append(dict(item=code,description="R31 子件待补主档，暂未判定合规",
                                  supplier=None,actor=None,selected_at=None,pending_master=True,
                                  quantity=c["quantity"],unit=c.get("unit")))
        for item in items:
            pending=components.get(item["item"],{}).get("pending_replacements")
            if pending:
                item["pending_replacements"]=pending
        items.sort(key=lambda item:item["item"])
    require(items,"项目或 BOM 无物料")
    options = {}
    for option in _source_options(db,project=project,bom=bom):
        options.setdefault(option.pop("item"),[]).append(option)
    for item in items:
        item["options"] = options.get(item["item"],[])
        item["valid"] = not item.get("pending_master") and (item["supplier"] is None or
                         any(option["supplier"]==item["supplier"] for option in item["options"]))
    return dict(project=project,bom=bom,items=items)


def _link_usage(link):
    """Read old stored associations defensively before any arithmetic."""
    try:
        path = json.loads(link["path"])
        if not isinstance(path,list) or len(path)>20 or any(
            not isinstance(step,dict) or not isinstance(step.get("name"),str) or not step["name"].strip()
            for step in path
        ):
            return None, None
        factors = [link["quantity"],link["weight"],*(step.get("qty") for step in path)]
        if any(type(value) not in (int,float) or not math.isfinite(value) or value<=0 for value in factors):
            return path, None
        # The inputs are decimal quantities. Multiply and convert units before
        # returning a JSON number so binary rounding does not accumulate.
        grams = float(math.prod(Decimal(str(v)) for v in (*factors, UNITS[link["unit"]])))
        return path, grams if math.isfinite(grams) and grams>0 else None
    except (TypeError, ValueError, KeyError, OverflowError):
        return None, None


def _weight_total(weights):
    if not weights or None in weights:
        return None
    try:
        value = float(sum(Decimal(str(w)) for w in weights))
    except (OverflowError, InvalidOperation):
        return None
    return value if math.isfinite(value) and value>0 else None


def catalog_links(db, item, supplier=None):
    links = rows(db, """select l.*,m.name,m.class,m.state,m.revision,m.supplier,m.model,m.maker from link l join material m
                         on m.id=l.material where l.item=?""" +
                         (" and m.supplier=?" if supplier is not None else "") + " order by l.id",
                 *([item,supplier] if supplier is not None else [item]))
    totals = {}
    supplier_weights = {}
    for r in links:
        path, grams = _link_usage(r)
        if path is None:
            r["path"] = None
        r["grams"] = grams
        supplier_weights.setdefault(r["supplier"], []).append(grams)
        for i in range(1, len(path or [])+1):
            key = " / ".join(step["name"] for step in path[:i])
            totals.setdefault(key, []).append(grams)
    by_supplier = {supplier: _weight_total(weights) for supplier,weights in supplier_weights.items()}
    multiple_sources = len(by_supplier) > 1
    total = next(iter(by_supplier.values())) if len(by_supplier)==1 else None
    for r in links:
        r["percent"] = round(100*(r["grams"]/total), 4) if total else None
    groups = {} if multiple_sources else {k: _weight_total(v) for k,v in totals.items()}
    return dict(item=item,links=links,total_g=total,groups=groups,by_supplier=by_supplier,
                weight_gap="此料有多个供应商拆分，BOM尚未指定采用哪一来源，无法确定整料重量" if multiple_sources else None)


def latest(db, material, revision):
    found = {}
    for r in rows(db, """select e.id,e.kind,e.number,e.issued,e.expires,e.filename,e.sha,e.values_json from evidence e
                         where e.material=? and e.revision=?
                           and not exists(select 1 from evidence_superseded s where s.evidence_id=e.id)
                         order by e.issued desc nulls last,e.id desc""", material, revision):
        if r["kind"] not in found:
            r["expires"] = effective_expiry(r)
            found[r["kind"]] = r
    return found


def standards_for(db, customer):
    sources = [COMPANY] if customer == COMPANY else [COMPANY, customer]
    rules, gaps, versions = [], [], {}
    for src in sources:
        std = one(db, "select * from standard where customer=? and active=1", src)
        if not std:
            gaps.append("缺少已批准的标准版本：" + src)
            continue
        versions[src] = std["version"]
        for rule in json.loads(std["rules"]):
            rules.append((src, std["version"], std["anchor"], rule))
    return rules, versions, gaps


MATERIAL_ALIASES = {
    "金属":"metal", "塑料":"plastic", "陶瓷":"ceramic", "玻璃":"glass",
    "焊料":"solder", "纸":"paper", "纸材":"paper", "胶水":"glue",
    "橡胶":"rubber", "液体":"liquid", "泡棉":"foam", "胶粘剂":"adhesive",
    "不锈钢":"stainless", "非金属":"nonmetal", "非金属材料":"nonmetal",
    "金属材料":"metal", "聚氯乙烯":"pvc", "塑胶":"plastic", "纸类":"paper",
}


def material_key(value):
    normalized = unicodedata.normalize("NFKC", value or "").casefold().strip()
    return MATERIAL_ALIASES.get(normalized, normalized)


def coverage_gaps(rules, material_class, details, customer=COMPANY, path=None, *, a17_reviewed=False):
    key = material_key(material_class)
    if not key:
        return ["缺材料分类"]
    scopes = {material_key(rule["scope"]) for _, _, _, rule in rules} - {"*"}
    if scopes and key not in MATERIAL_ALIASES.values() and key not in scopes and not a17_reviewed:
        return ["材质未能对应到受控规则，请核对类别：" + str(material_class)]
    gaps = []
    if not any(row["source"] == COMPANY for row in details):
        gaps.append("此材质及判定路径缺少适用的公司标准")
    customer_rules = [rule for source,_,_,rule in rules if source==customer]
    if customer!=COMPANY and customer_rules and (
        path is None or any(rule["path"]==path for rule in customer_rules)
    ) and not any(row["source"]==customer for row in details):
        gaps.append("此材质及判定路径缺少适用的客户标准：" + customer)
    return gaps


class ReportChecks(dict):
    """One read transaction only. Distinct rows can refer to the same archived PDF."""
    def __init__(self):
        super().__init__()
        self._verified_files = set()

    def verify(self, db, eid):
        row = one(db, "select sha from evidence where id=? and coalesce(length(data),0)=0", eid)
        if not row:
            # Legacy inline bytes are independent of any archive with the same name.
            evidence_bytes(db, eid)
        elif row["sha"] not in self._verified_files:
            stored_file_bytes(db, row["sha"])
            self._verified_files.add(row["sha"])


def checked_reports(db, mid, rev, checked, *, review_supplemental=False):
    available = {}
    issues = []
    today = date.today().isoformat()
    files = latest(db,mid,rev)
    kinds=["MSDS","TEST"]
    if review_supplemental:
        kinds.extend(kind for kind in ("HALOGEN","REACH") if kind in files)
    for kind in kinds:
        report = files.get(kind)
        if not report or not report["issued"] or not report["expires"] or not report["issued"] <= today <= report["expires"]:
            issues.append(mid + "：缺有效 " + kind)
            continue
        if kind == "TEST":
            try:
                values = json.loads(report["values_json"] or "{}")
            except (TypeError, ValueError):
                values = None
            if not isinstance(values,dict) or not values:
                issues.append(mid + "：RoHS 检测结果缺失或无法读取")
                continue
        eid = report["id"]
        if eid not in checked:
            try:
                if isinstance(checked, ReportChecks):
                    checked.verify(db, eid)
                else:
                    evidence_bytes(db,eid)
                checked[eid] = None
            except (ValueError, OSError):
                checked[eid] = f"{mid}：{kind} 报告 {report['number']} 原件缺失、不可读或摘要不一致"
        if checked[eid]:
            issues.append(checked[eid])
        else:
            available[kind] = report
    return available, issues


def rule_detail(rule, values, evidence, *, accept_rohs_nd=False, confirmed=()):
    missing = []
    measurements = []
    qualifiers = {}
    reported = {}
    nd_keys = set()
    if rule["path"] == "test":
        normalized = {}
        duplicates = set()
        for key, value in values.items():
            canonical = test_key(key)
            if canonical in normalized and normalized[canonical] != value:
                duplicates.add(canonical)
            normalized[canonical] = value
        values = {key: value for key, value in normalized.items() if key not in duplicates}
    seen = set()
    for substance in rule["substances"]:
        key = test_key(substance) if rule["path"] == "test" else substance
        if key in seen:
            missing.append(substance)
            continue
        seen.add(key)
        value = values.get(key)
        if accept_rohs_nd and rule["path"]=="test":
            reported[substance] = value
            if rohs_not_detected(key,value):
                nd_keys.add(substance)
                qualifiers[substance] = "ND"
        if substance not in nd_keys and isinstance(value, str) and value.strip().upper() in ("ND", "NA"):
            qualifiers[substance] = value.strip().upper()
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, ValueError):
            amount = None
        if amount is None or not amount.is_finite() or not 0 <= amount <= 1_000_000:
            missing.append(substance)
        else:
            measurements.append(amount)
    op = rule["op"]
    verdict = "PENDING"
    measured = None
    dash_na=(accept_rohs_nd and rule["path"]=="test" and len(seen)==1 and len(rule["substances"])==1
             and "Cr6+" not in seen and seen.issubset(confirmed) and values.get(next(iter(seen)))=="NA")
    if (dash_na or nd_keys and len(nd_keys)==len(rule["substances"])) and op in ("ND","禁用","<","<="):
        verdict="PASS"
        missing=[]
    elif op in ("ND","禁用"):
        # These are qualitative requirements. Neither NA nor a numeric zero attests non-detection.
        raw=values.get(test_key(rule["substances"][0]))
        normalized=str(raw).strip().upper()
        if normalized=="ND" or rule["substances"]==["Cr6+"] and normalized=="ND ΜG/CM²":
            verdict="PASS"
            missing=[]
        elif measurements and measurements[0]>0:
            measured=measurements[0]
            verdict="FAIL"
        elif rule["substances"]==["Cr6+"] and isinstance(raw,str) and raw.endswith(" µg/cm²"):
            token=raw.split()[0]
            if re.fullmatch(r"\d+(?:\.\d+)?",token) and Decimal(token)>0:
                verdict="FAIL"
    elif not missing:
        limit = Decimal(str(rule["ppm"]))
        measured = sum(measurements, Decimal(0))
        if op in (">", ">="):
            triggered = measured > limit if op == ">" else measured >= limit
            verdict = "DECLARE" if triggered else "PASS"
        elif op in ("<", "<="):
            complies = measured < limit if op == "<" else measured <= limit
            verdict = "PASS" if complies else "FAIL"
    return dict(substances=rule["substances"], path=rule["path"], op=op, limit=rule["ppm"],
                measured=float(measured) if measured is not None else None, verdict=verdict,
                missing=missing, qualifiers=qualifiers, evidence=evidence.get("id"), report=evidence.get("number"),
                sha=evidence.get("sha"), **({"reported_readings":reported} if nd_keys or dash_na else {}))


def material_rules(rules, material_class, readings, evidence, mid, revision, *, a17_application=None, scope_proofs=None, confirmed=()):
    """Evaluate only the supplied paths; draft input and certified items share the comparisons."""
    details = []
    for source, version, anchor, rule in rules:
        path = rule["path"]
        if path not in readings:
            continue
        if source==COMPANY and version in CONTROLLED_VERSIONS:
            if not controlled_rule_applies(version,rule,material_class,a17_application):
                continue
        elif material_key(rule["scope"]) not in ("*", material_key(material_class)):
            continue
        row = rule_detail(rule, readings[path], evidence.get(path, {}), accept_rohs_nd=source==COMPANY and version=="A18",
                          confirmed=confirmed)
        row.update(material=mid, revision=revision, source=source, version=version, anchor=anchor)
        if rule.get("reference"):
            row["reference"]=rule["reference"]
        details.append(row)
    if "composition" in readings and any(s==COMPANY and v=="A18" for s,v,_,_ in rules):
        from a18_policy import composition_checks
        details.extend(composition_checks(readings["composition"],material_class,a17_application,
                                          evidence.get("composition",{}),mid,revision,scope_proofs))
    return details


def verdict_for(details, gaps):
    verdicts = {r["verdict"] for r in details}
    if "FAIL" in verdicts:
        return "FAIL"
    if gaps or not details or verdicts & {"DECLARE", "PENDING"}:
        return "PENDING"
    return "PASS"


def legacy_a17_reviews(db, material):
    history = rows(db,"""select revision,version,reviewer,reviewed_at,note,application,report_sha,nd_bounds
                         from a17_material_review where material=? order by revision desc""",material["id"])
    for record in history:
        record["nd_bounds"]=json.loads(record["nd_bounds"])
    return history


def save_assessment(db, result, actor):
    result["assessment"]=db.execute("insert into assessment(item,customer,actor,created,verdict,detail) values(?,?,?,?,?,?)",
        (result["item"],result["customer"],actor,datetime.now(timezone.utc).isoformat(timespec="seconds"),
         result["verdict"],js(result))).lastrowid
    return result


def assess(db, item, customer, actor=None, supplier=None, checked=None, review_round=None, *, certification_screen=False):
    require(one(db, "select code from item where code=?", item), "料号不存在")
    rules, versions, gaps = standards_for(db, customer)
    details = []
    tree = catalog_links(db,item)
    links = tree["links"]
    if supplier is None:
        required = {r["supplier"] for r in rows(db, """select r.supplier from relation r left join supplier_master s on s.code=r.supplier
                    where r.item=? and r.active=1 and coalesce(s.active,1)=1
                    union select t.supplier from task t left join supplier_master s on s.code=t.supplier
                    where t.item=? and t.state in ('OPEN','REVIEW') and coalesce(s.active,1)=1""", item,item)}
        disabled = {r["code"] for r in rows(db,"select code from supplier_master where active=0")}
        links = [link for link in links if link["supplier"] not in disabled]
    else:
        required = {supplier}
        links = [l for l in links if l["supplier"] == supplier]
        if one(db,"select 1 from supplier_master where code=? and active=0",supplier):
            gaps.append("已停用供应商：" + supplier)
    for code in sorted(required - {l["supplier"] for l in links}):
        gaps.append("供应商 " + code + " 缺少此料号的材料拆分或认证证据")
    for option in _source_options(db,item=item,supplier=supplier):
        if option["supplier"] in required and option["source_issue"]:
            gaps.append(option["source_issue"])
    if not links:
        gaps.append("缺少均质材料拆分")
    if checked is None:
        checked = {}
    version=versions.get(COMPANY)
    if version in CONTROLLED_VERSIONS and review_round is None:
        suppliers=required|{link["supplier"] for link in links}
        for vendor in sorted(suppliers):
            relations=rows(db,"select mpn,brand from relation where item=? and supplier=? and active=1",item,vendor)
            current=None
            if len(relations)==1:
                source=(item,vendor,relations[0]["mpn"],relations[0]["brand"])
                current=next(current_certificates(db,source,customer,checked),None)
            if current:
                details.extend(current[1]["details"])
            else:
                gaps.append("供应商 "+vendor+" 缺少与当前供货来源、资料及客户相符的有效物料认证第一阶段结论")
        result=dict(item=item,customer=customer,supplier=supplier,verdict=verdict_for(details,gaps),
                    versions=versions,gaps=gaps,details=details)
        return save_assessment(db,result,actor) if actor else result
    a17_checked = None
    material_analysis = {}
    if version in CONTROLLED_VERSIONS:
        a17_checked = {(r["material"],r["revision"]):r for r in rows(db,"""select *
            from task_a17_review where task_id=? and round_token=? and customer=? and standard_version=?""",*review_round,customer,version)}
    for link in links:
        mid, rev = link["material"], link["revision"]
        if link["grams"] is None:
            gaps.append(mid + "：缺有效用量重量，请核对数量、层级和单位")
        if link["state"] != "PUBLISHED":
            gaps.append(mid + "：请先审核通过该均质材料")
            continue
        if link["valid_revision"] != rev:
            gaps.append(mid + "：请复核并确认此材料的使用位置")
            continue
        valid, issues = checked_reports(db,mid,rev,checked,review_supplemental=certification_screen)
        gaps.extend(issues)
        review=None if a17_checked is None else a17_checked.get((mid,rev))
        if review and review["report_sha"]!=valid.get("TEST",{}).get("sha"):
            review=None
        if certification_screen:
            from certification_decision import inspect_material
            matches, blockers, points = inspect_material(db, rules, link, valid, review)
            analysis = material_analysis.setdefault(mid, {"blocking_reasons":[], "review_points":[]})
            for dest, messages in (("blocking_reasons", blockers), ("review_points", points)):
                analysis[dest].extend(message for message in messages if message not in analysis[dest])
            details.extend(matches)
            gaps.extend(f"{mid}：{message}" for message in blockers)
            continue
        if a17_checked is not None and not review:
            gaps.append(f"{mid} 第 {rev} 版尚未在本轮物料认证第一阶段登记 {version} 复核依据")
        values = json.loads(valid["TEST"]["values_json"]) if "TEST" in valid else {}
        from rohs_qualifiers import verified_qualifiers
        confirmed=verified_qualifiers(db,valid.get("TEST",{}),values,link["class"]) if "NA" in values.values() else ()
        comps = {r["cas"]:r["ppm"] for r in rows(db,"select cas,ppm from composition where material=? and revision=?",mid,rev)} if "MSDS" in valid else {}
        matches = material_rules(rules, link["class"], {"test":values, "composition":comps},
                                 {"test":valid.get("TEST", {}), "composition":valid.get("MSDS", {})},
                                 mid, rev, a17_application=review["application"] if review else None,
                                 confirmed=confirmed,
                                 scope_proofs=json.loads(review["scope_checks"]) if review and version=="A18" else None)
        if review:
            bounds=json.loads(review["nd_bounds"])
            chromium_unit=cr6_nd_unit(db,valid.get("TEST",{}),values) if "Cr6+" in bounds else None
            resolve_a17_nd(matches,values,bounds,chromium_unit=chromium_unit)
            if version=="A18":
                from a18_policy import apply_documented_exemptions
                path=_link_usage(link)[0] or []
                use_names={step["name"].strip() for step in path} | {review["application"]}
                apply_documented_exemptions(db,matches,valid.get("TEST",{}),link["class"],review["application"],customer,
                                            use_paths=[use_names])
            if not any(row["source"]==COMPANY and row["version"]==version and row["path"]=="test" for row in matches):
                gaps.append(f"{mid}：当前分类和用途无法对应到 {version} 判据，请修正分类或核实实际用途")
            # A recorded human conclusion covers only manual clauses. Numeric
            # failures, missing measurements and customer rules still decide independently.
            matches.append(dict(source=COMPANY,version=version,path="人工复核",material=mid,revision=rev,
                anchor=f"{version} 专项复核",substances=["特殊条款（"+review["application"]+"用途）"],verdict="PASS",
                measured=None,limit=None,op="",qualifiers={},missing=[],
                report=valid["TEST"]["number"],evidence=valid["TEST"]["id"],sha=review["report_sha"],
                note=review["note"],reviewer=review["reviewer"],nd_bounds=json.loads(review["nd_bounds"])))
        details.extend(matches)
        gaps.extend(mid + "：" + issue for issue in coverage_gaps(rules,link["class"],matches,customer,a17_reviewed=bool(review)))
    verdict = verdict_for(details, gaps)
    result = dict(item=item,customer=customer,supplier=supplier,verdict=verdict,versions=versions,gaps=gaps,details=details)
    if certification_screen:
        result.update(material_analysis=material_analysis, blocking_reasons=list(dict.fromkeys(gaps)),
                      review_points=list(dict.fromkeys(
                          f"{mid}：{point}" for mid, analysis in material_analysis.items() for point in analysis["review_points"])))
    return save_assessment(db,result,actor) if actor else result
