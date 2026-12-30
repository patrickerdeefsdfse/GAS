"""Render one supplier and one mailbox's notifications from a single pending-work snapshot."""
from collections import Counter
from datetime import date, timedelta
from html import escape

from core import active_reports_due, business_mail_contacts, one, reminder_policy, rows
import mineral_mail
from reports import add_library_status


CERT = "物料环保认证"
SURVEY = "环保调查"
MATERIAL = "均质材料认证"
MINERAL = "冲突矿产调查"
REPORT = "均质库报告待更新"
NEWS = "新公告"
PATHS = {
    CERT: "认证流程 → 待办任务",
    SURVEY: "认证流程 → 待办任务",
    MATERIAL: "认证流程 → 待办任务",
    MINERAL: "认证流程 → 冲突矿产调查 → 我的待办",
    REPORT: "材料填报 → 均质库 → 待更新",
    NEWS: "首页 → 系统公告",
}
PREVIEW_LIMIT = 5


def _category(notice):
    kind = notice["kind"]
    if kind in mineral_mail.KINDS:
        return MINERAL
    if kind == "报告更新":
        return REPORT
    if kind == NEWS:
        return NEWS
    return SURVEY if kind == "调查催办" or notice.get("task_kind") == SURVEY else CERT


def _material_counts(db, owner, today, pending, overdue):
    # Match SupplierPortal.reportNeedsUpdate, counting materials, not individual
    # reports. The displayed expiry remains the published one during renewal.
    materials = rows(db, """select m.id,m.state,m.revision from material m
        where m.supplier=? and m.state<>'DELETED' and not (
            exists(select 1 from link l join qa_fixture_source q on q.item=l.item and q.supplier=m.supplier
                   where l.material=m.id)
            and not exists(select 1 from link l where l.material=m.id and not exists(
                select 1 from qa_fixture_source q where q.item=l.item and q.supplier=m.supplier)))""", owner)
    if not materials:
        return
    add_library_status(db, materials, today=today)
    policy = reminder_policy(db, "report")
    due = set()
    if policy["enabled"]:
        cutoff = (date.fromisoformat(today) + timedelta(days=policy["lead_days"])).isoformat()
        due = {r["material"] for r in active_reports_due(db, today, cutoff, supplier=owner)
               if r["kind"] in ("TEST","ROHS","MSDS")}
    for material in materials:
        if material["state"] in ("DRAFT","OPEN"):
            pending[MATERIAL] += 1
        published = material["state"] == "PUBLISHED" or any(
            material[field] and material[field] < material["revision"]
            for field in ("rohs_expiry_revision","msds_expiry_revision"))
        if (material["id"] in due or material["library_status"] in ("EXPIRED","PENDING_UPDATE")
                or (published and material["report_status"] in ("已过期","即将过期"))):
            pending[REPORT] += 1
            if material["report_status"] == "已过期":
                overdue[REPORT] += 1


def _pending(db, owner, recipient, today, items):
    # Reuse the supplier inbox rules, including approved plans awaiting a date
    # and outstanding disputes. A survey-specific address only sees that survey.
    from mineral_survey import _DRAFT_DUE, _SUPPLIER_PENDING

    registered = any(c["enabled"] and c["email"].strip().casefold() == recipient
                     for c in business_mail_contacts(db, owner))
    pending = Counter()
    overdue = Counter()
    if registered:
        for task in rows(db, """select t.kind,count(*) n,
                sum(case when nullif(t.due,'') < ? then 1 else 0 end) late
                from task t where t.supplier=? and t.state='OPEN' and t.account_hold=0
                and (t.kind='环保调查' or not exists(select 1 from qa_fixture_source q
                     where q.item=t.item and q.supplier=t.supplier)) group by t.kind""", today, owner):
            category = SURVEY if task["kind"] == SURVEY else CERT
            pending[category] += task["n"]
            overdue[category] += task["late"]
        _material_counts(db, owner, today, pending, overdue)

    if owner != "QA-GPCM-SUPPLIER":
        for task in rows(db, f"""select t.id, coalesce({_DRAFT_DUE},nullif(t.correction_due,''),t.due) deadline,
                    a.task targeted from mineral_task t left join mineral_notice_target a on a.task=t.id
                    where t.supplier=? and {_SUPPLIER_PENDING}""", owner):
            if (task["targeted"] or not registered) and (MINERAL, task["id"]) not in items:
                continue
            pending[MINERAL] += 1
            if task["deadline"] and task["deadline"] < today:
                overdue[MINERAL] += 1
    return pending, overdue, registered


def _description(owner, notices):
    labels = "、".join(dict.fromkeys(n["kind"] for n in notices))
    descriptions = []
    for notice in notices:
        text = notice["body"].removeprefix(owner + "，")
        if notice["kind"] in mineral_mail.KINDS:
            # Keep the requirements, correction reasons and authenticated resource URL.
            # The recipient and navigation instructions belong to the whole email.
            lines = text.replace("https://gpm.megmeet.com:7443/", mineral_mail.SUPPLIER_ENTRY).splitlines()
            text = "\n".join(line for i, line in enumerate(lines)
                             if not (i == 1 and line.startswith("尊敬的"))
                             and not line.startswith(("登录 GPM 管理平台 →", "登录填报：",
                                                      "4. 登录 "+mineral_mail.SUPPLIER_ENTRY+" →")))
        if descriptions and text.partition("。")[0] == descriptions[0].partition("。")[0]:
            text = text.partition("。")[2]
        if text and text not in descriptions:
            descriptions.append(text)
    return f"【{labels}】" + "".join(descriptions)


