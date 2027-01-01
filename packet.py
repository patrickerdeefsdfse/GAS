"""Save a supplier's complete material submission in the request's existing transaction."""
import hashlib
import json
import re
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from core import audit, day, js, latest, number, one, require, rows, string
from files import evidence_bytes, store_file
from reports import LAB_REPORT_LABELS, REPORT_KINDS, REPORT_YEARS, ROHS_KEYS, max_expiry, validate_pdf
from material_policy import replace_other_components, required_results, save_exemptions, selectable_clause
from workflow import apply, get_material, readings


def fixed_rohs(values, category="", *, all_ten=False):
    parsed = readings(values, "test")
    missing = set(ROHS_KEYS if all_ten else required_results(category)) - parsed.keys()
    require(not missing, "请补全 RoHS 测试项目：" + "、".join(k for k in ROHS_KEYS if k in missing))
    require(not parsed.keys() - set(ROHS_KEYS), "RoHS 表单只接受固定的 10 项检测结果")
    return parsed


def draft_form(raw):
    flags={"supplemental_values","supplemental_origins","cr6_unit","edited_tests","bulk_nd","raw_material_change","claim_details","correction_note"}
    require(isinstance(raw,dict) and set(raw)<= {"tests","claims","reports","components"}|flags,"材料草稿格式无效")
    tests,claims,reports=(raw.get(key,{}) for key in ("tests","claims","reports"))
    require(isinstance(tests,dict) and set(tests).issubset(ROHS_KEYS),"材料草稿的测试项目无效")
    require(all(isinstance(value,(str,int,float)) and not isinstance(value,bool) and len(str(value))<=100
                for value in tests.values()), "材料草稿的检测值无效")
    readings(tests,"test",allow_blank=True)
    require(isinstance(claims,dict) and set(claims).issubset(ROHS_KEYS)
            and all(isinstance(value,str) and len(value)<=120 and (not value or value.isprintable())
                    for value in claims.values()), "材料草稿的豁免条款无效")
    limits={"number":1000,"issued":10,"expires":10,"issuer":200,"conclusion":500,"sample":32,"part":200,"sample_proof":64}
    require(isinstance(reports,dict) and set(reports).issubset(REPORT_KINDS),"材料草稿的报告类别无效")
    for kind,report in reports.items():
        require(isinstance(report,dict) and set(report)<=limits.keys()|{"reading","supplier_note","use_notes"},"材料草稿的报告字段无效")
        if "use_notes" in report:
            from supplemental_results import use_notes_for
            report["use_notes"]=use_notes_for(kind,report["use_notes"])
        if "reading" in report:
            from supplier_interpretation import validate_envelope
            validate_envelope(report["reading"])
        if "supplier_note" in report:
            note=report["supplier_note"]
            require(isinstance(note,str) and len(note)<=2000 and all(c.isprintable() or c in "\n\r\t" for c in note),"报告解读备注最多 2000 字")
        require(all(isinstance(value,str) and len(value)<=limits[key] and (not value or value.isprintable())
                    for key,value in report.items() if key in limits), "材料草稿的报告字段无效")
        if "sample_proof" in report:
            proof=report["sample_proof"]
            require(kind=="TEST" and report.get("sample") and len(proof)==64 and
                    all(ch in "0123456789abcdef" for ch in proof), "材料草稿的样品确认无效")
    form=dict(tests=tests,claims=claims,reports=reports)
    if "supplemental_values" in raw:
        from supplemental_results import values_for
        supplied=raw["supplemental_values"]
        require(isinstance(supplied,dict),"附加报告检测值格式无效")
        form["supplemental_values"]={kind:values_for(kind,values) for kind,values in supplied.items()}
    if "supplemental_origins" in raw:
        from supplemental_results import KEYS
        origins=raw["supplemental_origins"]
        require(isinstance(origins,dict) and origins.keys()<=form.get("supplemental_values",{}).keys(),
                "附加报告草稿检测值来源无效")
        for kind,markers in origins.items():
            require(isinstance(markers,dict) and markers.keys()<=KEYS[kind]
                    and all(source=="manual" or (source=="unknown" and key in form["supplemental_values"][kind])
                            for key,source in markers.items()),"附加报告草稿检测值来源无效")
        form["supplemental_origins"]=origins
    if "cr6_unit" in raw:
        require(raw["cr6_unit"] in ("ppm","µg/cm²"),"六价铬单位无效")
        form["cr6_unit"]=raw["cr6_unit"]
    if "claim_details" in raw:
        details=raw["claim_details"]
        require(isinstance(details,dict) and set(details)<=set(ROHS_KEYS) and len(js(details))<=20000
                and all(isinstance(v,dict) and set(v)<={"basis","rationale","customer","customer_acceptance","expires"}
                        and all(isinstance(value,dict) if key=="basis" else isinstance(value,str)
                                for key,value in v.items()) for v in details.values()),"豁免申报草稿无效")
        form["claim_details"]=details
    if "correction_note" in raw:
        require(isinstance(raw["correction_note"],str) and len(raw["correction_note"])<=2000,"整改说明过长")
        form["correction_note"]=raw["correction_note"]
    if "edited_tests" in raw:
        edited=raw["edited_tests"]
        require(isinstance(edited,list) and len(edited)<=len(ROHS_KEYS)
                and all(isinstance(key,str) and key in tests for key in edited), "材料草稿的检测项目无效")
        form["edited_tests"]=list(dict.fromkeys(edited))
    if "bulk_nd" in raw:
        marked=raw["bulk_nd"]
        require(isinstance(marked,list) and len(marked)<=len(ROHS_KEYS)
                and all(isinstance(key,str) and tests.get(key)=="ND" and key not in form.get("edited_tests",[]) for key in marked),
                "批量填写 ND 的项目与草稿读数不一致")
        form["bulk_nd"]=list(dict.fromkeys(marked))
    if "raw_material_change" in raw:
        require(type(raw["raw_material_change"]) is bool,"材料草稿的原材料变更标志无效")
        form["raw_material_change"]=raw["raw_material_change"]
    if "components" in raw:
        components=raw["components"]
        fields={"cas":1000,"percent":100,"remark":500,"name":180,"original_content":1000,"original_name":180,"original_sha":64}
        require(isinstance(components,list) and len(components)<=2000,"材料草稿成分最多 2000 项")
        for row in components:
            require(isinstance(row,dict) and set(row)<=fields.keys()|{"from_draft"} and
                    all(type(value) is bool if key=="from_draft" else
                        isinstance(value,str) and len(value)<=fields[key] and (not value or value.isprintable())
                        for key,value in row.items())
                    and ("original_sha" not in row or re.fullmatch(r"[0-9a-f]{64}",row["original_sha"])),"材料草稿成分格式无效")
        form["components"]=components
    return form


