"""Resolve the old manufacturer and supplier identifiers before changing native supply sources."""
import hashlib
import json
import sqlite3
from functools import lru_cache

from core import js,one,require,rows
from erp import source_record
from erp_legacy import predates_retry
from erp_record_details import reference_key,store_reference
from erp_reference import clean_text,reference_record,stored_reference
from erp_v2 import certification_request


class MissingMapping(Exception):
    """A later master-data synchronization can make this row actionable."""


MANUFACTURER_LABEL="旧 ERP 厂家编码 · "
MODEL_LABEL="旧 ERP 型号 ID · "
LEGACY_IDENTITIES="legacy-source-identities"
UNKNOWN_SUPPLIER_CODE="供应商编码尚未同步，请按 SUPPLIER 对应的 CODE 同步供应商档案。"


def labeled(prefix,value):
    full=prefix+value
    return full if len(full)<=1000 else full[:965]+" · "+hashlib.sha256(full.encode()).hexdigest()[:32]


def _identity(db,native):
    return stored_reference(db,LEGACY_IDENTITIES,reference_key(tuple(native[k] for k in ("item","supplier","mpn","brand"))))


def need(value,reason):
    if not value:
        raise MissingMapping(reason)


def text(row,key):
    return clean_text(row.get(key) if row.get(key) is not None else "",key)


def catalog_rows(db,kind,filters):
    sql="select payload from erp_reference where kind=?"
    values=[kind]
    for path,value in filters:
        # All paths are fixed identifiers in this module.
        expr=("json_extract(payload,'$."+path+"')" if isinstance(db,sqlite3.Connection)
              else ("payload::jsonb ->> '"+path+"'" if "." not in path
                    else "payload::jsonb #>> '{"+path.replace(".",",")+"}'"))
        sql+=" and "+expr+"=?"
        values.append(value)
    return [json.loads(row[0]) for row in db.execute(sql,tuple(values))]


def identify_supplier(db,value):
    need(value,"缺少供应商编码 SUPPLIER。")
    # Both SyncPartSupplierRel and SyncFlow send SyncSupplier.CODE. A different
    # company's internal ID can have exactly the same digits as this code.
    need(one(db,"select 1 from supplier_master where code=?",value),UNKNOWN_SUPPLIER_CODE)
    return value


def _record(kind,db,identity):
    record=reference_record(db,kind,identity)
    return record["record"] if record else {}


def planning_resolver(db):
    """Bounded memoization strictly within one read-only ERP assessment snapshot.

    Keep every input used by resolve_source. Organization remarks and request
    numbers can differ, but IDs, labels and codes are never interchangeable.
    Status, TYPE and request IDs are validated separately for every row.
    """
    fields=("PART","PART_ID","SUPPLIER","MPN","MPN_ID","MPN_MODEL_ID","MPN_MODEL")

    @lru_cache(maxsize=4096)
    def supplier_result(value):
        try:
            return identify_supplier(db,value),None
        except MissingMapping as error:
            return None,str(error)

    def lookup(value):
        code,error=supplier_result(value)
        if error is not None:
            raise MissingMapping(error)
        return code

    @lru_cache(maxsize=2048)
    def match(values):
        try:
            return resolve_source(db,dict(zip(fields,values)),supplier_lookup=lookup),None
        except MissingMapping as error:
            return None,str(error)

    def resolve(row):
        values=tuple(row.get(k) for k in fields)
        if any(v is not None and (not isinstance(v,str) or len(v)>1000) for v in values):
            return resolve_source(db,row)
        result,error=match(values)
        if error is not None:
            raise MissingMapping(error)
        return result

    return resolve


