"""Resolve live supplier mineral notices and schedule deadline reminders."""
from datetime import date, datetime, timedelta, timezone
from html import escape
import json
import re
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
PORTAL = SUPPLIER_ENTRY
CHASERS = (0, 15, 30)
ALL_TASKS = """select t.*,s.name supplier_name,coalesce(nullif(t.correction_due,''),t.due) deadline,
          coalesce((select e.id from mineral_event e where e.task=t.id and
                    e.action in ('下发调查','退回供应商','生成整改要求') order by e.at desc,e.id desc limit 1),'initial') round_id
          from mineral_task t join supplier_master s on s.code=t.supplier and s.active=1
          """
TRACKING = "exists(select 1 from mineral_plan_followup p where p.task=t.id and p.phase<>'PAUSED')"
LIVE = ALL_TASKS+"where t.state in ('OPEN','REMEDIATION') and t.dispute_state<>'PENDING' and not "+TRACKING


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
    disabled.update(other_supplier_addresses(db,supplier,addresses,registered))
    return [dict(email=email,enabled=bool(target["valid"] and email.lower() not in disabled)) for email in addresses]


def notify_task(db,kind,task,suffix,supplier,contacts=None):
    if contacts is None:
        contacts=business_mail_contacts(db,supplier)
    notify(db,kind,task+"@"+suffix,supplier,contacts=task_contacts(db,task,supplier,contacts))


def issue_defaults(resources,year="{year}",deadline="{due}"):
    """Shared copy for the editable staff form and notices sent by older clients."""
    versions={kind:[d["version"] for d in resources if d["kind"]==kind and d.get("active",1)==1]
              for kind in ("CMRT","EMRT")}
    templates="、".join(" 或 ".join(v if i or re.match(kind+r"\b",v,re.I) else kind+" "+v for i,v in enumerate(active))
                       if active else kind+" 最新发布版本" for kind,active in versions.items())
    return dict(title=f"麦格米特关于 {year} 年度冲突矿产调查的通知",
                requirements="麦格米特积极响应全球对冲突矿产的抵制，请贵司配合完成本年度调查。\n\n"
                f"一、提交要求\n1. 请于 {deadline} 前完成填报并提交。\n"
                f"2. 报告统计年度为 {year} 年。请使用 {templates}。\n"
                "3. 不涉及相关金属也请填写 DECLARATION（声明）页的公司名称、地址、联系人、签署人等信息，勿空缺或仅口头回复。\n"
                f"4. 登录 {PORTAL} → 认证流程 → 冲突矿产调查 → 待办任务，上传报告并提交。\n\n"
                "二、填写注意事项\n代理商请按与麦格米特交易的各个品牌原厂分别上传报告。请使用原始 Excel 工作簿（.xlsx），不要转为 PDF、图片或压缩包。\n\n"
                "三、数据用途\n仅用于汇总麦格米特冲突矿产报告并提供给有需要的客户，不向 RMI 等组织或其他第三方提供。")


def _reminder(task, day):
    elapsed=(day-date.fromisoformat(task["deadline"])).days
    if elapsed not in CHASERS:
        return None,""
    # A new return or compliance-list change may reuse an earlier deadline.
    # Give it its own cycle, and reject notices still queued for a previous round.
    return (DUE if elapsed==0 else OVERDUE), "@".join((task["deadline"],day.isoformat(),task["round_id"]))


def _plans(db, *, ident=None, through=None, details=False):
    # Schedule once per survey and date. Resolve the current factories at delivery.
    fields=",f.factory" if ident or details else ""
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
    if elapsed == -7 or elapsed in CHASERS:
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
        r["reminder"]=bool(reminder_number(kind,r["round"]))
        r["trigger"]="人工下发" if kind==ISSUED else "人工退回" if kind==RETURNED else "系统自动"
        r["error"]=r.pop("last_error") or (r["status"] if r["status"] in ("缺联系人","已关闭邮件推送") else "")
    return records


