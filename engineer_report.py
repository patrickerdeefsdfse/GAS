"""Engineer review of a submitted report, tied to its original and selected sample."""
import hashlib
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation

from core import js, one
from report_authenticity import verification_result
from reports import ROHS_KEYS, rohs_not_detected, test_key
from supplier_interpretation import report_conclusion_status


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


def _sgs_abbreviation(a,b):
    """A group abbreviation can match a known issuer, never two different branches."""
    a,b=(" ".join(unicodedata.normalize("NFKC",str(v)).upper().split()) for v in (a,b))
    if b=="SGS":
        a,b=b,a
    return a=="SGS" and bool(re.fullmatch(
        r"SGS(?:-CSTC STANDARDS TECHNICAL SERVICES(?: \([A-Z ]{2,30}\))? CO\.,? LTD\.?(?: [A-Z ]{2,30} BRANCH)?"
        r"| TAIWAN LTD\.?(?: (?:台灣|臺灣|台湾)檢驗科技股份有限公司)?)",b))


def _saved_reading(kind,key,row):
    value,issue=row.get("value"),row.get("issue") or ""
    raw=row.get("raw")
    if (value is None and kind=="TEST" and rohs_not_detected(key,raw)
            and issue=="请核对原文限定符、单位或读数"
            and _unit(row.get("unit")) in ("","-","—","/","ppm")
            and _unit(row.get("source_unit")) in ("","-","—","/","ppm")
            and "g/cm" not in _unit(raw)):
        # Older readings retained the printed qualifier before the parser supported it.
        return raw,""
    return value,issue


def _discrepancies(report, metadata, selected, reading, values, category=None):
    """Only compare readings within the same sample. Preserve qualifiers and original units."""
    from rohs_qualifiers import metal_area_negative, paired_dash
    findings=[]
    for field,label in FIELDS.items():
        if field=="conclusion" and report.get("kind")=="TEST":
            # RoHS is declared item by item. There is no supplier input for an overall result.
            continue
        origin=reading.get("fields",{}).get(field) or {}
        value=origin.get("value")
        entered={**report,**metadata}.get(field)
        if value in (None,""):
            continue
        differs=str(value).strip()!=str(entered).strip() if field=="number" else _value(value)!=_value(entered)
        if field=="issuer" and _sgs_abbreviation(entered,value):
            continue
        if field=="conclusion" and (status := report_conclusion_status(value)):
            differs=status!=report_conclusion_status(entered)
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
        value,issue=_saved_reading(report.get("kind"),key,row)
        raw=row.get("raw") or value
        if value is None and not issue:
            continue
        entered=values.get(key)
        if report.get("kind")=="TEST":
            if paired_dash(row,entered) or metal_area_negative(row,category,entered):
                continue
            if key=="Cr6+" and str(entered).split(" ")[0]=="NA":
                issue="六价铬须有重量法或面积法的有效检测结果，请核对原件。"
        form_value,form_unit=entered,"ppm"
        if isinstance(entered,str):
            parts=re.fullmatch(r"(.+?)\s+(µg/cm²|μg/cm²|ug/cm2|μg/cm2)",entered)
            if parts:
                form_value,form_unit=parts.groups()
        unit=row.get("unit") or ""
        both_nd=(report.get("kind")=="TEST" and rohs_not_detected(key,value) and rohs_not_detected(key,form_value))
        unit_diff=bool(unit and _unit(unit)!=_unit(form_unit) and (not both_nd or entered!=form_value))
        if key=="Cr6+" and any("g/cm" in _unit(v) for v in (unit,row.get("source_unit"),raw,value,entered)):
            area_entered="g/cm" in _unit(entered)
            area_reported=any("g/cm" in _unit(v) for v in (unit,row.get("source_unit"),raw,value))
            unit_diff=area_entered!=area_reported or _unit(unit)=="ppm" or _unit(row.get("source_unit"))=="ppm"
        if issue or (not both_nd and _value(value)!=_value(form_value)) or unit_diff:
            finding=dict(field=key,reported=f"{_display(raw)} {row.get('source_unit') or unit}".strip(),
                         entered=f"{entered} {form_unit}" if entered is not None and form_value==entered else _display(entered),
                         page=row.get("page"),sample=row.get("sample") or sample,reason=issue)
            if value is None and issue:
                finding["unconfirmed"]=True
            findings.append(finding)
    return findings


