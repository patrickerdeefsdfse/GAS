"""Resolve the old manufacturer and supplier identifiers before changing native supply sources."""
import hashlib
import json
import sqlite3
from functools import lru_cache

from core import Problem,one,production_source_sql,require,rows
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
FLOW_IDENTITIES="legacy-flow-identities"
UNKNOWN_SUPPLIER_CODE="供应商编码尚未同步，请按 SUPPLIER 对应的 CODE 同步供应商档案。"

# Confirmed packaging spellings, scoped to a distributor and a manufacturer.
# "(反)" can be significant on other parts. Never strip it or match by prefix.
CONFIRMED_FLOW_MODELS = {
    ("R300403G9","531511","浙江联和","XHB-5A(2.4长针)红编带(反)"): "XHB-5A(2.4长针)红编",
    ("R300403GB","531511","浙江联和","XHB-4A(2.4)黄编带(空)(反)"): "XHB-4A(2.4)黄编带(空)",
    ("R300403GC","531511","浙江联和","XHB-4A(2.4)红编带(空)(反)"): "XHB-4A(2.4)红编带(空)",
}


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
    def match(values,flow):
        try:
            return resolve_source(db,dict(zip(fields,values)),supplier_lookup=lookup,flow=flow),None
        except MissingMapping as error:
            return None,str(error)

    def resolve(row,*,flow=False):
        values=tuple(row.get(k) for k in fields)
        if any(v is not None and (not isinstance(v,str) or len(v)>1000) for v in values):
            return resolve_source(db,row,flow=flow)
        result,error=match(values,flow)
        if error is not None:
            raise MissingMapping(error)
        return result

    # Reuse the pending status snapshot only within this read-only assessment.
    resolve.pending_stops=lru_cache(maxsize=1)(lambda: _pending_stops(db))
    return resolve


def _flow_model_id(db,models,item,supplier,maker,part_id,maker_id,label,incoming):
    """SyncFlow IDs can be local to the application table. Never use one as a supplier key.

    Only translate to an existing ASL identity when the model master and exactly
    one registered source independently agree on the full business identity.
    Keep the strict path for matching IDs, including legacy ID-only sources.
    """
    # An MES source may represent two identical rows of the ERP manufacturer
    # catalogue. Only map an alias back to an already bound, unique source.
    # A true collision with a different model always follows the strict path.
    if part_id and maker_id and len(models)>1:
        from vendor_identity import equivalent, model_label
        copies=[m for m in models if model_label(m.get("model_name"))==model_label(label)]
        unnamed=not model_label(label) and len(copies)==len(models)
        if (len(copies)>1 and equivalent(copies,allow_unnamed=unnamed) and copies[0].get("part_id")==part_id
                and copies[0].get("manufacturer_id")==maker_id
                and not any(m.get("model_id")==incoming and (m not in copies or not m.get("active")) for m in models)):
            ids={m["model_id"] for m in copies if m.get("active") is True}
            known=[]
            for rel in rows(db,"select mpn,brand from relation where item=? and supplier=?",item,supplier):
                src=dict(item=item,supplier=supplier,**rel)
                details=_record("sources",db,src).get("details",{})
                if (details.get("manufacturer_code")==maker and model_label(details.get("model_name"))==model_label(label)):
                    known.append((src,details))
            if len(known)==1:
                src,details=known[0]
                mid=details.get("model_id")
                saved=(_identity(db,src) or {}).get("record",{})
                owner=one(db,"select active from mes_vendor_link where record_key=? and supplier=?",
                          reference_key((item,supplier,src["mpn"],src["brand"])),supplier)
                if (owner and owner["active"] and mid in ids
                        and details.get("item_id")==part_id and details.get("manufacturer_id")==maker_id
                        and saved.get("model_id")==mid and saved.get("manufacturer_code")==maker):
                    return mid
    if not incoming:
        return incoming
    by_id=[m for m in models if incoming==(m.get("model_id") or m.get("model_code"))]
    if by_id:
        need(not label or all(not m.get("model_name") or label==m["model_name"] for m in by_id),
             "认证申请的型号 ID 对应其他型号，请核对厂家型号。")
        return incoming
    # For items with no named model anywhere, require a single ASL row for
    # this item and maker (even counting disabled records) and a single
    # matching distributor source explicitly stored under that ASL ID.
    if not label and len(models)!=1:
        return incoming
    named=[m for m in models if label==(m.get("model_name") or "")]
    if not named or not part_id or not maker_id:
        return incoming
    need(len(named)==1,"同一物料和制造商存在多个同名型号，无法确认认证来源。")
    model=named[0]
    canonical=model.get("model_id")
    if not canonical or model.get("part_id")!=part_id or model.get("manufacturer_id")!=maker_id:
        return incoming
    candidates=[]
    for rel in rows(db,"select mpn,brand from relation where item=? and supplier=?",item,supplier):
        native=dict(item=item,supplier=supplier,**rel)
        details=_record("sources",db,native).get("details",{})
        if details.get("manufacturer_code")!=maker:
            continue
        # An ID that actually names another model in this source cannot be ignored.
        if details.get("model_id")==incoming:
            need(details.get("model_name")==label,"认证申请的型号 ID 与供货关系中的型号名称冲突。")
            return incoming
        if not label or details.get("model_name")==label:
            candidates.append((details,native))
    if not candidates:
        return incoming
    need(len(candidates)==1,"该物料、分销商、制造商和型号对应多条供货关系，需人工核对。")
    details,native=candidates[0]
    if not label:
        need(not details.get("model_name") and native["mpn"]==labeled(MODEL_LABEL,canonical),
             "认证申请缺少型号名称，无法唯一核对供货关系。")
    need(details.get("item_id")==part_id and details.get("manufacturer_id")==maker_id
         and details.get("model_id")==canonical,
         "供货关系与制造商型号主档的物料、厂家或型号 ID 不一致。")
    saved=(_identity(db,native) or {}).get("record",{})
    need(saved.get("model_id")==canonical and saved.get("manufacturer_code")==maker,
         "缺少可交叉核对的 ERP 供货来源标识。")
    return canonical