def _instructions(owner, items):
    # Short messages keep their actionable references. Large mailings are
    # summarized, reserving the preview for notices requiring an explanation.
    if len(items) <= PREVIEW_LIMIT:
        selected = list(items.values())
    else:
        priority = ("任务退回", NEWS, mineral_mail.RETURNED, mineral_mail.CORRECTION,
                    mineral_mail.PLAN_DUE, mineral_mail.PLAN_LATE, mineral_mail.ISSUED)
        selected = []
        for kind in priority:
            groups = [group for group in items.values() if any(n["kind"] == kind for n in group)]
            selected.extend(group for group in groups[:PREVIEW_LIMIT] if group not in selected)
    lines = [f"{i}. {_description(owner, group)}" for i, group in enumerate(selected, 1)]
    if len(selected) < len(items):
        kinds = Counter(n["kind"] for group in items.values() for n in group)
        lines.insert(0, "本批通知类型　" + "、".join(f"{kind} {n} 条" for kind,n in kinds.items()))
        lines.append("请登录平台查看全部明细，及时签收新任务，优先处理逾期及退回事项。")
    return lines


def _table(data):
    cell = "border:1px solid #ccdcd6;padding:8px;text-align:left"
    output = ['<table style="width:100%;border-collapse:collapse;font-size:14px">']
    for index, row in enumerate(data):
        tag = "th" if index == 0 else "td"
        style = ("background:#146450;color:#fff" if index == 0 else
                 "background:#e7f3ed;font-weight:bold" if index == len(data)-1 else "")
        output.append(f'<tr style="{style}">')
        for column, value in enumerate(row):
            emphasis = ";color:#b3311e;font-weight:bold" if column == 2 and isinstance(value,int) and value else ""
            output.append(f'<{tag} style="{cell}{emphasis}">{escape(str(value))}</{tag}>')
        output.append("</tr>")
    return "".join(output) + "</table>"


def render_digest(db, owner, notices, today, platform, *, snapshot=None):
    recipient = notices[0]["recipient"].strip().casefold()
    items = {}
    for notice in notices:
        if notice.get("supplier",owner) != owner or notice["recipient"].strip().casefold() != recipient:
            raise ValueError("汇总邮件必须属于同一供应商及收件人")
        key = (_category(notice), notice.get("report_material") or notice["ref"].partition("@")[0])
        items.setdefault(key, []).append(notice)
    batch = Counter(category for category, _ in items)
    supplier = one(db, "select name from supplier_master where code=?", owner) if db is not None else None
    name = " ".join((supplier or {}).get("name","").split()) or owner
    greeting = f"尊敬的{name}，您好！"
    pending, overdue, registered = (_pending(db, owner, recipient, today.isoformat(), items)
                                    if db is not None else (Counter(), Counter(), False))
    scope = "贵司" if registered else "本次通知范围内"
    summary = f"{platform}本次共有 {len(items)} 项通知。"
    if db is not None:
        when = snapshot.strftime("%Y-%m-%d %H:%M:%S") if snapshot else today.isoformat()
        summary += (f"统计时间（北京时间）{when}。{scope}当前未处理 {sum(pending.values())} 项，"
                    f"其中逾期 {sum(overdue.values())} 项。")
    categories = [k for k in PATHS if batch[k] or pending[k]]
    data = [("待办事项", "未处理总数", "逾期未处理", "本次通知", "系统模块")]
    for k in categories:
        counted = db is not None and k != NEWS
        data.append((k, pending[k] if counted else "—", overdue[k] if counted else "—",
                     batch[k], PATHS[k].split(" → ")[1]))
    data.append(("合计", sum(pending.values()) if db is not None else "—",
                 sum(overdue.values()) if db is not None else "—", len(items), ""))
    note = "本次通知按事项去重，逾期数已包含在未处理总数中。"
    if REPORT in categories:
        note += "报告待更新按均质材料计数，同一材料多份报告只算一项，已过期计入逾期。"
    if NEWS in batch:
        note += "公告仅计入本次通知。"
    if any(k != NEWS for k in categories):
        note += "请以登录平台时的当前待办为准。"
    if any(k in (CERT,SURVEY,MATERIAL) for k in categories):
        note += "已提交、已撤销或已关闭的流程，请到「认证流程 → 流程查询」查看。已撤销并移除的任务无需办理。"
    details = _instructions(owner, items)
    paths = list(dict.fromkeys(PATHS[k] for k in categories))
    entry = mineral_mail.SUPPLIER_ENTRY
    table = "\n".join(" | ".join(map(str,row)) for row in data)
    plain = "\n\n".join([greeting, summary, table, note, *details,
                         "办理路径\n" + "\n".join(paths), "供应商平台入口\n" + entry])
    paragraphs = "".join("<p>" + escape(line).replace("\n","<br>") + "</p>" for line in details)
    html = ('<div lang="zh-CN" style="max-width:760px;color:#203934;line-height:1.65;font-family:Arial,sans-serif">'
            f'<p><strong>{escape(greeting)}</strong></p><p>{escape(summary)}</p>{_table(data)}'
            f'<p style="font-size:13px;color:#485f58">{escape(note)}</p>{paragraphs}'
            '<p><strong>办理路径</strong><br>' + '<br>'.join(map(escape,paths)) + '</p>'
            f'<p>供应商平台入口<br><a href="{entry}" style="color:#12634e">{entry}</a></p></div>')
    return len(items), plain, html
