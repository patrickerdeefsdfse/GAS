"""Employee review of a submitted item against the controlled A18 standard."""
import hashlib
import re

from core import COMPANY, js, one, require, rows
from engineer_report import TITLES
from reports import ROHS_KEYS, rohs_not_detected
import flow_review
import portal


def _unique(values):
    return list(dict.fromkeys(value for value in values if value))


def _excerpt(points, limit):
    text="；".join(point.strip().rstrip("。；") for point in points[:limit])
    return text if len(text)<=180 else text[:179]+"…"


def _material_text(text, material, name):
    for prefix in (material+"：",material+": "):
        if text.startswith(prefix):
            text=text[len(prefix):]
            break
    names={"TEST":"RoHS","MSDS":"MSDS","HALOGEN":"卤素","REACH":"REACH"}
    for kind,title in names.items():
        if text=="缺有效 "+kind:
            return "缺少有效的 "+title+" 报告"
        if text.startswith(kind+" 报告 "):
            return title+text[len(kind):]
    return text.replace(material+" 第 ",name+" 第 ",1) if text.startswith(material+" 第 ") else text


def _display_findings(card, facts):
    issues=[]
    points=list(facts.get("review_points",[]))
    dated=set()
    for report in card.get("engineer_reports",[]):
        title=TITLES[report["kind"]]+(" "+report["number"] if report["number"] else "")
        issues.extend(f"{title} · {issue}" for issue in report["blockers"])
        if (negative := report.get("negative_conclusion")):
            page=f"第{negative['page']}页" if negative.get("page") else ""
            points.insert(0,f"{title} 的{negative['source']}{page}标示不合格，请核对涉及的样品和 A18 管控项目")
        if any(reason in ("报告已过期","尚未生效","签发日或有效期缺失") for reason in report["blockers"]):
            dated.add("缺少有效的 "+TITLES[report["kind"]]+" 报告")
        fields="、".join(_unique(d["field"] for d in report["differences"] if not d.get("unconfirmed")))
        if fields:
            issues.append(f"{title} 的原件读取结果与填报信息有差异（{fields}），请核对原件并更正后重提")
        unconfirmed_by_page={}
        for finding in report["differences"]:
            if finding.get("unconfirmed"):
                unconfirmed_by_page.setdefault(finding.get("page"),[]).append(finding["field"])
        for page,fields in unconfirmed_by_page.items():
            location=f"第{page}页" if page else "原页"
            points.append(f"{title} 的{'、'.join(_unique(fields))}读数尚未识别清楚，请对照{location}确认申报值")
    issues.extend(card["gaps"])
    issues.extend(facts.get("blocking_reasons",[]))
    material,name=card["material"],card["name"]
    issues=[text for text in _unique(_material_text(text,material,name) for text in issues) if text not in dated]
    points=_unique(_material_text(text,material,name) for text in points)
    exempted=_unique(f"{row['exemption']['substance']} 超过{row.get('screened_application') or '相应'}用途限值，已沿用 {row['exemption']['code']} 豁免，本项通过"
                     for row in card["details"] if row.get("exemption",{}).get("substance")
                     and row.get("without_exemption")=="FAIL" and row["verdict"]=="PASS")
    exemption_note="；".join(exempted)
    if issues:
        message=_excerpt(issues,2)
    elif points:
        message=_excerpt(points,2)
    else:
        message=exemption_note or "已核对本材料的报告和 A18 适用要求。"
    return {**card,"issues":issues,"review_points":points,"summary":message,"exemption_note":exemption_note}


def _display_text(count, blockers, points, rohs_note):
    opening=f"按 A18 核对了 {count} 种均质材料。" if count else "尚无可核对的均质材料。"
    if blockers:
        return opening+_excerpt(blockers,2).rstrip("。")+"。系统建议暂缓通过，最终由审核员决定。"
    if rohs_note:
        opening+=rohs_note+"。"
    if points:
        return opening+_excerpt(points,2).rstrip("。")+"。请结合这些事项决定是否通过。"
    return opening+"报告及适用要求已核对，可以通过。"


def _supplier_return_reason(materials):
    instructions=[]
    for material in materials:
        name=material["name"]
        for report in material.get("engineer_reports",[]):
            title=f"{name}的{TITLES[report['kind']]}报告 {report['number'] or ''}".rstrip()
            # Issuer verification results and employee-only notes remain on the employee side.
            if report["third_party"]["blocking"]:
                instructions.append(f"请补充{title}的出具机构原件和版本说明")
            elif any(s in report["blockers"] for s in ("报告已过期","尚未生效","签发日或有效期缺失")):
                instructions.append(f"请补充当前有效的{title}并核对日期")
            fields="、".join(_unique(d["field"] for d in report["differences"] if not d.get("unconfirmed")))
            if fields:
                instructions.append(f"请对照{title}复核填报的{fields}")
            if report.get("negative_conclusion"):
                instructions.append(f"请说明{title}中不合格结论对应的样品和检测项，补充依据")
        if not material["evidence"]:
            instructions.append(f"请为{name}补充有效的 RoHS 报告")
        if "缺少有效的 MSDS 报告" in material["issues"]:
            instructions.append(f"请为{name}补充有效的 MSDS 报告")
        for detail in material["details"]:
            if detail["verdict"]=="FAIL":
                chemicals="、".join(detail["substances"])
                instructions.append(f"请核对{name}的{chemicals}及适用要求，补充依据")
    return (_excerpt(_unique(instructions),2) or "请复核本次物料的申报内容并补充相应原件或说明")+"，然后重新提交。"


