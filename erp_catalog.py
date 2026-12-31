"""Bounded, employee-only reads of ERP master data."""
import json
import sqlite3
from itertools import islice

from core import Problem, one, rows, require, string
from database import Postgres
from erp_legacy_bom import PROJECT as LEGACY_BOM_PROJECT

# References are not address book entries. Only account managers can consult
# them, and only while this exact registered company still lacks a registered contact.
_MASKED_REFERENCES = """(
    select source.supplier,source.supplier_name,source.name,source.origin,
        case when ce.supplier is null then source.email else '' end as email,
        case when cp.supplier is null then source.phone else '' end as phone
    from (
        select supplier,supplier_name,name,email,phone,origin from supplier_reference_contact old_ref
        where not exists (select 1 from supplier_directory_supplement newer
            where newer.supplier=old_ref.supplier and newer.supplier_name=old_ref.supplier_name
              and (old_ref.name='' or old_ref.name=newer.name)
              and (old_ref.phone='' or old_ref.phone=newer.phone)
              and (old_ref.email='' or lower(old_ref.email)=lower(newer.email)))
        union all
        select supplier,supplier_name,name,email,phone,origin from supplier_directory_supplement
    ) source
    left join supplier_directory_conflict ce on ce.supplier=source.supplier and ce.field='email'
        and ce.contact_value=source.email and ce.supplier_name=source.supplier_name
    left join supplier_directory_conflict cp on cp.supplier=source.supplier and cp.field='phone'
        and cp.contact_value=source.phone and cp.supplier_name=source.supplier_name
)"""
# Search, counts, details and exports can only see the remaining reference fields.
REFERENCE_CONTACTS = f"""(
    select r.supplier,r.name,r.email,r.phone,r.origin || '待核实' as job
    from {_MASKED_REFERENCES} r join supplier_master m on m.code=r.supplier
    where m.source in ('ERP','业务补录') and m.active=1 and m.name=r.supplier_name
      and not exists(select 1 from contact a where a.supplier=r.supplier)
      and not exists(select 1 from supplier_role_contact b where b.supplier=r.supplier)
      and (r.phone<>'' or r.email<>'')
      and (r.phone='' or r.phone not in (
          select phone from contact where phone is not null union all
          select phone from supplier_role_contact where phone is not null))
      and (r.email='' or lower(r.email) not in (
          select lower(email) from contact where email is not null union all
          select lower(email) from supplier_role_contact where email is not null union all
          select lower(email) from supplier_recovery_mailbox where email is not null))
)"""
REGISTERED_CONTACTS = (("supplier_role_contact", "role"), ("contact", "job"))

# Table names and expressions are fixed. All user-supplied values are bound parameters.
CATALOGS = {
    "items": ("item x", "x.*", ("code", "description"), ("code",), ("code",)),
    "boms": (f"""(select project,bom from bom union select project,bom from erp_bom_snapshot
                 where project='{LEGACY_BOM_PROJECT}') x""", "x.*", ("project", "bom"), ("project", "bom"), ("project", "bom")),
    "relations": ("relation x", "x.*", ("item", "supplier", "mpn", "brand", "exempt"), ("item", "supplier", "mpn", "brand"), ("item", "supplier")),
    "suppliers": ("supplier_master x", "x.*", ("code", "name", "address", "source"), ("code",), ("code",)),
    "contacts": ("contact x", "x.*", ("supplier","name","job","email","phone"), ("supplier","id"), ("supplier",)),
    "role-contacts": ("supplier_role_contact x", "x.*", ("supplier","name","role","email","phone"), ("supplier","role"), ("supplier",)),
    "directory-contacts": ("", "x.*", ("supplier","name","job","email","phone","origin"),
                           ("supplier","origin","job","name","email"), ("supplier",)),
}


def catalog_availability(db):
    return {kind: bool(one(db, f"select 1 as present from {table} limit 1"))
            for kind, table in (("items", "item"), ("boms", "bom"), ("relations", "relation where active=1"),
                                ("suppliers", "supplier_master"),
                                ("active_suppliers", "supplier_master x where "+business_supplier_filter("x", db)))}


def literal_search(text):
    return "%" + text.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"