def load_draft_form(db, material):
    record = one(db,"select fields from material_draft_form where material=? and revision=?",material["id"],material["revision"])
    return json.loads(record["fields"]) if record else None


def check_draft_components(db,material,draft_rows):
    """Direct submission must account for raw rows that did not become declared components."""
    from workflow import cas_ok
    amounts=Counter()
    for index,row in enumerate(draft_rows,1):
        prefix=f"均质材料成分第 {index} 行："
        cas=row.get("cas","").strip()
        require(cas=="/" or cas_ok(cas),prefix+"请选择有效的 CAS 号")
        require(cas=="/" or cas not in amounts,prefix+"CAS 号 "+cas+" 重复，请合并或更正")
        require(cas!="/" or row.get("remark","").strip(),prefix+"请填写其他成分备注")
        try:
            percent=Decimal(row.get("percent",""))
        except InvalidOperation:
            raise ValueError(prefix+"请填写成分百分比") from None
        require(percent.is_finite() and 0<=percent<=100,prefix+"成分百分比须为 0 至 100")
        amounts[cas]+=percent*10000
    declared={r["cas"]:Decimal(str(r["ppm"])) for r in rows(db,
              "select cas,ppm from composition where material=? and revision=?",material["id"],material["revision"])}
    require(dict(amounts)==declared,"草稿成分与申报明细不一致，请打开草稿核对各行后提交")


