"""Resolve live supplier mineral notices and schedule deadline reminders."""
from datetime import date, datetime, timedelta, timezone
import json
import os
from urllib.parse import urlencode

from core import business_mail_contacts, business_mail_contacts_for, notify, one, rows


ISSUED = "矿产调查下发"
RETURNED = "矿产调查退回"
CORRECTION = "矿产调查整改"
DUE = "矿产调查到期提醒"
OVERDUE = "矿产调查逾期催办"
PLAN_DUE="矿产调查移除计划到期提醒"
PLAN_LATE="矿产调查移除计划逾期催办"
KINDS = (ISSUED, RETURNED, CORRECTION, DUE, OVERDUE, PLAN_DUE, PLAN_LATE)
SUPPLIER_ENTRY = "https://gpm.megmeet.com:7442/"
PORTAL = (SUPPLIER_ENTRY if os.environ.get("ENV_GPM_SPLIT_PORTS")=="1"
          else "https://gpm.megmeet.com:7443/")
ALL_TASKS = """select t.*,s.name supplier_name,coalesce(nullif(t.correction_due,''),t.due) deadline
          from mineral_task t join supplier_master s on s.code=t.supplier and s.active=1
          """
TRACKING = "exists(select 1 from mineral_plan_followup p where p.task=t.id and p.phase<>'PAUSED')"
LIVE = ALL_TASKS+"where t.state in ('OPEN','REMEDIATION') and not "+TRACKING


def task_contacts(db, task, supplier, registered):
    """A one-survey recipient never changes account recovery, other tasks or supplier preferences."""
    from mineral_recipients import other_supplier_addresses
    target=one(db,"""select a.email,case when x.active=1 and x.name=a.supplier_name and x.code=?
                      and exists(select 1 from account u where u.supplier=x.code and u.enabled=1 and u.role='supplier')
                      then 1 else 0 end valid
                      from mineral_notice_target a left join supplier_master x on x.code=a.supplier
                      where a.task=?""",supplier,task)
    if target is None:
        return registered
    addresses=[target["email"]]+[r["email"] for r in rows(db,
        "select email from mineral_notice_extra where task=? order by email",task)]
    disabled={c["email"].lower() for c in registered if not c["enabled"]}
    disabled.update(other_supplier_addresses(db,supplier,addresses))
    return [dict(email=email,enabled=bool(target["valid"] and email.lower() not in disabled)) for email in addresses]


def notify_task(db,kind,task,suffix,supplier,contacts=None):
    if contacts is None:
        contacts=business_mail_contacts(db,supplier)
    notify(db,kind,task+"@"+suffix,supplier,contacts=task_contacts(db,task,supplier,contacts))


def issue_defaults(resources,year="{year}",deadline="{due}"):
    """Shared copy for the editable staff form and notices sent by older clients."""
    versions={kind:[d["version"] for d in resources if d["kind"]==kind and d.get("active",1)==1]
              for kind in ("CMRT","EMRT")}
    templates="、".join(kind+(" "+" 或 ".join(active) if active else " 最新发布版本")
                       for kind,active in versions.items())
    return dict(title=f"麦格米特关于 {year} 年度冲突矿产调查的通知",
                requirements="麦格米特积极响应全球对冲突矿产的抵制，请贵司配合完成本年度调查。\n\n"
                f"一、提交要求\n1. 请于 {deadline} 前完成填报并提交。\n"
                f"2. 报告统计年度为 {year} 年。请使用 {templates}。\n"
                "3. 不涉及相关金属也请填写 DECLARATION（声明）页的公司名称、地址、联系人、签署人等信息，勿空缺或仅口头回复。\n"
                f"4. 登录 {PORTAL} → 认证流程 → 冲突矿产调查 → 待办任务，上传报告并提交。\n\n"
                "二、填写注意事项\n代理商请按与麦格米特交易的各个品牌原厂分别上传报告。请使用原始 Excel 工作簿（.xlsx），不要转为 PDF、图片或压缩包。\n\n"
                "三、数据用途\n仅用于汇总麦格米特冲突矿产报告并提供给有需要的客户，不向 RMI 等组织或其他第三方提供。")


