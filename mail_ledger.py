"""Business mail sent by the notification worker, one snapshot per relay attempt."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
import sqlite3
from zoneinfo import ZoneInfo

from flask import g, jsonify, request

from core import Problem, js, one, require, rows
from mineral_mail import KINDS as MINERAL_KINDS


TASK_KINDS = ("任务下发", "任务退回", "认证催办", "调查催办")
BUSINESS_KINDS = TASK_KINDS + ("报告更新", "新公告") + MINERAL_KINDS
FINAL = ("已投递", "待核实", "投递失败", "待重试", "未投递")
SHANGHAI = ZoneInfo("Asia/Shanghai")


def begin_delivery(db, owner, claimed, message, now):
    """Called under the worker's writer lock, before SMTP. Never archive account mail."""
    if not claimed or any(n["kind"] not in BUSINESS_KINDS for n in claimed):
        return None
    recipient = message["recipient"].strip()
    require(owner and recipient and all(n["supplier"] == owner and
            n["recipient"].strip().casefold() == recipient.casefold() for n in claimed),
            "邮件与业务通知的收件人不一致")
    # A transport failure before submission restores the retry budget. Only
    # explicitly unsent attempts release their key for a subsequent retry.
    identity = sorted((n["id"],n["kind"],n["ref"],(n.get("attempts") or 0)+1) for n in claimed)
    key = hashlib.sha256(js([owner,recipient.casefold(),identity]).encode()).hexdigest()
    supplier = one(db, "select name from supplier_master where code=?", owner)
    files = [a["filename"] for a in message.get("attachments", ())]
    kind = "、".join(dict.fromkeys(n["kind"] for n in claimed))
    row = one(db, """insert into mail_ledger(attempt_key,supplier,supplier_name,recipient,
            subject,body,attachments,kind,notice_count,created_at,status)
        values(?,?,?,?,?,?,?,?,?,?,'投递中') on conflict do nothing returning id""",
        key,owner,(supplier or {}).get("name") or "",recipient,message["subject"],message["body"],
        js(files),kind,len(claimed),now)
    require(row, "该批通知已有邮件记录，请核实投递状态")
    db.executemany("""insert into mail_ledger_notice(delivery_id,notice_id,kind,ref,body)
                       values(?,?,?,?,?)""",
                   [(row["id"],n["id"],n["kind"],n["ref"],n["body"]) for n in claimed])
    return row["id"]


def finish_delivery(db, delivery_id, completed, status):
    if delivery_id is None:
        return
    require(status in FINAL, "邮件投递状态无效")
    db.execute("""update mail_ledger set status=?, sent_at=?
                  where id=? and status='投递中'""",
               (status,completed if status == "已投递" else None,delivery_id))


def reconcile_deliveries(db, cutoff):
    # An interrupted sender cannot know whether the relay accepted DATA.
    db.execute("update mail_ledger set status='待核实' where status='投递中' and created_at<?", (cutoff,))


def _boundary(value, *, end=False):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
        at = datetime.combine(day,datetime.min.time(),SHANGHAI) + timedelta(days=int(end))
        return at.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError):
        raise Problem("请填写有效日期") from None


def _number(name, default, maximum):
    raw = request.args.get(name, str(default))
    require(re.fullmatch(r"[0-9]{1,8}",raw) and 1 <= int(raw) <= maximum, "分页参数无效")
    return int(raw)


def _marks(items):
    return ",".join("?" for _ in items)


def _records(db):
    # Old rows contain one notice, not necessarily one email. Never invent
    # their subject, digest membership or text from today's mutable business data.
    sqlite = isinstance(db,sqlite3.Connection)
    position = "instr" if sqlite else "strpos"
    # Convert the notice reference, never the indexed business key. Mineral
    # and announcement references share this column but need not be numeric.
    numeric = ("h.target" if sqlite else
               "case when h.target ~ '^[0-9]{1,18}$' then cast(h.target as bigint) end")
    sql = f"""with history as (
        select n.id,n.kind,n.ref,n.recipient,n.status,d.claimed_at,d.sent_at,
            case when {position}(n.ref,'@')>0 then substr(n.ref,1,{position}(n.ref,'@')-1)
                 else n.ref end as target
        from notice n left join notice_delivery d on d.notice_id=n.id
        where n.kind in ({_marks(BUSINESS_KINDS)}) and n.recipient<>'' and
            (n.status='已投递' or (n.status in ('投递中','待核实','待重试','投递失败') and d.claimed_at is not null))
            and not exists (select 1 from mail_ledger_notice l where l.notice_id=n.id
                            and l.kind=n.kind and l.ref=n.ref)
    ), historical_owners as (
        select h.*,case when h.kind='新公告' and {position}(h.ref,'@')>0
            then substr(h.ref,{position}(h.ref,'@')+1)
            else coalesce(t.supplier,m.supplier,mt.supplier,'') end as supplier
        from history h
        left join task t on h.kind in ({_marks(TASK_KINDS)}) and t.id={numeric}
        left join evidence e on h.kind='报告更新' and e.id={numeric}
        left join material m on m.id=e.material
        left join mineral_task mt on h.kind in ({_marks(MINERAL_KINDS)}) and mt.id=h.target
    ), messages as (
        select 1 as saved,id,supplier,supplier_name,recipient,subject,status,kind,created_at,sent_at,
               notice_count,body,attachments,'' as ref from mail_ledger
        union all
        select 0,h.id,h.supplier,coalesce(s.name,''),h.recipient,'',h.status,h.kind,
               coalesce(h.claimed_at,h.sent_at),h.sent_at,1,null,null,h.ref
        from historical_owners h left join supplier_master s on s.code=h.supplier
    ) """
    return sql, [*BUSINESS_KINDS,*TASK_KINDS,*MINERAL_KINDS]


