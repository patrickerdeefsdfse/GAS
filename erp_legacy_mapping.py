"""Conservative projections from archived GPCM envelopes into native ERP records.

Receiving a row and applying a native change are separate outcomes. The caller
keeps the complete legacy row, including fields we do not understand yet.
"""

from core import one, require
from erp import item_record, supplier_record
from erp_legacy import predates_retry
from erp_reference import clean_text, manufacturer_record, reference_record
from erp_legacy_source import project_flow, project_source


REMARKS = {field: field.lower() for field in ("REMARK", "REMARK1", "REMARK2", "REMARK3")}
ITEM_DETAILS = {
    "ID": "erp_id", "COMPANY": "organization", "ENGNAME": "english_name",
    "CATEGORY": "category_code", "CATEGORY_NAME": "category_name",
    "STATUS": "status_code", "REV": "revision", **REMARKS,
}
PENDING = {
    "syncpartcategory": "已保留分类主数据；待确定新系统分类映射。",
    "syncuser": "已保留旧人员资料，不创建或修改环保系统账户。",
    "process": "已保留旧认证查询条件，不把查询参数写成供货关系。",
}


def _text(row, key, required=False):
    # Old payloads carry string identifiers; preserve zeros and never cast
    # item or supplier codes to integers.
    value = row.get(key, "")
    if value is None and not required:
        value = ""
    return clean_text(value, key, required=required)


def _fields(row, mapping):
    return {target: _text(row, source) for source, target in mapping.items() if source in row}


def _enabled(row, key):
    value = row.get(key)
    if type(value) is int:
        value = str(value)
    require(isinstance(value, str) and value.strip() in ("0", "1"), f"{key} 须为 0 或 1")
    return value.strip() == "1"


def _supplier(db, row, user):
    details = _fields(row, {"ID": "erp_id", **REMARKS})
    active = _enabled(row, "STATUS")
    details["status_code"] = str(int(active))
    code = _text(row, "CODE", True)
    if user.get("bulk_replay") and one(db, "select 1 from supplier_master where code=?", code):
        return {"status":"PENDING","reason":"供应商档案已存在，请核对变更顺序后单批重试。"}
    if "erp_replay_received_at" in user:
        current=one(db,"select synced_at from supplier_master where code=?",code)
        if current and not predates_retry(user,current["synced_at"],seconds=True):
            return {"status":"PENDING","reason":"供应商档案已有更新或变更顺序不明，未覆盖现有资料。"}
    existing = one(db, "select address from supplier_master where code=?", code) if "ADDRESS" not in row else None
    return supplier_record(db, {
        "code": code, "name": _text(row, "NAME", True),
        "address": existing["address"] if existing else _text(row, "ADDRESS"),
        "active": active, "details": details,
    }, user)


def _item(db, row, user):
    key = _text(row, "CODE", True)
    details = _fields(row, ITEM_DETAILS)
    existing = reference_record(db, "items", {"item": key})
    basic = not existing and one(db, """select 1 from bom_item_basic b join item i on i.code=b.code
                           where b.code=? and i.description=b.description""", key)
    if user.get("bulk_replay") and (existing or not basic and one(db, "select 1 from item where code=?", key)):
        return {"status":"PENDING","reason":"物料档案已存在，请核对变更顺序后单批重试。"}
    if "erp_replay_received_at" in user:
        current=one(db,"select description from item where code=?",key)
        if not basic and (current or existing) and not (current and existing and predates_retry(user,existing["updated_at"])
                                          and current["description"]==existing["record"].get("description")):
            return {"status":"PENDING","reason":"物料档案已有更新或变更顺序不明，未覆盖现有资料。"}
    previous_organization = existing["record"].get("details", {}).get("organization") if existing else None
    if previous_organization and details.get("organization") and previous_organization != details["organization"]:
        return {"status": "PENDING", "reason": "同料号已记录不同所属组织，已保留原文等待映射。"}
    if previous_organization and not details.get("organization"):
        details.pop("organization", None)
    # ITEM.STATUS has its own domain, including "2"; native items have no
    # corresponding lifecycle flag. Store it as source metadata.
    return item_record(db, {"item": key, "description": _text(row, "NAME", True), "details": details}, user)


def _manufacturer(db, row, user):
    item = _text(row, "PART_CODE", True)
    maker = _text(row, "MPN_CODE", True)
    model_id = _text(row, "MPN_MODEL_ID")
    # Model labels are not necessarily unique. Keep the explicit source code
    # or stable source ID as the reference key, and store the label verbatim.
    model_key = _text(row, "MPN_MODEL_CODE") or model_id
    model_name = _text(row, "MPN_MODEL_NAME")
    if not model_key and model_name:
        return {"status": "PENDING", "reason": "仅提供型号名称，缺少可区分同名型号的型号编码或 ID。"}
    identity = {"item": item, "manufacturer_code": maker, "model_code": model_key}
    fields = _fields(row, {
        "ID": "external_id", "PART_ID": "part_id", "MPN_ID": "manufacturer_id",
        "MPN_MODEL_ID": "model_id", "MPN_MODEL_NAME": "model_name",
        "COMPANY": "organization", "UPDATE_TIME": "updated_at",
    })
    existing = reference_record(db, "manufacturers", identity)
    if user.get("bulk_replay") and existing:
        return {"status":"PENDING","reason":"制造商型号已存在，请核对变更顺序后单批重试。"}
    if "erp_replay_received_at" in user and existing and not predates_retry(user,existing["updated_at"]):
        return {"status":"PENDING","reason":"制造商型号已有更新或变更顺序不明，未覆盖现有资料。"}
    previous = existing["record"] if existing else {}
    if any(previous.get(key) and fields.get(key) and
           previous[key] != fields[key] for key in ("organization", "model_id", "manufacturer_id")):
        return {"status": "PENDING", "reason": "同参考键有不同的组织、厂家或型号 ID，已保留原文等待映射。"}
    for key in ("organization", "model_id", "manufacturer_id"):
        if previous.get(key) and not fields.get(key):
            fields.pop(key, None)
    return manufacturer_record(db, {
        **identity, **fields, "manufacturer_name": _text(row, "MPN_NAME", True),
        "active": _enabled(row, "MPN_ENABLE"), "remarks": {**previous.get("remarks", {}), **_fields(row, REMARKS)},
    }, user)


def _bom(db,row,user,sequence=None):
    from erp_legacy_bom import project_bom
    return project_bom(db,row,user,sequence=sequence)


MAPPERS = {"syncsupplier": _supplier, "syncpart": _item, "syncpartmpnrel": _manufacturer,
           "syncpartsupplierrel": project_source, "syncflow": project_flow, "syncbom": _bom}


def project_row(db, kind, row, user, *, sequence=None):
    require(isinstance(row, dict), "请求行须为 JSON 对象")
    if kind=="syncbom":
        return _bom(db,row,user,sequence=sequence)
    # Technical ERP IDs, status and revision can be sent as JSON integers.
    # Business codes stay strings, including significant leading zeros.
    numeric = {key: str(value) for key, value in row.items()
               if key in ("ID","PART_ID","MPN_ID","MPN_MODEL_ID","REV","STATUS")
               and type(value) is int and value >= 0}
    if numeric:
        row = {**row, **numeric}
    handler = MAPPERS.get(kind)
    if handler:
        return handler(db, row, user)
    return {"status": "PENDING", "reason": PENDING.get(kind, "已保留原文，待确认字段含义。")}
