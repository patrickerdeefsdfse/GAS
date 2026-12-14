"""Resolve live supplier mineral notices and schedule deadline reminders."""
from datetime import date, timedelta
import json
from urllib.parse import urlencode

from core import business_mail_contacts_for, notify, one, rows


ISSUED = "矿产调查下发"
RETURNED = "矿产调查退回"
CORRECTION = "矿产调查整改"
DUE = "矿产调查到期提醒"
OVERDUE = "矿产调查逾期催办"
KINDS = (ISSUED, RETURNED, CORRECTION, DUE, OVERDUE)
PORTAL = "https://gpm.megmeet.com:7443/"
LIVE = """select t.*,coalesce(nullif(t.correction_due,''),t.due) deadline
          from mineral_task t join supplier_master s on s.code=t.supplier and s.active=1
          where t.state in ('OPEN','REMEDIATION')"""


def _reminder(deadline, today):
    due = date.fromisoformat(deadline)
    elapsed = (today - due).days
    if -3 <= elapsed <= 0:
        return DUE, (due-timedelta(days=3)).isoformat()
    if elapsed >= 7:
        return OVERDUE, (due+timedelta(days=(elapsed//7)*7)).isoformat()
    return None, ""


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
            notify(db,kind,task["id"]+"@"+cycle,task["supplier"],contacts=contacts.get(task["supplier"],[]))
            db.execute("""insert into reminder_schedule(kind,ref,created_on) values(?,?,?)
                        on conflict(kind,ref) do update set created_on=excluded.created_on""",
                       (kind,task["id"],cycle))


def live_tasks(db, keys):
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    return {t["id"]:t for t in rows(db,LIVE+" and t.id in ("+marks+")",*keys)}


def source(db, notice, today, tasks=None):
    ident, _, suffix = notice["ref"].partition("@")
    task = tasks.get(ident) if tasks is not None else one(db,LIVE+" and t.id=?",ident)
    if not task:
        return None
    kind = notice["kind"]
    lines = [f"{task['supplier']}，冲突矿产调查《{task['title']}》。截止日期 {task['deadline']}。"]
    if kind in (DUE,OVERDUE):
        if _reminder(task["deadline"],today)!=(kind,suffix):
            return None
        lines.append("请在截止日前完成填报。" if kind==DUE else "调查已逾期，请尽快完成填报。")
    else:
        event = one(db,"""select id,action,note from mineral_event where task=? and
              action in ('下发调查','退回供应商','生成整改要求') order by at desc,id desc limit 1""",ident)
        expected = {ISSUED:"下发调查", RETURNED:"退回供应商", CORRECTION:"生成整改要求"}[kind]
        if not event or event["id"]!=suffix or event["action"]!=expected:
            return None
        if kind==ISSUED:
            if task["state"]!="OPEN":
                return None
            if task["requirements"]:
                lines.append("调查要求："+task["requirements"])
            lines.append("请逐家原厂填写 CMRT 和 EMRT，或在平台登记无法获取的原因。")
            contacts = rows(db,"select name,email,phone from company_contact_directory order by id limit 3")
            lines.append("咨询联系人："+"；".join(" ".join(str(c[k]) for k in ("name","email","phone") if c[k]) for c in contacts)
                         if contacts else "如有疑问，请联系日常对接的麦格米特采购或环保专员。")
        else:
            if task["state"]!="REMEDIATION":
                return None
            lines.append(("退回原因：" if kind==RETURNED else "整改要求：")+event["note"])
    url = PORTAL+"?"+urlencode({"page":"冲突矿产调查","mineral":ident})
    lines += ["登录填报："+url, "登录后下载调查资料（模板及填写指南）："+PORTAL+"api/minerals/tasks/"+ident+"/resources.zip"]
    return task["supplier"], "\n".join(lines)


def correction_attachment(db, ident):
    from mineral_excel import export_rows
    issues = []
    for f in rows(db, """select factory,filename,evaluated from mineral_file
        where task=? and active=1 and kind='CMRT' order by factory,filename,id""",ident):
        issues.extend({**row, "factory":f["factory"],"filename":f["filename"]} for row in json.loads(f["evaluated"])
                      if row["verdict"]=="noncompliant")
    if not issues:
        return None
    columns = [("factory","原厂"),("filename","填报文件"),("metal","矿种"),("cid","冶炼厂识别码"),
               ("name","冶炼厂"),("country","所在国家/地区"),("status","RMAP 状态"),("list_version","清单版本")]
    return {"filename":f"不合规冶炼厂明细-{ident}.xlsx","data":export_rows("整改明细",columns,issues),
            "subtype":"vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
