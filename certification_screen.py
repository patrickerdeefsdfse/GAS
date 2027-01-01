"""Read-only screening of the *current* certification review. Never signs or returns a task."""
import json
import re
from decimal import Decimal, InvalidOperation

from a18_policy import SHA256
from core import COMPANY, one, rows
from engineer_report import TITLES, _saved_reading, _unit
from reports import ROHS_KEYS, rohs_not_detected, test_key
from rohs_qualifiers import effective_rows, metal_area_negative, metal_mass_screen, organic_gap, paired_dash
from supplemental_results import CATALOG
from supplier_interpretation import _spec, detection_issues, report_conclusion_status


# Match core.latest's report per kind and the latest definitive finding on that exact file.
# Neither a subsequent UNCONFIRMED nor an old record for replaced bytes changes the result.
CURRENT_MISMATCH = """
    (
      (select v.status from evidence_verification v where v.evidence_id=e.id and v.sha=e.sha
         and v.status in ('MATCH','MISMATCH') order by v.version desc limit 1)='MISMATCH'
      or exists(select 1 from evidence_pdf_comparison c
         left join evidence_stamp_confirmation s on s.evidence_id=c.evidence_id and s.sha=c.sha
           and s.version=c.version and s.official_sha=c.official_sha
         where c.evidence_id=e.id and c.sha=e.sha and c.status='DIFFERENT' and s.confirmed_at is null)
      or exists(select 1 from evidence_issuer_lookup u
         where u.evidence_id=e.id and u.sha=e.sha and u.status='PREVIEW_DIFFERENT')
    )
    and e.id=(select f.id from evidence f where f.material=e.material and f.revision=e.revision
       and f.kind=e.kind order by f.issued desc nulls last,f.id desc limit 1)"""


def conflict_reason(mid,kind):
    title=TITLES.get(kind,"MSDS" if kind=="MSDS" else "检测")
    return f"{mid} 的 {title} 报告已由人工标记为不一致，请人工复核"


def manual_conflicts(db, revisions):
    """Honor definitive staff findings on selected originals only. No issuer requests."""
    ids=list(revisions)
    for start in range(0,len(ids),400):
        batch=ids[start:start+400]
        marks=",".join("?" for _ in batch)
        for row in rows(db,f"""select e.material,e.revision,e.kind from evidence e
            where e.material in ({marks}) and {CURRENT_MISMATCH}""",*batch):
            mid,rev,kind=row["material"],row["revision"],row["kind"]
            if rev==revisions[mid]:
                yield conflict_reason(mid,kind)


def _sources(db, ids):
    # Read only provenance and structured results. The assessment already checks the PDF bytes.
    result = {}
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        marks = ",".join("?" for _ in batch)
        records = rows(db, f"""select e.id,e.kind,e.material,e.revision,e.sha,e.number,e.values_json,r.summary_json,m.class as category,
            exists(select 1 from evidence_exemption x where x.evidence_id=e.id) as claimed
            from evidence e left join supplier_report_reading r on r.evidence_id=e.id
            left join material m on m.id=e.material
            where e.id in ({marks})""", *batch)
        result.update((row["id"], row) for row in records)
    return result


def _located(field):
    return bool(field and field.get("value") is not None and str(field["value"]).strip()
                and type(field.get("page")) is int and field["page"] > 0)


_FULLWIDTH_NUMBER = str.maketrans("０１２３４５６７８９．／","0123456789./")


def exact_ppm(raw):
    """Accept an unqualified decimal with an optional, explicit equivalent mass unit.

    The calling screen independently checks both normalized and source units.
    Never consume ranges, limit expressions, percentages or surface measurements.
    """
    text = str(raw).strip().translate(_FULLWIDTH_NUMBER)
    reading = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(?:ppm|mg\s*/\s*kg)?", text, re.I)
    return Decimal(reading[1]) if reading else None


