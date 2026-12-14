"""Bounded, employee-only reads of ERP master data."""
import json
from itertools import islice

from core import Problem, one, rows, require
from database import Postgres

# Table names and expressions are fixed. All user-supplied values are bound parameters.
CATALOGS = {
    "items": ("item x", "x.*", ("code", "description"), ("code",), ("code",)),
    "boms": ("(select distinct project,bom from bom) x", "x.*", ("project", "bom"), ("project", "bom"), ("project", "bom")),
    "relations": ("relation x", "x.*", ("item", "supplier", "mpn", "brand", "exempt"), ("item", "supplier", "mpn", "brand"), ("item", "supplier")),
    "suppliers": ("supplier_master x", "x.*", ("code", "name", "address", "source"), ("code",), ("code",)),
    "contacts": ("contact x", "x.*", ("supplier","name","job","email","phone"), ("supplier","id"), ("supplier",)),
    "role-contacts": ("supplier_role_contact x", "x.*", ("supplier","name","role","email","phone"), ("supplier","role"), ("supplier",)),
}


def catalog_availability(db):
    return {kind: bool(one(db, f"select 1 as present from {table} limit 1"))
            for kind, table in (("items", "item"), ("boms", "bom"), ("relations", "relation where active=1"),
                                ("suppliers", "supplier_master"), ("active_suppliers", "supplier_master where active=1"))}


def literal_search(text):
    return "%" + text.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


def survey_targets(query):
    """The search list and the bulk picker must use exactly the same two fields."""
    if hasattr(query, "getlist"):
        require(len(query.getlist("target_q"))==1, "请只输入一组供应商关键词")
    term = query["target_q"].strip()
    require(len(term)<=200 and (not term or term.isprintable()), "请输入不超过 200 字的供应商编码或名称")
    pattern = literal_search(term)
    return "(lower(x.code) like ? escape '!' or lower(x.name) like ? escape '!')", (pattern,pattern)


def active_supplier_codes(db, query):
    sql = "select x.code from supplier_master x where x.active=1"
    params = ()
    if "target_q" in query:
        clause,params = survey_targets(query)
        require(query["target_q"].strip(), "请先输入供应商编码或名称，再选择匹配的供应商")
        sql += " and "+clause
    codes=[row["code"] for row in rows(db,sql+" order by x.code",*params)]
    result = dict(codes=codes,total=len(codes))
    if "target_q" in query:
        result["target_q"]=query["target_q"]
    return result


def supplier_names(db, codes):
    require(isinstance(codes, list) and len(codes) <= 100, "每次最多查询 100 个厂商代码")
    require(all(isinstance(code, str) and 0 < len(code) <= 160 and code.isprintable() and code.strip()
                for code in codes), "厂商代码无效")
    unique = list(dict.fromkeys(codes))
    if not unique:
        return {}
    marks = ",".join("?" for _ in unique)
    return {r["code"]: r["name"] for r in rows(db, f"select code,name from supplier_master where code in ({marks})", *unique)}


def column_filters(raw, allowed):
    require(len(raw) <= 4096, "列筛选条件过长")
    try:
        filters = json.loads(raw)
    except (ValueError, RecursionError):
        raise Problem("列筛选条件无效") from None
    require(isinstance(filters, dict) and filters.keys() <= allowed, "目录不支持该筛选列")
    require(all(isinstance(v, str) and len(v) <= 200 and (not v or v.isprintable()) for v in filters.values()),
            "每列筛选条件最多 200 字")
    return {k:v.strip() for k,v in filters.items() if v.strip()}


def displayed_sync_time(db):
    if isinstance(db, Postgres):
        local = """case when pg_input_is_valid(x.synced_at,'timestamptz') then
                  to_char((case when x.synced_at ~* '(Z|[+-]([0-9]{2}|[0-9]{2}:[0-9]{2}|[0-9]{4}))$'
                            then x.synced_at::timestamptz else x.synced_at::timestamp at time zone 'UTC' end)
                          at time zone 'Asia/Shanghai','YY-MM-DD HH24:MI') end"""
    else:
        local = "substr(strftime('%Y-%m-%d %H:%M',x.synced_at,'+8 hours'),3)"
    return f"case when length(x.synced_at)=10 then substr(x.synced_at,3) else coalesce({local},x.synced_at) end"