def survey_targets(query, master="x"):
    """Match only supplier codes and names across directories and bulk pickers."""
    if hasattr(query, "getlist"):
        require(len(query.getlist("target_q"))==1, "请只输入一组供应商关键词")
    term = query["target_q"].strip()
    require(len(term)<=200 and (not term or term.isprintable()), "请输入不超过 200 字的供应商编码或名称")
    pattern = literal_search(term)
    return f"(lower({master}.code) like ? escape '!' or lower({master}.name) like ? escape '!')", (pattern,pattern)


def business_supplier_filter(master, db, *, include_test=False):
    """Issuance and readiness use active suppliers only, regardless of code or MES history."""
    formal = "" if include_test else f" and {master}.source<>'内部测试'"
    return f"{master}.active=1{formal}"


def _directory_filter(master, term):
    # Reconciliation and exports show inactive companies too. A test account
    # can only be found via its exact code, never in an unfiltered roster.
    code = term.strip().upper()
    clause = f"{master}.source<>'内部测试'"
    if code.startswith("QA-"):
        return f"({clause} or upper({master}.code)=?)", (code,)
    return clause, ()


def missing_supplier_masters(db, term):
    """Show recent inspections independently. A receipt never grants an ERP identity."""
    from datetime import timedelta
    from mineral_iqc import _today
    today=_today()
    clause,args=survey_targets({"target_q":term},"f")
    records=rows(db, f"""with inspections as (
            select supplier,supplier_name,day from mineral_iqc_unmatched
            union all
            select supplier,supplier_name,day from mineral_iqc_candidate
        ), f as (
            select supplier code, supplier_name name, max(day) last_day
            from inspections i
            where day between ? and ? and trim(supplier)<>''
              and not exists(select 1 from supplier_master s where s.code=i.supplier)
            group by supplier,supplier_name
        )
        select f.code,f.name,f.last_day,count(*) over() as total
        from f where {clause} order by f.code,f.name limit 100""",
        (today-timedelta(days=364)).isoformat(),today.isoformat(),*args)
    return {"total":records[0]["total"] if records else 0,"rows":records}


def active_supplier_codes(db, query):
    rule, params = _directory_filter("x", query.get("target_q",""))
    sql = "select x.code from supplier_master x where x.active=1 and "+rule
    if "target_q" in query:
        clause,args = survey_targets(query)
        params += args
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


def _scope_filter(kind, scope, alias):
    if scope == "all":
        return "1=1"
    demo = " or ".join(f"substr({alias}.{key},1,3)='QA-'" for key in CATALOGS[kind][4])
    return ("" if scope == "demo" else "not ") + "(" + demo + ")"


def _bom_links(codes, scope, parents=()):
    """Use bom(item) and the (project,bom,item) key before grouping the requested items."""
    marks = ",".join("?" for _ in codes)
    parents=[(item,project,bom) for item,project,bom in parents if item in codes]
    extra=("union all select * from (values "+",".join("(?,?,?,1)" for _ in parents)+") supplied") if parents else ""
    sql = f"""select b.code,b.project,b.bom,max(b.is_parent) as is_parent from (
        select item as code,project,bom,0 as is_parent from bom where item in ({marks})
        union all
        select bom as code,project,bom,1 as is_parent from bom where project=? and bom in ({marks})
        union all
        select bom as code,project,bom,1 as is_parent from erp_bom_snapshot where project=? and bom in ({marks})
        {extra}
    ) b where {_scope_filter("boms", scope, "b")} group by b.code,b.project,b.bom"""
    return sql, (*codes, LEGACY_BOM_PROJECT, *codes, LEGACY_BOM_PROJECT, *codes,
                 *(v for parent in parents for v in parent))


def _item_counts(db, records, scope, parents=()):
    by_code = {row["code"]: row for row in records}
    for record in records:
        record.update(relation_count=0, bom_count=0)
    marks = ",".join("?" for _ in by_code)
    for row in rows(db, f"""select r.item,count(*) n from relation r where r.item in ({marks})
            and {_scope_filter("relations", scope, "r")} group by r.item""", *by_code):
        by_code[row["item"]]["relation_count"] = row["n"]
    links, params = _bom_links(by_code, scope, parents)
    for row in rows(db, f"select code,count(*) n from ({links}) linked group by code", *params):
        by_code[row["code"]]["bom_count"] = row["n"]