def _confirmed_flow_label(db,models,item,supplier,maker,part_id,maker_id,label,incoming):
    alternate=CONFIRMED_FLOW_MODELS.get((item,supplier,maker,label))
    if not alternate or any(label in (m.get("model_name"),m.get("model_code")) for m in models):
        return label
    # Never redirect an exact source or resolve competing identities through
    # an alias, even when one of the competing rows has since been disabled.
    if not (part_id and maker_id and incoming and len(models)==1):
        return label
    model=models[0]
    canonical=model.get("model_id")
    if not (canonical and model.get("active") is True and model.get("model_name")==alternate
            and model.get("part_id")==part_id and model.get("manufacturer_id")==maker_id):
        return label
    sources=[]
    for rel in rows(db,"select mpn,brand from relation where item=? and supplier=?",item,supplier):
        native=dict(item=item,supplier=supplier,**rel)
        details=_record("sources",db,native).get("details",{})
        if label in (rel["mpn"],details.get("model_name"),details.get("model_code")):
            return label
        if details.get("manufacturer_code")==maker:
            sources.append((native,details))
    if len(sources)!=1:
        return label
    native,d=sources[0]
    saved=(_identity(db,native) or {}).get("record",{})
    if (d.get("model_name")==alternate and d.get("model_id")==canonical and d.get("item_id")==part_id
            and d.get("manufacturer_id")==maker_id and saved.get("manufacturer_code")==maker
            and saved.get("model_id")==canonical and saved.get("model_name")==alternate):
        return alternate
    return label