def page(db, kind, query, *, manage=False, export=False):
    require(kind in CATALOGS, "目录类型无效")
    require(not export or (kind=="suppliers" and manage), "需要供应商账号管理权限")
    require("activity" not in query or (kind=="suppliers" and manage),"需要供应商账号管理权限")
    source, columns, fields, order, demo_keys = CATALOGS[kind]
    search_fields = {key:"x."+key for key in fields}
    with_supplier = kind in ("relations", "contacts", "role-contacts")
    if with_supplier:
        source += " left join supplier_master sm on sm.code=x.supplier"
        columns += ",sm.name as supplier_name"
        search_fields["supplier_name"] = "sm.name"
    try:
        number, limit = int(query.get("page", 1)), int(query.get("limit", 20))
    except (ValueError, TypeError):
        raise Problem("页码或每页条数无效") from None
    require(1 <= number <= 100000000 and 1 <= limit <= 100, "页码或每页条数无效")
    clauses, params = [], []

    def match(text, names):
        pattern = literal_search(text)
        params.extend([pattern] * len(names))
        return "(" + " or ".join(f"lower({name}) like ? escape '!'" for name in names) + ")"

    if query.get("q", "").strip():
        clauses.append(match(query["q"].strip(), search_fields.values()))
    if "target_q" in query:
        require(kind=="suppliers", "当前目录不支持供应商筛选")
        clause, args = survey_targets(query)
        if query["target_q"].strip():
            clauses.append(clause)
            params.extend(args)
    if "columns" in query:
        allowed = set(search_fields)
        if kind in ("relations", "suppliers"):
            allowed.add("active")
        if kind == "suppliers":
            allowed.update(("synced_at", "contact_names"))
        for key, text in column_filters(query["columns"], allowed).items():
            if key == "contact_names":
                clauses.append("(" + " or ".join(
                    f"exists(select 1 from {table} c where c.supplier=x.code and {match(text, ['c.name'])})"
                    for table in ("contact", "supplier_role_contact")) + ")")
            elif key == "active":
                require(text in ("0", "1"), "有效状态只支持 0 或 1")
                clauses.append("x.active=?")
                params.append(int(text))
            elif key == "supplier" and with_supplier:
                clauses.append(match(text, ["x.supplier", "sm.name"]))
            elif key == "synced_at":
                clauses.append(match(text, [displayed_sync_time(db)]))
            else:
                clauses.append(match(text, [search_fields[key]]))
    scope = query.get("scope", "all")
    require(scope in ("all", "demo", "formal"), "数据范围无效")
    if scope != "all":
        demo = " or ".join(f"substr(x.{key},1,3)='QA-'" for key in demo_keys)
        clauses.append(("" if scope == "demo" else "not ") + "(" + demo + ")")
    if kind == "relations" and "item" in query:
        clauses.append("x.item=?")
        params.append(query["item"])
        if query.get("eligible") == "1":
            clauses.append("x.active=1 and not exists (select 1 from supplier_master s where s.code=x.supplier and s.active=0)")
    if kind in ("contacts","role-contacts") and query.get("supplier","").strip():
        clauses.append("x.supplier=?")
        params.append(query["supplier"].strip())
    if kind == "suppliers":
        if query.get("active") in ("0", "1"):
            clauses.append("x.active=?")
            params.append(int(query["active"]))
        if query.get("contact", "").strip():
            contact_filters = []
            for table, job in (("contact", "job"), ("supplier_role_contact", "role")):
                fields = ["c.name", "c.phone", "c.email", "c."+job]
                contact_filters.append(f"exists (select 1 from {table} c where c.supplier=x.code and " +
                                       match(query["contact"].strip(), fields) + ")")
            clauses.append("(" + " or ".join(contact_filters) + ")")
        if query.get("account"):
            status = query["account"]
            require(manage and status in ("missing","enabled","disabled"), "账号筛选不可用")
            qualifier = "" if status == "missing" else (" and a.enabled=1" if status=="enabled" else " and a.enabled=0")
            clauses.append(("not " if status=="missing" else "") +
                           "exists (select 1 from account a where a.role='supplier' and a.name=x.code and a.supplier=x.code" + qualifier + ")")
        if query.get("order") == "name":
            order = ("name", "code")
    where = " where "+" and ".join(clauses) if clauses else ""
    if kind=="suppliers" and manage:
        from supplier_activity import catalog_page
        result=catalog_page(db,where,params,order,number,limit,query.get("activity","all"),
                            export=export,
                            include_summary=query.get("activity_summary","1" if "activity" in query else "0")!="0")
        if export:
            return _export_directory(db,result,query.get("contact","").strip())
    else:
        total = one(db, f"select count(*) n from {source}{where}", *params)["n"]
        ordering = ",".join("x."+field for field in order)
        data = rows(db, f"select {columns} from {source}{where} order by {ordering} limit ? offset ?",
                *params, limit, (number-1)*limit)
        result=dict(rows=data,total=total)
    if kind=="suppliers" and query.get("directory")=="1" and result["rows"]:
        _directory(db,result["rows"],query.get("contact","").strip(),manage)
    return result


def _export_directory(db, cursor, term):
    records=map(dict,cursor)
    while batch:=list(islice(records,400)):
        # Attach only the displayed contact names, never recovery addresses.
        _directory(db,batch,term,False)
        yield from batch


def _directory(db, records, term, manage):
    by_code={row["code"]:row for row in records}
    marks=",".join("?" for _ in by_code)
    names={code:[] for code in by_code}
    for table, job in (("supplier_role_contact","role"),("contact","job")):
        args=list(by_code)
        clause=""
        if term:
            clause=" and ("+" or ".join(f"lower({key}) like ? escape '!'" for key in ("name","email","phone",job))+")"
            args.extend([literal_search(term)]*4)
        for c in rows(db,f"select distinct supplier,name from {table} where supplier in ({marks}){clause} order by supplier,name",*args):
            if c["name"] and c["name"] not in names[c["supplier"]]:
                names[c["supplier"]].append(c["name"])
    for code,row in by_code.items():
        row["contact_names"]="、".join(names[code])
    if manage:
        for entry in rows(db,f"""select s.code,a.name as account_name,a.enabled,r.email as recovery_email,c.confirmed_on
            from supplier_master s left join account a on a.name=s.code and a.supplier=s.code and a.role='supplier'
            left join supplier_recovery_mailbox r on r.supplier=a.supplier left join supplier_contact_check c on c.supplier=s.code
            where s.code in ({marks})""",*by_code):
            by_code[entry.pop("code")].update(entry)
