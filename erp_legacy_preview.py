"""Read-only staff preview of engineering/reference data received through old ERP routes."""

import json
import re
from collections import defaultdict

from core import js, require, rows


PAGE_SIZE = 50
POSITIVE = re.compile(r"[1-9][0-9]{0,6}")
SOURCE_ID = re.compile(r"[A-Za-z0-9:_-]{1,120}")
FIELDS = {
    "syncsupplier": {"CODE": "supplier", "NAME": "name", "STATUS": "source_status"},
    "syncpart": {"CODE": "item", "NAME": "description", "COMPANY": "organization",
                 "CATEGORY": "category_code", "REV": "revision", "STATUS": "source_status"},
    "syncpartmpnrel": {"PART_CODE": "item", "MPN_CODE": "manufacturer_code", "MPN_NAME": "manufacturer_name",
                       "MPN_MODEL_ID": "model_id", "MPN_MODEL_NAME": "model_name", "COMPANY": "organization",
                       "MPN_ENABLE": "source_status"},
    "syncpartsupplierrel": {"PART": "item", "SUPPLIER": "supplier", "MPN": "manufacturer",
                            "MPN_MODEL_ID": "model_id", "MPN_MODEL": "model_name",
                            "SUPPLIER_STATUS": "source_status", "Deault_STATUS": "default_status"},
    "syncflow": {"PART": "item", "SUPPLIER": "supplier", "MPN": "manufacturer", "MPN_MODEL_ID": "model_id",
                 "MPN_MODEL": "model_name", "TYPE": "flow_type", "OWNER": "owner", "CE": "ce"},
    "syncbom": {"PARENT_PART": "item", "PARENT_PART_ID": "item_id"},
    "syncpartcategory": {"CODE": "category_code", "NAME": "name", "STATUS": "source_status"},
}
CHILD_FIELDS = {"PART": "item", "PART_ID": "item_id", "NUM": "quantity", "UNIT": "unit",
                "IS_PRO": "is_pro", "IS_TOUCH": "is_touch"}


def _text(value):
    if type(value) is int:
        return str(value) if abs(value) < 10**120 else ""
    return value.strip()[:240] if isinstance(value, str) and value.isprintable() else ""


def _project(record, fields):
    return {label: _text(record.get(key)) for key, label in fields.items()}


def _page_number(query, key, default=None):
    value = query.get(key)
    if value is None:
        return default
    require(POSITIVE.fullmatch(value) is not None, "报文页码或行号无效")
    return int(value)


def _known(db, table, keys):
    if not keys:
        return {}
    marks = ",".join("?" for _ in keys)
    fields = "code,active" if table == "supplier_master" else "code,1 as active"
    return {r["code"]: bool(r["active"]) for r in rows(db, f"select {fields} from {table} where code in ({marks})", *keys)}


def _annotate(db, display, needs_item, needs_supplier):
    items = _known(db, "item", {r["item"] for r in display if r.get("item")}) if needs_item else {}
    suppliers = _known(db, "supplier_master", {r["supplier"] for r in display if r.get("supplier")}) if needs_supplier else {}
    for row in display:
        gaps = []
        if needs_item and row.get("item") not in items:
            gaps.append("料号尚未同步" if row.get("item") else "缺少料号")
        code = row.get("supplier")
        if needs_supplier and code not in suppliers:
            gaps.append("供应商尚未同步" if code else "缺少供应商编码")
        elif needs_supplier and not suppliers[code]:
            gaps.append("供应商已停用")
        if gaps:
            row["references"] = "、".join(gaps)
        elif needs_item or needs_supplier:
            row["references"] = "已找到主数据"


def _replacements(values):
    terms = []
    for v in values[:100] if isinstance(values, list) else []:
        token = v.strip()[:4000] if isinstance(v, str) and v.isprintable() else _text(v)
        for code in token.split(","):
            code = code.strip()[:240]
            if code and code not in terms:
                terms.append(code)
            if len(terms) >= 100:
                return terms
    return terms


def _identify_replacements(display, records):
    """Use only exact part IDs whose codes agree everywhere in the same message."""
    wanted = {term for row in display for term in row.get("replacement_list", [])}
    if not wanted:
        return
    matches = defaultdict(set)

    def record(source, id_field, code_field):
        if isinstance(source, dict):
            part = _text(source.get(id_field))
            code = _text(source.get(code_field))
            if part in wanted and SOURCE_ID.fullmatch(part) and code:
                matches[part].add(code)

    for parent in records:
        if not isinstance(parent, dict):
            continue
        record(parent, "PARENT_PART_ID", "PARENT_PART")
        members = parent.get("ITEMS")
        for child in members if isinstance(members, list) else ():
            record(child, "PART_ID", "PART")
    for row in display:
        ids = row.get("replacement_list", [])
        row["replacement_matches"] = [f"{part} → {next(iter(matches[part]))}" for part in ids if len(matches[part]) == 1]
        row["replacement_unresolved"] = [part + ("（报文中料号冲突）" if matches[part] else "（无对应料号）")
                                         for part in ids if len(matches[part]) != 1]


def preview(db, kind, raw, query):
    records = json.loads(raw)["REQUESTS"]
    page = _page_number(query, "page", 1)
    parent = _page_number(query, "parent")
    if parent is not None:
        require(kind == "syncbom" and parent <= len(records), "BOM 父项行号无效")
        header = records[parent-1]
        require(isinstance(header, dict) and isinstance(header.get("ITEMS"), list), "该行没有可用的 BOM 子件数据")
        target = header["ITEMS"]
    else:
        target = records
    start = (page-1)*PAGE_SIZE
    require(page == 1 or start < len(target), "报文没有此页")
    display = []
    first = {}
    if kind == "syncflow" and parent is None:
        for number, record in enumerate(records[:start+PAGE_SIZE], 1):
            if isinstance(record, dict):
                first.setdefault(js(record), number)
    fields = CHILD_FIELDS if parent is not None else FIELDS.get(kind, {})
    for number, record in enumerate(target[start:start+PAGE_SIZE], start+1):
        projected = {"row": number}
        if not isinstance(record, dict):
            projected["references"] = "此行不是 JSON 对象"
        else:
            projected.update(_project(record, fields))
            if parent is not None:
                projected["replacement_list"] = _replacements(record.get("REPLACE"))
            elif kind == "syncbom":
                members = record.get("ITEMS")
                projected["child_count"] = len(members) if isinstance(members, list) else 0
            elif kind == "syncflow":
                position = first[js(record)]
                if number != position:
                    projected["duplicate_of"] = position
        display.append(projected)
    if parent is not None:
        _identify_replacements(display, records)
    needs_item = kind in {"syncpartmpnrel", "syncpartsupplierrel", "syncflow", "syncbom"}
    needs_supplier = kind in {"syncpartsupplierrel", "syncflow"}
    _annotate(db, [r for r in display if not r.get("references")], needs_item, needs_supplier)
    return {"rows": display, "total": len(target), "page": page, "page_size": PAGE_SIZE,
            "has_more": start+PAGE_SIZE < len(target), "parent": parent,
            "parent_item": _text(header.get("PARENT_PART")) if parent is not None else None}
