"""A single employee decision over the current A18 material certification evidence."""
import json

import a18_policy
import flow_review
from a17_bounds import _unit_kind, cr6_nd_unit, resolve_a17_nd
from core import (COMPANY, Problem, _link_usage, assess, audit, js, material_rules, one,
                  record_certification, require, rows, save_assessment, standards_for)
from history import utc_now
from material_policy import check_claims, check_composition_total
from reports import rohs_not_detected, test_key
from rohs_qualifiers import effective_rows, verified_qualifiers


def _pending_text(row):
    names = "、".join(row["substances"])
    if row.get("required_scopes"):
        return names + " 的申报成分涉及 A18 特殊条款，请核对实际适用范围。", True
    missing = row.get("missing") or []
    qualifiers = row.get("qualifiers") or {}
    if missing and all(qualifiers.get(name) == "ND" for name in missing):
        if row.get("nd_bounds"):
            return names + " 的现有检出限不足以证明合计值符合 A18 限值。", False
        return names + " 适用合计限值，报告同时含未检出和数值结果，请核对合计上限。", True
    return names + " 缺少可用于此项 A18 判断的结果或适用单位。", False


def _chromium_unit(db, test, readings):
    """Treat an area unit in any original/entered representation as non-mass evidence."""
    chromium = next((v for k,v in readings.items() if test_key(k)=="Cr6+"),None)
    if not rohs_not_detected("Cr6+",chromium):
        return None
    saved = one(db,"""select r.summary_json,s.sample from supplier_report_reading r
                     left join evidence_sample s on s.evidence_id=r.evidence_id where r.evidence_id=?""",test["id"])
    units = {_unit_kind(str(chromium).rsplit(None,1)[-1])}
    if saved:
        summary = json.loads(saved["summary_json"] or "{}")
        if summary.get("source_sha")==test["sha"] and (summary.get("sample") or "")==(saved["sample"] or ""):
            for r in effective_rows(summary.get("readings",[])):
                if test_key(r.get("key") or "")=="Cr6+":
                    units.update(_unit_kind(r.get(k)) for k in ("source_unit","unit"))
                    for k in ("raw","value"):
                        words=str(r.get(k) or "").split()
                        if words:
                            units.add(_unit_kind(words[-1]))
    if "area" in units:
        return "conflict" if "ppm" in units else "area"
    return "ppm" if "ppm" in units else cr6_nd_unit(db,test,readings)