def _public(row):
    row["has_body"] = bool(row.pop("saved"))
    row["id"] = ("m" if row["has_body"] else "n") + str(row["id"])
    return row


def register(app, can_manage):
    @app.get("/api/admin/mail-ledger")
    def mail_ledger_list():
        if not can_manage() or g.erp_scope:
            return jsonify(error="仅限员工邮件管理员"),403
        page,limit = _number("page",1,1000000),_number("limit",20,100)
        sql,values = _records(g.db)
        filters = []
        status,kind = request.args.get("status"),request.args.get("kind")
        if status:
            require(status in FINAL+("投递中",), "邮件状态无效")
            filters.append("r.status=?")
            values.append(status)
        if kind:
            require(kind in BUSINESS_KINDS, "通知类型无效")
            filters.append("""(r.kind=? or (r.saved=1 and exists(select 1 from mail_ledger_notice l
                            where l.delivery_id=r.id and l.kind=?)))""")
            values.extend((kind,kind))
        start,end = request.args.get("start"),request.args.get("end")
        require(not start or not end or start<=end,"开始日期不能晚于结束日期")
        if start:
            filters.append("coalesce(r.sent_at,r.created_at)>=?")
            values.append(_boundary(start))
        if end:
            filters.append("coalesce(r.sent_at,r.created_at)<?")
            values.append(_boundary(end,end=True))
        term = request.args.get("q","").strip()
        if term:
            require(len(term)<=200 and "\x00" not in term,"搜索内容过长或无效")
            contains = "instr" if isinstance(g.db,sqlite3.Connection) else "strpos"
            filters.append(f"""({contains}(lower(r.supplier||' '||r.supplier_name||' '||r.recipient||
                  ' '||r.subject||' '||r.ref||' '||coalesce(r.body,'')),lower(?))>0 or
                  (r.saved=1 and exists(select 1 from mail_ledger_notice l
                       where l.delivery_id=r.id and {contains}(lower(l.ref||' '||l.body),lower(?))>0)))""")
            values.extend((term,term))
        source = " from messages r" + (" where " + " and ".join(filters) if filters else "")
        total = one(g.db,sql+"select count(*) as n"+source,*values)["n"]
        data = rows(g.db,sql+"""select saved,id,supplier,supplier_name,recipient,subject,status,kind,
            created_at,sent_at,notice_count"""+source+""" order by coalesce(sent_at,created_at) desc nulls last,
            saved desc,id desc limit ? offset ?""",*values,limit,(page-1)*limit)
        return jsonify(page=page,limit=limit,total=total,rows=[_public(row) for row in data])

    @app.get("/api/admin/mail-ledger/<ident>")
    def mail_ledger_detail(ident):
        if not can_manage() or g.erp_scope:
            return jsonify(error="仅限员工邮件管理员"),403
        require(re.fullmatch(r"[mn][1-9][0-9]{0,18}",ident) and int(ident[1:])<2**63, "邮件编号无效")
        sql,values = _records(g.db)
        saved,number = int(ident[0]=="m"),int(ident[1:])
        row = one(g.db,sql+"select * from messages where saved=? and id=?",*values,saved,number)
        if not row:
            return jsonify(error="未找到邮件记录"),404
        ref = row.pop("ref")
        row["attachments"] = json.loads(row["attachments"]) if saved else []
        row["notices"] = (rows(g.db,"""select notice_id,kind,ref,body from mail_ledger_notice
                      where delivery_id=? order by notice_id""",number) if saved else
                      [dict(notice_id=number,kind=row["kind"],ref=ref,body=None)])
        return jsonify(_public(row))
