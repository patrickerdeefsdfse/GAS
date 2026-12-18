"""Supplier-authored feedback. Only staff can list it or mark it as read."""
import re
from datetime import datetime, timedelta, timezone

from flask import g, jsonify, request

from core import audit, one, rows, require
from erp_catalog import literal_search


CATEGORIES = ("platform", "environment", "other")
PAGE_SIZE = 20


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def register_suggestions(app, role_admin):
    @app.post("/api/supplier/suggestions")
    def leave_suggestion():
        user = g.user
        if user["role"] != "supplier" or not user["supplier"]:
            return jsonify(error="仅供应商可提交建议"),403
        data = request.get_json()
        category, body, token = (data.get(key) for key in ("category", "body", "client_id"))
        require(category in CATEGORIES, "请选择建议类别")
        require(isinstance(body,str) and 0 < len(body.strip()) <= 1000
                and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]",body), "请填写有效的建议内容，最多 1000 字")
        require(isinstance(token,str) and re.fullmatch("[a-f0-9]{32}",token), "请重新打开建议窗口")
        body = body.strip()
        vendor = user["supplier"]
        prior = one(g.db,"select id,category,body from supplier_suggestion where supplier=? and client_id=?",vendor,token)
        if prior:
            if prior["category"] != category or prior["body"] != body:
                return jsonify(error="本条建议已经提交，请重新打开窗口提交新建议"),409
            return jsonify(id=prior["id"])
        # The application serializes POSTs. Count accepted submissions only, after
        # resolving retries, across accounts belonging to this supplier.
        created = _now()
        now = datetime.fromisoformat(created)
        recent = rows(g.db, """select created_at from supplier_suggestion where supplier=? and created_at>?
                                order by created_at desc limit 20""",vendor,(now-timedelta(days=1)).isoformat())
        until = []
        for limit,span in ((5,timedelta(hours=1)),(20,timedelta(days=1))):
            if len(recent)>=limit:
                until.append(datetime.fromisoformat(recent[limit-1]["created_at"])+span)
        if until and max(until)>now:
            retry = int((max(until)-now).total_seconds())
            return jsonify(error="建议提交频繁，每家供应商每小时最多 5 条，24 小时内最多 20 条，请稍后再试。"),429,{"Retry-After":str(retry)}
        master = one(g.db,"select name from supplier_master where code=?",vendor)
        name = (master or {}).get("name") or vendor
        g.db.execute("""insert into supplier_suggestion(supplier,supplier_name,category,body,client_id,created_at)
                        values(?,?,?,?,?,?)""",(vendor,name,category,body,token,created))
        ident = one(g.db,"select id from supplier_suggestion where supplier=? and client_id=?",vendor,token)["id"]
        audit(g.db,user["name"],"提交供应商建议",dict(id=ident,supplier=vendor,category=category))
        return jsonify(id=ident)

    @app.get("/api/admin/suggestions")
    def suggestion_inbox():
        if not role_admin():
            return jsonify(error="仅员工管理员可查看供应商建议"),403
        category = request.args.get("category","")
        state = request.args.get("state","")
        page = request.args.get("page","1")
        q = request.args.get("q","").strip()
        require(not category or category in CATEGORIES, "建议类别无效")
        require(state in ("","read","unread"), "阅读状态无效")
        require(re.fullmatch("[1-9][0-9]{0,7}",page) and len(q)<=100 and "\x00" not in q, "查询条件无效")
        clauses, args = [], []
        if q:
            clauses.append("""(lower(supplier) like ? escape '!' or lower(supplier_name) like ? escape '!'
                           or lower(body) like ? escape '!')""")
            args.extend([literal_search(q)]*3)
        if category:
            clauses.append("category=?")
            args.append(category)
        where = " where "+" and ".join(clauses) if clauses else ""
        stats = one(g.db,"""select count(*) as total,count(read_at) as seen from supplier_suggestion"""+where,*args)
        counts = dict(all=stats["total"],read=stats["seen"],unread=stats["total"]-stats["seen"])
        if state:
            clauses.append("read_at is null" if state=="unread" else "read_at is not null")
            where = " where "+" and ".join(clauses)
        total = counts[state or "all"]
        page = min(int(page),max(1,(total+PAGE_SIZE-1)//PAGE_SIZE))
        items = rows(g.db,"""select id,supplier,supplier_name,category,body,created_at,read_at
                from supplier_suggestion"""+where+" order by id desc limit ? offset ?",
                *args,PAGE_SIZE,(page-1)*PAGE_SIZE)
        return jsonify(items=items,total=total,page=page,page_size=PAGE_SIZE,counts=counts)

    @app.post("/api/admin/suggestions/<int:ident>/read")
    def mark_suggestion_read(ident):
        if not role_admin():
            return jsonify(error="仅员工管理员可标记建议"),403
        if ident>2**63-1 or not one(g.db,"select id from supplier_suggestion where id=?",ident):
            return jsonify(error="未找到这条建议"),404
        changed = g.db.execute("""update supplier_suggestion set read_at=?,reader=?
                              where id=? and read_at is null""",(_now(),g.user["name"],ident))
        if changed.rowcount:
            audit(g.db,g.user["name"],"查阅供应商建议",dict(id=ident))
        return jsonify(id=ident,read=True)