def inspect_material(db, rules, link, reports, prior):
    """Keep factual rule results and explicitly separate facts needing an engineer's judgment."""
    mid, rev, category = link["material"], link["revision"], link["class"]
    test = reports.get("TEST") or {}
    msds = reports.get("MSDS") or {}
    readings = json.loads(test.get("values_json") or "{}")
    composition = {r["cas"]:r["ppm"] for r in rows(db,
                   "select cas,ppm from composition where material=? and revision=?",mid,rev)} if msds else {}
    blockers, points = [], []
    if msds:
        try:
            check_composition_total(db,mid,rev)
        except Problem as exc:
            blockers.append(str(exc))
    if test:
        try:
            check_claims(db,test["id"],category,approve=True)
        except Problem as exc:
            blockers.append(str(exc))
    path, _ = _link_usage(link)
    use_names = {step["name"].strip() for step in (path or [])}
    # A supplier's path label cannot attest that the ordinary-use rules alone apply.
    declared = use_names & (set(a18_policy.APPLICATIONS)-{"普通"})
    if len(declared) > 1:
        blockers.append("使用位置列出了互相冲突的材料用途，请核实关联。")
    use = next(iter(declared)) if len(declared)==1 else None
    if prior and use and prior["application"]!=use:
        blockers.append("已记录的 A18 材料用途与当前使用位置不一致。")
    use = use or (prior["application"] if prior else None)
    application = use or "普通"
    values = {}
    if test:
        values["test"] = readings
    if msds:
        values["composition"] = composition
    evidence = {"test":test, "composition":msds}
    proofs = json.loads(prior["scope_checks"]) if prior and prior["application"]==application else {}
    confirmed=verified_qualifiers(db,test,readings,category)
    matches = material_rules(rules,category,values,evidence,mid,rev,
                             a17_application=application,scope_proofs=proofs,confirmed=confirmed)
    bounds = json.loads(prior["nd_bounds"]) if prior else {}
    unit = _chromium_unit(db,test,readings)
    resolve_a17_nd(matches,readings,bounds,chromium_unit=unit)
    if len(declared)<=1 and (not prior or not declared or prior["application"] in declared):
        a18_policy.apply_documented_exemptions(db,matches,test,category,application,COMPANY,
                                               use_paths=[use_names | ({use} if use else set())])
    if test and not any(row["path"]=="test" for row in matches):
        blockers.append("材料类别或用途未能对应到 A18 检测条款。")
    for row in matches:
        row["screened_application"] = application
        if (unit in ("area","conflict") and "Cr6+" in row["substances"]
                and not (unit=="area" and row["substances"]==["Cr6+"] and "Cr6+" in confirmed
                         and row["source"]==COMPANY and row["version"]=="A18")
                and row["path"]=="test" and row["op"] in ("<","<=")):
            if row["verdict"]!="FAIL":
                row["verdict"]="PENDING"
            blockers.append("六价铬原件单位与本项质量限值不匹配，需补充对应单位的报告。")
            continue
        if row["verdict"]=="FAIL":
            names = "、".join(row["substances"])
            measured = row.get("measured")
            value = f"（实测或申报 {measured:g} ppm）" if measured is not None else ""
            blockers.append(f"{names}{value}不符合 A18 {application}用途要求。")
            if row.get("exemption_issue"):
                blockers.append(row["exemption_issue"])
        elif row["verdict"] in ("PENDING","DECLARE"):
            text, manual = _pending_text(row)
            (points if manual else blockers).append(text)
    if not use and test:
        # A component name is not an authoritative end-use declaration. Show any
        # more restrictive outcome before the engineer attests applicability.
        for purpose in a18_policy.applications_for(category):
            if purpose=="普通":
                continue
            alternative = material_rules(rules,category,values,evidence,mid,rev,a17_application=purpose,confirmed=confirmed)
            resolve_a17_nd(alternative,readings,bounds,chromium_unit=unit)
            affected = list(dict.fromkeys("、".join(row["substances"]) for row in alternative
                                         if row["verdict"]!="PASS"))
            if affected:
                points.append(f"若用于{purpose}，请核实{'、'.join(affected)}适用要求后再决定。")
    return matches, list(dict.fromkeys(blockers)), list(dict.fromkeys(points))


def simple_certification_assessment(db,task,round_token,*,checked=None):
    versions = standards_for(db,COMPANY)[1]
    gap = None
    if versions.get(COMPANY)!=a18_policy.VERSION:
        gap = "公司 A18 规范尚未启用，系统无法核对适用的检测条款。"
        versions = {}
    elif not task["item"] or not one(db,"select 1 from item where code=?",task["item"]):
        gap = "该流程缺少有效的物料编码，请核对物料档案。"
    if gap:
        return dict(item=task["item"],supplier=task["supplier"],customer=COMPANY,versions=versions,details=[],
                    gaps=[gap],verdict="PENDING",blocking_reasons=[gap],review_points=[],material_analysis={})
    return assess(db,task["item"],COMPANY,supplier=task["supplier"],checked=checked,review_round=(task["id"],round_token or ""),
                  certification_screen=True)


