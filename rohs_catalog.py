"""Import exemption references without changing previously maintained clauses."""
import json
import re
import unicodedata
from datetime import date
from functools import lru_cache

from core import ROOT, audit, require, rows
from reports import ROHS_KEYS


CATALOG_PATH = ROOT / "rohs_catalog_2026-11-19.json"
HYPHENS = str.maketrans({char: "-" for char in "‐‑‒–—−"})


def normalize_substance(value):
    return "Cr6+" if value.strip().casefold() == "crvi" else value.strip()


def normalize_code(value):
    return "".join(unicodedata.normalize("NFKC", value).translate(HYPHENS).split())


def identity(substance, code):
    return normalize_substance(substance), normalize_code(code).casefold()


def deadline_fields(expiry_text):
    """Read printed expiry dates only. A renewal application date is not a new deadline."""
    months=("january","february","march","april","may","june","july","august","september","october","november","december")
    dates=set()
    for day,month,year in re.findall(r"\bexpires\s+(?:for all categories\s+)?on\s+(\d{1,2})\s+([a-z]+)\s+(\d{4})\b",
                                     expiry_text,re.I):
        if month.casefold() in months:
            dates.add(date(int(year),months.index(month.casefold())+1,int(day)).isoformat())
    ordered=sorted(dates)
    # Device categories are absent from material declarations. No later branch
    # can be presumed to apply just because the material family is known.
    return {"source_dates":ordered,"source_expires":ordered[0] if ordered else "","source_expiry_text":expiry_text}


@lru_cache(maxsize=1)
def _reference_index():
    catalog=json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return {identity(record["substance"],record["code"]):
            {"summary_zh":record["summary_zh"],**deadline_fields(record["expiry_text"])}
            for record in catalog["records"]}


def catalog_reference(substance,code):
    try:
        return _reference_index().get(identity(substance,code),{})
    except FileNotFoundError:
        return {}


def public_summaries():
    try:
        return {key:reference["summary_zh"] for key,reference in _reference_index().items()}
    except FileNotFoundError:
        return {}


def read_catalog():
    from material_policy import ROHS_DESCRIPTION_LIMIT

    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    source = catalog["source"]
    prepared = {}
    for record in catalog["records"]:
        row = record["row"]
        substance = normalize_substance(record["substance"])
        code = normalize_code(record["code"])
        summary = record["summary_zh"].strip()
        expiry = record["expiry_text"].strip()
        scope = record["scope_en"].strip()
        key = identity(substance, code)
        require(substance in ROHS_KEYS and 0 < len(code) <= 120 and key not in prepared and summary and scope,
                f"豁免清单第 {row} 行内容无效或重复")
        description = "\n".join((summary, "供申报，适用性须审核确认。", f"到期／期限：{expiry or '原表未填写，待核实'}",
                                  f"适用范围（英文）：{scope}",
                                  f"来源：{source['filename']}，{source['sheet']}，第 {row} 行"))
        require(len(description) <= ROHS_DESCRIPTION_LIMIT, f"豁免清单第 {row} 行说明过长")
        prepared[key] = (code, substance, description)
    return source, prepared


def import_rohs_catalog(db):
    """Make reference clauses selectable under the caller's write transaction."""
    source, prepared = read_catalog()
    existing = {identity(row["substance"], row["code"])
                for row in rows(db, "select substance,code from rohs_exemption_clause")}
    inserted = 0
    for key, fields in prepared.items():
        if key not in existing:
            inserted += db.execute("""insert into rohs_exemption_clause(code,substance,description,active)
                                      values(?,?,?,1) on conflict(code,substance) do nothing""", fields).rowcount
    summary = {"source": source, "total": len(prepared), "inserted_selectable": inserted,
               "existing_preserved": len(prepared) - inserted}
    audit(db, "服务器资料管理", "导入 RoHS 豁免申报参考清单", summary)
    return summary