def resolve_source(db,row,*,supplier_lookup=None,flow=False):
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
    maker_id=text(row,"MPN_ID")
    incoming=model_id
    if flow:
        label=_confirmed_flow_label(db,catalog,item,supplier,maker,part_id,maker_id,label,incoming)
        model_id=_flow_model_id(db,catalog,item,supplier,maker,part_id,maker_id,label,incoming)
    if model_id:
        catalog=[c for c in catalog if model_id==c.get("model_id") or
                 (not c.get("model_id") and model_id==c.get("model_code"))]
    elif label:
        catalog=[c for c in catalog if label in (c.get("model_name"),c.get("model_code"))]
    need(len(catalog)<=1,"该厂家与型号在制造商档案中对应多条记录，请核对型号编码。")
    catalog=catalog[0] if catalog else {}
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
        if flow and id_ok and label and d.get("model_name"):
            need(label==d["model_name"],"认证申请的型号名称与供货关系不一致，请核对厂家型号。")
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

    need(not conflicts,"厂家或型号 ID 与已登记供货来源冲突，请核对厂家和型号对应关系。")
    if not direct and by_label:
        known_makers=set()
        for field in ("model_name","model_code"):
            known_makers.update(c.get("manufacturer_code") for c in catalog_rows(
                db,"manufacturers",[("item",item),(field,label)]) if c.get("manufacturer_code"))
        need(not(known_makers-{maker}),"同一物料及型号描述已出现不同厂家，无法仅凭名称匹配已有商业来源。")
        direct=by_label
    need(len(direct)<=1,"厂家及型号对应多条供货来源，请核对品牌和型号。")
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
    if incoming!=model_id:
        need(rel and catalog.get("model_id")==model_id,"认证申请与实际供货来源未能唯一匹配。")
    return native,rel,catalog


def _pending_stops(db):
    """A stop can arrive before its masters, leaving no inactive relation yet."""
    from auto_retry_erp import _checked
    pending=("json_extract(m.result,'$.pending')" if isinstance(db,sqlite3.Connection)
             else "(m.result::jsonb->>'pending')::int")
    stops={}
    for m in db.execute(f"""select m.* from erp_legacy_message m
             where m.kind='syncpartsupplierrel' and {pending}>0
               and not exists(select 1 from erp_legacy_message n
                   where n.kind=m.kind and n.message_id=m.message_id and n.id>m.id)"""):
        records,result=_checked(m)
        for r,outcome in zip(records,result["rows"]):
            if outcome["status"]!="PENDING" or not isinstance(r,dict) or str(r.get("SUPPLIER_STATUS")).strip()=="1":
                continue
            item,supplier,maker,model,label=(str(r[k]).strip() if r.get(k) is not None else ""
                for k in ("PART","SUPPLIER","MPN","MPN_MODEL_ID","MPN_MODEL"))
            stops.setdefault((item,supplier,maker),set()).add((model,label))
    return stops


def flow_supply(db,row,resolve=None,*,batch=None):
    """Read-only. A missing relation in a successful result is a verified new distributor."""
    from erp_catalog import business_supplier_filter

    def lookup(record):
        return resolve(record,flow=True) if resolve else resolve_source(db,record,flow=True)

    native,rel,catalog=lookup(row)
    if rel is not None:
        return native,rel,catalog

    # SyncFlow.SUPPLIER is the distributor CODE. Its MPN_MODEL_ID may belong
    # to a different table. Build the native key only from the matching ASL.
    item,supplier=native["item"],native["supplier"]
    maker,part_id,maker_id,label,incoming=(text(row,k) for k in
        ("MPN","PART_ID","MPN_ID","MPN_MODEL","MPN_MODEL_ID"))
    need(part_id and maker_id and incoming,
         "供货关系尚未同步，认证申请缺少物料、制造商或型号 ID。")
    models=catalog_rows(db,"manufacturers",[("item",item),("manufacturer_code",maker)])
    matching=[m for m in models if (m.get("model_name") or "")==label]
    need(len(matching)==1 and (label or len(models)==1),
         "供货关系尚未同步，申请的制造商及型号与该料号的型号档案未能唯一对应。")
    model=matching[0]
    canonical=model.get("model_id")
    need(canonical and part_id==model.get("part_id") and maker_id==model.get("manufacturer_id"),
         "认证申请与型号档案的物料或制造商 ID 不一致，或缺少型号档案 ID。")
    need(model.get("active") is True,"制造商型号停用或未确认启用，不能新增供货关系。")
    if resolve is not None and hasattr(resolve,"pending_stops"):
        stops=resolve.pending_stops()
    elif batch is not None and batch.get("erp_legacy_archive_id"):
        if "_flow_stops" not in batch:
            batch["_flow_stops"]=_pending_stops(db)
        stops=batch["_flow_stops"]
    else:
        stops=_pending_stops(db)
    for stopped_id,stopped_label in stops.get((item,supplier,maker),()):
        if stopped_id==canonical or not stopped_label or not label or stopped_label==label:
            raise MissingMapping("该分销商和制造商型号有待核对的停用通知，暂不建立供货关系。")
    if incoming!=canonical:
        need(not catalog,"认证申请的型号 ID 已对应其他型号，不能新增供货关系。")
        native,rel,catalog=lookup({**row,"MPN_MODEL_ID":canonical})
    need(rel is None and catalog.get("model_id")==canonical,
         "该型号已有其他供货来源标识，请核对原始供货关系。")
    need(not any(v.upper().startswith("QA-") for v in (item,supplier,maker,label))
         and one(db,f"""select 1 from (select ? as item, ? as supplier) r
             join supplier_master s on s.code=r.supplier
             where {business_supplier_filter('s',db)} and {production_source_sql('r')}""",item,supplier),
         "供应商已停用或该来源不在正式业务范围内。")
    need(not _identity(db,native) and not reference_record(db,"sources",native),
         "供货来源有旧记录但当前关系不存在，请先核对停用或删除记录。")
    return native,None,catalog


