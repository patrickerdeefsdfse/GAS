"""Employee item-certification queries. Project ids before fetching the wide task rows."""
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from unicodedata import normalize

import flow_review
import portal
from core import Problem, js, one, require, rows
from display_labels import display_label
from iam_auth import active_employees
from reports import add_library_status, library_report_status
from review_insights import ACTOR, annotate_approvals


_KIND = "coalesce(t.kind,'')<>'环保调查'"
_STAGE = " left join flow_review_stage st on st.subject='task' and st.ref=cast(t.id as text)"
_FILTERS = {"flow_type", "status_name", "review_channel"}
_COLUMNS = _FILTERS | {
    "id", "flow_id", "cert_origin", "item", "item_name", "brand", "mpn", "supplier",
    "supplier_name", "submitted_at", "due", "overdue", "review_note", "report_status",
    "current_handler", "revision", "survey_title", "certification_analysis", "issued", "received",
}
_STATUS = """case
    when t.account_hold=1 then '暂存（待开通或激活账号）'
    when t.state in ('CLOSED','PUBLISHED') then '通过'
    when t.state in ('CANCELED','CANCELLED') then '已终止'
    when t.state='REVIEW' then '待审核'
    when t.state in ('OPEN','DRAFT') then case when coalesce(sub.review_note,'')<>'' then '驳回' else '待提交' end
    else '待核实' end"""
_ORIGIN = """case
    when t.kind='变更重认证' and t.issue_source='MES_PCN' then 'MES PCN · 变更重认证'
    when t.kind='变更重认证' and t.issue_source='SUPPLIER_PCN' then '供应商 PCN · 变更重认证'
    when t.kind='变更重认证' and t.issue_source='EMPLOYEE_PCN' then '员工 PCN · 变更重认证'
    when t.kind='首次认证' and t.issue_source='manual' then '员工补发 · 首次认证'
    when t.kind='首次认证' and t.reason in ('ERP 自动发起物料认证','ERP 手工发起物料认证') then 'ERP · 首次认证'
    when t.kind='首次认证' and t.reason='订单触发' and t.order_no<>'' and t.line<>'' then '订单触发 · 首次认证'
    else coalesce(nullif(t.kind,''),'来源待核实') end"""
_CHANNEL = """case when t.state='CLOSED' then coalesce((
    select case when a.actor=p.auto_actor then 'AI 自动审核' else '人工审核' end
    from flow_review_archive a where a.subject='task' and a.ref=cast(t.id as text)
      and a.supplier=t.supplier and a.revision is null and a.action='approve' and a.actor<>''
    order by a.id desc limit 1),'历史未记录') else '' end"""
_OVERDUE = """case when t.account_hold=1 then '暂未计时' when t.state not in ('OPEN','REVIEW') then '已办结'
    when coalesce(t.due,'')='' then '待核实' when t.due<p.today then '已逾期'
    when t.due=p.today then '今日到期' else '期限内' end"""


def _staff(user):
    require(user.get("role") in ("reviewer", "reader") and not user.get("supplier") and user.get("name"),
            "仅员工可查询物料认证任务")


def _number(args, key, default, minimum=1, maximum=2**63-1):
    value = str(args.get(key, default))
    require(len(value) <= 19 and value.isascii() and value.isdecimal() and minimum <= int(value) <= maximum,
            "分页参数无效 " + key)
    return int(value)


def _text(value, limit):
    require(isinstance(value, str) and len(value) <= limit and "\x00" not in value, "任务筛选条件无效或过长")
    return value.strip()


def _criteria(raw, allowed):
    if isinstance(raw, str):
        try:
            raw = json.loads(_text(raw, 12000))
        except (ValueError, RecursionError):
            raise Problem("任务筛选条件格式无效") from None
    require(isinstance(raw, dict) and raw.keys() <= allowed, "任务筛选列无效")
    return {key: v for key, value in raw.items() if (v := _text(value, 100))}


def _pending(db, user):
    # isStaffPending includes unassigned work and owners who have lost their access.
    others = active_employees(db, local=flow_review._local())
    others.pop(user["name"], None)
    source = "json_each(?)" if isinstance(db, sqlite3.Connection) else "jsonb_each_text(cast(? as jsonb))"
    return f"t.state='REVIEW' and (st.reviewer is null or st.reviewer not in (select key from {source}))", js(others)