def generate(db, today):
    deadlines=[(today-timedelta(days=offset)).isoformat() for offset in CHASERS]
    records = rows(db, """select x.id,x.supplier,x.deadline,x.round_id from ("""+LIVE+""") x
                    where x.deadline in (?,?,?) and not exists(select 1 from reminder_schedule r
                    where r.kind in (?,?) and r.ref=x.id||'@'||x.deadline||'@'||x.round_id
                    and r.created_on=?)""",*deadlines,DUE,OVERDUE,today.isoformat())
    scheduled = []
    for task in records:
        kind, cycle = _reminder(task, today)
        if kind:
            scheduled.append((kind, cycle, task))
    for i in range(0,len(scheduled),200):
        part = scheduled[i:i+200]
        contacts = business_mail_contacts_for(db, {task["supplier"] for _,_,task in part})
        for kind,cycle,task in part:
            notify_task(db,kind,task["id"],cycle,task["supplier"],contacts.get(task["supplier"],[]))
            db.execute("""insert into reminder_schedule(kind,ref,created_on) values(?,?,?)
                        on conflict(kind,ref) do update set created_on=excluded.created_on""",
                       (kind,task["id"]+"@"+task["deadline"]+"@"+task["round_id"],today.isoformat()))


def live_tasks(db, keys):
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    return {t["id"]:t for t in rows(db,ALL_TASKS+"where t.id in ("+marks+")",*keys)}


def _date(stamp):
    return datetime.fromisoformat(stamp).astimezone(timezone(timedelta(hours=8))).date().isoformat()



def reminder_number(kind, ref):
    """Count scheduled follow-ups only; the plan's seven-day heads-up is not a chase."""
    if kind not in (DUE, OVERDUE, PLAN_DUE, PLAN_LATE):
        return 0
    try:
        _,deadline,scheduled,*_=ref.split("@")
        days=(date.fromisoformat(scheduled)-date.fromisoformat(deadline)).days
        return CHASERS.index(days)+1
    except ValueError:
        return 0


def _node_valid(task, kind, suffix, today):
    """Allow SMTP retries across midnight, never a stale deadline, round or cycle."""
    parts=suffix.split("@")
    if len(parts)<2:
        return False
    try:
        scheduled=date.fromisoformat(parts[1])
    except ValueError:
        return False
    if not 0 <= (today-scheduled).days <= 2:
        return False
    if kind in (PLAN_DUE,PLAN_LATE):
        # References created by older workers can include a per-file revision.
        return _plan_node(task,scheduled)==(kind,"@".join(parts[:2]))
    return _reminder(task,scheduled)==(kind,suffix)


def _issues(db, task, plan_due=""):
    """Only the currently submitted CMRTs. Exclude private drafts and other plan dates."""
    query="""select f.factory,f.kind,f.filename,f.evaluated from mineral_file f
             where f.task=? and f.submitted=1 and f.kind='CMRT'"""
    params=[task["id"]]
    if plan_due:
        query+=""" and f.submitted_due=? and exists(select 1 from mineral_plan_followup p
                where p.task=f.task and p.file_id=f.id and p.phase='ACTIVE' and p.due=f.submitted_due)"""
        params.append(plan_due)
    issues=[]
    for file in rows(db,query+" order by f.factory,f.filename,f.id",*params):
        for rec in json.loads(file.pop("evaluated") or "[]"):
            if rec["verdict"] in ("noncompliant","unlisted"):
                issues.append({**rec, **file,"supplier":task["supplier"],"supplier_name":task["supplier_name"],
                               "verdict_name":"未收录" if rec["verdict"]=="unlisted" else "不合规"})
    return issues