def order_source(db,fields,details):
    """Match legacy supply identities without exposing GPM display keys to ERP."""
    item,supplier,maker,label=(fields[k] for k in ("item","supplier","brand","mpn"))
    models=catalog_rows(db,"manufacturers",[("item",item),("manufacturer_code",maker)])
    # A purchase order model is a business label, not a SyncFlow-local ID.
    # Require the model and supply to agree even when the order omits IDs.
    candidates=[m for m in models if m.get("model_name")==label]
    if not candidates:
        alternate=CONFIRMED_FLOW_MODELS.get((item,supplier,maker,label))
        if alternate and len(models)==1 and models[0].get("model_name")==alternate:
            candidates=models
    require(len(candidates)==1,"请先同步该料号、供应商、厂家型号和品牌的供货关系，确保厂家型号唯一")
    model=candidates[0]
    canonical=model.get("model_id")
    part_id,maker_id=model.get("part_id"),model.get("manufacturer_id")
    require(canonical and maker_id and part_id and model.get("active") is True,
            "订单的厂家型号已停用或缺少可核对的 ERP 标识")
    for field,expected in (("manufacturer_code",maker),("model_name",label),("model_id",canonical),
                           ("item_id",part_id),("manufacturer_id",maker_id)):
        require(not details.get(field) or details[field]==expected,"订单的 "+field+" 与厂家型号主档不一致")
    try:
        native,rel,_=resolve_source(db,{"PART":item,"SUPPLIER":supplier,"MPN":maker,"MPN_MODEL":label,
            "PART_ID":part_id,"MPN_ID":maker_id,"MPN_MODEL_ID":canonical},flow=True)
    except MissingMapping as error:
        raise Problem(str(error)) from error
    d=_record("sources",db,native).get("details",{})
    identity=(_identity(db,native) or {}).get("record",{})
    require(rel and d.get("item_id")==part_id and d.get("manufacturer_id")==maker_id
            and d.get("manufacturer_code")==maker and d.get("model_name")==model["model_name"]
            and d.get("model_id")==canonical and identity.get("model_id")==canonical
            and identity.get("manufacturer_code")==maker,
            "请先同步该料号、供应商、厂家型号和品牌的供货关系，核对原始 ERP 型号")
    return {"mpn":native["mpn"],"brand":native["brand"]}


def binary(row,key):
    value=row.get(key)
    if type(value) is int:
        value=str(value)
    require(isinstance(value,str) and value.strip() in ("0","1"),key+" 须为 0 或 1")
    return value.strip()=="1"