def decide(db,data,user):
    from certification_review import review_data
    from portal import admin_action, require_material_approval, task_for
    require(user["role"]=="reviewer","仅员工审核员可办理物料认证")
    require(type(data.get("task")) is int,"请选择物料认证任务")
    require(data.get("customer") in (None,"",COMPANY),"物料认证仅适用公司 A18 规范")
    require(data.get("decision") in ("approve","reject"),"请选择通过或驳回")
    task = task_for(db,data["task"],user)
    require(task and task["kind"]!="环保调查" and task["state"]=="REVIEW","任务已办理或已撤回，请刷新待办列表")
    require("expected_round" in data and data["expected_round"]==task["round_token"],"送审批次已变化，请刷新后再办理")
    require(not task["current_reviewer"] or task["current_reviewer"]==user["name"] or task["can_reassign"],
            "此任务已由其他员工办理")
    note = data.get("note","")
    require(isinstance(note,str) and len(note)<=1000,"审核意见最多 1000 字")
    assessment, checks, review = review_data(db,task)
    if data["decision"]=="approve":
        require_material_approval(review["material_blockers"])
    require(review["decision_token"]==data.get("basis"),"报告、规范或送审资料已变化，请刷新后重新查看分析")
    active = flow_review.start_review(db,task,data,user)
    if data["decision"]=="reject":
        reason = note.strip() or review["return_reason"]
        return admin_action(db,"task_return",dict(task_id=task["id"],reason=reason,
            expected_round=active["round_token"],rectification={"target":"其他资料","category":"其他",
            "checklist":[reason[i:i+400] for i in range(0,len(reason),400)]}),user,None)
    require(review["can_approve"],"请等待供应商签收并提交本次物料认证")
    return _finish(db,task,assessment,checks,review,user["name"],note)


def _finish(db, task, assessment, checks, review, actor, note, *, automatic=False):
    """Persist a server-verified decision under the same transaction as the evidence checks."""
    require(review["can_approve"] and not review.get("material_blockers"), "请先审核通过本轮全部均质材料")
    if automatic:
        require(review["screen"]["status"]=="ELIGIBLE" and not review["screen"]["reasons"]
                and not review["blocking_reasons"] and not review["review_points"]
                and assessment["verdict"]==checks["verdict"]=="PASS","仅允许自动通过完整无异常的认证")
    accepted_at = utc_now()
    override = bool(review["blocking_reasons"])
    resolution = dict(actor=actor,decided_at=accepted_at,decision="通过",note=note.strip(),
                      decision_token=review["decision_token"],override=override,
                      blocking_reasons=review["blocking_reasons"],review_points=review["review_points"])
    if automatic:
        resolution.update(automatic=True, policy="A18", screen=review["screen"])
    checks = {**checks,"snapshot":True,"round_token":None,"automated_verdict":checks["verdict"],
              "verdict":"PASS","employee_decision":resolution}
    assessment.update(automated_verdict=assessment["verdict"],first_stage_checks=checks,employee_decision=resolution)
    if not override:
        # A normal sign-off can resolve review-only declarations for later use.
        assessment["details"]=[{**row,"automated_verdict":row["verdict"],"verdict":"PASS",
                                "resolution":"员工整单复核","reviewer":actor}
                               if row["verdict"] in ("PENDING","DECLARE") else row for row in assessment["details"]]
        assessment["verdict"]="PASS"
    save_assessment(db,assessment,actor)
    # A decision despite adverse findings is signed for this task only.
    reusable = not override and record_certification(db,task,assessment)
    if not reusable:
        structure=rows(db,"""select l.material,l.path,l.weight,l.quantity,l.unit,m.supplier
            from link l join material m on m.id=l.material where l.item=? and m.supplier=? order by l.id""",
            task["item"],task["supplier"])
        db.execute("insert into task_final_material_checks(task_id,result,structure,closed_at) values(?,?,?,?)",
                   (task["id"],js(checks),js(structure),accepted_at))
    flow_review.capture(db,task,"approve",actor,note=note,assessment=assessment,reusable=reusable)
    flow_review.clear_stage(db,task)
    db.execute("update task set state='CLOSED' where id=?",(task["id"],))
    audit(db,actor,"close",dict(task=task["id"],approval_versions=assessment["versions"],
          **({"automatic":True,"policy":"A18"} if automatic else {}),
          reason=note.strip() or ("审核员人工通过本次物料认证" if override else ""),
          override=override,automated_verdict=checks["automated_verdict"],assessment=assessment["assessment"],
          decision_token=review["decision_token"]))
    return dict(task_id=task["id"],state="CLOSED",versions=assessment["versions"],reusable=reusable)
