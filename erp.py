"""Versioned ERP API for the Linux workbench and its native business records."""
import hashlib
import json
import math
import re
from collections import Counter

from core import Problem, audit, event, js, one, pending_source_task, production_source_sql, require, reusable_certification, rows, string, update_bom_members
from erp_record_details import normalize_bom_components, normalize_record_details, store_bom_details, store_record_details
from erp_reference import manufacturer_record, process_record, reference_record
from history import utc_now
from reports import effective_expiry
from workflow import apply, sync_supplier


QA_PREFIX = "QA-"
SCOPE_ERROR = "演示对接账号只能访问 QA- 编号的数据"
SCOPE_FIELDS = {
    "suppliers": ("code",),
    "items": ("item",),
    "sources": ("item", "supplier"),
    "bom": ("project", "bom"),
    "orders": ("event_id", "order_no", "item", "supplier"),
    "manufacturers": ("item",),
    "processes": ("item", "supplier"),
}


def scoped_keys(prefix, *values):
    return not prefix or all(isinstance(value,str) and value.strip().startswith(prefix)
                             and len(value.strip())>len(prefix) for value in values)


def scoped_batch(prefix, kind, payload):
    if not prefix:
        return True
    if kind not in SCOPE_FIELDS or not scoped_keys(prefix,payload.get("batch_id")):
        return False
    records = payload.get("records")
    if not isinstance(records,list) or len(records)>1000:
        return False
    for record in records:
        if not isinstance(record,dict) or not scoped_keys(prefix,*(record.get(key) for key in SCOPE_FIELDS[kind])):
            return False
        if kind=="bom":
            members, components = record.get("items", []), record.get("components", [])
            details = record.get("details", {})
            if not isinstance(details,dict) or ("parent_item" in details and not scoped_keys(prefix,details["parent_item"])):
                return False
            if not isinstance(members,list) or len(members)>3000 or not scoped_keys(prefix,*members):
                return False
            if not isinstance(components,list) or len(components)>3000:
                return False
            for component in components:
                if not isinstance(component,dict) or not scoped_keys(prefix,component.get("item")):
                    return False
                replacements = component.get("replacement_list", [])
                if not isinstance(replacements,list) or not scoped_keys(prefix,*replacements):
                    return False
    return True


INVALID_TEXT = re.compile(r"[\x00\ud800-\udfff]")


def validate_record_fields(value):
    """Reject unrepresentable transport values before writing the row."""
    pending = [value]
    while pending:
        entry = pending.pop()
        if isinstance(entry, str):
            require(not INVALID_TEXT.search(entry), "报文含 NUL 或无效的 Unicode 字符，请核对该行原始数据")
        elif isinstance(entry, float):
            require(math.isfinite(entry), "报文数值超出有效范围，请核对该行原始数据")
        elif isinstance(entry, dict):
            pending.extend(entry.keys())
            pending.extend(entry.values())
        elif isinstance(entry, list):
            pending.extend(entry)


def batch_key(value):
    require(len(value)<=120,"批次编号最多 120 字")
    require(not INVALID_TEXT.search(value),"批次编号含无效字符")
    return value


def supplier_record(db, record, user):
    require(type(record.get("active")) is bool,"请提供供应商启停状态")
    details = normalize_record_details("suppliers",record)
    fields = {key:record[key] for key in ("code","name","address","active","source_version") if key in record}
    current = sync_supplier(db,{**fields,"source":"ERP"})
    if current["applied"]:
        accepted = {key:current[key] for key in ("code","name","address","source_version")}
        store_record_details(db,"suppliers",current["code"],details,base={**accepted,"active":bool(current["active"])})
    elif details and record.get("source_version")==current["source_version"]:
        previous = reference_record(db,"suppliers",{"code":current["code"]})
        previous_details = previous["record"].get("details",{}) if previous else {}
        require(all(previous_details.get(key)==value for key,value in details.items()),
                "供应商同一源版本对应不同的扩展资料")
    return {"status":"APPLIED" if current["applied"] else "SKIPPED","code":current["code"]}