def _write_source(db,user,native,rel,active,details,previous,*,flow_id=None):
    supplier_id=_record("suppliers",db,{"code":native["supplier"]}).get("details",{}).get("erp_id")
    if supplier_id:
        details["supplier_id"]=supplier_id
    result=source_record(db,{**native,"active":active,"exempt":rel["exempt"] if rel else "",
                             "details":details},user)
    # Archive ordering and the original SyncFlow key stay private. Later explicit
    # status updates use the same native identity and retain their precedence.
    key=tuple(native[k] for k in ("item","supplier","mpn","brand"))
    store_reference(db,LEGACY_IDENTITIES,key,
                    {**native,"manufacturer_code":details["manufacturer_code"],
                     "archive_id":user.get("erp_legacy_archive_id",0),
                     **({"origin":"syncflow","flow_model_id":flow_id} if flow_id else {}),
                     "model_id":details.get("model_id") or previous.get("model_id",""),
                     "model_name":details.get("model_name") or previous.get("model_name",""),
                     "brand_identity":"manufacturer_code" if native["brand"].startswith(MANUFACTURER_LABEL) else "commercial_brand",
                     "mpn_identity":"legacy_model_id" if native["mpn"].startswith(MODEL_LABEL) else "model"})
    return result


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
        result=_write_source(db,user,native,rel,active,details,previous)
        if replayed is not None:
            replayed.add(key)
        return result
    except MissingMapping as exc:
        return {"status":"PENDING","reason":str(exc)}


def _flow_message(db,user):
    """Use the archived ERP header, never a row number or the replay's batch ID."""
    archive=user["erp_legacy_archive_id"]
    cached=user.get("_flow_message")
    if cached is None or cached["id"]!=archive:
        cached=one(db,"""select m.id,m.message_id,m.digest,h.id as first_id,h.received_at
                       from erp_legacy_message m join erp_legacy_message h
                         on h.kind=m.kind and h.message_id=m.message_id
                       where m.id=? and m.kind='syncflow' order by h.id limit 1""",archive)
        need(cached,"无法确认本次认证申请的原始消息。")
        user["_flow_message"]=cached
    # A generated hash changes even for a mere note correction. It cannot
    # establish a new independent job on older installations without headers.
    return cached if cached["message_id"]!="GAS-"+cached["digest"] else None


def _processed_before_upgrade(db,message,key,native):
    """Only needed for a pre-upgrade unscoped request. Index one message's
    successful revisions once, including mixed batches with rows still pending.
    """
    if "processed" not in message:
        processed={}
        for envelope in db.execute("""select raw_payload,result from erp_legacy_message
                where kind='syncflow' and message_id=? and id<=?""",(message["message_id"],message["id"])):
            outcomes=json.loads(envelope["result"]).get("rows",[])
            if not outcomes:
                continue
            records=json.loads(envelope["raw_payload"].lstrip("\ufeff"))["REQUESTS"]
            for record,outcome in zip(records,outcomes):
                if outcome["status"] not in ("APPLIED","SKIPPED","REUSED"):
                    continue
                base=tuple(str(record.get(k,"")).strip() for k in ("ID","PART","SUPPLIER","MPN"))
                model=record.get("MPN_MODEL_ID")
                identity=str(model if model is not None else "").strip() or str(record.get("MPN_MODEL","")).strip()
                processed.setdefault(base,{})[identity]=record
        message["processed"]=processed
    accepted=message["processed"].get(tuple(key[:-1]),{})
    if key[-1] in accepted:
        return True
    # A legacy local ID may have been replaced with the ASL ID on retransmit.
    # Even an empty label is OK only if the original row resolves unambiguously.
    for record in accepted.values():
        normalized={k:str(v) if type(v) is int else v for k,v in record.items()}
        try:
            original,rel,_=resolve_source(db,normalized,flow=True)
        except MissingMapping:
            continue
        if rel and original==native:
            return True
    return False


def register_flow_supply(db,user,native,catalog,incoming):
    """Persist a new flow_supply match under the archive's write lock."""
    _flow_message(db,user)
    details={"manufacturer_code":catalog["manufacturer_code"],"manufacturer_id":catalog["manufacturer_id"],
             "item_id":catalog["part_id"],"model_id":catalog["model_id"]}
    for field in ("model_code","model_name"):
        if catalog.get(field):
            details[field]=catalog[field]
    _write_source(db,user,native,None,True,details,{},flow_id=incoming)


