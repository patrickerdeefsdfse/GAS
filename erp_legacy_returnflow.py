"""Read-only projection of GAS material workflows into DockHub's PartFlowDto."""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import sqlite3

from core import production_source_sql, require
from erp_legacy import SYNC_ROWS, wrapper
from erp_record_details import reference_key
from reports import effective_expiry


FIELDS = ("SUPPLIER_CODE", "PART_ID", "PART_CODE", "MPN_CODE", "MODEL_CODE",
          "REMARK1", "REMARK2", "REMARK3")
LOCAL = timezone(timedelta(hours=8))
LEGACY_IDENTITIES = "legacy-source-identities"
STATES = {"OPEN": 1, "REVIEW": 1, "CLOSED": 2, "CANCELED": 3}


def _filters(body):
    require(isinstance(body, dict) and "REQUESTS" in body, "请提供 REQUESTS 查询数组")
    values = body["REQUESTS"]
    require(isinstance(values, list) and len(values) <= SYNC_ROWS,
            "REQUESTS 须为最多 1000 行的查询数组")
    queries = []
    for row in values:
        require(isinstance(row, dict), "ReturnFlow 查询行须为对象")
        query = {}
        seen = set()
        for field, raw in row.items():
            field = str(field).upper()  # Newtonsoft binds DTO properties case-insensitively.
            if field not in FIELDS:
                continue
            require(field not in seen, "ReturnFlow 查询行字段重复")
            seen.add(field)
            if raw is None:
                continue
            if type(raw) is int:
                raw = str(raw)
            require(isinstance(raw, str) and len(raw) <= 1000 and "\0" not in raw,
                    "ReturnFlow 筛选值须为有效的文本编号")
            if raw.strip():
                query[field] = raw.strip()
        # DockHub skipped a row with no effective conditions.
        if query:
            queries.append(query)
    return queries, not values


def _day(raw):
    if not raw:
        return None
    try:
        d = datetime.fromisoformat(str(raw))
        if d.tzinfo is not None:
            d = d.astimezone(LOCAL)
        return d.date().isoformat()
    except (ValueError, TypeError, OverflowError):
        return None


def _expiry(snapshot):
    if not snapshot:
        return None
    values = []
    for link in json.loads(snapshot).get("basis", {}).get("links", []):
        for report in (link.get("reports") or {}).values():
            if isinstance(report, dict) and {"kind","issued","expires"} <= report.keys():
                expires = _day(effective_expiry(report))
                if expires:
                    values.append(expires)
    return min(values, default=None)


def _chunks(values):
    seq = sorted(set(values))
    for pos in range(0,len(seq),400):
        yield seq[pos:pos+400]


def _keys(db,kind,keys):
    """Fetch only the archive entries for candidate sources using the native index."""
    cache = {}
    ids = {reference_key(key):key for key in keys}
    for part in _chunks(ids):
        marks = ",".join("?" for _ in part)
        for row in db.execute(f"select record_key,payload from erp_reference where kind=? and record_key in ({marks})",
                              (kind,*part)):
            cache[ids[row["record_key"]]] = json.loads(row["payload"])
    return cache


def _makers(db,items):
    groups = defaultdict(list)
    expr = "json_extract(payload,'$.item')" if isinstance(db,sqlite3.Connection) else "payload::jsonb ->> 'item'"
    for part in _chunks(items):
        marks = ",".join("?" for _ in part)
        for row in db.execute(f"select payload from erp_reference where kind='manufacturers' and {expr} in ({marks})",part):
            record = json.loads(row["payload"])
            groups[record["item"]].append(record)
    return groups


def _narrow_suppliers(db,queries):
    """A cross-reference that names two suppliers must never disclose either one's tasks."""
    identifiers = {q["SUPPLIER_CODE"] for q in queries if "SUPPLIER_CODE" in q}
    if not identifiers:
        return queries
    owners = defaultdict(set)
    for batch in _chunks(identifiers):
        marks = ",".join("?" for _ in batch)
        for r in db.execute(f"select code from supplier_master where code in ({marks})",batch):
            owners[r["code"]].add(r["code"])
        for kind,native,external in (("suppliers","code","erp_id"),("sources","supplier","supplier_id")):
            expr = (f"json_extract(payload,'$.details.{external}')" if isinstance(db,sqlite3.Connection)
                    else f"payload::jsonb #>> '{{details,{external}}}'")
            for r in db.execute(f"select payload from erp_reference where kind=? and {expr} in ({marks})",
                                (kind,*batch)):
                entry = json.loads(r["payload"])
                if entry.get(native):
                    owners[entry["details"][external]].add(entry[native])
    out = []
    for q in queries:
        v = q.get("SUPPLIER_CODE")
        if not v:
            out.append(q)
        elif len(owners[v]) <= 1:
            out.append({**q,"_SUPPLIER":next(iter(owners[v]),v)})
    return out