def _reading_issue(source, report):
    """Missing supplier inputs and discrepancies are checked separately by review_report."""
    summary = json.loads(source["summary_json"] or "{}")
    kind = source["kind"]
    sample = report.get("sample") or ""
    count=summary.get("page_count")
    completed=summary.get("completed_pages")
    if (summary.get("whole_report") is not True or type(count) is not int or not 1<=count<=1000
            or not isinstance(completed,list) or len(completed)!=count
            or any(type(p) is not int or p!=index for index,p in enumerate(completed,1))
            or summary.get("unread_pages")!=[]):
        return "缺少完整的逐页识别记录，请重新识别全本或人工核实"
    if (not summary.get("version") or not source["sha"] or summary.get("source_sha") != source["sha"]
            or summary.get("kind") != kind or summary.get("unread_pages")
            or (summary.get("sample") or "") != sample
            or len(summary.get("available_samples") or []) > 1 and sample not in summary["available_samples"]):
        return "原件识别不完整或样品、版本待确认"
    fields = summary.get("fields") or {}
    if any(not _located(field) or field["page"]>count for field in fields.values()):
        return "原件字段页码待确认"
    if not all(_located(fields.get(k)) for k in ("number", "issuer", "issued")):
        return "原件编号、机构或签发日期待确认"
    if not sample and not any(_located(fields.get(k)) for k in ("sample_name", "material_name", "sample_model")):
        return "原件样品待确认"
    conclusion = (fields.get("conclusion") or {}).get("value")
    if conclusion and report_conclusion_status(conclusion) != "pass":
        return "原件结论待核实"
    if report.get("conclusion") and report_conclusion_status(report["conclusion"])!="pass":
        return "供应商登记的报告结论待核实"
    spec = summary.get("spec_check") or {}
    declared = json.loads(source.get("values_json") or "{}")
    readings=summary.get("readings") or []
    if kind=="TEST":
        gap=organic_gap(declared,source.get("category"))
        if gap:
            return gap
        readings=effective_rows(readings)
        spec=metal_mass_screen(spec,readings,source.get("category"),declared)
    if (spec.get("standard") != "A18" or spec.get("source_sha") != SHA256
            or spec.get("status") != "checked" or spec.get("hits")):
        return "原件的 A18 核对尚未通过"
    required = set(ROHS_KEYS if kind == "TEST" else (row["key"] for row in CATALOG[kind]))
    validated = []
    observed, nd, na, area = set(), set(), set(), set()
    for row in readings:
        key = test_key(row.get("key") or "")
        value, issue = _saved_reading(kind, key, row)
        if (issue or not _located(dict(value=value, page=row.get("page"))) or row["page"]>count
                or (row.get("sample") or "") != sample or key in observed):
            return "原件读数、页码或样品待确认"
        observed.add(key)
        if kind=="TEST" and paired_dash(row,declared.get(key),source.get("category")):
            na.add(key)
            validated.append({**row,"key":key,"cas":""})
            continue
        if kind=="TEST" and metal_area_negative(row,source.get("category"),declared.get(key)):
            area.add(key)
            nd.add(key)
            validated.append({**row,"key":key,"cas":""})
            continue
        # Validate both the normalized value and its original dimension *before* treating
        # a qualitative result as ND. Historical saved readings may have lost the suffix.
        raw = str(row.get("raw") if row.get("raw") is not None else "").strip()
        if (_unit(row.get("unit"))!="ppm" or _unit(row.get("source_unit") or row["unit"])!="ppm"
                or any("g/cm" in _unit(v) for v in (value,raw,declared.get(key)))):
            return "原件读数或单位待确认"
        validated.append({**row,"key":key,"value":value,"unit":"ppm",
                          "cas":"" if kind in ("TEST","HALOGEN") else row.get("cas")})
        if rohs_not_detected(key, value) or kind == "HALOGEN" and value == "ND":
            if not (rohs_not_detected(key,raw) or kind=="HALOGEN" and raw.upper() in ("ND","N.D.","N.D","未检出")):
                return "未检出原文或检出限需人工核实"
            nd.add(key)
            continue
        if type(value) not in (int,float):
            return "原件读数或单位待确认"
        number = Decimal(str(value))
        if (not number.is_finite() or number < 0
                or exact_ppm(raw)!=number):
            return "原件读数或单位待确认"
    if not required or required != observed or summary.get("additional_readings"):
        return "原件检测项不完整"
    if (all(r.get("read_source")=="MODEL" for r in validated) or any(
            r.get("read_source")=="MODEL" and r["page"] not in (summary.get("text_completed_pages") or [])
            for r in validated)):
        return "模型读数缺少原件文字层佐证，需人工核实"
    bounds=detection_issues(kind,validated,source.get("category"))
    if bounds:
        return bounds[0]
    # A signed receipt predating a rule fix can legitimately say "checked". Re-evaluate
    # current A18 on its immutable readings without rewriting the supplier's archive.
    current=_spec(validated,[],[],"A18")
    if kind=="TEST":
        current=metal_mass_screen(current,validated,source.get("category"),declared)
    if current["status"]!="checked":
        return "按现行 A18 复核原件存在超限、申报或适用范围待确认事项"
    if kind=="HALOGEN" and len(nd & {"Cl","Br"})==1:
        return "氯、溴合计含未检出项，需核实合计上限"
    preliminary = summary.get("preliminary") or {}
    reasons = preliminary.get("reasons") or []
    # Reconcile only the exact qualifiers verified above. Other gaps remain pending.
    nd_only = bool(reasons) and all(
        row.get("reason") in ("unresolved", "no_report_limit") and row.get("key") in (nd|na)
        or row.get("reason") in ("unverified_bound","detection_limit") and row.get("key") in area
        or row.get("reason") == "incomplete_panel" and row.get("keys") and set(row["keys"]) <= (nd|na)
        for row in reasons)
    if preliminary.get("status") != "pass" or reasons:
        if preliminary.get("status") != "pending" or not nd_only:
            return "原件初判存在待确认项"
    return None