def _reminder(deadline, today):
    due = date.fromisoformat(deadline)
    elapsed = (today - due).days
    if -3 <= elapsed <= 0:
        return DUE, (due-timedelta(days=3)).isoformat()
    if elapsed >= 7:
        return OVERDUE, (due+timedelta(days=(elapsed//7)*7)).isoformat()
    return None, ""


def _plans(db, *, ident=None, through=None):
    # Schedule once per survey and date. Resolve the current factories at delivery.
    fields=",f.factory" if ident else ""
    sql=f"""select distinct t.id,t.supplier,p.due deadline{fields}
        from mineral_plan_followup p join mineral_task t on p.task=t.id
        join mineral_file f on f.id=p.file_id and f.task=p.task
        join supplier_master s on s.code=t.supplier and s.active=1
        where p.phase='ACTIVE' and t.state='REMEDIATION' and t.dispute_state<>'PENDING'
        and f.kind='CMRT' and f.submitted=1 and f.submitted_plan<>'' and f.submitted_due=p.due"""
    if ident:
        sql+=" and t.id=?"
    else:
        sql+=" and p.due<=?"
    for row in db.execute(sql,(ident or through,)):
        yield dict(row)


def _plan_node(task,today):
    elapsed=(today-date.fromisoformat(task["deadline"])).days
    if elapsed in (-7,0) or (elapsed>0 and elapsed%15==0):
        return (PLAN_DUE if elapsed<=0 else PLAN_LATE),task["deadline"]+"@"+today.isoformat()
    return None,""


def generate_plans(db,today):
    import mineral_followup as followup
    day=today.isoformat()
    # Called with the worker write lock. Approval later the same day must still be picked up.
    if one(db,"select 1 from reminder_schedule where kind=? and ref=? and created_on=?",followup.DAILY_SCAN,"daily",day):
        return
    followup.backfill(db)
    followup.finish_confirmed(db,today)
    db.execute("""insert into reminder_schedule(kind,ref,created_on) values(?,?,?)
            on conflict(kind,ref) do update set created_on=excluded.created_on""",(followup.DAILY_SCAN,"daily",day))
    for task in _plans(db,through=(today+timedelta(days=7)).isoformat()):
        kind,node=_plan_node(task,today)
        if not kind:
            continue
        ref=task["id"]+"@"+node
        # Older workers appended a report revision. Clearing one of several reports
        # can change that revision without changing the supplier's deadline.
        prior=one(db,"select 1 from notice where kind=? and (ref=? or ref like ?) limit 1",
                  kind,ref,ref+"@%")
        elapsed=(today-date.fromisoformat(task["deadline"])).days
        timing="将在 7 天后到期" if elapsed<0 else "今日到期" if not elapsed else f"已逾期 {elapsed} 天"
        reminder=f"{day} 提醒：冶炼厂移除计划（{task['deadline']}）{timing}，请更新 CMRT 并重新送审。"
        if not prior:
            notify_task(db,kind,task["id"],node,task["supplier"])
            followup._system_event(db,task["id"],"移除计划待办提醒",reminder)
        db.execute("""update mineral_plan_followup set reminder=?
            where task=? and due=? and phase='ACTIVE' and reminder<>?""",
            (reminder,task["id"],task["deadline"],reminder))


def annotate_issuance(db,tasks):
    """Flag blocked, unsubmitted invitations for employees without returning any recipient data."""
    pending={t["id"]:t for t in tasks if t["state"]=="OPEN"}
    if not pending:
        return
    marks=",".join("?" for _ in pending)
    for row in db.execute(f"""select t.id,
            exists(select 1 from account a where a.supplier=t.supplier and a.role='supplier'
                   and a.enabled=1) has_account,
            exists(select 1 from mineral_event e join notice n on n.kind=? and n.ref=e.task||'@'||e.id
                   where e.task=t.id and e.action='下发调查' and n.status='缺联系人'
                   and not exists(select 1 from notice sent where sent.kind=n.kind and sent.ref=n.ref
                                  and sent.recipient<>'')) missing
            from mineral_task t where t.id in ({marks})""",(ISSUED,*pending)):
        issues=[]
        if not row["has_account"]:
            issues.append("无启用账号")
        if row["missing"]:
            issues.append("下发邮件缺联系人")
        if issues:
            pending[row["id"]]["issuance_warning"]=" · ".join(issues)


def notification_history(db,ident):
    records=rows(db,"""select n.id,n.kind,n.status,n.ref,n.recipient,d.sent_at,d.last_error
        from notice n left join notice_delivery d on d.notice_id=n.id
        where n.kind like ? and n.ref like ? order by coalesce(d.sent_at,'') desc,n.id desc""","矿产调查%",ident+"@%")
    for r in records:
        kind=r["kind"]
        r["round"]=r.pop("ref")
        r["reminder"]=kind in (DUE,OVERDUE,PLAN_DUE,PLAN_LATE)
        r["trigger"]="人工下发" if kind==ISSUED else "人工退回" if kind==RETURNED else "系统自动"
        r["error"]=r.pop("last_error") or (r["status"] if r["status"] in ("缺联系人","已关闭邮件推送") else "")
    return records


def generate(db, today):
    cutoff = (today+timedelta(days=3)).isoformat()
    # Remember each deadline/cycle so a worker restart or missed run sends it only once.
    records = rows(db, """select x.id,x.supplier,x.deadline,l.created_on as last_due,o.created_on as last_overdue
           from ("""+LIVE+""") x left join reminder_schedule l on l.kind=? and l.ref=x.id
           left join reminder_schedule o on o.kind=? and o.ref=x.id where x.deadline<=?""", DUE,OVERDUE,cutoff)
    scheduled = []
    for task in records:
        kind, cycle = _reminder(task["deadline"], today)
        if kind and cycle != task["last_due" if kind == DUE else "last_overdue"]:
            scheduled.append((kind, cycle, task))
    for i in range(0,len(scheduled),200):
        part = scheduled[i:i+200]
        contacts = business_mail_contacts_for(db, {task["supplier"] for _,_,task in part})
        for kind,cycle,task in part:
            notify_task(db,kind,task["id"],cycle,task["supplier"],contacts.get(task["supplier"],[]))
            db.execute("""insert into reminder_schedule(kind,ref,created_on) values(?,?,?)
                        on conflict(kind,ref) do update set created_on=excluded.created_on""",
                       (kind,task["id"],cycle))


def live_tasks(db, keys):
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    return {t["id"]:t for t in rows(db,ALL_TASKS+"where t.id in ("+marks+")",*keys)}


def _date(stamp):
    return datetime.fromisoformat(stamp).astimezone(timezone(timedelta(hours=8))).date().isoformat()


def source(db, notice, today, tasks=None):
    ident, _, suffix = notice["ref"].partition("@")
    task = (tasks if tasks is not None else live_tasks(db,[ident])).get(ident)
    if not task:
        return None
    kind = notice["kind"]
    name=task["supplier_name"] or task["supplier"]
    year=task["year"]
    issued=_date(task["created"])
    deadline=task["deadline"]
    followup=(today+timedelta(days=7)).isoformat()
    lines=[f"{task['supplier']}，冲突矿产调查《{task['title']}》。",f"尊敬的{name}，您好！"]
    if kind in (PLAN_DUE,PLAN_LATE):
        # Accept queued references written before the revision suffix was retired.
        node="@".join(suffix.split("@",2)[:2])
        plans=[p for p in _plans(db,ident=ident) if _plan_node(p,today)==(kind,node)]
        if not plans:
            return None
        timing="已逾期" if kind==PLAN_LATE else "今日到期" if plans[0]["deadline"]==today.isoformat() else "将在 7 天后到期"
        lines+=[f"贵司提交的冶炼厂移除计划{timing}，整改完成时间为 {plans[0]['deadline']}。",
                "涉及原厂："+"、".join(sorted({p['factory'] for p in plans})),
                "请按计划移除未收录冶炼厂，进入本次调查更新 CMRT，并重新提交。"]
    elif task["state"] not in ("OPEN","REMEDIATION"):
        return None
    elif one(db,"select 1 from mineral_task t where t.id=? and "+TRACKING,ident):
        return None
    elif kind in (DUE,OVERDUE):
        if _reminder(deadline,today)!=(kind,suffix):
            return None
        if task["state"]=="OPEN":
            lines+=[f"我司于 {issued} 发出 {year} 年度冲突矿产调查通知，截至目前尚未收到贵司提交的报告。",
                    "请上传 CMRT 和 EMRT。不涉及相关金属也请填写 DECLARATION 公司信息。无冶炼厂明细请先联系环保专员核实。"]
        else:
            event=one(db,"""select at from mineral_event where task=? and action in ('退回供应商','生成整改要求')
                        order by at desc limit 1""",ident)
            when=_date(event["at"]) if event else issued
            lines+=[f"我司于 {when} 发出整改通知，尚未收到贵司更新的整改资料。",
                    "请重新上传更新后的 CMRT，或对未收录冶炼厂提交移除计划并填写整改完成时间。"]
        lines += [f"原截止日期为 {deadline}。请于 {followup} 前（本邮件发出后 7 天内）完成反馈。",
                  "逾期未处理将影响双方后续合作及贵司供应商绩效评价。"]
    else:
        event = one(db,"""select id,action,note from mineral_event where task=? and
              action in ('下发调查','退回供应商','生成整改要求') order by at desc,id desc limit 1""",ident)
        expected = {ISSUED:"下发调查", RETURNED:"退回供应商", CORRECTION:"生成整改要求"}[kind]
        if not event or event["id"]!=suffix or event["action"]!=expected:
            return None
        if kind==ISSUED:
            if task["state"]!="OPEN":
                return None
            # New tasks store the full edited notification. Older tasks only
            # carried a short supplement, so resolve their pinned editions.
            if "一、提交要求" not in task["requirements"]:
                from mineral_resources import active_resources
                lines.append(issue_defaults(active_resources(db),year,deadline)["requirements"])
            if task["requirements"]:
                lines.append(task["requirements"])
        else:
            if task["state"]!="REMEDIATION":
                return None
            lines.append(("退回原因：" if kind==RETURNED else "整改要求：")+event["note"])
            if kind==CORRECTION:
                lines+=["请核对附件中的 CMRT 冶炼厂清单，重新上传更新后的报告。未收录项也可提供移除计划并说明整改完成时间。"]
            lines.append(f"请于 {deadline} 前完成整改。")
    contacts = rows(db,"select name,email,phone from company_contact_directory order by id limit 3")
    lines.append("咨询联系人："+"；".join(" ".join(str(c[k]) for k in ("name","email","phone") if c[k]) for c in contacts)
                 if contacts else "如有疑问，请联系日常对接的麦格米特采购或环保专员。")
    lines.append("登录 GPM 管理平台 → 认证流程 → 冲突矿产调查，打开本次调查并提交。感谢贵司配合！")
    url = PORTAL+"?"+urlencode({"page":"冲突矿产调查","mineral":ident})
    lines += ["登录填报："+url, "登录后下载调查资料（模板及填写指南）："+PORTAL+"api/minerals/tasks/"+ident+"/resources.zip"]
    return task["supplier"], "\n".join(lines)


def subject(db, notice):
    task=one(db,"""select t.year,t.state,s.name from mineral_task t join supplier_master s on t.supplier=s.code
               where t.id=?""",notice["ref"].partition("@")[0])
    name=" ".join(task["name"].split())
    if notice["kind"]==ISSUED:
        return f"关于 {task['year']} 年度冲突矿产调查的通知"
    if notice["kind"]==CORRECTION:
        return f"关于冲突矿产调查不合规冶炼厂移除的通知（{name}）"
    if notice["kind"] in (DUE,OVERDUE) and task["state"]=="OPEN":
        return f"催办｜{task['year']} 年度冲突矿产（CMRT / EMRT）调查填报（{name}）"
    if notice["kind"]==RETURNED:
        return f"冲突矿产调查退回整改通知（{name}）"
    return f"催办｜冲突矿产调查冶炼厂移除整改（{name}）"


def correction_attachment(db, ident):
    from mineral_excel import export_rows
    issues = []
    for f in rows(db, """select t.supplier,s.name supplier_name,f.factory,f.kind,f.filename,f.evaluated
        from mineral_file f join mineral_task t on f.task=t.id join supplier_master s on s.code=t.supplier
        where f.task=? and f.submitted=1 and f.kind='CMRT' order by f.factory,f.kind,f.filename,f.id""",ident):
        issues.extend({**row, **{k:f[k] for k in ("supplier","supplier_name","factory","kind","filename")}} for row in json.loads(f["evaluated"])
                      if row["verdict"] in ("noncompliant","unlisted"))
    if not issues:
        return None
    columns = [("supplier","供应商编码"),("supplier_name","供应商名称"),("factory","原厂"),("kind","报告类型"),
               ("filename","填报文件"),("metal","矿种"),("cid","冶炼厂识别码"),
               ("name","冶炼厂"),("country","所在国家/地区"),("status","RMAP 状态"),("list_version","清单版本")]
    return {"filename":f"不合规冶炼厂明细-{ident}.xlsx","data":export_rows("整改明细",columns,issues),
            "subtype":"vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