def declared_readings(report):
    try:
        values=json.loads(report.get("values_json") or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(values,dict):
        return None
    return {test_key(key):value for key,value in values.items()}


def _report_category(db,evidence_id):
    # latest() returns the evidence id, not a material id. Do not use today's
    # classification to relax limits for a report from a different revision.
    from a18_policy import VERSION, applies_to, company_standard
    row=one(db,"""select m.class from evidence e join material m
                  on m.id=e.material and m.revision=e.revision where e.id=?""",evidence_id)
    category=(row or {}).get("class")
    # Generic packaging/battery rules apply to every category. Only an explicit
    # material match permits a narrower screen; unknowns retain all limits.
    if category and any(rule["materials"] and applies_to(VERSION,rule,category,"普通")
                        for rule in company_standard()["rules"]):
        return category
    return None


def review_report(db,report,today):
    from supplemental_results import CATALOG
    from supplier_interpretation import _remark, detection_issues, read_saved
    kind=report["kind"]
    metadata=one(db,"select issuer,conclusion from report_metadata where evidence_id=?",report["id"]) or {}
    selected=one(db,"select sample from evidence_sample where evidence_id=?",report["id"]) or {}
    reading=read_saved(db,report["id"]) or {}
    from rohs_qualifiers import effective_rows, metal_area_negative, metal_mass_screen, paired_dash
    category=None
    if kind=="TEST" and reading.get("readings"):
        reading={**reading,"readings":effective_rows(reading["readings"])}
        category=_report_category(db,report["id"])
    values=declared_readings(report)
    required=ROHS_KEYS if kind=="TEST" else [row["key"] for row in CATALOG[kind]]
    missing=[key for key in required if (values or {}).get(key) in (None,"")]
    findings=_discrepancies(report,metadata,selected.get("sample"),reading,values or {},category)
    verified=verification_result(db,report)
    blockers=["已保存的报告读数无法读取，请核对后重新提交"] if values is None else []
    if verified["blocking"]:
        blockers.append(verified["label"])
    if not report.get("issued") or not report.get("expires"):
        blockers.append("签发日或有效期缺失")
    elif report["issued"]>today or report["expires"]<today:
        blockers.append("尚未生效" if report["issued"]>today else "报告已过期")
    spec=reading.get("spec_check") or {}
    if kind=="TEST" and reading.get("source_sha") and reading.get("source_sha")==report.get("sha"):
        current=metal_mass_screen(spec,reading.get("readings") or [],category,values or {})
        if current is not spec and reading.get("remark_text")==_remark(spec["hits"]):
            reading={**reading,"remark_text":None}
        spec=current
    source_conclusion=reading.get("fields",{}).get("conclusion") or {}
    negative=None
    if report_conclusion_status(source_conclusion.get("value"))=="fail":
        negative=dict(source="原件",page=source_conclusion.get("page"))
    elif report_conclusion_status(metadata.get("conclusion"))=="fail":
        negative=dict(source="供应商登记的报告",page=None)
    reasons=list(dict.fromkeys(filter(None,[reading.get("remark_text"),reading.get("supplier_note")])))
    if not negative:
        for label,value in (("原件",source_conclusion.get("value")),("供应商登记的报告",metadata.get("conclusion"))):
            if value and report_conclusion_status(value)!="pass":
                findings.append(dict(field="报告自身结论",reported=label,entered=str(value),
                                     page=source_conclusion.get("page"),reason="结论须人工确认",unconfirmed=True))
    if any(r.get("mdl_raw") for r in reading.get("readings",[])):
        for warning in detection_issues(kind,reading["readings"],category):
            reasons.append(warning)
            findings.append(dict(field="检出限",reported=warning,entered="待核实",page=None,
                                 reason=warning,unconfirmed=True))
    has_reading=bool(reading.get("version"))
    preliminary=reading.get("preliminary") or {}
    prelim_reasons=preliminary.get("reasons") or []
    confirmed_nd,confirmed_area=set(),set()
    if kind=="TEST" and prelim_reasons:
        for item in reading.get("readings",[]):
            key=test_key(item.get("key") or "")
            read,issue=_saved_reading(kind,key,item)
            entered=(values or {}).get(key)
            if paired_dash(item,entered) or not issue and rohs_not_detected(key,read) and rohs_not_detected(key,entered):
                confirmed_nd.add(key)
            if metal_area_negative(item,category,entered):
                confirmed_area.add(key)
    nd_only=bool(prelim_reasons) and all(
        reason.get("reason") in ("no_report_limit","unresolved") and reason.get("key") in confirmed_nd
        or reason.get("reason") in ("unverified_bound","detection_limit") and reason.get("key") in confirmed_area
        or reason.get("reason")=="incomplete_panel" and reason.get("keys") and set(reason["keys"])<=confirmed_nd
        for reason in prelim_reasons)
    check_initial=(preliminary.get("status") in ("conditional","fail") or preliminary.get("status")=="pending" and not nd_only)
    actionable=bool(negative or findings or spec.get("hits") or has_reading and (missing or check_initial))
    notes={}
    if kind=="REACH":
        from supplemental_results import read_use_notes
        notes=read_use_notes(db,report["id"])
    return dict(id=report["id"],kind=kind,number=report.get("number"),sample=selected.get("sample") or reading.get("sample"),
                conclusion=metadata.get("conclusion"),interpretation_note=reading.get("remark_text") or "",
                supplier_note=reading.get("supplier_note") or "",remarks=reasons,third_party=verified,differences=findings,
                missing_items=missing,coverage_total=len(required),preliminary=reading.get("preliminary"),
                standard_alerts=spec.get("hits") or [],has_reading=has_reading,blockers=blockers,needs_note=actionable,
                **({"negative_conclusion":negative} if negative else {}),
                **({"use_notes":notes,"values":{k:(values or {}).get(k) for k in notes}} if notes else {}),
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
        if r["kind"]=="REACH":
            from supplemental_results import read_use_notes
            if notes:=read_use_notes(db,eid):
                stamp[-1].append(notes)
    return hashlib.sha256(js(stamp).encode()).hexdigest()


def model_review_guide(report):
    """The model can sequence follow-up checks, but cannot change evidence or approve a report."""
    from ai_review import _bounded_file, _paths, _request_json
    from prompt_templates import engineer_report_guidance
    options={
        "sample":"核对报告样品编号与本次物料及所选结果列。",
        "signatures":"对照原件核对机构全称、签署、印章、页数以及补充件版本。",
    }
    if report["blockers"]:
        options["blocker"]="先处理暂不能接受的依据："+"；".join(report["blockers"])+"。"
    differences=[row for row in report["differences"] if not row.get("unconfirmed")]
    unconfirmed=[row for row in report["differences"] if row.get("unconfirmed")]
    def references(findings):
        return "、".join(dict.fromkeys(
            f"{r['field']}（第 {r['page']} 页）" if type(r.get("page")) is int and r["page"]>0 else r["field"]
            for r in findings[:10]))
    if differences:
        options["difference"]="对照原件核实填报差异："+references(differences)+"。"
    if unconfirmed:
        options["reading"]="对照原件确认尚未读清的项目："+references(unconfirmed)+"。"
    if report["missing_items"]:
        options["coverage"]="核对未填项目（"+"、".join(report["missing_items"][:10])+"）是否在报告检测范围内，缺少依据时请供应商补件。"
    if report["standard_alerts"]:
        options["standard"]="依规范 4.1 核实成分对应的管控范围、限值、计量单位及适用豁免；记录实际适用条款。"
    if report["third_party"]["status"]=="NOT_CHECKED":
        options["issuer"]="可按报告核验入口向出具机构核查。未能取得机构件时，登记原因后继续其他核对。"
    facts={"报告类型":TITLES[report["kind"]],"核验状态":report["third_party"]["status"],
           "申报差异数":len(differences),"未读清项目数":len(unconfirmed),"未填项目数":len(report["missing_items"]),
           "规范提示数":len(report["standard_alerts"]),"可选操作":list(options)}
    prompt=(engineer_report_guidance(report["kind"])+"\n\n"
            "本次仅为员工排列已核实事实对应的跟进动作。可选操作由系统生成，仅使用本次提供的事实。"
            "已证实差异优先处理；未取得机构件不构成退回理由。模型不批准、不退回、不解释为造假。"
            "本次接口只返回 JSON 对象 {\"checks\":[\"键\"]}，从可选操作中按重要程度选 1 到 4 个不同的键。\n"
            +js(facts))
    def validated(data):
        chosen=data["checks"]
        if (not isinstance(chosen,list) or not 1<=len(chosen)<=4
                or any(not isinstance(key,str) or key not in options for key in chosen) or len(set(chosen))!=len(chosen)):
            raise ValueError("invalid review checks")
        priorities=[key for key in ("blocker","difference","reading") if key in options]
        keys=list(dict.fromkeys(priorities+chosen))
        return {"checks":[options[key] for key in keys[:4]],"executed_by_model":False}
    return _request_json(_bounded_file(_paths()[0],256),prompt,"report",validated,max_tokens=450,timeout=16)