def resolve_source(db,row,*,supplier_lookup=None):
    item,maker,model_id,label=(text(row,k) for k in ("PART","MPN","MPN_MODEL_ID","MPN_MODEL"))
    need(item,"缺少物料编码 PART。")
    need(one(db,"select 1 from item where code=?",item),"该料号尚未同步，请先同步物料档案。")
    value=text(row,"SUPPLIER")
    supplier=identify_supplier(db,value) if supplier_lookup is None else supplier_lookup(value)
    need(maker,"缺少制造商编码 MPN，无法核对供货来源。")
    need(label or model_id,"厂家型号和型号 ID 均为空，无法区分供货来源。")
    part_id=text(row,"PART_ID")
    known_id=_record("items",db,{"item":item}).get("details",{}).get("erp_id")
    need(not(part_id and known_id and part_id!=known_id),"PART_ID 与该料号已记录的 ERP ID 不一致。")

    catalog=catalog_rows(db,"manufacturers",[("item",item),("manufacturer_code",maker)])
    if model_id:
        catalog=[c for c in catalog if model_id==c.get("model_id") or
                 (not c.get("model_id") and model_id==c.get("model_code"))]
    elif label:
        catalog=[c for c in catalog if label in (c.get("model_name"),c.get("model_code"))]
    need(len(catalog)<=1,"该旧厂家与型号在制造商档案中对应多条记录，请核对型号编码。")
    catalog=catalog[0] if catalog else {}
    maker_id=text(row,"MPN_ID")
    need(not (maker_id and catalog.get("manufacturer_id") and maker_id!=catalog["manufacturer_id"]),
         "MPN_ID 与该制造商档案的源 ID 不一致，请核对厂家身份。")
    brand=catalog.get("brand","")
    direct=[]
    by_label=[]
    conflicts=False
    for rel in rows(db,"select mpn,brand,active,exempt from relation where item=? and supplier=?",item,supplier):
        ident={"item":item,"supplier":supplier,"mpn":rel["mpn"],"brand":rel["brand"]}
        d=_record("sources",db,ident).get("details",{})
        source_id=d.get("model_id")
        source_maker=d.get("manufacturer_code")
        label_ok=label and label in (rel["mpn"],d.get("model_name"),d.get("model_code"))
        id_ok=model_id and (model_id==source_id or (not source_id and model_id==d.get("model_code")))
        if source_maker and source_maker!=maker:
            if label==rel["mpn"] and brand==rel["brand"]:
                conflicts=True   # The requested native key already belongs to another manufacturer.
            continue
        if maker_id and d.get("manufacturer_id") and maker_id!=d["manufacturer_id"]:
            if source_maker==maker or (brand==rel["brand"] and label==rel["mpn"]):
                conflicts=True
            continue
        if not (label_ok or id_ok or (model_id and brand==rel["brand"] and
                                     catalog.get("model_name") and catalog["model_name"]==rel["mpn"])):
            continue
        if model_id and source_id and source_id!=model_id:
            if (source_maker==maker and not rel["brand"].startswith(MANUFACTURER_LABEL)) or brand==rel["brand"]:
                conflicts=True
            continue
        if brand and rel["brand"]!=brand and not rel["brand"].startswith(MANUFACTURER_LABEL):
            if source_maker==maker and id_ok:
                conflicts=True
            continue
        if rel["brand"].startswith(MANUFACTURER_LABEL) and not _identity(db,ident):
            conflicts=True
            continue
        if source_maker==maker or (brand and brand==rel["brand"]):
            if part_id and d.get("item_id") and part_id!=d["item_id"]:
                conflicts=True
                continue
            direct.append(rel)
        elif not source_maker and not brand and label and label==rel["mpn"]:
            by_label.append(rel)

    need(not conflicts,"旧厂家或型号 ID 与已登记供货来源冲突，请核对厂家和型号对应关系。")
    if not direct and by_label:
        known_makers=set()
        for field in ("model_name","model_code"):
            known_makers.update(c.get("manufacturer_code") for c in catalog_rows(
                db,"manufacturers",[("item",item),(field,label)]) if c.get("manufacturer_code"))
        need(not(known_makers-{maker}),"同一物料及型号描述已出现不同厂家，无法仅凭名称匹配已有商业来源。")
        direct=by_label
    need(len(direct)<=1,"旧厂家及型号对应多条供货来源，请核对品牌和型号。")
    if direct:
        rel=direct[0]
        native={"item":item,"supplier":supplier,"mpn":rel["mpn"],"brand":rel["brand"]}
    else:
        # A registered old manufacturer identity can identify a source without declaring a commercial brand.
        # Keep model IDs distinct even if the old display names are identical.
        mpn=label or labeled(MODEL_LABEL,model_id)
        if not brand and model_id and label:
            mpn=labeled("",label+" · "+MODEL_LABEL+model_id)
        native={"item":item,"supplier":supplier,"mpn":mpn,"brand":brand or labeled(MANUFACTURER_LABEL,maker)}
        collision=one(db,"select 1 from relation where item=? and supplier=? and mpn=? and brand=?",
                      *[native[k] for k in ("item","supplier","mpn","brand")])
        need(not collision,"登记的来源键已被占用且无法确认厂家或型号身份，请核对映射。")
        rel=None
    return native,rel,catalog


def binary(row,key):
    value=row.get(key)
    if type(value) is int:
        value=str(value)
    require(isinstance(value,str) and value.strip() in ("0","1"),key+" 须为 0 或 1")
    return value.strip()=="1"