def project_flow(db,row,user):
    try:
        native,rel,catalog=flow_supply(db,row,batch=user)
        need(rel or user.get("erp_legacy_archive_id"),"供货关系尚未同步，仅接受已归档的 ERP 认证申请建立关系。")
        need(catalog.get("active") is not False,"该厂家型号登记为停用，请先核对制造商主档。")
        need(text(row,"ID"),"缺少稳定的本次认证作业 ID，无法识别重发的申请。")
        automatic=binary(row,"TYPE")
        incoming=text(row,"MPN_MODEL_ID")
        model_id=(catalog.get("model_id") or incoming) if incoming else text(row,"MPN_MODEL")
        key=[text(row,"ID"),native["item"],native["supplier"],text(row,"MPN"),model_id]
        request_id="legacy-flow-"+reference_key(key)
        # Some ERP sites repeat the item ID in the job field. Only in that
        # case distinguish messages. Genuine job IDs keep their previous key.
        message=None
        if key[0]==text(row,"PART_ID") and user.get("erp_legacy_archive_id"):
            message=_flow_message(db,user)
        original_id=request_id
        retry=user.get("erp_replay_received_at")
        if message:
            request_id="legacy-flow-"+reference_key([message["message_id"],*key[:-1],catalog.get("model_id") or model_id])
            if message["first_id"]!=message["id"]:
                retry=message["received_at"]
        repeated=one(db,"select 1 from erp_v2_cert_request where request_id=?",request_id)
        if message and not repeated:
            previous=one(db,"select received_at from erp_v2_cert_request where request_id=?",original_id)
            if previous and _processed_before_upgrade(db,message,key,native):
                request_id=original_id
                repeated=True
        if message and not repeated:
            source=tuple(native[k] for k in ("item","supplier","mpn","brand"))
            latest=stored_reference(db,FLOW_IDENTITIES,reference_key(source))
            # A late retry must not reopen the task after a newer request has
            # already been accepted, even if that newer task has since closed.
            if ((latest and latest["record"]["archive_id"]>message["first_id"]) or
                (previous and retry and not predates_retry({"erp_replay_received_at":retry},previous["received_at"]))):
                return {"status":"SKIPPED","reason":"已有后续认证申请，未重复下发旧申请。",
                        "request_id":request_id,"task_id":None,**native}
        if automatic and not repeated and retry:
            from erp_flow_retry import later_task
            newer=later_task(db,native,retry)
            if newer is not None:
                return newer
        if rel is None:
            need(not repeated,"原申请已有处理记录，不能重新建立已移除的供货关系。")
            register_flow_supply(db,user,native,catalog,incoming)
        result=certification_request(db,{**native,"request_id":request_id,
                    "trigger_mode":"automatic" if automatic else "manual"},user)
        if rel is None:
            require(result["status"] in ("APPLIED","REUSED","SKIPPED"),result.get("reason") or "供货关系与认证申请不一致")
            result={**result,"reason":"已按 SyncFlow 建立分销商与制造商的供货关系。"+result["reason"]}
        if message and not repeated and result["status"] in ("APPLIED","REUSED","SKIPPED"):
            store_reference(db,FLOW_IDENTITIES,source,{"archive_id":message["first_id"],"request_id":request_id})
        if repeated and result["status"]=="APPLIED":
            result={**result,"status":"SKIPPED","reason":"同一认证申请已处理，沿用原任务。"}
        elif result["status"]=="REUSED":
            result={**result,"status":"SKIPPED"}
        requested=text(row,"MPN_MODEL")
        matched=catalog.get("model_name")
        if matched and CONFIRMED_FLOW_MODELS.get((native["item"],native["supplier"],text(row,"MPN"),requested))==matched:
            result={**result,"reason":result["reason"]+f"；已按确认的型号别名匹配：{requested} → {matched}（{model_id}）。"}
        elif rel is not None and incoming and incoming!=model_id:
            result={**result,"reason":result["reason"]+"；已按料号、分销商、制造商和型号唯一核对供货关系。"}
        return result
    except MissingMapping as exc:
        return {"status":"PENDING","reason":str(exc)}
