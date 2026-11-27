"""ERP reference records and exact lookups for the workbench's versioned interface."""
import json
from datetime import datetime

from core import Problem, one, require
from erp_record_details import reference_key as storage_key
from erp_record_details import store_reference


REFERENCE_KEYS = {
    "suppliers": (("code",), ()),
    "items": (("item",), ()),
    "sources": (("item", "supplier", "mpn", "brand"), ()),
    "bom": (("project", "bom"), ()),
    "orders": (("order_no", "line"), ()),
    "manufacturers": (("item", "manufacturer_code"), ("model_code",)),
    "processes": (("item", "supplier"), ("manufacturer_code", "model_code", "organization")),
}
REFERENCE_SCOPE_FIELDS = {
    "suppliers": ("code",), "items": ("item",), "sources": ("item", "supplier"),
    "bom": ("project", "bom"), "orders": ("order_no",), "manufacturers": ("item",),
    "processes": ("item", "supplier"),
}
REMARK_FIELDS = {"remark", "remark1", "remark2", "remark3"}
COMMON_FIELDS = {"external_id", "part_id", "organization", "updated_at"}
MANUFACTURER_FIELDS = COMMON_FIELDS | {"manufacturer_id", "model_id", "model_name", "brand"}


def clean_text(value, field, *, required=False):
    require(isinstance(value, str), f"{field} 须为字符串")
    value = value.strip()
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise Problem(f"{field} 含无效字符") from exc
    require(len(value) <= 1000 and "\x00" not in value and (not required or value), f"请填写有效的 {field}")
    return value


def reference_identity(kind, data):
    require(kind in REFERENCE_KEYS, "未支持此类 ERP 参考资料")
    required, optional = REFERENCE_KEYS[kind]
    return {
        **{field: clean_text(data.get(field, ""), field, required=True) for field in required},
        **{field: clean_text(data.get(field, ""), field) for field in optional},
    }


def reference_key(kind, data):
    parts = list(reference_identity(kind, data).values())
    return storage_key(parts[0] if len(parts) == 1 else parts)


def extra_fields(record, fields):
    values = {field: clean_text(record[field], field) for field in fields if field in record}
    if values.get("updated_at"):
        try:
            values["updated_at"] = datetime.fromisoformat(values["updated_at"]).isoformat()
        except ValueError as exc:
            raise Problem("updated_at 须为有效的 ISO 8601 日期时间") from exc
    if "remarks" in record:
        source = record["remarks"]
        require(isinstance(source, dict) and source.keys() <= REMARK_FIELDS,
                "备注须为对象，字段为 remark、remark1、remark2、remark3")
        values["remarks"] = {field: clean_text(value, field) for field, value in source.items()}
    if "source_version" in record:
        version = record["source_version"]
        require(type(version) is int and 0 <= version < 2**63, "源版本须为非负整数")
        values["source_version"] = version
    return values


def stored_reference(db, kind, key):
    entry = one(db, "select payload,updated_at from erp_reference where kind=? and record_key=?", kind, key)
    if entry:
        return {"kind": kind, "record": json.loads(entry["payload"]), "updated_at": entry["updated_at"]}


def save_catalog_record(db, kind, identity, changes):
    key = tuple(identity.values())
    current = stored_reference(db, kind, storage_key(key))
    previous = current["record"] if current else {}
    payload = {**previous, **identity, **changes}
    previous_version = previous.get("source_version")
    source_version = changes.get("source_version")
    if previous_version is not None:
        if source_version is None or source_version < previous_version:
            return {"status": "SKIPPED", "reason": "源版本未更新", **identity}
        if source_version == previous_version:
            require(previous == payload, "同一源版本对应不同内容")
    if previous == payload:
        return {"status": "SKIPPED", "reason": "参考资料内容一致", **identity}
    store_reference(db, kind, key, payload)
    return {"status": "APPLIED", **identity}


def manufacturer_record(db, record, user):
    kind = "manufacturers"
    identity = reference_identity(kind, record)
    require(record.keys() <= identity.keys() | MANUFACTURER_FIELDS |
            {"manufacturer_name", "active", "remarks", "source_version"}, "制造商资料含未支持的字段")
    require(type(record.get("active")) is bool, "请提供制造商启停状态 active")
    changes = extra_fields(record, MANUFACTURER_FIELDS)
    changes.update(manufacturer_name=clean_text(record.get("manufacturer_name", ""), "manufacturer_name", required=True),
                   active=record["active"])
    return save_catalog_record(db, kind, identity, changes)


def process_record(db, record, user):
    kind = "processes"
    identity = reference_identity(kind, record)
    flags = {"active", "is_default"}
    require(record.keys() <= identity.keys() | COMMON_FIELDS | flags | {"remarks", "source_version"},
            "供货工艺关系含未支持的字段")
    changes = extra_fields(record, COMMON_FIELDS - {"organization"})
    for flag in flags & record.keys():
        require(type(record[flag]) is bool, f"{flag} 须为布尔值")
        changes[flag] = record[flag]
    return save_catalog_record(db, kind, identity, changes)


def manufacturer_match(db, process):
    if not process["manufacturer_code"] or not process["model_code"]:
        return {"state": "NEEDS_MODEL"}
    key = reference_key("manufacturers", process)
    manufacturer = stored_reference(db, "manufacturers", key)
    if not manufacturer:
        return {"state": "CATALOG_MISSING"}
    return {"state": "MATCHED" if manufacturer["record"]["active"] else "CATALOG_DISABLED",
            "record": manufacturer["record"]}


def reference_record(db, kind, query):
    result = stored_reference(db, kind, reference_key(kind, query))
    if result and kind == "processes":
        result["manufacturer_match"] = manufacturer_match(db, result["record"])
    return result