def draft_token(db,material):
    from material_intake import file_history
    from workflow import material_review_token
    return hashlib.sha256(js([material_review_token(db,material),load_draft_form(db,material),
                              file_history(db,material["id"])]).encode()).hexdigest()


def supplier_draft_attachment(db, material, kind, user):
    require(user["role"]=="supplier" and kind in REPORT_KINDS,"草稿附件不可用")
    current = get_material(db,material,user,draft=True)
    form = load_draft_form(db,current) or {}
    file = form.get("_files",{}).get(kind)
    require(file,"草稿附件不存在")
    return file,form.get("reports",{}).get(kind,{})


def stage_draft_attachments(db, payload, staged, reports, actor, *, validated_pdfs=None):
    from supplier_draft import decode_pdf

    uploads, removals = payload.get("draft_uploads",[]), payload.get("draft_remove_files",[])
    require(isinstance(uploads,list) and len(uploads)<=len(REPORT_KINDS)
            and isinstance(removals,list) and len(removals)<=len(REPORT_KINDS)
            and all(isinstance(kind,str) and kind in REPORT_KINDS for kind in removals),"草稿附件格式无效")
    require(all(isinstance(upload,dict) and set(upload) in ({"kind","filename","data"},{"kind","staged_pdf"})
                and upload["kind"] in REPORT_KINDS for upload in uploads),"草稿附件格式无效")
    kinds = [upload["kind"] for upload in uploads]
    require(len(set(kinds))==len(kinds) and not set(kinds).intersection(set(removals)|reports),"草稿附件类别重复")
    staged={kind:file for kind,file in staged.items() if kind not in removals and kind not in reports}
    for upload in uploads:
        if "staged_pdf" in upload:
            from material_intake import staged_pdf
            staged[upload["kind"]]=staged_pdf(db,actor,upload["staged_pdf"])
            continue
        filename=string(upload,"filename")
        require(filename.isprintable() and filename.lower().endswith(".pdf"),"仅接受文件名有效的 PDF 原件")
        data=decode_pdf(upload["data"])
        digest=hashlib.sha256(data).hexdigest()
        if not (validated_pdfs and digest in validated_pdfs):
            require(validate_pdf(data),"PDF 原件损坏、需要打开密码或无法读取，请检查后重传")
        staged[upload["kind"]]={"filename":filename,"sha":store_file(db,data)}
    return staged


def amend_draft_rohs(db, current, correction, actor, *, linked_submission=False):
    material, revision = current["id"], current["revision"]
    require(isinstance(correction,dict) and set(correction)=={"evidence_id","source_sha","values","exemptions"},
            "RoHS 检测结果修正格式无效")
    report = latest(db,material,revision).get("TEST")
    require(report and type(correction["evidence_id"]) is int and report["id"]==correction["evidence_id"]
            and report["sha"] and report["sha"]==correction["source_sha"],
            "已保存的 RoHS 原件已变更，请重新打开档案核对")
    previous_values=json.loads(report["values_json"] or "{}")
    values=readings(correction["values"],"test")
    if values!=previous_values:
        require(current["state"]=="DRAFT" and not linked_submission,
                "材料或关联任务正在审核中，请等待退回或撤回后再更新 RoHS 检测结果")
        values=fixed_rohs(values,current["class"],all_ten=True)
    evidence_bytes(db,report["id"])
    previous = {row["substance"]:row for row in rows(db,"select substance,code,description from evidence_exemption where evidence_id=?",report["id"])}
    save_exemptions(db,report["id"],values,correction["exemptions"],current["class"],previous)
    db.execute("update evidence set values_json=? where id=?", (js(values),report["id"]))
    audit(db,actor,"修正草稿 RoHS 结果",{"material":material,"revision":revision,"evidence":report["id"],
          "previous_values":previous_values,
          "previous_exemptions":{key:clause["code"] for key,clause in previous.items()},
          "values":values,"exemptions":correction["exemptions"]})