def item_record(db, record, user):
    fields = {key:string(record,key) for key in ("item","description")}
    details = normalize_record_details("items",record)
    apply(db,"item",fields,user)
    store_record_details(db,"items",fields["item"],details,base=fields)
    return {"status":"APPLIED","item":fields["item"]}


def source_record(db, record, user):
    fields = {key:string(record,key) for key in ("item","supplier","mpn","brand")}
    details = normalize_record_details("sources",record)
    require(one(db,"select code from item where code=?",fields["item"]),"请先同步物料")
    require(one(db,"select code from supplier_master where code=?",fields["supplier"]),"请先同步供应商")
    reason = record.get("exempt","")
    require(isinstance(reason,str) and len(reason)<=1000,"免触发说明最多 1000 字")
    accepted = {**fields,"active":record.get("active"),"exempt":reason.strip()}
    apply(db,"relation",accepted,user)
    store_record_details(db,"sources",tuple(fields.values()),details,base=accepted)
    return {"status":"APPLIED",**fields}


def _order_source(db,fields,details,previous):
    """V1/V2 share one order line, including lines from before the rollout."""
    keys=("item","supplier","mpn","brand")
    source=tuple(fields[k] for k in keys)
    if previous:
        # Re-delivery is immutable even if a source has since changed.
        original=reference_record(db,"orders",fields)
        if original and all(original["record"].get(k)==fields[k] for k in keys):
            item,supplier,mpn,brand=json.loads(previous["payload"])
            require((item,supplier)==source[:2],"订单行上下文冲突")
            return {"mpn":mpn,"brand":brand}
        return None   # core.order still enforces equality with the saved source.
    if one(db,"select 1 from relation where item=? and supplier=? and mpn=? and brand=?",*source):
        return None
    # Native ERP orders carry commercial labels. Older imported sources may
    # store generated keys, e.g. a manufacturer prefix and an ASL ID suffix.
    # Never derive a source just because the supplier only has one relation.
    from erp_legacy_source import order_source
    return order_source(db,fields,details or {})


def order_record(db, record, user):
    fields = {key:string(record,key) for key in ("event_id","order_no","line","item","supplier","mpn","brand")}
    details = normalize_record_details("orders",record)
    key = (fields["order_no"],fields["line"])
    require(one(db,"select code from item where code=?",fields["item"]),"请先同步物料")
    require(one(db,"select code from supplier_master where code=?",fields["supplier"]),"请先同步供应商")
    previous = one(db,"select payload from order_line where order_no=? and line=?",*key)
    resolved=_order_source(db,fields,details,previous)
    result = event(db,{**fields,"details":details} if details else fields,"order",user["name"],
                   order_source=resolved)
    if not previous:
        store_record_details(db,"orders",key,details,base=fields)
    return result


def bom_record(db, record, user, *, pending_master=frozenset()):
    project,bom,version = (string(record,key) for key in ("project","bom","version"))
    codes, components = normalize_bom_components(record)
    # Only the internal legacy projector can defer a software component.
    # The public batch format still rejects any supplied pending_* fields.
    if pending_master:
        require(components and all(c.startswith("R31") for c in pending_master)
                and bom not in pending_master,"仅可暂存缺少主档的 R31 子件或替代料")
        for component in components:
            if component["item"] in pending_master:
                component["pending_master"]=True
            waiting=sorted(pending_master.intersection(component.get("replacement_list", ())))
            if waiting:
                component["pending_replacements"]=waiting
    source_version = record.get("source_version")
    require(type(source_version) is int and 0<=source_version<2**63,"BOM 源版本须为非负整数")
    details = normalize_record_details("bom",record)
    latest = one(db,"select * from erp_bom_snapshot where project=? and bom=?",project,bom)
    snapshot = [version,codes]
    if components is not None or details:
        snapshot.extend([components,details])
    digest = hashlib.sha256(js(snapshot).encode()).hexdigest()
    if latest and source_version <= latest["source_version"]:
        if source_version==latest["source_version"]:
            require(digest==latest["digest"],"同一 BOM 源版本对应不同内容")
        return {"status":"SKIPPED","reason":"BOM 源版本未更新","project":project,"bom":bom}
    references = set(codes)
    if details and details.get("parent_item"):
        references.add(details["parent_item"])
    for component in components or ():
        references.update(component.get("replacement_list", ()))
    referenced_codes = sorted(references)
    for start in range(0,len(referenced_codes),400):
        chunk=referenced_codes[start:start+400]
        placeholders=",".join("?" for _ in chunk)
        known={row["code"] for row in rows(db,f"select code from item where code in ({placeholders})",*chunk)}
        missing=next((code for code in chunk if code not in known and code not in pending_master),None)
        require(not missing,f"BOM 引用的料号尚未同步：{missing}")
    current = {row["item"] for row in rows(db,"select item from bom where project=? and bom=?",project,bom)}
    # The snapshot keeps every code and quantity. Membership has a real FK to
    # item; never create a synthetic item, supplier or compliance decision.
    update_bom_members(db,project,bom,current,set(codes)-pending_master)
    db.execute("""insert into erp_bom_snapshot(project,bom,version,source_version,digest) values(?,?,?,?,?)
                  on conflict(project,bom) do update set version=excluded.version,
                  source_version=excluded.source_version,digest=excluded.digest""",(project,bom,version,source_version,digest))
    store_bom_details(db,project,bom,version,source_version,codes,components,record)
    return {"status":"APPLIED","project":project,"bom":bom,"version":version,"item_count":len(codes)}