def _letter(db, notice, today, tasks=None):
    ident,_,suffix=notice["ref"].partition("@")
    task=(tasks if tasks is not None else live_tasks(db,[ident])).get(ident)
    if not task or task["dispute_state"]=="PENDING" or task["state"] not in ("OPEN","REMEDIATION"):
        return None
    kind=notice["kind"]
    number=reminder_number(kind,notice["ref"])
    year=task["year"]
    name=" ".join((task["supplier_name"] or task["supplier"]).split())
    deadline=task["deadline"]
    followup=(today+timedelta(days=7)).isoformat()
    issued=_date(task["created"])
    event=None
    plan_due=""
    if kind in (PLAN_DUE,PLAN_LATE):
        plans=[p for p in _plans(db,ident=ident) if _node_valid(p,kind,suffix,today)]
        if not plans:
            return None
        plan_due=deadline=plans[0]["deadline"]
        factories=sorted({p["factory"] for p in plans})
    else:
        if one(db,"select 1 from mineral_task t where t.id=? and "+TRACKING,ident):
            return None
        if kind in (DUE,OVERDUE):
            if not _node_valid(task,kind,suffix,today):
                return None
        else:
            expected={ISSUED:"下发调查", RETURNED:"退回供应商", CORRECTION:"生成整改要求"}[kind]
            if task["round_id"]!=suffix or (kind==ISSUED)!=(task["state"]=="OPEN"):
                return None
            event=one(db,"select note from mineral_event where task=? and id=? and action=?",ident,suffix,expected)
            if not event:
                return None
        factories=[f["name"] for f in rows(db,"select name from mineral_factory where task=? order by name",ident)]
    lines=[]
    after=[]
    issues=[]
    if kind==ISSUED:
        subject=f"关于 {year} 年度冲突矿产调查的通知"
        requirements=task["requirements"].replace("https://gpm.megmeet.com:7443/",SUPPLIER_ENTRY)
        if "一、提交要求" not in requirements:
            from mineral_resources import active_resources
            lines.append(issue_defaults(active_resources(db),year,deadline)["requirements"])
        if requirements:
            lines.append(requirements)
    elif kind==RETURNED:
        subject=f"冲突矿产调查退回整改通知（{name}）"
        lines+=[f"退回原因：{event['note']}",f"请于 {deadline} 前完成整改后重新提交。"]
    elif task["state"]=="OPEN":
        subject=f"催办（第{number}次）｜{year} 年度冲突矿产（CMRT / EMRT）调查填报（{name}）"
        lines+=[f"我司于 {issued} 发出的 {year} 年度冲突矿产调查通知，截至目前尚未收到贵司提交的报告。",
                f"烦请于 {followup}（本邮件发出后 7 天）内，登录 GPM 管理平台 → 认证流程 → 冲突矿产调查 → 待办任务完成上传。"
                "产品不涉及相关金属的，同样需在 DECLARATION 页面填写公司信息后上传。",
                "如逾期未提交，将影响双方后续合作及贵司供应商绩效评价。","感谢贵司的配合！"]
    else:
        issues=_issues(db,task,plan_due)
        if plan_due:
            remaining=(date.fromisoformat(plan_due)-today).days
            timing=f"将在 {remaining} 天后到期" if remaining>0 else "今日到期" if not remaining else f"已逾期 {-remaining} 天"
            lines.append(f"贵司提交的冶炼厂移除计划{timing}，整改完成时间为 {deadline}。")
        if event:
            lines.append(event["note"])
        if issues:
            subject=f"关于冲突矿产调查不合规冶炼厂移除的通知（{name}）"
            lines.append("经核查，贵司提交的 CMRT 报告中列示的以下冶炼厂或精炼厂，不符合我司客户及相关法规的管理要求，请按要求整改。")
            if any(row["verdict"]=="unlisted" for row in issues):
                after.append("未收录的冶炼厂可选择以下任一方式整改：\n1. 重新上传更新后的 CMRT 报告。\n2. 提交冶炼厂移除计划，说明移除时间。")
            if any(row["verdict"]=="noncompliant" for row in issues):
                after.append("判定为不合规的冶炼厂，请更新 CMRT 报告后重新提交。如对判定有异议，请申请异议复核。此类记录不能只提交移除计划。")
        else:
            # A returned declaration can require edits unrelated to any smelter.
            # Do not call a now-cleared CMRT noncompliant.
            subject=f"关于冲突矿产调查整改资料更新的通知（{name}）"
            if not event:
                prior=one(db,"select note from mineral_event where task=? and id=?",ident,task["round_id"])
                if prior and prior["note"] and not plan_due:
                    lines.append(prior["note"])
            after.append("请核对调查详情，更新报告或补充整改资料后重新送审。")
        if number:
            lines.insert(0,f"第 {number} 次催办，原整改截止日期为 {deadline}。")
        if plan_due and not number:
            after.append(f"请在 {deadline} 前登录 GPM 管理平台 → 认证流程 → 冲突矿产调查 → 待办任务更新报告并提交。")
        else:
            after.append(f"烦请于 {followup}（本邮件发出后 7 天）内，登录 GPM 管理平台 → 认证流程 → 冲突矿产调查 → 待办任务上传。")
        after+=["如逾期未提交，将影响双方后续合作及贵司供应商绩效评价。","感谢贵司的理解与配合！"]
    return dict(id=ident, supplier=task["supplier"],name=name,kind=kind,subject=subject,title=task["title"],
                factories="、".join(factories),lines=lines,after=after,issues=issues,
                url=SUPPLIER_ENTRY+"?"+urlencode({"page":"冲突矿产调查","mineral":ident}),
                resources=SUPPLIER_ENTRY+"api/minerals/tasks/"+ident+"/resources.zip")