def amend_draft_report(db, current, correction, actor):
    """Correct metadata or supplemental readings in a draft revision while retaining its stored original."""
    fields = {"kind", "evidence_id", "source_sha", "number", "issued", "expires", "issuer", "conclusion","supplier_note","use_notes","values"}
    require(isinstance(correction,dict) and set(correction) <= fields
            and correction.get("kind") in REPORT_KINDS and type(correction.get("evidence_id")) is int,
            "报告草稿信息格式无效")
    material, revision, kind = current["id"], current["revision"], correction["kind"]
    notes_only=kind=="REACH" and set(correction)=={"kind","source_sha","evidence_id","use_notes"}
    values_only=kind in ("HALOGEN","REACH") and set(correction) <= {"kind","source_sha","evidence_id","values","use_notes"} and "values" in correction
    require(notes_only or current["state"]=="DRAFT",
            "当前状态不可直接修改报告信息，请等待退回草稿或上传对应 PDF 原件。")
    report = latest(db,material,revision).get(kind)
    require(report and report["id"]==correction["evidence_id"] and report["sha"]
            and report["sha"]==correction.get("source_sha"),"已保存的报告原件已变更，请重新打开档案核对")
    evidence_bytes(db,report["id"])
    current_values = json.loads(report["values_json"] or "{}")
    if "values" in correction:
        require(kind in ("HALOGEN","REACH") and current["state"]=="DRAFT",
                "仅可在草稿状态下修正卤素或 REACH 报告的检测值")
        from supplemental_results import values_for
        updated_values = values_for(kind, correction["values"])
        if updated_values != current_values:
            db.execute("update evidence set values_json=? where id=?", (js(updated_values), report["id"]))
            audit(db, actor, "修正草稿附加报告结果", {"material":material,"revision":revision,"evidence":report["id"],
                  "kind":kind,"before":current_values,"after":updated_values})
            current_values = updated_values
    if "use_notes" in correction:
        from supplemental_results import read_use_notes, use_notes_for, save_use_notes
        notes=use_notes_for(kind,correction["use_notes"],current_values)
        previous_notes=read_use_notes(db,report["id"])
        if notes!=previous_notes:
            save_use_notes(db,report["id"],notes)
            audit(db,actor,"修正 REACH 物质用途备注",dict(material=material,revision=revision,
                    evidence=report["id"],before=previous_notes,after=notes))
        if notes_only:
            return
    if values_only:
        return
    issued = day(string(correction,"issued"))
    if "supplier_note" in correction:
        from supplier_interpretation import save
        save(db,report,correction["supplier_note"],None,None)
    cap = max_expiry(kind,issued) if kind in REPORT_YEARS else None
    expires = day(string(correction,"expires")) if correction.get("expires") else cap
    from supplier_interpretation import read_saved,check_source_expiry
    if saved_reading:=read_saved(db,report["id"]):
        check_source_expiry({"issued":issued,"expires":expires},saved_reading)
    require(issued<=date.today().isoformat() and (expires is None or issued<=expires)
            and (not cap or expires<=cap),"请核对报告的生效日期和有效期")
    if kind in LAB_REPORT_LABELS:
        require(expires >= date.today().isoformat(), f"{LAB_REPORT_LABELS[kind]}已过期，请上传有效的报告原件")
    # Keep the selected original current under latest()'s ordering by date and id.
    superseding = one(db,"""select id from evidence where material=? and revision=? and kind=? and id<>?
                            and not exists(select 1 from evidence_superseded s where s.evidence_id=evidence.id)
                            and (issued>? or (issued=? and id>?)) limit 1""",
                      material,revision,kind,report["id"],issued,issued,report["id"])
    require(not superseding,"这个生效日期会使另一份报告成为本版的送审原件。请核对两份报告的日期，确认本次要提交的原件。")
    number_value = report["number"] if kind=="MSDS" else string(correction,"number")
    require(not one(db,"select id from evidence where material=? and revision=? and kind=? and number=? and id<>?",
                    material,revision,kind,number_value,report["id"]),"本版本已保存该报告编号")
    previous = one(db,"select issuer,conclusion from report_metadata where evidence_id=?",report["id"]) or {}
    metadata = {}
    for key, limit in (("issuer",200),("conclusion",500)):
        value = correction.get(key,previous.get(key,""))
        require(isinstance(value,str) and len(value.strip())<=limit and (not value.strip() or value.strip().isprintable()),
                "请填写有效的检测机构或报告结论")
        metadata[key] = value.strip()
    require(kind not in ("TEST","MSDS") or not metadata["conclusion"],"RoHS 和 MSDS 请按项目填写")
    db.execute("update evidence set number=?,issued=?,expires=? where id=?",(number_value,issued,expires,report["id"]))
    if number_value != report["number"] or issued != report["issued"]:
        db.execute("""delete from evidence_stamp_confirmation
                      where evidence_id=? and sha=? and actor='GPM自动审核'""", (report["id"], report["sha"]))
    db.execute("""insert into report_metadata(evidence_id,issuer,conclusion) values(?,?,?)
                   on conflict(evidence_id) do update set issuer=excluded.issuer,conclusion=excluded.conclusion""",
               (report["id"],metadata["issuer"],metadata["conclusion"]))
    audit(db,actor,"修正草稿报告信息",{"material":material,"revision":revision,"evidence":report["id"],"kind":kind,
           "before":{key:report[key] for key in ("number","issued","expires")}|previous,
           "after":{"number":number_value,"issued":issued,"expires":expires}|metadata})


