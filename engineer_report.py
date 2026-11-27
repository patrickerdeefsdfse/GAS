"""Engineer review of a submitted report, tied to its original and selected sample."""
import hashlib
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from core import js, one
from report_authenticity import verification_result
from reports import ROHS_KEYS, test_key


TITLES = {"TEST":"RoHS", "HALOGEN":"卤素", "REACH":"REACH"}
FIELDS = {"number":"报告编号","issued":"签发日期","issuer":"检测机构","conclusion":"报告自身结论"}


def _value(value):
    text=unicodedata.normalize("NFKC",str(value)).strip().casefold()
    try:
        return Decimal(text)
    except InvalidOperation:
        return {"n.d.":"nd","n.d":"nd","n/a":"na"}.get(text,text)


def _unit(value):
    normalized=unicodedata.normalize("NFKC",str(value or "")).lower().replace(" ","").replace("μ","u").replace("µ","u")
    return "ppm" if normalized in ("ppm","mg/kg") else normalized


def _display(value):
    if value is None or value=="":
        return "未填写"
    return str(value)


def _discrepancies(report, metadata, selected, reading, values):
    """Only compare readings within the same sample. Preserve qualifiers and original units."""
    findings=[]
    for field,label in FIELDS.items():
        origin=reading.get("fields",{}).get(field) or {}
        value=origin.get("value")
        entered={**report,**metadata}.get(field)
        if value in (None,""):
            continue
        differs=str(value).strip()!=str(entered).strip() if field=="number" else _value(value)!=_value(entered)
        if differs:
            findings.append(dict(field=label,reported=str(value),entered=_display(entered),page=origin.get("page")))
    sample=reading.get("sample") or ""
    if selected and sample and selected!=sample:
        findings.append(dict(field="样品",reported=sample,entered=selected,page=None))
        return findings
    for row in reading.get("readings",[]):
        key=test_key(row.get("key") or "")
        if not key or (row.get("sample") and (selected or sample) and row["sample"]!=(selected or sample)):
            continue
        value=row.get("value")
        raw=row.get("raw") or value
        if value is None and not row.get("issue"):
            continue
        entered=values.get(key)
        form_value,form_unit=entered,"ppm"
        if isinstance(entered,str):
            parts=re.fullmatch(r"(.+?)\s+(µg/cm²|μg/cm²|ug/cm2|μg/cm2)",entered)
            if parts:
                form_value,form_unit=parts.groups()
        unit=row.get("unit") or ""
        unit_diff=bool(unit and _unit(unit)!=_unit(form_unit))
        if row.get("issue") or _value(value)!=_value(form_value) or unit_diff:
            findings.append(dict(field=key,reported=f"{_display(raw)} {row.get('source_unit') or unit}".strip(),
                                 entered=f"{entered} {form_unit}" if entered is not None and form_value==entered else _display(entered),
                                 page=row.get("page"),sample=row.get("sample") or sample,reason=row.get("issue") or ""))
    return findings


def review_report(db,report,today):
    from supplemental_results import CATALOG
    from supplier_interpretation import read_saved
    kind=report["kind"]
    metadata=one(db,"select issuer,conclusion from report_metadata where evidence_id=?",report["id"]) or {}
    selected=one(db,"select sample from evidence_sample where evidence_id=?",report["id"]) or {}
    reading=read_saved(db,report["id"]) or {}
    values={test_key(k):v for k,v in json.loads(report.get("values_json") or "{}").items()}
    required=ROHS_KEYS if kind=="TEST" else [row["key"] for row in CATALOG[kind]]
    missing=[key for key in required if values.get(key) in (None,"")]
    findings=_discrepancies(report,metadata,selected.get("sample"),reading,values)
    verified=verification_result(db,report)
    blockers=[]
    if verified["blocking"]:
        blockers.append(verified["label"])
    if not report.get("issued") or not report.get("expires"):
        blockers.append("签发日或有效期缺失")
    elif report["issued"]>today or report["expires"]<today:
        blockers.append("尚未生效" if report["issued"]>today else "报告已过期")
    spec=reading.get("spec_check") or {}
    reasons=list(dict.fromkeys(filter(None,[reading.get("remark_text"),reading.get("supplier_note")])))
    has_reading=bool(reading.get("version"))
    actionable=bool(findings or spec.get("hits") or has_reading and (missing or
                    (reading.get("preliminary") or {}).get("status") in ("pending","conditional","fail")))
    return dict(id=report["id"],kind=kind,number=report.get("number"),sample=selected.get("sample") or reading.get("sample"),
                conclusion=metadata.get("conclusion"),interpretation_note=reading.get("remark_text") or "",
                supplier_note=reading.get("supplier_note") or "",remarks=reasons,third_party=verified,differences=findings,
                missing_items=missing,coverage_total=len(required),preliminary=reading.get("preliminary"),
                standard_alerts=spec.get("hits") or [],has_reading=has_reading,blockers=blockers,needs_note=actionable,
                suggestion="补交有效报告" if blockers and verified["status"]!="AWAITING_COMPARISON" else
                           "完成机构原件比对" if blockers else "人工核对" if actionable or missing or not has_reading else "核对后可接收")