def _minute(value):
    try:
        return portal.local_minute(value)
    except (OverflowError, ValueError):
        return ""


def _hydrate(db, ids):
    if not ids:
        return []
    # Bound the number of parameters even for a 1,000-row export page on SQLite.
    result = {}
    for start in range(0, len(ids), 400):
        batch = ids[start:start+400]
        marks = ",".join("?" for _ in batch)
        for task in rows(db, portal.task_query(False) + f" where t.id in ({marks}) and {_KIND}", *batch):
            task["submitted_at_local"] = _minute(task.get("submitted_at"))
            result[task["id"]] = task
    tasks = [result[num] for num in ids if num in result]
    flow_review.fill_reviewers(db, tasks)
    annotate_approvals(db, tasks, [])
    return tasks


def overview(db, user):
    _staff(user)
    pending, owners = _pending(db, user)
    source = f" from task t {_STAGE} where {_KIND} and {pending}"
    count = one(db, "select count(*) as n" + source, owners)["n"]
    priority = rows(db, "select t.id" + source +
                    " and t.account_hold=0 and t.due<>'' order by t.due,t.id limit 3", owners) if count else []
    flags = one(db, f"""select exists(select 1 from task t where {_KIND} and t.account_hold=1) as held,
        exists(select 1 from task t where {_KIND} and t.state in ('CANCELLED','CANCELED') and t.account_hold=0) as cancelled""")
    return _hydrate(db, [r["id"] for r in priority]), dict(pending=count, held=bool(flags["held"]),
                                                          cancelled=bool(flags["cancelled"]))


def _fold(value):
    return normalize("NFKC", value or "").strip().lower()


def _contains(db, expr):
    # Substring search treats % and _ literally, as ColumnSearch.jsx does.
    value = f"coalesce(nullif(trim({expr}),''),'—')"
    if isinstance(db, sqlite3.Connection):
        return f"instr(staff_fold({value}),?)>0"
    return f"strpos(lower(normalize({value},NFKC)),?)>0"


def _search_columns(scope, term):
    if not term:
        return []
    # Flow id already includes the numeric id, and supplier includes the name.
    names = ["flow_id", "item", "supplier", "item_name", "brand", "mpn", "cert_origin",
             "review_note", "current_handler", "due", "submitted_at"]
    # These CASEs only return literal labels. Omit a costly archive lookup when
    # searching for a PN, supplier or item that cannot match any approval label.
    labels = {"flow_type":"物料环保认证流程", "status_name":_STATUS, "overdue":_OVERDUE}
    if scope == "history":
        labels["review_channel"] = _CHANNEL
    names.extend(k for k, sql in labels.items() if term in _fold(sql) or term == "—")
    if term == "—":
        names.append("revision" if scope == "history" else "certification_analysis")
    return names + ["report_status"]


def _report_text(m, today):
    """Same linked-material labels, published revision and validity dates as TaskCenter."""
    info = [] if m["rohs_expires"] and m["msds_expires"] else ["报告缺项"]
    if m["report_status"]:
        info.append(m["report_status"])
    def details(key):
        expiry, revision = m[key+"_expires"], m[key+"_expiry_revision"]
        if not expiry:
            return "失效日期待核实" if revision is not None else "暂无报告记录"
        status = library_report_status({"rohs_expires": expiry}, today)
        suffix = f"（已发布第 {revision} 版）" if revision != m["revision"] else (
            "" if m["state"] == "PUBLISHED" else "（未发布）")
        return f"{status} {expiry[2:]}{suffix}"
    return f"{m['id']} · {' / '.join(info)} (RoHS {details('rohs')} / MSDS {details('msds')})"