ACTIONS = {"items":item_record,"suppliers":supplier_record,"sources":source_record,"bom":bom_record,"orders":order_record,
           "manufacturers":manufacturer_record,"processes":process_record}


def records_digest(records):
    """Include rejected rows and preserve the original batch hash format."""
    fingerprint = json.dumps(records, ensure_ascii=False, allow_nan=True, sort_keys=True)
    return hashlib.sha256(fingerprint.encode("utf-8",errors="surrogatepass")).hexdigest()


def process_batch_rows(db,records,user,handler):
    detail = []
    for index, record in enumerate(records,1):
        db.execute("savepoint erp_row")
        try:
            require(isinstance(record,dict),"请求行须为对象")
            validate_record_fields(record)
            result = handler(db,record,user)
        except Problem as error:
            db.execute("rollback to savepoint erp_row")
            result = {"status":"ERROR","reason":str(error)}
        db.execute("release savepoint erp_row")
        detail.append({"row":index,**result})
    failed = sum(record["status"]=="ERROR" for record in detail)
    return detail, "ERROR" if failed==len(detail) else "PARTIAL" if failed else "PROCESSED"


def receive_batch(db,kind,payload,user):
    require(kind in ACTIONS,"未支持此类 ERP 批次")
    identifier = batch_key(string(payload,"batch_id"))
    records = payload.get("records")
    require(isinstance(records,list) and 0<len(records)<=1000,"每批请提供 1 至 1000 行 records")
    digest = records_digest(records)
    previous = one(db,"select payload_sha,result from erp_batch where kind=? and batch_id=?",kind,identifier)
    if previous:
        require(previous["payload_sha"]==digest,"同批次编号对应不同内容，请使用新的 batch_id")
        return json.loads(previous["result"])
    detail,status = process_batch_rows(db,records,user,ACTIONS[kind])
    result = {"batch_id":identifier,"kind":kind,"rows":detail,"status":status}
    db.execute("""insert into erp_batch(kind,batch_id,payload_sha,result,received_at)
                  values(?,?,?,?,?)""",(kind,identifier,digest,js(result),utc_now()))
    audit(db,user["name"],"ERP 批次处理",{"kind":kind,"event_id":identifier,"status":result["status"],"count":len(detail)})
    return result


def result_for(db,kind,identifier):
    require(kind in ACTIONS,"未支持此类 ERP 批次")
    record = one(db,"select result from erp_batch where kind=? and batch_id=?",kind,batch_key(identifier))
    return json.loads(record["result"]) if record else None


def receipt_entry(record, *, detail=False):
    result = json.loads(record["result"])
    entries = result["rows"]
    entry = {key:record[key] for key in ("kind","batch_id","received_at")}
    entry.update(demo=record["batch_id"].startswith(QA_PREFIX),status=result["status"],
                 counts=dict(Counter(row["status"] for row in entries)),row_count=len(entries))
    if detail:
        entry["rows"] = entries
    return entry