def project_source(db,row,user):
    try:
        native,rel,catalog=resolve_source(db,row)
        if user.get("bulk_replay") and rel is not None:
            raise MissingMapping("供货关系已存在，请核对变更顺序后单批重试。")
        active=binary(row,"SUPPLIER_STATUS")
        need(not active or catalog.get("active") is not False,"该厂家型号登记为停用，请先核对制造商主档。")
        details={"manufacturer_code":text(row,"MPN"),"supplier_status":str(int(active))}
        for field,target in (("PART_ID","item_id"),("MPN_ID","manufacturer_id"),("MPN_MODEL_ID","model_id"),
                             ("MPN_MODEL","model_name"),("REMARK1","remark1"),("REMARK2","remark2"),("REMARK3","remark3")):
            if field in row and (value:=text(row,field)):
                details[target]=value
        if catalog.get("model_code"):
            details["model_code"]=catalog["model_code"]
        # Keep the matched master's internal ID for reference only.
        supplier_id=_record("suppliers",db,{"code":native["supplier"]}).get("details",{}).get("erp_id")
        if supplier_id:
            details["supplier_id"]=supplier_id
        flags={binary(row,k) for k in ("Deault_STATUS","DEAULT_STATUS","DEFAULT_STATUS")
               if row.get(k) is not None and row.get(k)!=""}
        require(len(flags)<=1,"默认供应商标记互不一致。")
        if flags:
            details["is_default"]=next(iter(flags))
        key=tuple(native[k] for k in ("item","supplier","mpn","brand"))
        identity=_identity(db,native)
        previous=identity["record"] if identity else {}
        replayed=user.get("erp_replayed_sources")
        if replayed is not None and key not in replayed:
            source=reference_record(db,"sources",native)
            if rel or source or identity:
                # Native writes may have no legacy sequence, and a manual edit
                # can even leave the old ERP reference unchanged. Preserve both.
                saved=source["record"] if source else {}
                need(rel and source and saved.get("active")==bool(rel["active"])
                     and saved.get("exempt")==rel["exempt"]
                     and predates_retry(user,source["updated_at"])
                     and (not identity or (previous.get("archive_id",0)<user["erp_legacy_archive_id"]
                                            and predates_retry(user,identity["updated_at"]))),
                     "供货关系已有更新或变更顺序不明，已保留现状，请核对后由 ERP 推送最新状态。")
        result=source_record(db,{**native,"active":active,"exempt":rel["exempt"] if rel else "",
                                 "details":details},user)
        # An unchanged status from a newer receipt is still newer. Retain the
        # archive order privately, without exposing it in the native ERP payload.
        store_reference(db,LEGACY_IDENTITIES,key,
                        {**native,"manufacturer_code":details["manufacturer_code"],
                         "archive_id":user.get("erp_legacy_archive_id",0),
                         "model_id":details.get("model_id") or previous.get("model_id",""),
                         "model_name":details.get("model_name") or previous.get("model_name",""),
                         "brand_identity":"manufacturer_code" if native["brand"].startswith(MANUFACTURER_LABEL) else "commercial_brand",
                         "mpn_identity":"legacy_model_id" if native["mpn"].startswith(MODEL_LABEL) else "model"})
        if replayed is not None:
            replayed.add(key)
        return result
    except MissingMapping as exc:
        return {"status":"PENDING","reason":str(exc)}


def project_flow(db,row,user):
    try:
        native,rel,catalog=resolve_source(db,row)
        need(rel,"该物料、供应商和厂家型号的供货关系尚未同步，无法下发认证。")
        need(catalog.get("active") is not False,"该厂家型号登记为停用，请先核对制造商主档。")
        need(text(row,"ID"),"缺少稳定的本次认证作业 ID，无法识别重发的申请。")
        # Original ERP batches can group several different source lines under the same ID.
        # Keep the canonical source and its immutable legacy model identity, not a row number or a PO.
        key=[text(row,"ID"),native["item"],native["supplier"],text(row,"MPN"),
             text(row,"MPN_MODEL_ID") or text(row,"MPN_MODEL")]
        request_id="legacy-flow-"+hashlib.sha256(js(key).encode()).hexdigest()
        automatic=binary(row,"TYPE")
        result=certification_request(db,{**native,"request_id":request_id,
                    "trigger_mode":"automatic" if automatic else "manual"},user)
        if result["status"]=="REUSED":
            result={**result,"status":"SKIPPED"}
        return result
    except MissingMapping as exc:
        return {"status":"PENDING","reason":str(exc)}
