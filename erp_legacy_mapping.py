"""Conservative projections from archived GPCM envelopes into native ERP records.

Receiving a row and applying a native change are separate outcomes. The caller
keeps the complete legacy row, including fields we do not understand yet.
"""

from core import one, require
from erp import item_record, supplier_record
from erp_reference import clean_text, manufacturer_record, reference_record


REMARKS = {field: field.lower() for field in ("REMARK", "REMARK1", "REMARK2", "REMARK3")}
ITEM_DETAILS = {
    "ID": "erp_id", "COMPANY": "organization", "ENGNAME": "english_name",
    "CATEGORY": "category_code", "CATEGORY_NAME": "category_name",
    "STATUS": "status_code", "REV": "revision", **REMARKS,
}
PENDING = {
    "syncpartsupplierrel": "已保留供货关系原文；没有明确的品牌和型号映射，不生成交易来源。",
    "syncbom": "已保留 BOM 父子件、数量和替代料；待确定关联项目和生效版本。",
    "syncflow": "已保留旧认证触发信息；缺少可核实的采购订单行，不自动创建采购认证任务。",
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
    previous_organization = existing["record"].get("details", {}).get("organization") if existing else None
    if previous_organization and details.get("organization") and previous_organization != details["organization"]:
        return {"status": "PENDING", "reason": "同料号已记录不同所属组织，已保留原文等待映射。"}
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
    previous = existing["record"] if existing else {}
    if any(previous.get(key) and fields.get(key) and
           previous[key] != fields[key] for key in ("organization", "model_id", "manufacturer_id")):
        return {"status": "PENDING", "reason": "同参考键有不同的组织、厂家或型号 ID，已保留原文等待映射。"}
    return manufacturer_record(db, {
        **identity, **fields, "manufacturer_name": _text(row, "MPN_NAME", True),
        "active": _enabled(row, "MPN_ENABLE"), "remarks": {**previous.get("remarks", {}), **_fields(row, REMARKS)},
    }, user)


MAPPERS = {"syncsupplier": _supplier, "syncpart": _item, "syncpartmpnrel": _manufacturer}


def project_row(db, kind, row, user):
    require(isinstance(row, dict), "请求行须为 JSON 对象")
    handler = MAPPERS.get(kind)
    if handler:
        return handler(db, row, user)
    return {"status": "PENDING", "reason": PENDING.get(kind, "已保留原文，待确认字段含义。")}
