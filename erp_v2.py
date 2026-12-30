"""Batch imports and live source-specific certification queries for ERP v2."""
import json

import erp
from core import Problem, audit, js, one, require, reusable_certification, string, task_new
from history import utc_now


class ERPConflict(Problem):
    """A previously processed batch ID was reused for different content."""


SOURCE = ("item", "supplier", "mpn", "brand")
RESOURCE_FIELDS = {
    "items": {"item", "description", "details"},
    "suppliers": {"code", "name", "address", "active", "source_version", "details"},
    "supply-sources": {*SOURCE, "active", "exempt", "details"},
    "orders": {*SOURCE, "event_id", "order_no", "line", "details"},
    "boms": {"project", "bom", "version", "source_version", "items", "components", "details"},
    "certification-requests": {*SOURCE, "request_id", "trigger_mode"},
}


def only_fields(data,allowed):
    require(isinstance(data,dict),"请提供 JSON 对象")
    unexpected = data.keys() - allowed
    require(not unexpected,"含未支持的字段："+"、".join(sorted(unexpected)))


def records_in(payload):
    records=payload.get("records")
    require(isinstance(records,list) and 1<=len(records)<=1000,"每批请提供 1 至 1000 行 records")
    return records


def certification_request(db,record,user):
    request_id=string(record,"request_id")
    require(len(request_id)<=120,"request_id 最多 120 字")
    source=tuple(string(record,key) for key in SOURCE)
    mode=record.get("trigger_mode","automatic")
    require(mode in ("automatic","manual"),"trigger_mode 仅支持 automatic 或 manual")
    fields=dict(zip(SOURCE,source))
    digest=erp.records_digest({**fields,"trigger_mode":mode})
    previous=one(db,"select payload_sha,result from erp_v2_cert_request where request_id=?",request_id)
    if previous:
        if previous["payload_sha"]!=digest:
            return {"status":"ERROR","request_id":request_id,"code":"REQUEST_ID_CONFLICT",
                    "reason":"同一 request_id 已用于不同的供货来源或触发方式"}
        return json.loads(previous["result"])
    relation=one(db,"""select r.exempt,r.active,s.active as supplier_active from relation r
                       join supplier_master s on s.code=r.supplier
                       where r.item=? and r.supplier=? and r.mpn=? and r.brand=?""",*source)
    require(relation,"请先同步该料号、供应商、厂家型号和品牌的供货关系")
    require(relation["active"] and relation["supplier_active"],"该供货关系或供应商已停用")
    if relation["exempt"]:
        status,task,reason="SKIPPED",None,"该供货来源已设置免认证："+relation["exempt"]
    elif pending:=erp.exact_pending_certification(db,source):
        status,task,reason="REUSED",pending["id"],"该供货来源已有办理中的物料认证"
    elif mode=="automatic" and (approved:=reusable_certification(db,source)):
        status,task,reason="REUSED",approved["task"],approved["reason"]
    else:
        reason="ERP 手工发起物料认证" if mode=="manual" else "ERP 自动发起物料认证"
        task=task_new(db,source[0],source[1],"首次认证",reason,fields,automatic=mode=="automatic")
        status="APPLIED"
    result={"request_id":request_id,**fields,"trigger_mode":mode,"status":status,"task_id":task,"reason":reason}
    db.execute("insert into erp_v2_cert_request(request_id,payload_sha,result,received_at) values(?,?,?,?)",
               (request_id,digest,js(result),utc_now()))
    return result


RESOURCES = {
    "suppliers": erp.supplier_record,
    "items": erp.item_record,
    "manufacturer-models": erp.manufacturer_record,
    "supply-sources": erp.source_record,
    "orders": erp.order_record,
    "boms": erp.bom_record,
    "certification-requests": certification_request,
}


def submit(db,resource,payload,user):
    """Caller owns the write transaction (BEGIN IMMEDIATE / shared PostgreSQL write lock)."""
    require(resource in RESOURCES,"未知 ERP v2 资源")
    only_fields(payload,{"batch_id","records"})
    identifier=erp.batch_key(string(payload,"batch_id"))
    records=records_in(payload)
    digest=erp.records_digest(records)
    previous=one(db,"select payload_sha,result from erp_v2_batch where resource=? and batch_id=?",resource,identifier)
    if previous:
        if previous["payload_sha"]!=digest:
            raise ERPConflict("同一资源的 batch_id 已处理且对应不同内容，请使用新的 batch_id")
        return json.loads(previous["result"])

    def handle(conn,record,actor):
        if resource in RESOURCE_FIELDS:
            only_fields(record,RESOURCE_FIELDS[resource])
        return RESOURCES[resource](conn,record,actor)

    rows,status=erp.process_batch_rows(db,records,user,handle)
    result={"resource":resource,"batch_id":identifier,"status":status,"rows":rows}
    db.execute("insert into erp_v2_batch(resource,batch_id,payload_sha,result,received_at) values(?,?,?,?,?)",
               (resource,identifier,digest,js(result),utc_now()))
    audit(db,user["name"],"ERP v2 批次处理",{"kind":resource,"event_id":identifier,"status":status,"count":len(rows)})
    return result


def receipt(db,resource,batch_id):
    require(resource in RESOURCES,"未知 ERP v2 资源")
    batch_id=erp.batch_key(string({"batch_id":batch_id},"batch_id"))
    previous=one(db,"select result from erp_v2_batch where resource=? and batch_id=?",resource,batch_id)
    return json.loads(previous["result"]) if previous else None


def query_certifications(db,payload):
    """Read the actual workflow and approval data without importing ERP process labels."""
    only_fields(payload,{"records"})
    result=[]
    checked = {}  # Share full-file verification outcomes across rows of this request only.
    for row,record in enumerate(records_in(payload),1):
        try:
            require(isinstance(record,dict),"请求行须为对象")
            erp.validate_record_fields(record)
            only_fields(record,set(SOURCE))
            entry={"status":"OK",**erp.certification_status(db,record,exact_source=True,checked=checked,for_erp=True)}
        except Problem as error:
            entry={"status":"ERROR","reason":str(error)}
        result.append({"row":row,**entry})
    return {"rows":result}