def _tasks(db,queries):
    # Bind an observed material source; never copy an item-wide task to each manufacturer.
    # An approved historical task may bind its precise source only in its immutable certificate.
    select = """with scoped as (
        select t.id,t.item,t.supplier,t.state,t.issued,t.due,t.received,
               coalesce(nullif(t.mpn,''),c.mpn) as actual_mpn,
               coalesce(nullif(t.brand,''),c.brand) as actual_brand,
               c.approved_at,c.snapshot,f.closed_at
          from task t
          left join task_certification c on t.state='CLOSED' and c.task_id=t.id and c.item=t.item and c.supplier=t.supplier
            and (nullif(t.mpn,'') is null or c.mpn=t.mpn)
            and (nullif(t.brand,'') is null or c.brand=t.brand)
          left join task_final_material_checks f on f.task_id=t.id
          where t.kind<>'环保调查' and {production_source} {scope}
    ), numbered as (
        select scoped.*,row_number() over(partition by item,supplier,actual_mpn,actual_brand
                                          order by case when issued is null then 1 else 0 end, issued desc, id desc) as rn
        from scoped where nullif(actual_mpn,'') is not null and nullif(actual_brand,'') is not null
    ) select * from numbered where rn=1 order by item,supplier,actual_mpn,actual_brand"""
    results = []
    key,col = next(((k,c) for k,c in (("PART_CODE","item"),("_SUPPLIER","supplier"))
                    if queries and all(k in q for q in queries)),(None,None))
    if key:
        batches = list(_chunks(q[key] for q in queries))
    elif queries and all("PART_ID" in q for q in queries):
        # Resolve PART_ID via erp_reference before scanning task rows.
        expr = "json_extract(payload,'$.details.erp_id')" if isinstance(db,sqlite3.Connection) else "payload::jsonb #>> '{details,erp_id}'"
        part_items = set()
        for part in _chunks(q["PART_ID"] for q in queries):
            marks = ",".join("?" for _ in part)
            for r in db.execute(f"select payload from erp_reference where kind='items' and {expr} in ({marks})", part):
                item_code = json.loads(r["payload"]).get("item")
                if item_code:
                    part_items.add(item_code)
            m_expr = "json_extract(payload,'$.part_id')" if isinstance(db,sqlite3.Connection) else "payload::jsonb ->> 'part_id'"
            for r in db.execute(f"select payload from erp_reference where kind='manufacturers' and {m_expr} in ({marks})", part):
                item_code = json.loads(r["payload"]).get("item")
                if item_code:
                    part_items.add(item_code)
            s_expr = "json_extract(payload,'$.details.item_id')" if isinstance(db,sqlite3.Connection) else "payload::jsonb #>> '{details,item_id}'"
            for r in db.execute(f"select payload from erp_reference where kind='sources' and {s_expr} in ({marks})", part):
                item_code = json.loads(r["payload"]).get("item")
                if item_code:
                    part_items.add(item_code)
        if not part_items:
            return []
        col = "item"
        batches = list(_chunks(part_items))
    else:
        batches = [None]
    for batch in batches:
        where = f"and t.{col} in ("+",".join("?" for _ in batch)+")" if batch else ""
        results.extend(dict(r) for r in db.execute(select.format(scope=where,production_source=production_source_sql("t")),batch or ()))
    return results


def _values(*vals):
    return {v for v in vals if isinstance(v,str) and v}