def receipt_console(db, query):
    if "kind" in query or "batch_id" in query:
        kind, identifier = string(query,"kind"), batch_key(string(query,"batch_id"))
        require(kind in ACTIONS,"未支持此类 ERP 批次")
        record = one(db,"select kind,batch_id,result,received_at from erp_batch where kind=? and batch_id=?",
                     kind,identifier)
        return {"batch":receipt_entry(record,detail=True)} if record else None
    return {"batches":[receipt_entry(record) for record in db.execute(
        """select kind,batch_id,result,received_at from erp_batch
           order by received_at desc,kind,batch_id limit 100""")]}


def workflow_state(task):
    if not task:
        return "NOT_STARTED"
    if task["state"]=="OPEN":
        return "IN_PROGRESS" if task["received"] else "AWAITING_RECEIPT"
    return {"REVIEW":"UNDER_REVIEW","CLOSED":"COMPLETED","CANCELED":"CANCELED"}.get(task["state"],"UNKNOWN")


def exact_pending_certification(db,source):
    return one(db,"""select id,state,issued,received,due from task where item=? and supplier=? and mpn=? and brand=?
                     and kind<>'环保调查' and state in ('OPEN','REVIEW') order by id desc limit 1""",*source)


def certification_status(db, data, *, exact_source=False, checked=None, for_erp=False):
    if checked is None:
        checked = {}
    item,supplier = (string(data,key) for key in ("item","supplier"))
    sql = """select r.mpn,r.brand,r.active,s.active as supplier_active from relation r
             left join supplier_master s on s.code=r.supplier where r.item=? and r.supplier=?"""
    params = [item,supplier]
    if for_erp:
        sql += " and " + production_source_sql("r")
    for field in ("mpn","brand"):
        if field in data:
            sql += f" and r.{field}=?"
            params.append(string(data,field))
    status = []
    for relation in rows(db,sql+" order by r.brand,r.mpn",*params):
        key=(item,supplier,relation["mpn"],relation["brand"])
        task=exact_pending_certification(db,key) if exact_source else pending_source_task(db,key)
        if not task:
            # Older item-level recertifications identify the exact source in
            # the immutable approval snapshot once the reviewer closes them.
            task=one(db,"""select id,state,issued,received,due from task t where t.item=? and t.supplier=?
                           and t.kind<>'环保调查'
                           and ((t.mpn=? and t.brand=?) or exists(
                               select 1 from task_certification c where c.task_id=t.id
                               and c.item=t.item and c.supplier=t.supplier and c.mpn=? and c.brand=?))
                           order by id desc limit 1""",*key,relation["mpn"],relation["brand"])
        history=one(db,"""select task_id,approved_at,snapshot from task_certification where item=? and supplier=? and mpn=? and brand=?
                          order by approved_at desc,task_id desc limit 1""",*key)
        active=bool(relation["active"] and relation["supplier_active"]!=0)
        current=active and task and task["state"]=="CLOSED" and reusable_certification(db,key,checked=checked)
        if current and history and current["task"] != history["task_id"]:
            history=one(db,"select task_id,approved_at,snapshot from task_certification where task_id=?",current["task"])
        snapshot=json.loads(history["snapshot"]) if history else {}
        expiries=[expires for link in snapshot.get("basis",{}).get("links",[])
                  for report in link.get("reports",{}).values() if (expires := effective_expiry(report))]
        status.append({"mpn":relation["mpn"],"brand":relation["brand"],"active":active,
                       "task_id":task["id"] if task else None,"workflow_state":workflow_state(task),
                       "issued_on":task["issued"] if task else None,"received_on":task["received"] if task else None,
                       "due_on":task["due"] if task else None,
                       "certification_state":"CURRENT" if current else "NEEDS_REVIEW" if task or history else "NONE",
                       "approved_at":history["approved_at"] if history else None,
                       "report_valid_until":min(expiries) if expiries else None})
    return {"item":item,"supplier":supplier,"sources":status}