def page(db, kind, query, *, manage=False, export=False):
    require(kind in CATALOGS, "目录类型无效")
    require(not export or (kind=="suppliers" and manage), "需要供应商账号管理权限")
    activity_fields=("activity","login","login_from","login_to")
    require(not any(k in query for k in activity_fields) or (kind=="suppliers" and manage),"需要供应商活跃度查看权限")
    require("contact_state" not in query or (kind=="suppliers" and manage),"需要供应商账号管理权限")
    source, columns, fields, order, _ = CATALOGS[kind]
    scope = query.get("scope", "all")
    require(scope in ("all", "demo", "formal"), "数据范围无效")
    if hasattr(query, "getlist"):
        require(all(len(query.getlist(k))<=1 for k in activity_fields),"供应商活跃度筛选参数重复")
        require(all(len(query.getlist(k)) <= 1 for k in ("links", "lookup", "linked_item","profile")), "关联查询参数重复")
    require("links" not in query or (kind == "items" and query["links"] in ("0", "1")), "物料关联参数无效")
    links = query.get("links") == "1"
    profile = query.get("profile")=="1"
    require("profile" not in query or (profile and (links or kind=="relations" and query.get("item")
            or kind=="boms" and query.get("linked_item"))),"当前查询不支持 ERP 关联资料")
    parents=[]
    if profile and kind in ("items","boms"):
        from erp_item_profile import project_parents
        parents=project_parents(db, LEGACY_BOM_PROJECT, _scope_filter("boms",scope,"s"))
    lookup = query.get("lookup", "")
    require(not lookup or (links and lookup in ("relation", "bom")), "物料反查方式无效")
    clauses, params = [], []
    from product_bom import PRODUCT, supplements
    product = virtual_item = None
    if profile and links and lookup!="relation":
        code = query.get("q","").strip().upper()
        product = supplements(db, [code], scope, parents).get(code)
        if product and not one(db, "select 1 from item where code=?", code):
            # A structural parent may not have a master yet. Add it only to
            # this exact product search, before filters, counts and pagination.
            source = "(select code,description from item union all select ?,?) x"
            params.extend((code, product["description"] or ""))
            virtual_item = code
    if "linked_item" in query:
        require(kind == "boms", "当前目录不支持关联物料筛选")
        item = string(query, "linked_item")
        require(item.isprintable(), "物料编码无效")
        if profile and supplements(db,[item],scope,parents):
            parents.append((item,PRODUCT,item))
        linked, link_params = _bom_links([item], scope, parents)
        source = f"({linked}) x"
        columns = "x.project,x.bom,x.is_parent"
        params.extend(link_params)
    contacts = REGISTERED_CONTACTS + (((REFERENCE_CONTACTS,"job"),) if manage else ())
    if kind=="directory-contacts":
        source = """(select id,supplier,name,job,email,phone,'普通联系人' as origin from contact
            union all select null,supplier,name,role,email,phone,'供应商负责人' from supplier_role_contact"""
        if manage:
            source += f""" union all select null,supplier,name,'' as job,email,phone,ref.job
                           from {REFERENCE_CONTACTS} ref"""
        source += ") x"
    search_fields = {key:"x."+key for key in fields}
    with_supplier = kind in ("relations", "contacts", "role-contacts", "directory-contacts")
    if with_supplier:
        source += " left join supplier_master sm on sm.code=x.supplier"
        columns += ",sm.name as supplier_name"
        search_fields["supplier_name"] = "sm.name"
    try:
        number, limit = int(query.get("page", 1)), int(query.get("limit", 20))
    except (ValueError, TypeError):
        raise Problem("页码或每页条数无效") from None
    require(1 <= number <= 100000000 and 1 <= limit <= 100, "页码或每页条数无效")
    if query.get("directory")=="management" or (kind=="suppliers" and "target_q" in query):
        # Apply before pagination, activity counts, contact lookup and export.
        # Keep the raw ERP reconciliation catalog independent.
        require(kind in ("suppliers","directory-contacts"), "当前目录不支持供应商管理筛选")
        term = query.get("target_q") or query.get("q" if kind=="suppliers" else "supplier","")
        rule, values = _directory_filter("x" if kind=="suppliers" else "sm", term)
        clauses.append(rule)
        params.extend(values)

    def match(text, names):
        pattern = literal_search(text)
        params.extend([pattern] * len(names))
        # SQLite's built-in LIKE already folds ASCII just like its built-in
        # lower(). Avoid allocating a new string for every field of every row.
        # PostgreSQL keeps lower(column) to use the existing trgm indexes.
        if kind == "items" and isinstance(db, sqlite3.Connection):
            return "(" + " or ".join(f"{name} like ? escape '!'" for name in names) + ")"
        return "(" + " or ".join(f"lower({name}) like ? escape '!'" for name in names) + ")"

    term = query.get("q", "").strip()
    if lookup and term:
        require(len(term) <= 200 and term.isprintable(), "反查关键词最多 200 字")
        if product and lookup == "bom":
            # The product row opens its direct children and the full export.
            clauses.append("x.code=?")
            params.append(product["code"])
        elif lookup == "relation":
            fields = ("r.supplier", "sm.name", "r.brand", "r.mpn")
            clauses.append(f"""x.code in (select r.item from relation r
                left join supplier_master sm on sm.code=r.supplier
                where {_scope_filter("relations", scope, "r")} and {match(term, fields)})""")
        else:
            # Search the project/number once, then include members and legacy parents.
            extra=""
            if parents:
                extra="union all select * from (values "+",".join("(?,?,?)" for _ in parents)+") supplied"
                params.extend(v for parent in parents for v in parent)
            # A parent can consist entirely of pending R31 components. Its
            # snapshot exists before the first FK-backed child membership.
            extra+=f""" union all select s.bom,s.project,s.bom from erp_bom_snapshot s
                      where s.project=? and {_scope_filter("boms",scope,"s")}"""
            params.append(LEGACY_BOM_PROJECT)
            clauses.append(f"""x.code in (with members as (
                select b.item,b.project,b.bom from bom b where {_scope_filter("boms", scope, "b")}
                {extra}), matched as (select * from members b where {match(term, ("b.project", "b.bom"))})
                select item from matched union all select bom from matched where project=?)""")
            params.append(LEGACY_BOM_PROJECT)
    elif term:
        clauses.append(match(term, search_fields.values()))
    choices = None
    if "target_q" in query:
        directory = kind=="directory-contacts" and query.get("directory")=="management"
        require(kind=="suppliers" or directory, "当前目录不支持供应商筛选")
        clause, args = survey_targets(query, "sm" if directory else "x")
        if query["target_q"].strip():
            clauses.append(clause)
            params.extend(args)
            if directory:
                # Include firms with no contacts yet. Contact filters must never narrow
                # multiple matching firms to a single, misleading target for creation.
                choices = rows(db, f"""select sm.code,sm.name from supplier_master sm
                    where {rule} and {_scope_filter("suppliers",scope,"sm")} and {clause}
                    order by sm.code limit 11""", *values, *args)
    filters = {}
    if "columns" in query:
        allowed = set(search_fields)
        if kind in ("relations", "suppliers"):
            allowed.add("active")
        if kind == "suppliers":
            allowed.update(("synced_at", "contact_names"))
        filters = column_filters(query["columns"], allowed)
        for key, text in filters.items():
            if key == "contact_names":
                clauses.append("(" + " or ".join(
                    f"exists(select 1 from {table} c where c.supplier=x.code and {match(text, ['c.name','c.job'] if table==REFERENCE_CONTACTS else ['c.name'])})"
                    for table,_ in contacts) + ")")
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
    if scope != "all" and "linked_item" not in query:
        clauses.append(_scope_filter(kind, scope, "x"))
    if kind == "relations" and "item" in query:
        clauses.append("x.item=?")
        params.append(query["item"])
        if query.get("eligible") == "1":
            clauses.append("x.active=1 and not exists (select 1 from supplier_master s where s.code=x.supplier and s.active=0)")
    if kind in ("contacts","role-contacts","directory-contacts") and query.get("supplier","").strip():
        clauses.append("x.supplier=?")
        params.append(query["supplier"].strip())
    if kind == "suppliers":
        if query.get("active") in ("0", "1"):
            clauses.append("x.active=?")
            params.append(int(query["active"]))
        if query.get("contact", "").strip():
            contact_filters = []
            for table, job in contacts:
                fields = ["c.name", "c.phone", "c.email", "c."+job]
                contact_filters.append(f"exists (select 1 from {table} c where c.supplier=x.code and " +
                                       match(query["contact"].strip(), fields) + ")")
            clauses.append("(" + " or ".join(contact_filters) + ")")
        if query.get("contact_state"):
            state = query["contact_state"]
            require(state in ("registered","reference","missing"), "联系人状态无效")
            tables = {"registered": REGISTERED_CONTACTS, "reference": contacts[-1:], "missing": contacts}[state]
            clauses.append(("not " if state=="missing" else "") + "(" + " or ".join(
                f"exists (select 1 from {table} c where c.supplier=x.code)" for table,_ in tables) + ")")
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
                            login=query.get("login",""),login_from=query.get("login_from",""),login_to=query.get("login_to",""),
                            export=export,
                            include_summary=query.get("activity_summary","1" if "activity" in query else "0")!="0")
        if export:
            return _export_directory(db,result,query.get("contact","").strip())
    else:
        # Count selective item searches and de-duplicated BOMs in the same
        # scan. Keep cheap ordered LIMIT for unfiltered / short broad terms.
        count_in_page = kind == "boms" or (kind == "items" and (
            bool(lookup and term) or len(term) >= 3 or any(len(text) >= 3 for text in filters.values())))
        if count_in_page:
            columns += ",count(*) over () as matched_count"
        ordering = ",".join("x."+field for field in order)
        data = rows(db, f"select {columns} from {source}{where} order by {ordering} limit ? offset ?",
                *params, limit, (number-1)*limit)
        if count_in_page and (data or number == 1):
            total = data[0]["matched_count"] if data else 0
            for row in data:
                del row["matched_count"]
        else:
            total = one(db, f"select count(*) n from {source}{where}", *params)["n"]
        if links and data:
            products = supplements(db,[r["code"] for r in data],scope,parents) if profile else {}
            parents.extend((code,PRODUCT,code) for code in products)
            _item_counts(db, data, scope, parents)
            if profile:
                from erp_item_profile import describe_items
                describe_items(db,data,_scope_filter("relations",scope,"r"))
                for row in data:
                    if row["code"]==virtual_item:
                        row["supplemental"]=True
        if profile and kind=="boms" and any(p==PRODUCT and code==b for code,p,b in parents):
            for row in data:
                if row["project"]==PRODUCT and row["bom"]==item:
                    row["supplemental"]=True
        if profile and kind=="relations" and data:
            from erp_item_profile import describe_relations
            describe_relations(db,data)
        result=dict(rows=data,total=total)
    if choices is not None:
        result["supplier_choices"] = choices[:10]
        result["more_supplier_choices"] = len(choices)>10
    if kind=="suppliers" and query.get("directory") in ("1","management") and result["rows"]:
        _directory(db,result["rows"],query.get("contact","").strip(),manage)
    return result