def review_data(db,task,*,checked=None):
    """Use the same assessment and evidence on the list, in detail, and when signing."""
    from certification_decision import simple_certification_assessment
    require(task["state"]=="REVIEW" and task["kind"]!="环保调查","仅可办理待审核的物料认证流程")
    active=flow_review.stage(db,task) or {}
    round_token=active.get("round_token")
    assessment=simple_certification_assessment(db,task,round_token,checked=checked)
    checks=portal.task_material_checks(db,task,COMPANY,assessment,report_analysis=True)
    materials=[_display_findings(card,assessment.get("material_analysis",{}).get(card["material"],{}))
               for card in checks["materials"]]
    material_ids={m["material"] for m in materials}
    issues=[]
    points=[]
    submission=one(db,"select submitted_at,feedback from task_submission where task_id=?",task["id"])
    submitted=bool(task.get("received") and submission and submission.get("submitted_at"))
    if not submitted:
        issues.insert(0,"缺少供应商本轮签收或送审记录，请先核对流程")
    for material in materials:
        issues.extend(material["name"]+"："+text for text in material["issues"])
        points.extend(material["name"]+"："+text for text in material["review_points"])
        material["verdict"]="FAIL" if material["issues"] else "PENDING" if material["review_points"] else "PASS"
    # Material-specific issues were rendered above, including the report number when an expiry
    # or a mismatch is known. Add only task-level findings here to avoid a second generic warning.
    issues.extend(text for text in assessment["blocking_reasons"] if text.partition("：")[0] not in material_ids)
    points.extend(text for text in assessment["review_points"] if text.partition("：")[0] not in material_ids)
    if assessment["versions"]!={COMPANY:"A18"}:
        issues.insert(0,"公司 A18 审核标准当前不可用，请联系标准维护人员")
    if not materials and not issues:
        issues.append("请先关联本次认证的均质材料和报告")
    material_blockers=checks["material_blockers"]
    issues,points=_unique(material_blockers+issues),_unique(points)
    count=len(materials)
    verdict="FAIL" if issues else "PENDING" if points else "PASS"
    checks.update(materials=materials,verdict=verdict)
    # Bind the actual submission and evidence seen, including claim-independent legacy rounds.
    fingerprint=js([task["id"],task["item"],task["supplier"],task["brand"],task["mpn"],submission,
                    round_token,assessment,checks["structure_basis"],
                    [(m["material"],m["basis"]) for m in materials],issues,points])
    rohs_note=""
    if materials and not issues and all(rohs_not_detected(key,m["readings"].get(key)) for m in materials for key in ROHS_KEYS):
        rohs_note="本轮材料的 RoHS 十项均为未检出，单项结果符合要求"
    used=[f"{m['name']}：{m['exemption_note']}" for m in materials if m["exemption_note"]]
    exemption_note=_excerpt(used,2)
    if len(used)>2:
        exemption_note+=f"；另有 {len(used)-2} 种材料沿用了豁免，详见材料分析"
    summary=("请先审核通过本轮全部均质材料。"+_excerpt(material_blockers,2)
             if material_blockers else _display_text(count,issues,points,rohs_note))
    if exemption_note:
        summary+=exemption_note+"。"
    review=dict(task_id=task["id"],standard="A18",rohs_result_note=rohs_note,exemption_note=exemption_note,summary=summary,
                can_approve=submitted and not material_blockers,material_blockers=material_blockers,
                blocking_reasons=issues,review_points=points,
                return_reason=_supplier_return_reason(materials),
                decision_token=hashlib.sha256(fingerprint.encode()).hexdigest(),round_token=round_token,
                material_count=count,material_progress=checks["material_progress"],materials=materials)
    from certification_screen import screen
    review["screen"]=screen(db,task,assessment,checks,review)
    return assessment,checks,review


def pending_summaries(db,raw_ids):
    tokens=(raw_ids or "").split(",")
    require(1<=len(tokens)<=30 and all(re.fullmatch(r"[1-9][0-9]{0,17}",t) for t in tokens),
            "请提供当前页最多 30 个有效的流程编号")
    ids=list(dict.fromkeys(map(int,tokens)))
    placeholders=",".join("?" for _ in ids)
    tasks=rows(db,f"select * from task where state='REVIEW' and kind<>'环保调查' and id in ({placeholders})",*ids)
    result={}
    checked={}
    for task in tasks:
        _,_,review=review_data(db,task,checked=checked)
        result[str(task["id"])]={key:value for key,value in review.items() if key!="materials"}
    return result