def _report_match(db, term, today, params):
    # Search by material identifier without re-reading every report for ordinary PN, item
    # or supplier terms. Only validity/date searches need the report annotations.
    links = """select l.item,m.supplier from link l join material m on m.id=l.material
               join item i on i.code=l.item where m.state<>'DELETED'"""
    # l.material is the same identifier as m.id. Filter the links first so unrelated
    # item and PN searches need no material detail or evidence reads.
    match = _contains(db, "l.material")
    params.append(term)
    if ("·" in term
            or (all(c in "0123456789 -/().rohsmd已过期即将有效报告缺项失效日期待核实暂无记录发布第版未" for c in term)
                and (any(c in "rohsmd已过期即将有效报告缺项失效日期待核实暂无记录发布第版未/()" for c in term)
                     or bool(re.search(r"\d-\d", term))))):
        matched, after = [], ""
        # Displayed dates use YY-MM-DD. Longer digit runs outside the material
        # identifier can only be a previous publication's revision number.
        revision = max((int(s[:9]) for s in re.findall(r"[0-9]{3,}", term)), default=0) if "·" not in term else 0
        while True:
            batch = rows(db, """select m.id,m.revision,m.state from material m where m.state<>'DELETED'
                and m.id>? and m.revision>? and exists(select 1 from link l where l.material=m.id)
                order by m.id limit 400""", after, revision)
            if not batch:
                break
            add_library_status(db, batch, today)
            matched.extend(m["id"] for m in batch if term in _fold(_report_text(m, today)))
            after = batch[-1]["id"]
            if len(batch) < 400:
                break
        if matched:
            table = "json_each(?)" if isinstance(db, sqlite3.Connection) else "jsonb_array_elements_text(cast(? as jsonb))"
            match += f" or l.material in (select value from {table})"
            params.append(js(matched))
    linked = f"(t.item,t.supplier) in ({links} and ({match}))"
    if term in "未关联均质材料":
        linked = f"({linked} or not exists({links} and l.item=t.item and m.supplier=t.supplier))"
    closed = "true" if term in "见结案报告记录" else "false"
    return f"(case when t.state='CLOSED' then {closed} else {linked} end)"


def _fields(db, names, today):
    sqlite = isinstance(db, sqlite3.Connection)
    joins, params = [], []
    reviewers = {}
    if "current_handler" in names:
        reviewers = active_employees(db, local=flow_review._local())
        joins.append(""" left join employee_display e on e.account_name=st.reviewer
            left join rd_owner rd on substr(st.reviewer,1,4)='iam:' and rd.employee=substr(st.reviewer,5)""")
    if {"status_name","submitted_at","review_note"} & names:
        joins.append(" left join task_submission sub on sub.task_id=t.id")
    if "item_name" in names:
        joins.append(" left join item i on i.code=t.item")
    if "flow_id" in names:
        joins.append(" left join task_flow_number n on n.task_id=t.id")
    if {"supplier","supplier_name"} & names:
        joins.append(" left join supplier_master v on v.code=t.supplier")
    joins.append(" cross join (select cast(? as text) as today,cast(? as text) as auto_actor,cast(? as text) as owners) p")
    params.extend([today, ACTOR, js(reviewers)])
    if sqlite:
        db.create_function("staff_fold", 1, _fold, deterministic=True)
        db.create_function("staff_label", 1, display_label, deterministic=True)
        db.create_function("staff_minute", 1, _minute, deterministic=True)
        submitted = "coalesce(nullif(staff_minute(sub.submitted_at),''),sub.submitted_at)"
        name = "(select value from json_each(p.owners) where key=st.reviewer)"
    else:
        # Legacy timestamps without a zone are stored in UTC.
        stamp = """case when substr(sub.submitted_at,12) ~ '[Zz+-]' then sub.submitted_at
                     else sub.submitted_at||'Z' end"""
        submitted = f"""case when length(sub.submitted_at)>=16 and pg_input_is_valid({stamp},'timestamptz')
            then to_char(cast({stamp} as timestamptz) at time zone 'Asia/Shanghai','YYYY-MM-DD HH24:MI')
            else sub.submitted_at end"""
        name = "(cast(p.owners as jsonb)->>st.reviewer)"
    label = f"coalesce(nullif({name},''),nullif(e.display_name,''),rd.display_name,'')"
    handler = f"""case when t.account_hold=1 then '待开通或激活账号'
        when t.state in ('OPEN','DRAFT') then t.supplier when t.state<>'REVIEW' then '已办结'
        when coalesce(st.reviewer,'')='' then '待审核员领取'
        when substr(st.reviewer,1,4)<>'iam:' then coalesce(nullif({label},''),st.reviewer)
        when lower(trim({label})) in ('',lower(st.reviewer),lower(substr(st.reviewer,5))) then '姓名待补充'
        else trim({label}) end"""
    def display(col):
        if sqlite:
            return f"staff_label({col})"
        return f"""case when strpos({col},'旧')>0 then regexp_replace({col},
            '^\\s*旧\\s*ERP\\s*厂家编码\\s*·\\s*|^\\s*旧\\s*ERP\\s*型号\\s*ID\\s*·\\s*[^·]*(·\\s*){{0,1}}|\\s*·\\s*旧\\s*ERP\\s*型号\\s*ID\\s*·\\s*[^·]*$','','gi')
            else {col} end"""
    fields = dict(
        id="cast(t.id as text)", flow_id="coalesce(n.flow_no,'')||' '||cast(t.id as text)",
        flow_type="'物料环保认证流程'", status_name=_STATUS, cert_origin=_ORIGIN, review_channel=_CHANNEL,
        item="t.item", item_name="i.description", brand=display("t.brand"), mpn=display("t.mpn"),
        supplier="coalesce(t.supplier,'')||' '||coalesce(v.name,'')", supplier_name="v.name",
        submitted_at=submitted, issued="t.issued", received="t.received",
        due="case when t.account_hold=1 then '暂未计时' else t.due end", overdue=_OVERDUE,
        current_handler=handler, review_note="""case when t.account_hold=0 and t.state in ('DRAFT','OPEN')
            then sub.review_note else '' end""",
        revision="''", survey_title="''", certification_analysis="''",
    )
    return fields, "".join(joins), params