def source(db, notice, today, tasks=None):
    letter=_letter(db,notice,today,tasks)
    if letter:
        return letter["supplier"], render_letters([letter])[0]


def delivery(db, notice, today, tasks):
    """Resolve everything under the final worker lock, including reopened reports and changed contacts."""
    letter=_letter(db,notice,today,tasks)
    if not letter:
        return None
    return dict(body=render_letters([letter])[0],subject=letter["subject"],supplier=letter["supplier"],
                mineral_letter=letter)


_ISSUE_COLUMNS=(("factory","原厂"),("filename","报告文件"),("metal","矿种"),("cid","CID"),
                ("name","冶炼厂"),("country","所在国家/地区"),("verdict_name","判定"))


def _table(issues):
    data=[[label for _,label in _ISSUE_COLUMNS]]
    data.extend([[str(row.get(k) or "—") for k,_ in _ISSUE_COLUMNS] for row in issues])
    plain="\n".join(" | ".join(row) for row in data)
    html=['<table style="border-collapse:collapse;width:100%;font-size:14px">']
    for index,row in enumerate(data):
        tag="th" if not index else "td"
        style="background:#146450;color:#fff" if not index else ""
        html.append(f'<tr style="{style}">'+''.join(
            f'<{tag} style="padding:6px;border:1px solid #c5d6cf;text-align:left;overflow-wrap:anywhere">{escape(v)}</{tag}>'
            for v in row)+'</tr>')
    return plain,"".join(html)+"</table>"


def render_letters(letters):
    """Keep identical instructions once when several factories are issued together."""
    greeting=f"尊敬的{letters[0]['name']}：\n\n您好！"
    if len(letters)>1:
        greeting+=f"\n\n本次共有 {len(letters)} 项通知。"
    grouped={}
    for letter in letters:
        key=(tuple(letter["lines"]),tuple(letter["after"]))
        grouped.setdefault(key,[]).append(letter)
    plain=[]
    html=['<div lang="zh-CN" style="max-width:820px;color:#193c32;font-family:Arial,sans-serif;line-height:1.65">']

    def paragraph(text):
        plain.append(text)
        html.append("<p>"+escape(text).replace("\n","<br>")+"</p>")

    paragraph(greeting)
    for (lines,after),group in grouped.items():
        for paragraph_text in lines:
            paragraph(paragraph_text)
        issues=[r for letter in group for r in letter["issues"]]
        if issues:
            table,rich=_table(issues)
            plain.append(table)
            html.append(rich)
        for paragraph_text in after:
            paragraph(paragraph_text)
        for letter in group:
            title=letter["title"]+(" · 原厂 "+letter["factories"] if letter["factories"] else "")
            plain.append(f"{title}\n登录填报：{letter['url']}\n下载模板及填写指南：{letter['resources']}")
            html.append(f'<p><strong>{escape(title)}</strong><br><a href="{escape(letter["url"])}">登录填报</a>　'
                        f'<a href="{escape(letter["resources"])}">下载模板及填写指南</a></p>')
    html.append("</div>")
    return "\n\n".join(plain),"".join(html)


def correction_attachment(letters):
    from mineral_excel import export_rows
    issues=[row for letter in letters for row in letter["issues"]]
    if not issues:
        return None
    columns = [("supplier","供应商编码"),("supplier_name","供应商名称"),("factory","原厂"),("kind","报告类型"),
               ("filename","填报文件"),("metal","矿种"),("cid","冶炼厂识别码"),
               ("name","冶炼厂"),("country","所在国家/地区"),("status","RMAP 状态"),
               ("verdict_name","判定"),("list_version","清单版本")]
    return {"filename":"不合规冶炼厂明细.xlsx","data":export_rows("整改明细",columns,issues),
            "subtype":"vnd.openxmlformats-officedocument.spreadsheetml.sheet"}

PENDING_COLUMNS = [
    ("supplier","供应商编码"),("supplier_name","供应商名称"),("factory","原厂"),("year","调查年度"),
    ("title","调查主题"),("stage","催办环节"),("issued","下发日期"),("deadline","本轮截止日期"),
    ("first","首次催办"),("second","第二次催办"),("third","第三次催办"),
    ("reply_by","最近反馈期限"),("state","反馈情况"),("id","调查编号")]