def _export_directory(db, cursor, term):
    records=map(dict,cursor)
    while batch:=list(islice(records,400)):
        # Attach only the displayed contact names, never recovery addresses.
        _directory(db,batch,term,False,export=True)
        yield from batch


def _directory(db, records, term, manage, *, export=False):
    by_code={row["code"]:row for row in records}
    marks=",".join("?" for _ in by_code)
    names={code:[] for code in by_code}
    references={}
    for table, job in REGISTERED_CONTACTS + (((REFERENCE_CONTACTS,"job"),) if manage or export else ()):
        args=list(by_code)
        clause=""
        if term:
            clause=" and ("+" or ".join(f"lower({key}) like ? escape '!'" for key in ("name","email","phone",job))+")"
            args.extend([literal_search(term)]*4)
        display = "'' as name" if export and table==REFERENCE_CONTACTS else "name"
        if table==REFERENCE_CONTACTS:
            display+=",job as origin"
        for c in rows(db,f"select distinct supplier,{display} from {table} directory where supplier in ({marks}){clause} order by supplier,name",*args):
            if table==REFERENCE_CONTACTS:
                references.setdefault(c["supplier"],set()).add(c["origin"])
            if c["name"] and c["name"] not in names[c["supplier"]]:
                names[c["supplier"]].append(c["name"])
    for code,row in by_code.items():
        row["contact_names"]="、".join(names[code])
        if code in references:
            label=" / ".join(sorted(references[code]))
            row["contact_names"] = label if export or not row["contact_names"] else row["contact_names"]+"（"+label+"）"
    if manage:
        for entry in rows(db,f"""select s.code,a.name as account_name,a.enabled,r.email as recovery_email,c.confirmed_on
            from supplier_master s left join account a on a.name=s.code and a.supplier=s.code and a.role='supplier'
            left join supplier_recovery_mailbox r on r.supplier=a.supplier left join supplier_contact_check c on c.supplier=s.code
            where s.code in ({marks})""",*by_code):
            by_code[entry.pop("code")].update(entry)