def save_packet(db, payload, user):
    require(user["role"] in ("supplier", "reviewer"), "需要供应商或内部审核权限")
    request_id = string(payload, "request_id")
    digest = hashlib.sha256(js(payload).encode()).hexdigest()
    saved = one(db, "select fingerprint,result from request_receipt where actor=? and request_id=?", user["name"], request_id)
    if saved:
        require(saved["fingerprint"] == digest, "同一提交编号对应不同内容，请重新提交")
        return json.loads(saved["result"])
    generated = payload.get("material") in (None,"")
    material = "" if generated else string(payload,"material")
    submit = payload.get("submit", False)
    require(type(submit) is bool, "请明确是否提交审核")
    if user["role"]=="supplier":
        require("claim_update" not in payload and not (isinstance(payload.get("draft_fields"),dict)
                and "claim_details" in payload["draft_fields"]), "供应商只需选择物质的豁免条款，审核依据由员工维护")
    form = draft_form(payload["draft_fields"]) if "draft_fields" in payload else None
    basics = {key:payload[key] for key in ("name","class","model","maker","supplier") if key in payload}
    if user["role"]=="supplier":
        basics.setdefault("supplier",user["supplier"])
    if "color" in payload:
        basics["color"]=payload["color"]
    basics["material"]=material
    basics["raw_material_change"]=payload.get("raw_material_change",False)
    if "task" in payload:
        task_id = payload["task"]
        require(type(task_id) is int and task_id>0, "任务编号无效")
        task = one(db,"select item,supplier,state,received,kind from task where id=?",task_id)
        require(task and task["supplier"]==basics.get("supplier") and task["item"]==payload.get("item")
                and task["state"]=="OPEN" and task["received"] and task["kind"]!="环保调查",
                "资料须对应已签收的同一供应商物料认证任务")
    if "draft_token" in payload:
        require(not generated and draft_token(db,get_material(db,material,user,draft=True))==payload["draft_token"],
                "材料草稿已由其他窗口更新，请重新打开档案核对")
    saved_basics=apply(db, "material", basics, user, partial_material=user["role"]=="supplier" and not submit)
    if generated:
        material=saved_basics["material"]
    current = get_material(db, material, user, draft=True)
    if "revision" in payload:
        require(type(payload["revision"]) is int and payload["revision"] == current["revision"],
                "材料版本已变更，请重新打开档案")
    previous_form = load_draft_form(db,current) if not generated else None
    if form and user["role"]=="supplier":
        preserved={}
        if not submit and not generated and any(form["claims"].values()):
            previous_report=latest(db,material,current["revision"]).get("TEST")
            if previous_report:
                preserved={r["substance"]:r["code"] for r in rows(db,"select substance,code from evidence_exemption where evidence_id=?",previous_report["id"])}
            preserved.update((previous_form or {}).get("claims",{}))
        for substance,code in form["claims"].items():
            if code and code!=preserved.get(substance):
                selectable_clause(db,substance,code,current["class"])
    stored_draft_files = (previous_form or {}).get("_files",{})
    staged = stored_draft_files
    components = payload.get("components")
    require(isinstance(components, list) and len(components)<=2000, "请填写成分列表，每份档案最多 2000 项")
    require(all(isinstance(c, dict) for c in components), "成分格式错误")
    def component_amount(c,prefix):
        if "percent" not in c:
            return number(c.get("ppm"),ceiling=1e6)
        raw = c["percent"]
        require(not isinstance(raw,bool) and isinstance(raw,(str,int,float)) and len(str(raw))<=100,
                prefix+"成分百分比须为 0 至 100 的数值")
        try:
            percent = Decimal(str(raw))
        except InvalidOperation:
            raise ValueError(prefix+"成分百分比须为有效数字") from None
        require(percent.is_finite() and 0 <= percent <= 100, prefix+"成分百分比须在 0 至 100 之间")
        value=percent * 10000
        require(Decimal(str(float(value))) == value, prefix+"成分百分比精度超出可保存范围")
        return float(value)
    ordinary=[]
    other=[]
    for index,entry in enumerate(components,1):
        prefix=f"均质材料成分第 {index} 行："
        cas=entry.get("cas","")
        require(isinstance(cas,str) and 0<len(cas.strip())<=1000,prefix+"请选择成分的 CAS 号")
        cas=cas.strip()
        amount=component_amount(entry,prefix)
        if cas=="/":
            other.append({**entry,"ppm":amount})
        else:
            ordinary.append((cas,amount))
    ids=[cas for cas,_ in ordinary]
    draft_rows=form.get("components") if form is not None and not submit and user["role"]=="supplier" else None
    duplicates=[cas for cas,count in Counter(ids).items() if count>1]
    total=sum(Decimal(str(ppm)) for _,ppm in ordinary)+sum(Decimal(str(row["ppm"])) for row in other)
    if draft_rows and (duplicates or total>1_000_000):
        # Keep every editable row in draft_fields. A conflicting declaration cannot be assessed.
        ordinary,other,ids=[],[],[]
    else:
        require(not duplicates,"均质材料成分的 CAS 号重复："+"、".join(duplicates)+"，请合并或更正对应行")
        require(total<=1_000_000,"成分总量超过 100%")
    if other:
        ids.append("/")
    for start in range(0,len(ids),400):
        batch = ids[start:start+400]
        markers = ",".join("?" for _ in batch)
        known = {row["cas"] for row in rows(db,f"select cas from chemical where cas in ({markers})",*batch)}
        missing = set(batch)-known
        require(not missing,"CAS 字典缺少以下物质："+"、".join(sorted(missing)[:10]))
    # Split is complete and validated before replacing the current draft rows.
    db.execute("delete from composition where material=? and revision=?", (material, current["revision"]))
    db.executemany("insert into composition values(?,?,?,?)",
                   [(material,current["revision"],cas,ppm) for cas,ppm in ordinary])
    replace_other_components(db,material,current["revision"],other,(generated and user["role"]=="supplier") or user.get("require_rohs10"))
    if submit and form is not None and "components" in form:
        check_draft_components(db,current,form["components"])
    audit(db,user["name"],"composition",{"material":material,"revision":current["revision"],"count":len(components)})
    reports = payload.get("reports", [])
    require(isinstance(reports, list) and len(reports) <= len(REPORT_KINDS), "每种报告可提交一份")
    require(all(isinstance(report,dict) and report.get("kind") in REPORT_KINDS for report in reports),
            "报告类型或字段格式错误")
    require(len({r.get("kind") for r in reports}) == len(reports), "报告类型重复")
    report_kinds={report["kind"] for report in reports}
    if "draft_remove_files" in payload and submit:
        removals=payload["draft_remove_files"]
        require(user["role"]=="supplier" and isinstance(removals,list) and len(removals)<=len(REPORT_KINDS)
                and all(isinstance(kind,str) and kind in staged for kind in removals),"草稿附件格式无效")
        staged={kind:file for kind,file in staged.items() if kind not in removals}
    if "draft_uploads" in payload or ("draft_remove_files" in payload and not submit):
        require(user["role"]=="supplier" and not submit and form is not None,"仅供应商保存草稿时可上传暂存附件")
        staged=stage_draft_attachments(db,payload,staged,report_kinds,user["name"],
                                       validated_pdfs=user.get("_validated_pdfs"))
    elif not submit:
        staged={kind:file for kind,file in staged.items() if kind not in report_kinds}
    if form:
        for kind,fields in form["reports"].items():
            if fields.get("reading") is not None:
                verify_reading=user.get("verify_supplier_reading")
                require(callable(verify_reading),"请重新识别当前报告")
                summary=verify_reading(fields["reading"])
                file=staged.get(kind) or latest(db,material,current["revision"]).get(kind)
                if not file and kind in report_kinds:
                    # The same request may save a complete evidence object instead of a staged PDF.
                    reported=next(entry for entry in reports if entry["kind"]==kind)
                    require(reported.get("reading")==fields["reading"],"报告原件或样品已变更，请重新识别")
                else:
                    require(file and summary.get("source_sha")==file["sha"] and summary.get("kind")==kind and
                            (kind!="TEST" or summary["sample"]==fields.get("sample","")),"报告原件或样品已变更，请重新识别")
    # Record every saved draft original, including replaced or removed uploads.
    if "draft_uploads" in payload or "draft_remove_files" in payload:
        from datetime import datetime, timezone
        for kind in REPORT_KINDS:
            prior,new=stored_draft_files.get(kind),staged.get(kind)
            if prior==new or kind in report_kinds: continue
            marker=one(db,"""select max(version) v from material_file_version where material=? and revision=?
                        and kind=? and slot='primary'""",material,current["revision"],kind)["v"] or 0
            for rec in ([prior] if prior and not marker else [])+[new or {"sha":"","filename":prior["filename"]}]:
                marker+=1
                db.execute("insert into material_file_version values(?,?,?,?,?,?,?,?,?)",
                           (material,current["revision"],kind,"primary",marker,rec["sha"],rec["filename"],
                            user["name"],datetime.now(timezone.utc).isoformat()))
    if "rohs_correction" in payload:
        require(user["role"]=="supplier" and submit and "revision" in payload and not generated
                and all(report["kind"]!="TEST" for report in reports),"仅可在提交草稿时修正同一份 RoHS 原件")
        amend_draft_rohs(db,current,payload["rohs_correction"],user["name"],linked_submission=bool(payload.get("item") or "task" in payload))
    if "claim_update" in payload:
        from material_policy import exemption_register,update_claims
        change=payload["claim_update"]
        report=latest(db,material,current["revision"]).get("TEST")
        require(submit and "rohs_correction" not in payload and "TEST" not in report_kinds and report
                and isinstance(change,dict) and change.get("evidence_id")==report["id"] and report["sha"]
                and change.get("source_sha")==report["sha"],"豁免依据所用报告已变化，请重新打开档案")
        previous=exemption_register(db,report["id"])
        selected={c["substance"]:c["code"] for c in previous}
        update_claims(db,report["id"],current,selected,change.get("details"),user["name"])
        audit(db,user["name"],"补充豁免依据",{"material":material,"revision":current["revision"],"before":previous,
                                        "after":exemption_register(db,report["id"])})
    corrections=payload.get("report_corrections",[])
    if corrections:
        require(user["role"]=="supplier" and submit and "revision" in payload and not generated,
                "仅可在提交已保存的材料草稿时修正报告信息")
        require(isinstance(corrections,list) and len(corrections)<=len(REPORT_KINDS)
                and all(isinstance(entry,dict) and isinstance(entry.get("kind"),str) for entry in corrections),
                "报告草稿信息格式无效")
        corrected_kinds={entry["kind"] for entry in corrections}
        require(len(corrected_kinds)==len(corrections) and not corrected_kinds & report_kinds,"报告类别重复")
        for correction in corrections:
            amend_draft_report(db,current,correction,user["name"])
    if "names" in payload:
        apply(db, "surveys", {"material": material, "names": payload["names"]}, user)
    if payload.get("item"):
        association = {key: payload.get(key) for key in ("item", "material", "path", "quantity", "weight", "unit")}
        association["material"]=material
        association["link_id"] = payload.get("link_id")
        association["path"] = payload.get("path", [])
        apply(db, "link", association, user)
    if submit:
        require(not staged.keys()-report_kinds,"请填写已保存草稿附件的信息，或移除该附件后提交")
    # Check survey and association fields before creating immutable file objects.
    for report in reports:
        document = {**report, "material": material}
        archived_sha = None
        if "staged_pdf" in document:
            from material_intake import staged_pdf
            require("draft_source_sha" not in document and "data" not in document,"原件来源重复")
            file=staged_pdf(db,user["name"],document.pop("staged_pdf"))
            document["filename"], archived_sha = file["filename"], file["sha"]
        from_staged = "draft_source_sha" in document
        if from_staged:
            file=staged.get(report["kind"])
            require(user["role"]=="supplier" and submit and "data" not in document
                    and file and file["sha"]==document.pop("draft_source_sha"),"草稿附件已变更，请重新打开档案核对")
            document["filename"], archived_sha = file["filename"], file["sha"]
        if report["kind"] == "TEST":
            document["values"] = fixed_rohs(report.get("values"),current["class"],
                                            all_ten=from_staged or form is not None or bool(user.get("require_rohs10")))
        reading=document.pop("reading",None)
        note=document.pop("supplier_note","")
        result=apply(db, "evidence", document, user, archived_sha=archived_sha)
        if reading is not None or note:
            from supplier_interpretation import save
            evidence=one(db,"select id,kind,sha,issued,expires from evidence where id=?",result["id"])
            save(db,evidence,note,reading,user.get("verify_supplier_reading"),sample=document.get("sample",""),submitted=submit)
    if "file_changes" in payload:
        from material_intake import apply_file_changes
        apply_file_changes(db,material,current["revision"],user["name"],payload["file_changes"])
    if submit:
        report = latest(db, material, current["revision"]).get("TEST")
        require(report, "请上传 RoHS 测试报告")
        fixed_rohs(json.loads(report["values_json"] or "{}"),current["class"])
        if previous_form:
            previous_form.pop("_files",None)
            # The submitted packet has just replaced and validated the editable composition.
            previous_form.pop("components",None)
            if "rohs_correction" in payload or any(r["kind"]=="TEST" and "exemptions" in r for r in reports):
                previous_form.pop("claims",None)
            db.execute("update material_draft_form set fields=? where material=? and revision=?",
                       (js(previous_form),material,current["revision"]))
        apply(db, "submit", {"material":material,"revision":current["revision"],
                             **({"correction_note":payload["correction_note"]} if "correction_note" in payload else {})}, user)
    elif form is not None or previous_form is not None:
        form = form if form is not None else previous_form
        form.pop("_files",None)
        if staged:
            form["_files"]=staged
        with_origin=[row for row in form.get("components",[]) if row.get("original_sha")]
        if with_origin:
            source=staged.get("MSDS") or latest(db,material,current["revision"]).get("MSDS") or {}
            for row in with_origin:
                if row["original_sha"]!=source.get("sha"):
                    for key in ("original_sha","original_name","original_content"):
                        row.pop(key,None)
        db.execute("""insert into material_draft_form(material,revision,fields) values(?,?,?)
                      on conflict(material,revision) do update set fields=excluded.fields""",
                   (material,current["revision"],js(form)))
    result = {"material":material,"state":"REVIEW" if submit else "DRAFT","revision":current["revision"],"saved":True}
    if not submit and user["role"]=="supplier" and payload.get("continue_editing") is True:
        # Return the token for this write, never for a later concurrent edit.
        from material_intake import file_history
        result.update(draft_token=draft_token(db,current),draft_files=staged)
        if payload.get("file_changes"):
            result["additional_files"]=[r for r in file_history(db,material)
                                        if r["revision"]==current["revision"] and r["slot"]!="primary"]
    db.execute("insert into request_receipt values(?,?,?,?)", (user["name"], request_id, digest, js(result)))
    return result