def third_reminder_pending(db, today, year=None):
    """Current rounds with all three different reminders actually accepted by SMTP."""
    cutoff=(today-timedelta(days=CHASERS[-1])).isoformat()
    table={}
    params=[cutoff,cutoff]
    if year:
        params.append(int(year))
    for task in rows(db,ALL_TASKS+"""where t.state in ('OPEN','REMEDIATION') and t.dispute_state<>'PENDING'
               and (coalesce(nullif(t.correction_due,''),t.due)<=? or exists(
                    select 1 from mineral_plan_followup p where p.task=t.id and p.phase='ACTIVE'
                    and p.due<=?))"""+(" and t.year=?" if year else ""),*params):
        table[task["id"]]=task
    plans={}
    for row in _plans(db,through=cutoff,details=True):
        plans.setdefault(row["id"],{}).setdefault(row["deadline"],set()).add(row["factory"])
    data=[]
    # Older workers added a fourth, file-revision component to plan notices.
    # Count such deliveries once per task and scheduled day. Ordinary reminders
    # also have a fourth component, but it identifies the specific survey round.
    legacy={}
    if plans:
        for row in db.execute("""select n.kind,n.ref,min(d.sent_at) as sent from notice n
            join notice_delivery d on d.notice_id=n.id
            where n.status='已投递' and n.kind in (?,?) and n.ref like ?
            group by n.kind,n.ref""",(PLAN_DUE,PLAN_LATE,"%@%@%@%")):
            ident,deadline,scheduled,_=row["ref"].split("@",3)
            if deadline in plans.get(ident,{}) and row["sent"]:
                key=(row["kind"],"@".join((ident,deadline,scheduled)))
                day=_date(row["sent"])
                legacy[key]=min(day,legacy.get(key,day))
    ids=list(table)
    for pos in range(0,len(ids),200):
        keys=ids[pos:pos+200]
        marks=",".join("?" for _ in keys)
        groups={}
        for row in rows(db,f"""select t.id,f.name from mineral_task t
                 left join mineral_factory f on f.task=t.id where t.id in ({marks}) and not {TRACKING}""",*keys):
            groups.setdefault(row["id"],set()).add(row["name"] or "")
        expected={}
        for ident in keys:
            task=table[ident]
            plan=ident not in groups
            deadlines=plans.get(ident,{}) if plan else {task["deadline"]:groups[ident]}
            for deadline,factories in deadlines.items():
                day=date.fromisoformat(deadline)
                letters=[]
                for offset in CHASERS:
                    scheduled=day+timedelta(days=offset)
                    kind,suffix=(_plan_node({"deadline":deadline},scheduled) if plan else _reminder(task,scheduled))
                    letters.append((kind,ident+"@"+suffix))
                factory="、".join(sorted(factories))
                expected[ident,deadline]=(factory,plan,letters)
        sent={key:legacy[key] for _,plan,letters in expected.values() if plan for key in letters if key in legacy}
        refs=[ref for _,_,letters in expected.values() for _,ref in letters]
        for start in range(0,len(refs),400):
            batch=refs[start:start+400]
            placeholders=",".join("?" for _ in batch)
            for n in rows(db,f"""select n.kind,n.ref,min(d.sent_at) as sent from notice n
                join notice_delivery d on d.notice_id=n.id
                where n.status='已投递' and n.ref in ({placeholders}) group by n.kind,n.ref""",*batch):
                if n["sent"]:
                    ref_key=(n["kind"],n["ref"])
                    day=_date(n["sent"])
                    sent[ref_key]=min(day,sent.get(ref_key,day))
        for (ident,deadline),(factory,plan,letters) in expected.items():
            if not all(key in sent for key in letters):
                continue
            task=table[ident]
            first,second,third=(sent[key] for key in letters)
            reply_by=date.fromisoformat(third)+timedelta(days=7)
            stage="移除计划" if plan else "首次填报" if task["state"]=="OPEN" else "退回或清单更新整改"
            data.append(dict(id=ident,supplier=task["supplier"],supplier_name=task["supplier_name"],
                             title=task["title"],year=task["year"],issued=_date(task["created"]),factory=factory,
                             stage=stage,deadline=deadline,first=first,second=second,third=third,reply_by=reply_by.isoformat(),
                             state="已过反馈期，未提交" if today>reply_by else "反馈期内，未提交"))
    return sorted(data,key=lambda r:(r["reply_by"],r["supplier"],r["factory"],r["id"]))