def page(db, user, args):
    _staff(user)
    scope = args.get("scope", "history")
    require(scope in ("history", "inbox"), "请选择有效的任务范围")
    limit = _number(args, "limit", 20, maximum=1000)
    offset = _number(args, "offset", 0, minimum=0)
    filters = _criteria(args.get("filters", {}), _FILTERS)
    columns = _criteria(args.get("columns", {}), _COLUMNS)
    term = _fold(_text(args.get("q", ""), 200))
    search = _search_columns(scope, term)
    names = set(filters) | set(columns) | set(search)
    source, conditions, params = " from task t", [_KIND], []
    if scope == "inbox" or "current_handler" in names:
        source += _STAGE
    if names:
        today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        fields, joins, params = _fields(db, names, today)
        source += joins
        for key, value in filters.items():
            if key == "status_name":
                if value == "暂存（待开通或激活账号）":
                    conditions.append("t.account_hold=1")
                    continue
                if value == "通过":
                    conditions.append("t.account_hold=0 and t.state in ('CLOSED','PUBLISHED')")
                    continue
                if value == "已终止":
                    conditions.append("t.account_hold=0 and t.state in ('CANCELED','CANCELLED')")
                    continue
                if value == "待审核":
                    conditions.append("t.account_hold=0 and t.state='REVIEW'")
                    continue
                if value == "待提交":
                    conditions.append("t.account_hold=0 and t.state in ('OPEN','DRAFT') and coalesce(sub.review_note,'')=''")
                    continue
                if value == "驳回":
                    conditions.append("t.account_hold=0 and t.state in ('OPEN','DRAFT') and coalesce(sub.review_note,'')<>''")
                    continue
            conditions.append(fields[key]+"=?")
            params.append(value)
        def matches(key, value):
            if key == "report_status":
                return _report_match(db, value, today, params)
            params.append(value)
            return _contains(db, fields[key])
        for key, value in columns.items():
            conditions.append(matches(key, _fold(value)))
        if term:
            conditions.append("(" + " or ".join(matches(key, term) for key in search) + ")")
    if scope == "inbox":
        clause, owners = _pending(db, user)
        conditions.append(clause)
        params.append(owners)
    for key, op in (("before","<"),("id","=")):
        if key in args:
            conditions.append(f"t.id{op}?")
            params.append(_number(args, key, None))
    source += " where " + " and ".join(conditions)
    # Filtering may involve report, supplier and approval labels. Compute it once, and
    # always return the true total even if a mixed history page has only local rows.
    if names:
        selected = rows(db, "select t.id,count(*) over() as total" + source +
                        " order by t.id desc limit ? offset ?", *params, limit, offset)
        total = selected[0]["total"] if selected else (
            one(db, "select count(*) as n" + source, *params)["n"] if offset else 0)
    else:
        # Let the index satisfy an ordinary page or an export cursor without
        # sorting every previous task for the window count.
        total = one(db, "select count(*) as n" + source, *params)["n"]
        selected = rows(db, "select t.id" + source + " order by t.id desc limit ? offset ?",
                        *params, limit, offset) if offset < total else []
    return {"tasks": _hydrate(db, [row["id"] for row in selected]), "total": total}
