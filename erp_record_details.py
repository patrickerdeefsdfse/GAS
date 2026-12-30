"""Normalize ERP reference fields alongside the workbench's existing data."""

import hashlib
import json
import re
from collections import Counter

from core import Problem, js, one, require, string
from history import utc_now


COMMON_DETAILS = {
    "erp_id", "organization", "updated_at", "remark", "remark1", "remark2", "remark3",
}
SOURCE_DETAILS = {
    "item_id", "supplier_id", "manufacturer_id", "manufacturer_code", "manufacturer_name",
    "model_id", "model_code", "model_name",
}
DETAIL_TEXT_FIELDS = {
    "suppliers": COMMON_DETAILS | {"status_code"},
    "items": COMMON_DETAILS | {"english_name", "category_code", "category_name", "status_code", "revision"},
    "sources": COMMON_DETAILS | SOURCE_DETAILS | {"supplier_status"},
    "orders": COMMON_DETAILS | SOURCE_DETAILS | {"flow_id", "owner", "ce", "flow_type"},
    "bom": COMMON_DETAILS | {"parent_item", "parent_item_id"},
}
DETAIL_FLAGS = {"sources": {"is_default"}}
BOM_COMPONENT_TEXT = {"unit", "line_id", "item_id", "updated_at", "remark1", "remark2", "remark3",
                      "manufacturer_model"}
BOM_COMPONENT_FLAGS = {"is_pro", "is_touch"}
MAX_BOM_ITEMS = 3000
QUANTITY = re.compile(r"[0-9]+(?:\.[0-9]+)?")


def _optional_fields(source, text_fields, flag_fields):
    fields = {}
    for key, value in source.items():
        if key in text_fields:
            require(isinstance(value, str) and len(value) <= 1000, f"{key} 须为不超过 1000 字的字符串")
            fields[key] = value.strip()
        elif key in flag_fields:
            require(type(value) is bool, f"{key} 须为布尔值")
            fields[key] = value
    return fields


def normalize_record_details(kind, record):
    """Validate typed fields while allowing an older client to omit details."""
    if "details" not in record:
        return None
    details = record["details"]
    text_fields = DETAIL_TEXT_FIELDS[kind]
    flag_fields = DETAIL_FLAGS.get(kind, set())
    require(isinstance(details, dict), "details 须为对象")
    unsupported = details.keys() - (text_fields | flag_fields)
    require(not unsupported, "details 包含不支持的字段：" + ", ".join(sorted(unsupported)))
    return _optional_fields(details, text_fields, flag_fields) or None


def reference_key(key):
    parts = [key] if isinstance(key, str) else list(key)
    require(parts and all(isinstance(part, str) and "\x00" not in part for part in parts), "ERP 参考资料的编号无效")
    try:
        serialized = key if isinstance(key, str) else js(parts)
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    except UnicodeEncodeError as exc:
        raise Problem("ERP 参考资料的编号含无效字符") from exc


def store_reference(db, kind, key, payload):
    db.execute("""insert into erp_reference(kind,record_key,payload,updated_at) values(?,?,?,?)
                  on conflict(kind,record_key) do update
                  set payload=excluded.payload,updated_at=excluded.updated_at
                  where erp_reference.payload<>excluded.payload""",
               (kind, reference_key(key), js(payload), utc_now()))


def store_record_details(db, kind, key, details, *, base=None):
    if not details and not base:
        return
    previous = one(db, "select payload from erp_reference where kind=? and record_key=?", kind, reference_key(key))
    payload = json.loads(previous["payload"]) if previous else {}
    merged = {**payload, **(base or {})}
    if details:
        merged["details"] = {**payload.get("details", {}), **details}
    if merged != payload:
        store_reference(db, kind, key, merged)


def _quantity(value):
    if type(value) is int:
        value = str(value)
    require(isinstance(value, str) and len(value) <= 1000 and QUANTITY.fullmatch(value.strip()),
            "BOM 子件数量须为非负整数或十进制字符串")
    whole, _, fraction = value.strip().partition(".")
    whole = whole.lstrip("0") or "0"
    fraction = fraction.rstrip("0")
    # Oracle can pad recurring fractions with several leading decimal zeros.
    # The stored quantity is text. Preserve every significant digit for exact
    # snapshot matching and Decimal comparisons of repeated BOM lines.
    require(len(whole) <= 38, "BOM 子件数量整数部分最多 38 位")
    require(len(fraction) <= 64, "BOM 子件数量小数部分最多 64 位")
    return f"{whole}.{fraction}" if fraction else whole


def _bom_component(component):
    require(isinstance(component, dict), "BOM 子件须为对象")
    allowed = BOM_COMPONENT_TEXT | BOM_COMPONENT_FLAGS | {"item", "quantity", "replacement_list"}
    require(not component.keys() - allowed, "BOM 子件包含不支持的字段")
    item = string(component, "item")
    quantity = _quantity(component.get("quantity"))
    fields = {"item": item, "quantity": quantity, **_optional_fields(component, BOM_COMPONENT_TEXT, BOM_COMPONENT_FLAGS)}
    if "replacement_list" in component:
        replacements = component["replacement_list"]
        require(isinstance(replacements, list) and len(replacements) <= MAX_BOM_ITEMS,
                "BOM 子件替代料须为料号列表")
        fields["replacement_list"] = [string({"item": replacement}, "item") for replacement in replacements]
        require(len(set(fields["replacement_list"])) == len(replacements), "BOM 子件替代料不可重复")
    return fields


def normalize_bom_components(record):
    """Accept basic BOM membership or the richer list of engineering lines."""
    components = None
    if "components" in record:
        supplied_components = record["components"]
        require(isinstance(supplied_components, list) and 0 < len(supplied_components) <= MAX_BOM_ITEMS,
                "BOM 须有 1 至 3000 条子件明细")
        components = [_bom_component(component) for component in supplied_components]
        lines = [component["line_id"] for component in components if component.get("line_id")]
        require(len(lines) == len(set(lines)), "BOM 子件行号不可重复")
        counts = Counter(component["item"] for component in components)
        require(all(counts[component["item"]] == 1 or component.get("line_id") for component in components),
                "BOM 内重复料号须提供不同的子件行号")

    if components is not None and "items" not in record:
        return sorted(counts), components
    supplied_items = record.get("items")
    require(isinstance(supplied_items, list) and 0 < len(supplied_items) <= MAX_BOM_ITEMS,
            "BOM 须有 1 至 3000 个有效料号")
    items = sorted(string({"item": item}, "item") for item in supplied_items)
    require(len(set(items)) == len(items), "BOM 料号不可重复")
    if components is not None:
        require(set(items) == set(counts), "BOM 料号清单须与子件明细一致")
    return items, components


def store_bom_details(db, project, bom, version, source_version, items, components, record):
    payload = {"project": project, "bom": bom, "version": version, "source_version": source_version, "items": items}
    if components is not None:
        payload["components"] = components
    details = normalize_record_details("bom", record)
    if details:
        payload["details"] = details
    store_reference(db, "bom", (project, bom), payload)