def screen(db, task, assessment, checks, review):
    """Accept only server-computed review_data for one task. ELIGIBLE is advisory only."""
    reasons = []
    # A disabled supplier, a frozen account or an ambiguous source needs a human.
    sources = one(db, """select count(*) n from relation r
        where r.item=? and r.supplier=? and r.active=1 and coalesce(r.exempt,'')=''
          and (?='' or r.brand=?) and (?='' or r.mpn=?)
          and not exists(select 1 from gate g where g.supplier=r.supplier and g.frozen=1)
          and not exists(select 1 from supplier_master s where s.code=r.supplier and s.active=0)""",
        task["item"], task["supplier"], task["brand"] or "", task["brand"], task["mpn"] or "", task["mpn"])
    if sources["n"] != 1:
        reasons.append("请核对供货关系及供应商状态")
    if one(db, "select 1 as claimed from flow_review_stage where subject='task' and ref=? and started_at is not null",str(task["id"])):
        reasons.append("员工已开始办理，保留人工审核")
    cards = review.get("materials") or []
    reasons.extend(manual_conflicts(db,{m["material"]:m["revision"] for m in cards}))
    if review.get("material_blockers") or checks.get("material_blockers"):
        reasons.append("本轮均质材料尚未全部审核通过或关联版本已变化")
    if (task.get("state") != "REVIEW" or task.get("kind") == "环保调查"
            or task.get("id") != review.get("task_id") or not review.get("can_approve")
            or assessment.get("item") != task.get("item") or assessment.get("supplier") != task.get("supplier")
            or checks.get("snapshot") or not review.get("round_token")
            or checks.get("round_token") != review.get("round_token") or not review.get("decision_token")):
        reasons.append("流程或本轮送审资料待确认")
    if (review.get("standard") != "A18" or any(b.get("versions") != {COMPANY:"A18"}
            or b.get("customer") != COMPANY for b in (assessment, checks))):
        reasons.append("当前审核依据未确认使用公司 A18")
    details = assessment.get("details") or []
    if (not cards or len(cards) != review.get("material_count") or cards != checks.get("materials")
            or not details or {r["material"] for r in details} != {m["material"] for m in cards}):
        reasons.append("均质材料或判定明细不完整")
    if (any(b.get("verdict") != "PASS" or b.get("gaps") for b in (assessment, checks))
            or any(b.get("blocking_reasons") or b.get("review_points") for b in (assessment, review))
            or any(row.get("verdict") != "PASS" or row.get("missing") or row.get("required_scopes")
                   or row.get("exemption_issue") for row in details)):
        reasons.append("A18 存在不符合、缺项或待确认事项")
    if review.get("exemption_note") or any(r.get("exemption") or r.get("without_exemption") == "FAIL" for r in details):
        reasons.append("豁免适用性须人工确认")
    if one(db, "select 1 as found from flow_rectification where subject='task' and ref=? limit 1", str(task["id"])):
        reasons.append("曾退回整改，须复核整改结果")

    ids = sorted({r["id"] for m in cards for r in m.get("engineer_reports", [])})
    sources = _sources(db, ids)
    for card in cards:
        reports = card.get("engineer_reports") or []
        if (card.get("verdict") != "PASS" or card.get("issues") or card.get("gaps") or card.get("review_points")
                or card.get("report_state") != "有效" or (card.get("manual") or {}).get("decision") not in (None, "确认")
                or not any(r["kind"] == "TEST" and r["id"] == card.get("evidence") for r in reports)):
            reasons.append("均质材料或 RoHS 报告待核实")
        for report in reports:
            eid, kind = report["id"], report["kind"]
            if report.get("differences"):
                reasons.append("填报内容与原件有差异或读数待确认")
            if (report.get("blockers") or report.get("missing_items") or report.get("negative_conclusion")
                    or report.get("standard_alerts")):
                reasons.append("检测报告存在未解决的审核事项")
            source = sources.get(eid)
            if (not source or kind not in TITLES or source["kind"] != kind or source["material"] != card["material"]
                    or source["revision"] != card["revision"] or source["number"] != report.get("number")):
                reasons.append("报告与本轮材料版本未匹配")
                continue
            if source["claimed"]:
                reasons.append("豁免适用性须人工确认")
            if not report.get("has_reading"):
                reasons.append("缺少原件识别结果")
                continue
            try:
                reason = _reading_issue(source, report)
            except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
                reason = "原件读数无法确认"
            if reason:
                reasons.append(reason)
    return dict(status="MANUAL" if reasons else "ELIGIBLE", reasons=list(dict.fromkeys(reasons)),
                report_count=len(ids))