def _source_aliases(row,src,legacy,item,supplier,mfrs):
    d = src.get("details",{})
    maker = d.get("manufacturer_code") or legacy.get("manufacturer_code")
    modelcode = d.get("model_code")
    modelname = d.get("model_name") or legacy.get("model_name")
    modelid = d.get("model_id") or legacy.get("model_id")
    documented = _values(modelcode,modelname,modelid)
    mpn,brand = row["actual_mpn"],row["actual_brand"]
    # Commercial branding alone cannot establish the legacy manufacturer or model.
    # Require both a compatible brand (or an already known maker) and a unique model match.
    compatible = [m for m in mfrs if
                  (not maker or m.get("manufacturer_code")==maker) and
                  (m.get("brand")==brand or (maker and not m.get("brand"))) and
                  (not modelid or not m.get("model_id") or m.get("model_id")==modelid) and
                  (not modelcode or not m.get("model_code") or m.get("model_code")==modelcode) and
                  _values(m.get("model_code"),m.get("model_name"),m.get("model_id")) & (documented|{mpn})]
    m = compatible[0] if len(compatible)==1 else {}
    maker = maker or m.get("manufacturer_code")
    models = documented | _values(m.get("model_id"),m.get("model_code"),m.get("model_name"))
    if models and not mpn.startswith("旧 ERP 型号 ID · "):
        models.add(mpn)
    # V_PARTFLOW.MODEL_CODE was the model/specification rather than the internal model ID.
    model = modelname or m.get("model_name") or modelcode or m.get("model_code") or modelid
    iid = item.get("details",{}).get("erp_id")
    source_id = d.get("item_id")
    # If two registered pieces of evidence disagree, do not claim either ID.
    part = None if iid and source_id and iid!=source_id else iid or source_id or m.get("part_id")
    sid = supplier.get("details",{}).get("erp_id")
    source_sid = d.get("supplier_id")
    supplier_ids = _values(row["supplier"])
    if not (sid and source_sid and sid!=source_sid):
        supplier_ids |= _values(sid,source_sid)
    aliases = {"SUPPLIER_CODE":supplier_ids,"_SUPPLIER":{row["supplier"]},"PART_CODE":{row["item"]},
               "PART_ID":_values(part),"MPN_CODE":_values(maker),"MODEL_CODE":models}
    return part,maker,model,aliases


def _records(db,queries):
    tasks = _tasks(db,queries)
    items = {t["item"] for t in tasks}
    suppliers = {t["supplier"] for t in tasks}
    identities = {(t["item"],t["supplier"],t["actual_mpn"],t["actual_brand"]) for t in tasks}
    item_meta, sup_meta = _keys(db,"items",items), _keys(db,"suppliers",suppliers)
    src_meta, identity_meta = _keys(db,"sources",identities), _keys(db,LEGACY_IDENTITIES,identities)
    makers = _makers(db,items)
    records,index = [], defaultdict(set)
    for t in tasks:
        state = t["state"]
        if state not in STATES:
            continue
        item,supplier = t["item"],t["supplier"]
        key = (item,supplier,t["actual_mpn"],t["actual_brand"])
        part,maker,model,aliases = _source_aliases(t,src_meta.get(key,{}),identity_meta.get(key,{}),
                                                  item_meta.get(item,{}),sup_meta.get(supplier,{}),makers[item])
        step = {"OPEN":"待提交" if t["received"] else "待签收","REVIEW":"待审核",
                "CLOSED":"已办结","CANCELED":"已取消"}[state]
        # A receipt is not a pass verdict. Code 2 means closed without cancellation, even
        # when the certified documents are now expired. Only the exact task supplies dates.
        dto = {"SERIAL_NUMBER":str(t["id"]),"SUPPLIER_CODE":supplier,"PART_ID":part,
               "PART_CODE":item,"MPN_CODE":maker,"MODEL_CODE":model,"CREATE_TIME":_day(t["issued"]),
               "EXPIRE_TIME":_day(t["due"]),"FINISH_TIME":_day(t["approved_at"] or t["closed_at"]) if state=="CLOSED" else None,
               "CURRENT_STEP_NAME":step,"CURRENT_FINISH_STATUS":STATES[state],
               "PART_DOC_EXPIREDATE":_expiry(t["snapshot"]) if state=="CLOSED" else None,
               "FLOWURL":None,"PARTURL":None,"REMARK1":"","REMARK2":"","REMARK3":""}
        for field,values in aliases.items():
            for value in values:
                index[field,value].add(len(records))
        records.append(dto)
    return records,index


def return_flow(db,body):
    """Return the old uppercase JSON envelope; this function never mutates business data."""
    queries,unfiltered = _filters(body)
    queries = _narrow_suppliers(db,queries)
    if not queries and not unfiltered:
        return wrapper([],message="请求成功")
    records,index = _records(db,queries)
    if unfiltered:
        return wrapper(records,message="请求成功")
    answer = []
    for query in queries:
        matches = [index.get((field,value),set()) for field,value in query.items()]
        # The approved SQL view had fixed remark slots. Do not invent flow notes from source metadata.
        answer.extend(records[i] for i in sorted(set.intersection(*matches)))
    return wrapper(answer,message="请求成功")