def verify_fingerprint(db,links):
    """Bind the approval and future reuse to declarations and third-party records reviewed by employees."""
    from supplier_interpretation import read_saved
    stamp=[]
    reports={r["id"]:r for link in links for k,r in link["reports"].items() if k in TITLES}
    for eid,r in sorted(reports.items()):
        metadata=one(db,"select issuer,conclusion from report_metadata where evidence_id=?",eid)
        sample=one(db,"select sample from evidence_sample where evidence_id=?",eid)
        stamp.append([eid,metadata,sample,read_saved(db,eid),verification_result(db,r)])
    return hashlib.sha256(js(stamp).encode()).hexdigest()


def model_review_guide(report):
    """The model can sequence follow-up checks, but cannot change evidence or approve a report."""
    from ai_review import _bounded_file, _paths, _request_json
    options={
        "sample":"核对报告样品编号与本次物料及所选结果列。",
        "signatures":"对照原件核对机构全称、签署、印章、页数以及补充件版本。",
    }
    if report["blockers"]:
        options["blocker"]="先处理暂不能接受的依据："+"；".join(report["blockers"])+"。"
    if report["differences"]:
        options["difference"]="对照原件页码核实填报差异："+"、".join(x["field"] for x in report["differences"][:10])+"。"
    if report["missing_items"]:
        options["coverage"]="逐项检查未填项目的检测覆盖和适用性；请向供应商索取尚缺的依据。"
    if report["standard_alerts"]:
        options["standard"]="依规范 4.1 核实成分对应的管控范围、限值、计量单位及适用豁免；记录实际适用条款。"
    if report["third_party"]["status"]=="NOT_CHECKED":
        options["issuer"]="可按报告核验入口向出具机构核查。未能取得机构件时，登记原因后继续其他核对。"
    facts={"报告类型":TITLES[report["kind"]],"核验状态":report["third_party"]["status"],
           "申报差异数":len(report["differences"]),"未填项目数":len(report["missing_items"]),
           "规范提示数":len(report["standard_alerts"]),"可选操作":list(options)}
    prompt=("你协助麦格米特环保工程师复核供应商报告。依据审核模板 V1.3，按有效性、覆盖、数据、"
            "规范4.1、填报一致性、官方验真六关确定下面此报告的优先核查顺序。"
            "已证实差异优先处理；未取得机构件不构成退回理由。模型不批准、不退回、不解释为造假。"
            "只能从可选操作中按重要程度选 1 到 4 个不同的键，返回 JSON 对象 {\"checks\":[\"键\"]}。\n"
            +js(facts))
    def validated(data):
        chosen=data["checks"]
        if (not isinstance(chosen,list) or not 1<=len(chosen)<=4
                or any(not isinstance(key,str) or key not in options for key in chosen) or len(set(chosen))!=len(chosen)):
            raise ValueError("invalid review checks")
        keys=list(dict.fromkeys((["blocker"] if "blocker" in options else [])+chosen))
        return {"checks":[options[key] for key in keys[:4]],"executed_by_model":False}
    return _request_json(_bounded_file(_paths()[0],256),prompt,"report",validated,max_tokens=220,timeout=16)
