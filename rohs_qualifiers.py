"""Qualitative RoHS results tied to the actual report, analyte and sample."""
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal
from unicodedata import normalize

from reports import ROHS_KEYS, rohs_not_detected, test_key


def usable_result(row):
    return not row.get("issue") and (type(row.get("value")) in (int, float)
                                    or rohs_not_detected(row.get("key"),row.get("value")))


def _units(text):
    return "".join(normalize("NFKC",str(text or "")).casefold().split()).replace("μ","u").replace("^","")


def effective_rows(records):
    """Ignore an unused method beside a measured result, never a second result.

    Older CTI receipts marked both cells as conflicting and cleared the derived
    value. Resolve only the unambiguous pair on the same page, without altering
    the archived receipt. A second actual reading stays in the comparison.
    """
    if not any(r.get("raw")=="--" for r in records):
        return records
    grouped=defaultdict(list)
    for row in records:
        grouped[row.get("sample") or "",test_key(row.get("key") or "")].append(row)
    result=[]
    for (_,key),group in grouped.items():
        dashes=[r for r in group if r.get("raw")=="--"]
        if not dashes:
            result.extend(group)
            continue
        if (key=="Cr6+" and len(group)==2 and len(dashes)==1
                and len({r.get("page") for r in group})==1
                and all(r.get("value") is None and r.get("issue") in (
                    "不同页的补读结果不一致，请核对原页","同一样品同一检测项读数不一致，请对照原页",
                    "同一样品同一项目有不同读数，请核对原页") for r in group)):
            actual=next(r for r in group if r.get("raw")!="--")
            if (rohs_not_detected(key,actual.get("raw")) and _units(actual.get("unit")) in ("mg/kg","ppm")
                    and _units(actual.get("source_unit")) in ("","mg/kg","ppm")
                    and "ug/cm2" in _units(dashes[0].get("mdl_raw"))):
                result.append({**actual,"value":"ND","issue":""})
                continue
        measured=any(usable_result(r) for r in group)
        for row in group:
            if row.get("raw")=="--":
                if row.get("value") is None and row.get("issue")=="请核对原文限定符、单位或读数":
                    row={**row,"value":"NA","issue":""}
                if measured and not row.get("issue") and row.get("value")=="NA":
                    continue
            result.append(row)
    return result


def organic_gap(values, category):
    from a18_policy import ORGANIC_TESTS, allows_four_metal_panel
    missing=[key for key in ORGANIC_TESTS if values.get(key)=="NA"]
    if missing and not allows_four_metal_panel(category):
        return "A18 要求核实 "+"、".join(missing)+" 的检测结果，填报 NA 不能代替实测结果，请人工复核"
    return None


def paired_dash(row, entered, category):
    from a18_policy import ORGANIC_TESTS, allows_four_metal_panel
    key=test_key(row.get("key") or "")
    return (key in ROHS_KEYS and key!="Cr6+"
            and (key not in ORGANIC_TESTS or allows_four_metal_panel(category))
            and not row.get("issue") and row.get("raw")=="--" and row.get("value")=="NA" and entered=="NA")


def metal_area_negative(row, category, entered):
    """Match a surface test as a qualitative result. No conversion to ppm."""
    from a17_policy import _key
    if (test_key(row.get("key") or "")!="Cr6+" or row.get("issue")
            or _key(category) not in ("金属","不锈钢","表面金属镀层")
            or not all(rohs_not_detected("Cr6+",v) for v in (row.get("raw"),row.get("value"),entered))
            or _units(row.get("unit"))!="ug/cm2" or _units(row.get("source_unit")) not in ("","ug/cm2")
            or any(_units(v).endswith(("ppm","mg/kg")) for v in (row.get("raw"),row.get("value"),entered))):
        return False
    bound=_units(row.get("mdl_raw"))
    if bound in ("","-","—","/"):
        return True
    mdl=re.fullmatch(r"(\d+(?:\.\d+)?|\.\d+)(?:ug/cm2)?(?:\((?:mdl|loq|lod)\))?",bound)
    if not mdl or Decimal(mdl[1])<=0:
        return False
    limit=re.fullmatch(r"(\d+(?:\.\d+)?|\.\d+)ug/cm2",_units(row.get("limit_raw")))
    return not limit or Decimal(mdl[1])<=Decimal(limit[1])


def metal_mass_screen(spec, rows, category, values):
    """Resolve a generic plating/ink scope alert only for a matching metal mass assay.

    Packaging and other end-use limits are still evaluated in material_rules.
    Do not clear other alerts, exemptions or a different measurement.
    """
    from a17_policy import _key
    from a18_policy import SHA256, applies_to, screening_rules
    hits=spec.get("hits") or []
    if (spec.get("status")!="attention" or len(hits)!=1 or spec.get("source_sha")!=SHA256
            or spec.get("standard")!="A18" or _key(category) not in ("金属","不锈钢")):
        return spec
    hit=hits[0]
    tests=[r for r in rows if test_key(r.get("key") or "")=="Cr6+"]
    if hit.get("key")!="Cr6+" or hit.get("type")!="pending_scope" or len(tests)!=1:
        return spec
    row=tests[0]
    amount=row.get("value")
    raw=re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:ppm|mg\s*/\s*kg)?",str(row.get("raw")).strip(),re.I)
    if (not raw or type(amount) not in (int,float) or amount<=0 or Decimal(raw[1])!=Decimal(str(amount))
            or row.get("issue") or row.get("page")!=hit.get("page") or hit.get("value")!=amount
            or values.get("Cr6+")!=amount or _units(row.get("unit")) not in ("mg/kg","ppm")
            or _units(row.get("source_unit")) not in ("","mg/kg","ppm") or _units(hit.get("unit")) not in ("ppm","mg/kg")):
        return spec
    rules=[r for r in screening_rules() if r["substances"]==["Cr6+"] and applies_to("A18",r,category,"普通")]
    if len(rules)==1 and rules[0]["op"]=="<=" and amount<=rules[0]["ppm"]:
        return {**spec,"hits":[],"status":"checked"}
    return spec


def verified_qualifiers(db, report, values, category):
    """Only credit an original result in a complete, matching saved reading."""
    if not report.get("id") or not report.get("sha") or not (
            "NA" in values.values() or rohs_not_detected("Cr6+",values.get("Cr6+"))):
        return set()
    from core import one
    saved=one(db,"""select r.summary_json,s.sample from supplier_report_reading r
                 left join evidence_sample s on s.evidence_id=r.evidence_id where r.evidence_id=?""",report["id"])
    if not saved:
        return set()
    summary=json.loads(saved["summary_json"] or "{}")
    sample=saved["sample"] or ""
    n=summary.get("page_count")
    if (summary.get("kind")!="TEST" or not summary.get("version") or summary.get("source_sha")!=report["sha"]
            or summary.get("whole_report") is not True or type(n) is not int or not 1<=n<=1000
            or summary.get("completed_pages")!=list(range(1,n+1)) or summary.get("unread_pages")!=[]
            or (summary.get("sample") or "")!=sample
            or len(summary.get("available_samples") or [])>1 and sample not in summary["available_samples"]):
        return set()
    rows=effective_rows(summary.get("readings") or [])
    keys=[test_key(r.get("key") or "") for r in rows]
    counts=Counter(keys)
    return {k for k,r in zip(keys,rows) if counts[k]==1 and (r.get("sample") or "")==sample
            and type(r.get("page")) is int and 1<=r["page"]<=n
            and (paired_dash(r,values.get(k),category) or metal_area_negative(r,category,values.get(k)))}
