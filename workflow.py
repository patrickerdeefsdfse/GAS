import hashlib
import json
import re
import sqlite3
import flow_review
from datetime import date, datetime, timezone
from decimal import Decimal
from core import (COMPANY, UNITS, assess, audit, checked_reports, control, coverage_gaps, day, event, generate_reminders, js, latest, material_rules,
                  number, one, other_component_lines, receive, record_certification, require, rows, save_assessment, standards_for, string, task_new, verdict_for)
from files import decode_report_pdf, evidence_bytes, retention_metadata, store_file, stored_file_bytes
from history import capture_link, capture_material, draft_deletion_options, record_event
from reports import LAB_REPORT_LABELS, REPORT_KINDS, REPORT_YEARS, ROHS_KEYS, document_page_count, max_expiry, rohs_not_detected, test_key, validate_pdf
from material_policy import MATERIAL_CLASSES, check_composition_total, composition_total, replace_other_components, required_results, save_other_remark, save_policy
from a17_policy import VERSION as A17_VERSION, company_standard as a17_company_standard, is_metal_plating
import a18_policy
from a17_bounds import cr6_nd_unit, nd_applications, resolve_a17_nd, same_stored_bound, validate_nd_bounds

SUPPLIER_ACTIONS = {"material","delete_material","composition","evidence","link","batch_link","submit","reconfirm_material","revise","contact","remove_contact","surveys","receive","batch_receive","preview"}
INTEGRATION_ACTIONS = {"item","relation","order","change","gate_check","bom","bom_source","supplier_sync"}
MAPPING = {"item","description","project","bom","customer","version","verdict","material","name","supplier",
           "grams","report","msds","surveys","cas","composition","test_values","material_revision","unit",
           "quantity","weight","model","maker","pfas_survey"}


def get_material(db, mid, user, draft=False):
    m = one(db, "select * from material where id=?", mid)
    require(m and m["state"] != "DELETED" and (user["role"] != "supplier" or m["supplier"] == user["supplier"]),
            "材料不存在或无权限")
    require(not draft or m["state"] == "DRAFT", "请先建立新修订或退回草稿")
    return m


def material_review_token(db, material):
    """Bind a reviewer decision to the exact submission that was opened."""
    from portal import material_submission_id

    mid, rev = material["id"], material["revision"]
    contents = {
        "material": {key:material[key] for key in ("id","revision","name","class","model","color","maker","supplier")},
        "reports": latest(db,mid,rev),
        "components": rows(db,"select cas,ppm from composition where material=? and revision=? order by cas",mid,rev),
        "other_remark": one(db,"select remark from draft_other_detail where material=? and revision=?",mid,rev),
        "report_metadata": rows(db,"""select i.evidence_id,i.issuer,i.conclusion from report_metadata i join evidence e on e.id=i.evidence_id
                              where e.material=? and e.revision=? order by e.id""",mid,rev),
        "surveys": rows(db,"select name from survey where material=? and revision=? order by name",mid,rev),
        "links": rows(db,"select * from link where material=? order by id",mid),
        "submitted_event": material_submission_id(db,mid,rev),
        "claim_reviews": rows(db,"""select c.* from rohs_claim_review c join evidence e on c.evidence_id=e.id
                where e.material=? and e.revision=? order by c.evidence_id,c.substance""",mid,rev),
    }
    if reach:=contents["reports"].get("REACH"):
        from supplemental_results import read_use_notes
        if notes:=read_use_notes(db,reach["id"]):
            contents["reach_use_notes"]=notes
    if any(part["cas"]=="/" for part in contents["components"]):
        if others:=other_component_lines(db,mid,rev):
            contents["other_components"]=others
    return hashlib.sha256(js(contents).encode("utf-8")).hexdigest()


def reconfirmation_basis(db, material, user):
    """A historical submit audit alone cannot stand in for the supplier's snapshot."""
    from flow_review_archive import _contents
    from portal import reconfirmable_submissions

    if (user["role"]!="supplier" or user["supplier"]!=material["supplier"]
            or material["state"]!="REVIEW"):
        return None
    original = reconfirmable_submissions(db,[material]).get(material["id"])
    if not original:
        return None
    # Only the opaque digest leaves the server. Never accept a snapshot from the client.
    return hashlib.sha256(js([user["name"],original,_contents(db,material)]).encode()).hexdigest()


def check_optional_reports(db, material, revision, *, submitting=False):
    required = {row["kind"] for row in rows(db,"""select distinct f.kind from material_file_version f
        where f.material=? and f.revision=? and f.slot<>'primary' and f.sha<>'' and not exists (
        select 1 from material_file_version n where n.material=f.material and n.revision=f.revision
        and n.kind=f.kind and n.slot=f.slot and n.version>f.version)""",material,revision)}
    if revision>=2:
        event_id = "material-revision:"+js([material,revision-1])
        event = one(db,"select payload from event where id=?",event_id)
        if event:
            required.add(json.loads(event["payload"]).get("report_kind"))
    today = date.today().isoformat()
    reports = latest(db, material, revision)
    for kind,label in (("HALOGEN","卤素报告"),("REACH","REACH 报告")):
        report = reports.get(kind)
        if report or kind in required:
            require(report and report["issued"] and report["issued"]<=today
                    and (not report["expires"] or report["expires"]>=today),"请上传有效的"+label+"主件")
            evidence_bytes(db,report["id"])
            if submitting and kind=="REACH":
                from supplemental_results import require_use_notes
                require_use_notes(db,report)


def owned(supplier, user):
    require(user["role"] != "supplier" or supplier == user["supplier"], "超出供应商范围")
    return supplier


def cas_ok(s):
    if not re.fullmatch(r"[1-9]\d{1,6}-\d{2}-\d",s):
        return False
    digits = s.replace("-","")
    return sum(i*int(c) for i,c in enumerate(reversed(digits[:-1]),1)) % 10 == int(digits[-1])


def readings(raw, path, allow_blank=False):
    require(isinstance(raw, dict), "检测结果或成分须按物质填写 ppm 数值")
    result = {}
    for name, value in raw.items():
        require(isinstance(name, str) and name.strip(), "物质名称不能为空")
        key = name.strip()
        if path == "test":
            key = test_key(key)
        require(key not in result, "物质重复：" + key)
        if path == "composition":
            require(key == "/" or cas_ok(key), "成分应填写有效 CAS 号：" + key)
        if allow_blank and (value is None or value == ""):
            continue
        if path=="test" and rohs_not_detected(key,value):
            require(len(value.strip())<=80,"检测结果文字过长")
            result[key] = "ND" if value.strip().upper()=="ND" else value.strip()
            continue
        if key=="Cr6+" and path=="test" and isinstance(value,str) and value.endswith(" µg/cm²"):
            amount=value.removesuffix(" µg/cm²").strip().upper()
            if amount not in ("ND","NA"):
                number(amount,ceiling=1e6)
                require(len(amount)<=80,"六价铬面积读数过长")
            result[key]=amount+" µg/cm²"
            continue
        if path == "test" and isinstance(value, str) and value.strip().upper() in ("ND", "NA"):
            result[key] = value.strip().upper()
            continue
        result[key] = number(value, ceiling=1e6)
    return result


def preview(db, d, user):
    require(user["role"] in ("reviewer", "supplier"), "此账号无填报预判权限")
    mid = string(d, "material") if d.get("material") or user["role"]!="supplier" else None
    material = one(db, "select id,class,supplier,state,revision from material where id=?", mid) if mid else None
    if material:
        require(material["state"]!="DELETED", "材料不存在或无权限")
        owned(material["supplier"], user)
        material_class = material["class"]
        if material["state"] == "DRAFT" and "class" in d:
            material_class = string(d, "class")
        rev = material["revision"]
    else:
        owned(string(d, "supplier"), user)
        material_class = string(d, "class")
        rev = None
    customer = string(d, "customer") if d.get("customer") else COMPANY
    path = string(d, "path")
    require(path in ("test", "composition"), "请选择检测或成分比对路径")
    values = readings(d.get("values"), path, allow_blank=True)
    rules, versions, gaps = standards_for(db, customer)
    deferred=versions.get(COMPANY) in a18_policy.CONTROLLED_VERSIONS
    if deferred:
        rules=[entry for entry in rules if entry[0]!=COMPANY]
        versions={key:value for key,value in versions.items() if key!=COMPANY}
    details = material_rules(rules, material_class, {path: values}, {}, mid, rev)
    coverage=coverage_gaps(rules,material_class,details,customer,path)
    if deferred:
        coverage=[gap for gap in coverage if gap!="此材质及判定路径缺少适用的公司标准"]
    gaps.extend(coverage)
    if path == "composition" and sum(Decimal(str(v)) for v in values.values()) > 1_000_000:
        gaps.append("成分总量超过 100%，请核对单位或录入值")
    return dict(material=mid, revision=rev, customer=customer, path=path, versions=versions,
                details=details, gaps=gaps, verdict=verdict_for(details, gaps), preliminary=True)


def record_a17_review(db, m, data, actor, reports, key, *, page_counts=None):
    rules,versions,gaps=standards_for(db,data.get("customer") or COMPANY)
    version=versions.get(COMPANY)
    require(version in a18_policy.CONTROLLED_VERSIONS,"请重新读取当前物料认证标准")
    require(not gaps,"；".join(gaps))
    note=data.get("a17_review_note")
    require(isinstance(note,str) and 0<len(note.strip())<=2000
            and all(c.isprintable() or c in "\r\n\t" for c in note),
            f"请填写 {version} 专项复核依据（报告编号、页码或受控记录，最多 2000 字）")
    mid,rev=m["id"],m["revision"]
    application=data.get("a17_application")
    uses=a18_policy.applications_for(m["class"]) if version==a18_policy.VERSION else ("普通","包装","电池")
    require(application in uses,"请依据原件确认材料用途；用途待核实不能通过")
    report=reports["TEST"]
    values=json.loads(report["values_json"])
    raw_bounds=data.get("a17_nd_bounds",{})
    require(isinstance(raw_bounds,dict),"请按检测项目填写 ND 检出限及原件页码")
    cr6=values.get("Cr6+")
    if version==A17_VERSION and application=="普通" and is_metal_plating(m["class"]) and isinstance(cr6,str) and cr6.endswith(" µg/cm²"):
        amount=cr6.split()[0]
        if amount.upper() not in ("ND","NA","NEGATIVE"):
            require(Decimal(amount)<=Decimal("0.1"),"金属镀层六价铬超过 A17 表一的面积限值 0.1 µg/cm²")
    unit=cr6_nd_unit(db,report,values)
    applications,unit_notes=nd_applications(rules,m["class"],values,unit)
    require(not unit_notes[application],"；".join(unit_notes[application]))
    eligible=set(applications[application])
    prior=one(db,"""select reviewer,note,application,nd_bounds,scope_checks from task_a17_review where
              task_id=? and round_token=? and customer=? and material=? and revision=? and report_sha=? and standard_version=?""",
              *key,mid,rev,report["sha"],version)
    stored=json.loads(prior["nd_bounds"]) if prior else {}
    inactive=set(raw_bounds)-eligible
    require(all(same_stored_bound(stored.get(k),raw_bounds[k]) for k in inactive),
            "当前用途和材料类别不使用这些项目的 ppm 检出限："+"、".join(sorted(map(str,inactive))))
    supplied={k:v for k,v in raw_bounds.items() if k in eligible}
    def pages_of(eid):
        if page_counts is not None and eid in page_counts:
            return page_counts[eid]
        return document_page_count(evidence_bytes(db,eid))
    page_count=pages_of(report["id"]) if supplied else None
    bounds=validate_nd_bounds(supplied,values,page_count=page_count,chromium_unit=unit)
    if unit=="ppm" and "Cr6+" in bounds and stored.get("Cr6+",{}).get("unit")=="ppm":
        bounds["Cr6+"]["unit"]="ppm"
    parts={r["cas"]:r["ppm"] for r in rows(db,"select cas,ppm from composition where material=? and revision=?",mid,rev)}
    from rohs_qualifiers import verified_qualifiers
    details=material_rules(rules,m["class"],{"test":values,"composition":parts},
                           {"test":report,"composition":reports["MSDS"]},mid,rev,a17_application=application,
                           confirmed=verified_qualifiers(db,report,values,m["class"]))
    scope_proofs={}
    if version==a18_policy.VERSION:
        scope_proofs=a18_policy.check_scope_proofs(data.get("scope_checks",{}),a18_policy.required_scopes(details),reports,
                                                  pages_of)
        for row in details:
            required=row.get("required_scopes")
            if required and all(s["key"] in scope_proofs for s in required):
                row["verdict"]="PASS"
    require(any(row["source"]==COMPANY and row["version"]==version and row["path"]=="test" for row in details),
            f"现有材料分类和用途无法对应到 {version} 判据，请核实实际用途或由供应商修正均质材料分类后提交")
    resolve_a17_nd(details,values,bounds,chromium_unit=unit)
    if version==a18_policy.VERSION:
        from core import _link_usage
        links=rows(db,"""select l.* from link l join task t on t.item=l.item where t.id=?
                         and l.material=? and l.valid_revision=?""",key[0],mid,rev)
        paths=[{step["name"].strip() for step in (_link_usage(link)[0] or [])} | {application} for link in links]
        a18_policy.apply_documented_exemptions(db,details,report,m["class"],application,key[2],use_paths=paths)
    failed=[", ".join(row["substances"]) for row in details if row["verdict"]=="FAIL"]
    require(not failed,"已录数值超出适用标准，无法确认通过："+"、".join(failed))
    unresolved=[", ".join(row["substances"]) for row in details
                if row["source"]==COMPANY and row["verdict"]=="PENDING"]
    require(not unresolved,f"适用的 {version} 检测项目缺少足以判定的证据："+ "、".join(unresolved)
            +("。请核对未填项目、NA 或组合限值所需的原件依据。" if version==a18_policy.VERSION else
              "。ND 请补充原件的检出限及页码；NA、缺值或检出限过高请补充适用报告。"))
    # Preserve prior evidence which the current use cannot edit. Only this use's supplied
    # evidence was evaluated above; changing use is not an implicit attestation.
    bounds={**{k:v for k,v in stored.items() if k not in eligible},**bounds}
    if (prior and prior["reviewer"]==actor and prior["application"]==application and prior["note"]==note.strip()
            and stored==bounds and json.loads(prior["scope_checks"])==scope_proofs):
        return
    if not prior:
        superseded=one(db,"select * from task_a17_review where task_id=? and round_token=? and customer=? and material=? and standard_version<>?",
                       *key,mid,version)
        if superseded:
            audit(db,actor,"标准换版前复核留档",superseded)
    db.execute("""insert into task_a17_review(task_id,round_token,customer,material,revision,reviewer,reviewed_at,note,application,report_sha,nd_bounds,standard_version,scope_checks)
                  values(?,?,?,?,?,?,?,?,?,?,?,?,?) on conflict(task_id,round_token,customer,material) do update set
                  revision=excluded.revision,reviewer=excluded.reviewer,reviewed_at=excluded.reviewed_at,note=excluded.note,
                  application=excluded.application,report_sha=excluded.report_sha,nd_bounds=excluded.nd_bounds,
                  standard_version=excluded.standard_version,scope_checks=excluded.scope_checks""",
               (*key,mid,rev,actor,datetime.now(timezone.utc).isoformat(timespec="seconds"),note.strip(),application,report["sha"],js(bounds),version,js(scope_proofs)))
    db.execute("delete from task_first_stage_approval where task_id=? and round_token=? and customer=?",key)
    db.execute("delete from task_material_decision where task_id=? and round_token=? and customer=? and material=?",(*key,mid))


def next_material_revision(db,material,published_revision):
    abandoned=one(db,"""select max(revision) as revision from discarded_material_revision
                        where material=? and published_revision=?""",material,published_revision)
    return (abandoned["revision"] or published_revision)+1


def restore_revision_links(db,material,discarded,published,actor):
    event_id="material-revision:"+js([material,discarded-1])
    record=one(db,"select payload from event where id=?",event_id)
    event=json.loads(record["payload"]) if record else {}
    if event.get("before",{}).get("revision")!=published or event.get("after",{}).get("revision")!=discarded:
        return
    # Older events have no lower bound. Their source revision could open only one update.
    first=event.get("link_history_start",0)
    for entry in rows(db,"""select h.link_id,h.before_json,h.after_json from link_history h
              join link l on l.id=h.link_id and l.material=h.material
              where h.material=? and h.id>? and h.action='材料修订待重认' and l.valid_revision=?
              and not exists(select 1 from link_history n where n.material=h.material and n.link_id=h.link_id and n.id>h.id)""",
              material,first,-published):
        current=one(db,"select * from link where id=?",entry["link_id"])
        before=json.loads(entry["before_json"])
        if current!=json.loads(entry["after_json"]):
            continue
        db.execute("update link set valid_revision=? where id=?",(before["valid_revision"],entry["link_id"]))
        capture_link(db,entry["link_id"],current,actor,"撤销草稿恢复原关联")


def supplier_revision(db, m, d, actor):
    mid, old_rev = m["id"], m["revision"]
    report_kind = d.get("report_kind")
    require(report_kind is None or report_kind in REPORT_KINDS, "请选择需要更新的报告类型")
    # The client may supply the published revision to make a delayed replay safe after re-approval.
    expected = d.get("revision")
    if expected is not None:
        require(isinstance(expected, int) and not isinstance(expected, bool) and expected > 0,
                "需提供有效的原材料修订号")
    else:
        if m["state"] == "DRAFT" and old_rev>1:
            source=one(db,"select max(revision) as revision from material_revision where material=? and revision<?",mid,old_rev)
            expected=source["revision"] or old_rev-1
        else:
            expected=old_rev
    # Keep abandoned revisions reserved: their evidence, review history and receipts remain immutable.
    new_rev=next_material_revision(db,mid,expected)
    if "next_revision" in d or new_rev!=expected+1:
        require(type(d.get("next_revision")) is int and d["next_revision"]==new_rev,
                "材料草稿已变化，请重新打开档案后发起更新")
    eid = "material-revision:" + js([mid, new_rev-1])
    previous = one(db, "select result,payload from event where id=?", eid)
    if previous:
        original=json.loads(previous["payload"])
        require(original["before"]["revision"]==expected,"更新所依据的材料版本已变化，请重新打开档案")
        if report_kind is not None:
            require(original.get("report_kind")==report_kind,
                    "已发起另一种材料更新，请打开当前草稿核对")
        return json.loads(previous["result"])
    require(m["state"] == "PUBLISHED" and expected == old_rev, "只可从当前已发布修订重新发起认证")
    capture_material(db,mid,actor,"修订前存档")
    updated = db.execute("""update material set state='DRAFT',revision=?
                            where id=? and state='PUBLISHED' and revision=?""", (new_rev, mid, old_rev))
    require(updated.rowcount == 1, "材料状态已变更，请刷新档案")
    if report_kind:
        db.execute("""insert into composition(material,revision,cas,ppm)
                      select material,?,cas,ppm from composition where material=? and revision=?""", (new_rev, mid, old_rev))
        db.execute("""insert into composition_other_line(material,revision,line_no,name,ppm,remark)
                      select material,?,line_no,name,ppm,remark from composition_other_line where material=? and revision=?""",
                   (new_rev,mid,old_rev))
        db.execute("""insert into draft_other_detail(material,revision,remark)
                      select material,?,remark from draft_other_detail where material=? and revision=?""", (new_rev, mid, old_rev))
        db.execute("""insert into survey(material,revision,name)
                      select material,?,name from survey where material=? and revision=?""", (new_rev, mid, old_rev))
        today = date.today().isoformat()
        for kind, report in latest(db, mid, old_rev).items():
            if kind == report_kind or kind not in REPORT_KINDS or not report["issued"]:
                continue
            expires = report["expires"]
            if report["issued"] > today or (kind in REPORT_YEARS and not expires) or (expires and today > expires):
                continue
            if kind == "TEST":
                try:
                    keys=set(readings(json.loads(report["values_json"] or "{}"), "test"))
                    complete = set(required_results(m["class"])) <= keys <= set(ROHS_KEYS)
                except (TypeError, ValueError):
                    complete = False
                if not complete:
                    continue
            copied=db.execute("""insert into evidence(material,revision,kind,number,issued,expires,filename,sha,data,values_json)
                          select material,?,kind,number,issued,expires,filename,sha,data,values_json
                          from evidence where id=?""", (new_rev, report["id"]))
            db.execute("""insert into report_metadata(evidence_id,issuer,conclusion)
                          select ?,issuer,conclusion from report_metadata where evidence_id=?""",(copied.lastrowid,report["id"]))
            if kind=="REACH":
                db.execute("""insert into evidence_reach_use(evidence_id,use_notes)
                              select ?,use_notes from evidence_reach_use where evidence_id=?""",
                           (copied.lastrowid,report["id"]))
            db.execute("""insert into supplier_report_reading(evidence_id,summary_json,supplier_note)
                          select ?,summary_json,supplier_note from supplier_report_reading where evidence_id=?""",
                       (copied.lastrowid, report["id"]))
            db.execute("""insert into material_file_version(material,revision,kind,slot,version,sha,filename,actor,created)
                select material,?,kind,slot,1,sha,filename,?,? from material_file_version f
                where material=? and revision=? and kind=? and slot<>'primary' and sha<>'' and not exists
                (select 1 from material_file_version n where n.material=f.material and n.revision=f.revision
                 and n.kind=f.kind and n.slot=f.slot and n.version>f.version)""",
                (new_rev,actor,datetime.now(timezone.utc).isoformat(),mid,old_rev,kind))
            if kind=="TEST":
                db.execute("""insert into evidence_sample(evidence_id,sample)
                           select ?,sample from evidence_sample where evidence_id=?""",
                           (copied.lastrowid, report["id"]))
                db.execute("""insert into evidence_exemption(evidence_id,substance,code,description)
                           select ?,substance,code,description from evidence_exemption where evidence_id=?""",
                           (copied.lastrowid, report["id"]))
                db.execute("""insert into evidence_rohs_limits(evidence_id,limits_json)
                           select ?,limits_json from evidence_rohs_limits where evidence_id=?""",
                           (copied.lastrowid, report["id"]))
                db.execute("""insert into rohs_claim_review select ?,substance,material_class,basis_sha,basis_filename,
                         rationale,expires,customer,customer_acceptance,'' from rohs_claim_review where evidence_id=?""",
                           (copied.lastrowid,report["id"]))
    items = [r["item"] for r in rows(db, "select distinct item from link where material=? order by item", mid)]
    before_links=rows(db,"select * from link where material=?",mid)
    link_history_start=one(db,"select max(id) as id from link_history where material=?",mid)["id"] or 0
    db.execute("update link set valid_revision=? where material=?", (-old_rev, mid))
    for link in before_links:
        capture_link(db,link["id"],link,actor,"材料修订待重认")
    reason = f"材料 {mid} 从修订 {old_rev} 更新至 {new_rev}"
    if report_kind:
        label = {"TEST":"RoHS 测试报告","MSDS":"MSDS","HALOGEN":"无卤报告","REACH":"REACH 报告"}[report_kind]
        reason += f"（更新 {label}）"
    if d.get("reason"):
        reason += "：" + string(d, "reason")
    tasks = []
    for item in items:
        # An upstream BOM change may already have opened this supplier's item recertification.
        current = one(db, """select id,reason from task where item=? and supplier=? and kind='变更重认证'
                             and state='OPEN' order by id desc limit 1""", item, m["supplier"])
        if current:
            task_reason = "\n".join(filter(None, [current["reason"], reason]))
            db.execute("update task set reason=? where id=?", (task_reason, current["id"]))
            tasks.append(current["id"])
        else:
            tasks.append(task_new(db, item, m["supplier"], "变更重认证", reason, {}))
    payload = dict(event_id=eid, type="material", material=mid, supplier=m["supplier"], actor=actor,
                   items=items, reason=reason, report_kind=report_kind,link_history_start=link_history_start,
                   before={"revision":old_rev},after={"revision":new_rev})
    result = dict(material=mid, revision=new_rev, items=items, tasks=tasks,
                  diff=[dict(field="revision", before=old_rev, after=new_rev)])
    digest = hashlib.sha256(js(payload).encode("utf-8")).hexdigest()
    db.execute("insert into event values(?,?,?,?)", (eid, digest, js(result), js(payload)))
    record_event(db,eid)
    return result


def save_link(db, d, user, *, expiry_cache=None, pending_reviews=None):
    material = get_material(db,string(d,"material"),user)
    from reports import add_library_status
    if expiry_cache is None:
        expiry_cache={}
    if material["id"] not in expiry_cache:
        add_library_status(db,[material],today=date.today().isoformat())
        expiry_cache[material["id"]]=material["link_blocked_expired"]
    require(not expiry_cache[material["id"]], "材料 "+material["id"]+" 的报告已过期，请先更新报告再关联")
    item = string(d,"item")
    task_id = d.get("task")
    if task_id is not None:
        require(type(task_id) is int and one(db,"""select 1 from task where id=? and item=? and supplier=?
                and state='OPEN' and kind<>'环保调查' and received is not null""",task_id,item,material["supplier"]),
                "请从已签收且可办理的对应物料认证任务关联")
    require(material["state"]!="REVIEW" or task_id is not None,
            "审核中材料请从已签收的物料认证任务关联新的使用位置")
    if user["role"]=="supplier":
        require(one(db,"select 1 from task where item=? and supplier=? and state='OPEN' and received is not null",
                    item,material["supplier"]),"请先签收此料号认证任务")
    raw = d.get("path",[])
    require(isinstance(raw,list) and len(raw)<=20 and all(isinstance(step,dict) for step in raw),"子部件层级无效")
    path = [dict(name=string(step,"name"),qty=number(step["qty"],True)) for step in raw]
    require(task_id is None or path,"请填写本次使用的子部件名称")
    names = [step["name"] for step in path]
    existing = rows(db,"select * from link where item=? and material=?",item,material["id"])
    siblings = [r for r in existing if [s["name"] for s in json.loads(r["path"])]==names]
    if d.get("link_id") is not None:
        link_id=int(d["link_id"])
        previous=next((r for r in existing if r["id"]==link_id),None)
        require(previous,"关联不存在或与所选料号、材料不一致")
        require(all(r["id"]==link_id for r in siblings),"另一条材料关联已使用相同的子部件路径")
    else:
        require(len(siblings)<=1,"该材料在同名路径下有多条历史关联，请按关联编号核对")
        previous=siblings[0] if siblings else None
    unit=d.get("unit")
    require(unit in UNITS,"重量单位须为 mg/g/kg")
    shape=(js(path),number(d["quantity"],True),number(d["weight"],True),unit)
    revision=material["revision"]
    valid=previous["valid_revision"] if previous else revision
    changed=previous is not None and shape!=(js(json.loads(previous["path"])),previous["quantity"],
                                              previous["weight"],previous["unit"])
    if previous:
        require(not d.get("batch_create") or not changed,"目标料号已有同位置且重量或数量不同，请逐条核实")
        require(valid>=0 or revision>-valid,"变更后须先修订材料与报告")
        require(material["state"]!="REVIEW" or not changed,"审核中材料已有的使用位置请在审核完成或退回后修改")
    needs_review=previous is not None and material["state"]=="PUBLISHED" and (changed or valid==0)
    approval=0 if needs_review else revision
    writing=previous is None or changed or valid!=approval
    if writing and user["role"]=="supplier":
        from portal import association_review_open
        require(not association_review_open(db,item,material["supplier"]),"此物料有待审核流程，请在审核完成或退回后调整关联")
    if previous:
        link_id=previous["id"]
        if writing:
            db.execute("update link set path=?,quantity=?,weight=?,unit=?,valid_revision=? where id=?",(*shape,approval,link_id))
            capture_link(db,link_id,previous,user["name"],"修改关联待复核" if needs_review else "更新关联")
    else:
        values = (item, material["id"], *shape, approval)
        if isinstance(db, sqlite3.Connection):
            # Reusing a deleted ID would merge the old and new association histories.
            link_id = one(db, """select max(coalesce((select max(id) from link),0),
                              coalesce((select max(link_id) from link_history),0))+1 as id""")["id"]
            db.execute("""insert into link(id,item,material,path,quantity,weight,unit,valid_revision)
                          values(?,?,?,?,?,?,?,?)""", (link_id, *values))
        else:
            link_id=db.execute("""insert into link(item,material,path,quantity,weight,unit,valid_revision)
                                  values(?,?,?,?,?,?,?)""", values).lastrowid
        capture_link(db,link_id,None,user["name"],"建立材料关联")
    if writing and material["state"] in ("REVIEW","PUBLISHED"):
        if pending_reviews is None:
            flow_review.sync_linked_reviewers(db,[material])
        else:
            pending_reviews[material["id"]]=material
    return dict(saved=True,link_id=link_id,valid_revision=approval)


def batch_link(db, data, user):
    targets=data.get("tasks")
    require(isinstance(targets,list) and 0<len(targets)<=100 and all(type(x) is int for x in targets)
            and len(set(targets))==len(targets),"请选择本厂已签收的目标任务")
    tasks=[one(db,"select id,item,supplier,received,state,kind from task where id=?",i) for i in targets]
    require(all(t and t["state"]=="OPEN" and t["received"] and t["kind"]!="环保调查" for t in tasks),
            "目标任务已变化，请刷新后重选")
    supplier=owned(tasks[0]["supplier"],user)
    require(all(t["supplier"]==supplier for t in tasks),"请选择同一家供应商的任务")
    require(sum(key in data for key in ("source_task","source_item","entries"))==1,"请选择一种关联来源")
    if "source_task" in data:
        source_id=data["source_task"]
        require(type(source_id) is int and source_id not in targets,"请选择本厂已结案的历史单据")
        archived=one(db,"""select c.snapshot,f.structure from task t
            left join task_certification c on c.task_id=t.id and c.supplier=t.supplier
            left join task_final_material_checks f on f.task_id=t.id
            where t.id=? and t.supplier=? and t.state='CLOSED'""",source_id,supplier)
        require(archived and (archived["snapshot"] or archived["structure"]),"历史单据没有可用的结案结构")
        links=(json.loads(archived["snapshot"])["basis"]["links"] if archived["snapshot"] else json.loads(archived["structure"]))
        entries=[]
        for link in links:
            path=link.get("path")
            if isinstance(path,str):
                path=json.loads(path)
            require(isinstance(path,list) and path and link.get("supplier")==supplier,"历史结构缺少可核对的使用位置")
            entries.append(dict(material=link["material"],path=path,quantity=link["quantity"],weight=link["weight"],unit=link["unit"]))
    elif data.get("source_item"):
        source=string(data,"source_item")
        require(all(t["item"]!=source for t in tasks),"目标料号与结构来源不能相同")
        entries=rows(db,"""select l.material,l.path,l.quantity,l.weight,l.unit,l.valid_revision,m.revision
            from link l join material m on m.id=l.material
            where m.supplier=? and l.item=? and m.state<>'DELETED' order by l.id limit 501""",supplier,source)
        require(all(e["valid_revision"]==e["revision"] for e in entries),"来源结构含待复核的使用位置，请先完成关联复核")
        for entry in entries:
            entry["path"]=json.loads(entry["path"])
        require(all(entry["path"] for entry in entries),"来源结构存在空子部件名称，请先维护来源使用位置")
    else:
        entries=data.get("entries")
    require(isinstance(entries,list) and entries and len(entries)*len(tasks)<=500,
            "请选择均质材料或已有结构，单次最多生成 500 条使用位置")
    count=0
    expiry_cache={}
    pending_reviews={}
    for task in tasks:
        for entry in entries:
            require(isinstance(entry,dict) and all(k in entry for k in ("material","path","weight","unit")),
                    "请填写均质材料、使用位置和重量")
            values={k:entry[k] for k in ("material","path","weight","unit")}
            save_link(db,{**values,"quantity":entry.get("quantity",1),"item":task["item"],"task":task["id"],
                          "batch_create":True},user,expiry_cache=expiry_cache,pending_reviews=pending_reviews)
            count+=1
    flow_review.sync_linked_reviewers(db,pending_reviews.values())
    return {"saved":True,"positions":count,"tasks":targets}


def sync_supplier(db,d):
    code,name=(string(d,k) for k in ("code","name"))
    address=d.get("address","")
    require(isinstance(address,str) and len(address)<=1000,"供应商地址格式无效")
    address=address.strip()
    source=string(d,"source") if d.get("source") else "EIP"
    version=d.get("source_version", d.get("source_revision"))
    require(version is None or (type(version) is int and 0 <= version < 2**63),"供应商源版本须为非负整数")
    if "source_version" in d and "source_revision" in d:
        require(version==d["source_revision"],"供应商源版本不一致")
    previous=one(db,"select * from supplier_master where code=?",code)
    active=d.get("active",bool(previous["active"]) if previous else True)
    require(type(active) is bool,"须明确供应商是否启用")
    if previous and previous["source_version"] is not None:
        if version is None or version<previous["source_version"]:
            return {**previous,"applied":False}
        if version==previous["source_version"]:
            require((name,address,source,int(active))==(previous["name"],previous["address"],previous["source"],previous["active"]),
                    "供应商同一源版本对应不同数据")
            return {**previous,"applied":False}
    stamp=datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.execute("""insert into supplier_master(code,name,address,source,synced_at,source_version,active)
                  values(?,?,?,?,?,?,?) on conflict(code) do update set name=excluded.name,address=excluded.address,
                  source=excluded.source,synced_at=excluded.synced_at,source_version=excluded.source_version,active=excluded.active""",
               (code,name,address,source,stamp,version,int(active)))
    if previous and previous["active"] and not active:
        db.execute("""update account set credential_version=credential_version+1 where role='supplier' and supplier=?""",(code,))
    return dict(code=code,name=name,address=address,source=source,synced_at=stamp,source_version=version,active=int(active),applied=True)


def material_basics(data, *, partial=False):
    labels={"name":"均质名称","class":"材料类别","model":"均质型号","maker":"均质供应商名称","supplier":"填报供应商"}
    fields=[]
    missing=[]
    for key,label in labels.items():
        value=data.get(key,"")
        require(isinstance(value,str) and len(value.strip())<=1000, label+"格式无效，最多 1000 字")
        value=value.strip()
        if not value and (not partial or key=="supplier"):
            missing.append(label)
        fields.append(value)
    require(not missing,"请补全材料基础信息："+"、".join(missing))
    return tuple(fields)


def apply(db, action, d, user, *, partial_material=False, archived_sha=None):
    role, actor = user["role"], user["name"]
    require(role=="reviewer" or role=="supplier" and action in SUPPLIER_ACTIONS or role=="integration" and action in INTEGRATION_ACTIONS, "此账号无操作权限")
    if action=="certification_decision":
        from certification_decision import decide
        return decide(db,d,user)
    if action == "preview":
        return preview(db, d, user)
    result = {"saved":True}
    if action=="item":
        code = string(d,"item")
        db.execute("delete from bom_item_basic where code=?", (code,))
        db.execute("""insert into item values(?,?) on conflict(code) do update set description=excluded.description
                      where item.description<>excluded.description""",(code,string(d,"description")))
    elif action=="bom":
        db.execute("insert into bom values(?,?,?) on conflict(project,bom,item) do nothing",
                   tuple(string(d,k) for k in ("project","bom","item")))
    elif action=="bom_source":
        project,bom,item,supplier = (string(d,k) for k in ("project","bom","item","supplier"))
        require(one(db,"select 1 from bom where project=? and bom=? and item=?",project,bom,item),"料号不在此项目 BOM 中")
        require(one(db,"""select 1 from relation r left join supplier_master s on s.code=r.supplier
                           where r.item=? and r.supplier=? and r.active=1 and coalesce(s.active,1)=1""",item,supplier),
                "此供应商不是该料号的有效交易来源")
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        db.execute("""insert into bom_source(project,bom,item,supplier,actor,selected_at) values(?,?,?,?,?,?)
                      on conflict(project,bom,item) do update set supplier=excluded.supplier,
                      actor=excluded.actor,selected_at=excluded.selected_at""",(project,bom,item,supplier,actor,stamp))
        result = dict(saved=True,project=project,bom=bom,item=item,supplier=supplier)
    elif action=="supplier_sync":
        result = sync_supplier(db,d)
    elif action=="relation":
        active = d.get("active")
        require(isinstance(active,bool), "须明确交易关系是否有效")
        # An explicit ERP or employee write takes ownership, even if its values
        # are identical to the last MES snapshot.
        if not user.get("mes_vendor_sync"):
            from erp_record_details import reference_key
            key = reference_key(tuple(string(d,k) for k in ("item","supplier","mpn","brand")))
            db.execute("delete from mes_vendor_link where record_key=?", (key,))
        db.execute("""insert into relation values(?,?,?,?,?,?) on conflict(item,supplier,mpn,brand) do update
                      set active=excluded.active,exempt=excluded.exempt
                      where relation.active is distinct from excluded.active
                         or relation.exempt is distinct from excluded.exempt""",
                   (*[string(d,k) for k in ("item","supplier","mpn","brand")],int(active),d.get("exempt","")))
    elif action in ("order","change"):
        result = event(db,d,action,actor)
    elif action=="gate_check":
        result = control(db,string(d,"supplier"),string(d,"action"))
    elif action=="receive":
        result = receive(db,int(d["task"]),user["supplier"] if role=="supplier" else None)
    elif action=="batch_receive":
        ids = d.get("task_ids")
        require(isinstance(ids, list) and 0 < len(ids) <= 500
                and all(type(i) is int and 0 < i < 2**63 for i in ids),
                "请选择 1 至 500 条待签收任务")
        unique_ids = list(dict.fromkeys(ids))
        supplier = user["supplier"] if role=="supplier" else None
        marks = ",".join("?" for _ in unique_ids)
        where = f"id in ({marks}) and account_hold=0"
        params = list(unique_ids)
        if supplier is not None:
            where += " and supplier=?"
            params.append(supplier)
        found = rows(db, f"select id,state,received from task where {where}", *params)
        require(len(found) == len(unique_ids), "部分任务不存在或无权签收")
        to_mark = [t["id"] for t in found if not t["received"] and t["state"] == "OPEN"]
        already = [t["id"] for t in found if t["received"]]
        skipped = [t["id"] for t in found if not t["received"] and t["state"] != "OPEN"]
        require(to_mark or already, "部分任务已结束或正在审核，无法补签收")
        if to_mark:
            today = date.today().isoformat()
            mark_sql = ",".join("?" for _ in to_mark)
            db.execute(f"""update task set received=? where id in ({mark_sql})
                           and state='OPEN' and account_hold=0 and received is null""",
                       (today, *to_mark))
        result = {"saved": True, "received_count": len(to_mark),
                  "already_received": len(already), "skipped_count": len(skipped),
                  "task_ids": to_mark}
    elif action=="sla":
        value = number(d["days"], positive=True, ceiling=365)
        require(value.is_integer(), "任务期限须为整数天")
        days = int(value)
        require(0 < days <= 365 and one(db,"select 1 from sla where kind=?",string(d,"kind")), "任务类型或天数无效")
        db.execute("update sla set days=? where kind=?",(days,d["kind"]))
    elif action=="freeze":
        require(isinstance(d.get("frozen"),bool),"冻结状态无效")
        db.execute("""insert into gate values(?,?,?,?) on conflict(supplier) do update set
                      frozen=excluded.frozen, reason=excluded.reason, actor=excluded.actor""",
                   (string(d,"supplier"),int(d["frozen"]),string(d,"reason"),actor))
    elif action=="exception":
        require(d.get("action") in ("purchase","promise"),"未知采购动作")
        until = day(string(d,"until"))
        require(until >= date.today().isoformat(),"有效期已过")
        db.execute("insert into exception_grant(supplier,action,until_day,reason,actor) values(?,?,?,?,?)",
                   (string(d,"supplier"),d["action"],until,string(d,"reason"),actor))
    elif action=="close":
        t = one(db,"select * from task where id=?",int(d["task"]))
        require(t and t["received"] and t["state"] in ("OPEN","REVIEW"),"须为已签收的未结案任务")
        require(t["kind"] != "环保调查", "请在环保调查流程中审核供应商反馈")
        submitted = one(db,"select submitted_at from task_submission where task_id=?",t["id"])
        if user.get("require_task_submission") or submitted:
            require(t["state"]=="REVIEW" and submitted and submitted["submitted_at"], "请等待供应商提交本次任务审核后再结案")
        if "expected_submission" in d:
            require((submitted["submitted_at"] if submitted else None)==d["expected_submission"],
                    "供应商已重新提交，请刷新流程后再审核")
        flow_review.check_round(db,t,d,actor)
        if "expected_versions" in d:
            flow_review.approval_versions(db,d)
        customer=d.get("customer") or COMPANY
        require(customer==COMPANY or not user.get("require_task_submission") and
                standards_for(db,COMPANY)[1].get(COMPANY)!="A18","物料认证仅适用公司 A18 规范")
        if user.get("require_task_submission"):
            require(standards_for(db,COMPANY)[1].get(COMPANY)=="A18","公司 A18 规范尚未启用")
        from portal import material_approval_blockers, require_material_approval
        require_material_approval(material_approval_blockers(db,t))
        checks=None
        if standards_for(db,customer)[1].get(COMPANY) in a18_policy.CONTROLLED_VERSIONS:
            from portal import first_stage_basis
            active=flow_review.stage(db,t) or {}
            saved=one(db,"select * from task_first_stage_approval where task_id=? and round_token=? and customer=?",
                      t["id"],active.get("round_token"),customer)
            require(t["state"]=="REVIEW" and saved,"请在本轮物料认证第一阶段逐项确认全部材料后结案")
            current_basis=first_stage_basis(db,t,customer)
            require(current_basis,"请检查本次审核所用报告的有效期、原件和关联材料，补齐有效依据后重新确认")
            require(current_basis==saved["fingerprint"],"第一阶段核对后材料、来源或标准已变化，请刷新并重新逐项确认")
            checks=json.loads(saved["checks"])
            a=json.loads(saved["assessment"])
            if a["versions"].get(COMPANY)==a18_policy.VERSION:
                # Active rounds may still have confirmations made using the old review form.
                from certification_review import review_data
                _,_,current_review=review_data(db,t)
                require(current_review["can_approve"] and not current_review["blocking_reasons"],
                        "请在当前物料审核页面核对提示并办理："+"；".join(current_review["blocking_reasons"][:3]))
            for row in a["details"]:
                proof=row.get("nd_bounds",{}).get("Cr6+")
                if row["path"]=="test" and proof:
                    original=one(db,"select id,sha,values_json from evidence where id=?",row["evidence"])
                    unit=cr6_nd_unit(db,original,json.loads(original["values_json"])) if original else None
                    # Protect pending legacy approvals without performing another A17 numeric assessment at close.
                    require(unit=="ppm" or unit=="unknown" and proof.get("unit")=="ppm",
                            "请重新核对六价铬检出限的原件单位及页码，再确认本轮材料")
            a["first_stage_checks"]={**checks,"snapshot":True,"round_token":None}
            save_assessment(db,a,actor)
        else:
            a = assess(db,t["item"],customer,actor,supplier=t["supplier"])
        if a["verdict"] != "PASS":
            reasons = list(dict.fromkeys(a["gaps"]))[:3]
            if a["verdict"] == "FAIL":
                reasons.insert(0, "有项目不符合适用标准，请查看料号判定明细")
            require(False,"本次认证暂不能通过。"+"。".join(reasons or ["检测值或成分仍待核对"]))
        if t["state"]=="REVIEW":
            from portal import task_material_checks
            checks=checks or task_material_checks(db,t,a["customer"],assessment=a)
            require(checks["verdict"]=="PASS","请逐项确认本轮全部材料，需补正的材料应驳回办理")
            a["material_decisions"]={row["material"]:row["manual"] for row in checks["materials"]}
        a["reusable"] = record_certification(db,t,a)
        if t["state"]=="REVIEW" and not a["reusable"]:
            structure=rows(db,"""select l.material,l.path,l.weight,l.quantity,l.unit,m.supplier
                from link l join material m on m.id=l.material
                where l.item=? and m.supplier=? order by l.id""",t["item"],t["supplier"])
            db.execute("insert into task_final_material_checks(task_id,result,structure,closed_at) values(?,?,?,?)",
                       (t["id"],js({**checks,"snapshot":True,"round_token":None}),js(structure),
                        datetime.now(timezone.utc).isoformat(timespec="seconds")))
        flow_review.capture(db,t,"approve",actor,assessment=a,reusable=a["reusable"])
        flow_review.clear_stage(db,t)
        db.execute("update task set state='CLOSED' where id=?",(t["id"],))
        result = a
    elif action=="contact":
        from communications import contact_fields, save_contact_preferences
        supplier = owned(string(d,"supplier"),user)
        name, email, phone = contact_fields(d)
        job=d.get("job")
        require(isinstance(job,str) and 0<len(job.strip())<=120 and job.strip().isprintable(),"请填写有效的职务")
        values = (supplier,name,job.strip(),email,phone)
        contact_id=None
        if d.get("id") is not None:
            raw_id=str(d["id"])
            require(raw_id.isascii() and raw_id.isdecimal() and len(raw_id)<=19 and 0<int(raw_id)<2**63,
                    "联系人不存在，请刷新")
            contact_id=int(raw_id)
            prev=one(db,"select name,job,email,phone from contact where id=? and supplier=?",contact_id,supplier)
            require(prev,"联系人不存在")
        # The same supplier can have several people sharing a team mailbox.
        require(not one(db,"""select 1 from contact where supplier=? and lower(trim(email))=lower(?)
                         and trim(name)=? and trim(phone)=? and id<>?""",supplier,email,name,phone,contact_id or 0),
                "已有姓名、电话和邮箱完全相同的其他联系人，请直接修改已有记录。")
        changed=True
        if contact_id is not None:
            changed=tuple(prev[k] for k in ("name","job","email","phone"))!=values[1:]
            require(db.execute("update contact set supplier=?,name=?,job=?,email=?,phone=? where id=? and supplier=?",
                               (*values,contact_id,supplier)).rowcount,"联系人不存在")
        else:
            contact_id=db.execute("insert into contact(supplier,name,job,email,phone) values(?,?,?,?,?)",values).lastrowid
        save_contact_preferences(db,d,contact_id=contact_id)
        if changed:
            db.execute("delete from supplier_contact_check where supplier=?",(supplier,))
    elif action=="remove_contact":
        supplier=owned(string(d,"supplier"),user)
        require(db.execute("delete from contact where id=? and supplier=?",(int(d["id"]),supplier)).rowcount,"联系人不存在")
        db.execute("delete from supplier_contact_check where supplier=?",(supplier,))
    elif action=="chemical":
        cas = string(d,"cas")
        require(cas_ok(cas),"CAS 号码或校验位无效")
        db.execute("insert into chemical values(?,?)",(cas,string(d,"name")))
        for term in set([cas,d["name"],*d.get("aliases",[])]):
            db.execute("insert into alias values(?,?)",(term.strip(),cas))
    elif action=="survey_type":
        db.execute("insert into survey_type values(?)",(string(d,"name"),))
    elif action=="material":
        from material_number import DAILY_NUMBER,next_material_number
        generated=d.get("material") in (None,"")
        mid=next_material_number(db) if generated else string(d,"material")
        if generated:
            d={**d,"material":mid}
            result["material"]=mid
        color=d.get("color")
        require(color is None or isinstance(color,str) and len(color)<=100 and (not color or color.isprintable()),"颜色最多 100 字")
        m=get_material(db,mid,user,draft=True) if one(db,"select id from material where id=?",mid) else None
        fields=material_basics({**m,**d} if partial_material and m else d,partial=partial_material)
        owned(fields[-1],user)
        if m:
            require(m["supplier"]==fields[-1],"材料归属不可更改")
            if m["revision"]>1 and (fields[:-1]!=tuple(m[k] for k in ("name","class","model","maker")) or color is not None and color.strip()!=m["color"]):
                require(d.get("raw_material_change") is True, "更新基础资料前请勾选原材料变更")
            if user.get("require_rohs10") and fields[1]!=m["class"] and fields[1]:
                require(fields[1] in MATERIAL_CLASSES,"请选择系统提供的材料类别")
            db.execute("update material set name=?,class=?,model=?,maker=? where id=?",(*fields[:-1],mid))
        else:
            require(generated or not DAILY_NUMBER.fullmatch(mid),"新建均质材料时请留空编码，由系统按保存顺序分配。")
            if user.get("require_rohs10") and fields[1]:
                require(fields[1] in MATERIAL_CLASSES,"请选择系统提供的材料类别")
            db.execute("insert into material(id,name,class,model,maker,supplier,state) values(?,?,?,?,?,?,'DRAFT')",(mid,*fields))
        if color is not None:
            db.execute("update material set color=? where id=?", (color.strip(),mid))
    elif action=="delete_material":
        require(role=="supplier","仅材料所属供应商可删除草稿")
        mid=string(d,"material")
        m=one(db,"select * from material where id=? and supplier=?",mid,user["supplier"])
        rev=d.get("revision")
        require(m and type(rev) is int and rev>0,"材料不存在或版本已变化，请刷新档案")
        result=dict(deleted=True,material=mid)
        restored=one(db,"select published_revision from discarded_material_revision where material=? and revision=?",mid,rev)
        if restored and m["state"]=="PUBLISHED" and m["revision"]==restored["published_revision"]:
            return {**result,"published_revision":m["revision"]}
        require(m["revision"]==rev,"材料版本已变化，请刷新档案")
        if m["state"]=="DELETED" and rev==1:
            return result
        require(m["state"]=="DRAFT","仅可删除本厂的材料草稿，请刷新档案")
        issue,published=draft_deletion_options(db,[m])[mid]
        require(not issue,issue)
        if rev==1:
            changed=db.execute("update material set state='DELETED' where id=? and revision=? and state='DRAFT'",(mid,rev))
        else:
            result["published_revision"]=published["revision"]
            db.execute("insert into discarded_material_revision(material,revision,published_revision) values(?,?,?)",
                       (mid,rev,published["revision"]))
            changed=db.execute("""update material set name=?,class=?,model=?,maker=?,color=?,revision=?,state='PUBLISHED'
                               where id=? and revision=? and state='DRAFT'""",
                               (published["name"],published["class"],published["model"],published["maker"],published.get("color") or "",
                                published["revision"],mid,rev))
            restore_revision_links(db,mid,rev,published["revision"],actor)
        require(changed.rowcount==1,"材料状态已变化，请刷新档案")
        flow_review.clear_stage(db,m)
    elif action=="a17_review":
        from portal import require_material_approval, task_material_checks
        task=one(db,"select * from task where id=?",d.get("task")) if type(d.get("task")) is int else None
        require(task and task["state"]=="REVIEW" and task["kind"]!="环保调查","物料认证规范仅用于待审物料认证的第一阶段")
        active=flow_review.check_round(db,task,d,actor)
        require(active.get("reviewer")==actor and active.get("round_token") and active["round_token"]==d.get("expected_round"),
                "请先开始本轮物料认证审核")
        m=get_material(db,string(d,"material"),user)
        require(m["state"]=="PUBLISHED" and type(d.get("revision")) is int and d["revision"]==m["revision"],
                "材料版本已变化，请刷新本轮物料认证")
        require(isinstance(d.get("expected_versions"),dict),"请重新读取当前标准版本")
        versions=flow_review.approval_versions(db,d)
        if user.get("require_task_submission"):
            require(versions.get(COMPANY)=="A18","物料认证仅适用公司 A18 规范")
        require(versions.get(COMPANY) in a18_policy.CONTROLLED_VERSIONS,"公司当前未启用物料环保认证规范")
        customer=d.get("customer") or COMPANY
        require(customer==COMPANY or not user.get("require_task_submission") and versions.get(COMPANY)!="A18",
                "物料认证仅适用公司 A18 规范")
        checks=task_material_checks(db,task,customer)
        require_material_approval(checks["material_blockers"])
        card=next((row for row in checks["materials"] if row["material"]==m["id"]),None)
        require(card and card["basis"]==d.get("basis"),"材料、关联或判断依据已变化，请刷新认证流程")
        reports,issues=checked_reports(db,m["id"],m["revision"],{})
        require(not issues,"；".join(issues))
        check_composition_total(db,m["id"],m["revision"])
        from material_policy import check_claims
        check_claims(db,reports["TEST"]["id"],m["class"],approve=True)
        check_optional_reports(db,m["id"],m["revision"])
        record_a17_review(db,m,d,actor,reports,(task["id"],active["round_token"],customer),
                          page_counts=user.get("_evidence_page_counts"))
        result["approval_versions"]=versions
    elif action in ("submit","reconfirm_material","approve","reject","revise"):
        m = get_material(db,string(d,"material"),user)
        mid,rev,state = m["id"],m["revision"],m["state"]
        if action=="revise":
            result = supplier_revision(db, m, d, actor)
        else:
            require(state==("DRAFT" if action=="submit" else "REVIEW"),"审核状态冲突")
            confirming = action=="reconfirm_material"
            if confirming:
                require(role=="supplier" and type(d.get("revision")) is int and d["revision"]==rev,
                        "仅供应商可确认本厂当前版本的送审资料")
                basis = reconfirmation_basis(db,m,user)
                require(basis and d.get("basis")==basis,"送审资料或审核状态已变化，请重新打开档案核对")
                # Use the ordinary submit checks, with a new timestamp and an explicit note.
                action = "submit"
                d = dict(material=mid,revision=rev,correction_note="供应商核对当前资料后重新送审，补充本版送审归档")
            if "revision" in d:
                require(type(d["revision"]) is int and d["revision"]==rev, "材料修订已变化，请重新打开档案")
            if action in ("approve","reject") and (user.get("require_review_token") or "review_token" in d):
                require(d.get("review_token")==material_review_token(db,m), "审核资料已变化，请重新打开档案")
            if action=="reject":
                string(d,"reason")
                flow_review.return_case(db,m,d,user)
                db.execute("update material set state='DRAFT' where id=?",(mid,))
                flow_review.align_certification_reviews(db,m["supplier"])
            else:
                material_basics(m)
                if action=="submit":
                    from packet import check_draft_components, load_draft_form
                    draft=load_draft_form(db,m) or {}
                    require(not draft.get("_files"),
                            "请填写已保存草稿附件的信息，或移除该附件后提交")
                    if "components" in draft:
                        check_draft_components(db,m,draft["components"])
                reports, issues = checked_reports(db,mid,rev,{})
                require(not issues, "；".join(issues))
                from material_policy import check_claims
                check_claims(db,reports["TEST"]["id"],m["class"],approve=action=="approve")
                if action=="submit" and draft.get("claims"):
                    from material_policy import selectable_clause
                    pending={k:v for k,v in draft["claims"].items() if v}
                    for key,code in pending.items():
                        selectable_clause(db,key,code,m["class"])
                    if pending:
                        recorded={r["substance"]:r["code"] for r in rows(db,"select substance,code from evidence_exemption where evidence_id=?",reports["TEST"]["id"])}
                        require(recorded==pending,"草稿选择的豁免条款与 RoHS 报告不一致，请重新确认条款后提交")
                check_optional_reports(db,mid,rev,submitting=action=="submit")
                if action=="submit" and user.get("require_rohs10"):
                    from packet import fixed_rohs
                    fixed_rohs(json.loads(reports["TEST"]["values_json"]),m["class"])
                require(one(db,"select 1 from composition where material=? and revision=?",mid,rev),"缺少物质成分")
                if action=="submit":
                    check_composition_total(db,mid,rev)
                    from portal import material_returned, material_review_events
                    if confirming:
                        # Invalidate open decisions while preserving any assigned reviewer.
                        from history import utc_now
                        db.execute("""update flow_review_stage set round_token=?
                                      where subject=? and ref=? and started_at is null""",
                                   (utc_now(),*flow_review.subject(m)))
                    else:
                        flow_review.resubmit(db,m,d,legacy_return=bool(user.get("require_rohs10") and
                                                                material_returned(m,material_review_events(db,mid))),
                                             route=not bool(m.get("supplier")))
                    if user.get("require_rohs10") and one(db,"select 1 from composition where material=? and revision=? and cas='/'",mid,rev):
                        save_other_remark(db,mid,rev,None,required=True)
                        require(not one(db,"select 1 from composition_other_line where material=? and revision=? and trim(remark)=''",mid,rev),
                                "选择其他（Other）时请填写每一行的成分备注")
                    db.execute("delete from material_draft_form where material=? and revision=?",(mid,rev))
                    if user["role"]=="supplier":
                        from ai_usage import record_rohs_submission
                        record_rohs_submission(db,mid,rev,reports["TEST"])
                db.execute("update material set state=? where id=?",("REVIEW" if action=="submit" else "PUBLISHED",mid))
                if action=="submit":
                    flow_review.align_certification_reviews(db,m["supplier"])
                    flow_review.capture(db,m,"submit",actor,note=d.get("correction_note"))
                if action=="approve":
                    flow_review.check_round(db,m,d,actor)
                    standard=one(db,"select version from standard where customer=? and active=1",COMPANY)
                    if (not standard or standard["version"] not in a18_policy.CONTROLLED_VERSIONS) and "expected_versions" in d:
                        result["approval_versions"]=flow_review.approval_versions(db,d)
                    flow_review.capture(db,m,"approve",actor)
                    flow_review.clear_stage(db,m)
                    capture_material(db,mid,actor,"审核发布")
    elif action in ("composition","evidence","surveys"):
        m = get_material(db,string(d,"material"),user,True)
        mr = (m["id"],m["revision"])
        if action=="composition":
            cas = string(d,"cas")
            require(one(db,"select 1 from chemical where cas=?",cas),"请先维护 CAS 主数据")
            if cas=="/":
                entries=other_component_lines(db,*mr)
                if not entries:
                    legacy=one(db,"""select c.ppm,d.remark from composition c left join draft_other_detail d
                                     on d.material=c.material and d.revision=c.revision
                                     where c.material=? and c.revision=? and c.cas='/'""",*mr)
                    if legacy:
                        entries=[{"ppm":legacy["ppm"],**({"remark":legacy["remark"]} if legacy["remark"] else {})}]
                index=d.get("line_no",1 if len(entries)<=1 else None)
                require(type(index) is int and 1<=index<=min(len(entries)+1,2000),"请选定要更新的无 CAS 成分行")
                entry={k:d[k] for k in ("name","remark") if k in d}
                entry["ppm"]=number(d["ppm"],ceiling=1e6)
                if index==len(entries)+1:
                    entries.append(entry)
                else:
                    entries[index-1]={**entries[index-1],**entry}
                replace_other_components(db,*mr,entries,user.get("require_rohs10"))
            else:
                db.execute("""insert into composition values(?,?,?,?) on conflict(material,revision,cas)
                              do update set ppm=excluded.ppm""", (*mr,cas,number(d["ppm"],ceiling=1e6)))
            require(composition_total(db,*mr)<=1_000_000,"成分总量超过 100%")
        elif action=="surveys":
            if "revision" in d:
                require(type(d["revision"]) is int and d["revision"]==m["revision"],
                        "材料修订已变化，请重新打开档案")
            names = d.get("names")
            require(isinstance(names,list) and all(isinstance(name,str) for name in names),"调查项格式错误")
            selected = set(names)
            allowed = {r["name"] for r in rows(db,"select name from survey_type")}
            require(selected.issubset(allowed),"含有未登记的调查项，请重新打开档案")
            if "previous_names" in d:
                previous = d["previous_names"]
                require(isinstance(previous,list) and all(isinstance(name,str) for name in previous),"原调查项格式错误")
                current = {r["name"] for r in rows(db,"select name from survey where material=? and revision=?",*mr)}
                require(current in (set(previous),selected),"调查项已被更新，请重新打开档案核对")
            db.execute("delete from survey where material=? and revision=?",mr)
            db.executemany("insert into survey values(?,?,?)",[(*mr,n) for n in sorted(selected)])
            result.update(material=m["id"],revision=m["revision"],names=sorted(selected))
        else:
            kind = string(d,"kind")
            require(kind in REPORT_KINDS,"请选择文件类型")
            require(user["role"]!="supplier" or "claim_details" not in d,"供应商只需选择物质的豁免条款，审核依据由员工维护")
            for field, label, maximum in (("issuer","出具机构",200),("conclusion","报告结论",500)):
                value=d.get(field,"")
                require(isinstance(value,str) and len(value.strip())<=maximum and (not value.strip() or value.strip().isprintable()),
                        "请填写有效的"+label)
            require(kind not in ("TEST","MSDS") or not d.get("conclusion","").strip(),"RoHS 和 MSDS 请按项目填写")
            filename = string(d,"filename")
            require(filename.lower().endswith(".pdf"),"仅接受 PDF 原件")
            # Only packet.py supplies this keyword, after resolving the supplier's staged file or saved draft.
            data = stored_file_bytes(db,archived_sha) if archived_sha else decode_report_pdf(d.get("data"))
            values = d.get("values",{})
            require(isinstance(values,dict) and (kind!="TEST" or values),"测试报告需录入检测值（ppm）")
            if kind in ("REACH","HALOGEN") and values:
                from supplemental_results import values_for
                values = values_for(kind,values)
            else:
                values = readings(values, "test")
            if "use_notes" in d:
                from supplemental_results import use_notes_for, read_use_notes, save_use_notes
                notes=use_notes_for(kind,d["use_notes"],values)
            if kind=="TEST" and user.get("require_rohs10"):
                from packet import fixed_rohs
                values = fixed_rohs(values,m["class"],all_ten=True)
            issued = day(string(d, "issued"))
            expiry_cap = max_expiry(kind, issued) if kind in REPORT_YEARS else None
            expires = day(string(d, "expires")) if d.get("expires") else expiry_cap
            require(issued<=date.today().isoformat() and (expires is None or issued<=expires),"生效日期或失效日期有误")
            require(not expiry_cap or expires<=expiry_cap,"请核对有效期：RoHS、卤素和 REACH 报告从签发日起计一年，MSDS 最长五年")
            if user["role"] == "supplier" and kind in LAB_REPORT_LABELS:
                require(expires >= date.today().isoformat(), f"{LAB_REPORT_LABELS[kind]}已过期，请上传有效的报告原件")
            values_json = js(values)
            digest = archived_sha or hashlib.sha256(data).hexdigest()
            report_number = ("MSDS-"+digest[:24].upper()) if kind=="MSDS" and d.get("number") in (None,"") else string(d,"number")
            sample=d.get("sample")
            if sample is not None:
                require(kind=="TEST" and isinstance(sample,str) and 0<len(sample)<=32 and sample.isprintable(),"报告样品选择无效")
            current = latest(db,*mr).get(kind)
            replace_id = d.get("replace_evidence_id")
            replacing_current = False
            if replace_id is not None:
                require(type(replace_id) is int and current and current["id"] == replace_id and m["state"] == "DRAFT",
                        "待替换的草稿原件已变更，请重新打开档案核对")
                replacing_current = True
            previous = one(db,"""select id,issued,expires,filename,sha,values_json from evidence
                                where material=? and revision=? and kind=? and number=?""",*mr,kind,report_number)
            same_content = False
            if previous:
                selected=one(db,"select sample from evidence_sample where evidence_id=?",previous["id"])
                same_sample = sample is None or (selected and selected["sample"]==sample)
                same_fields = (issued,expires,filename,digest,values)==(previous["issued"],previous["expires"],
                        previous["filename"],previous["sha"],json.loads(previous["values_json"] or "{}"))
                same_notes = ("use_notes" not in d) or (read_use_notes(db,previous["id"])==notes)
                same_claims = (kind!="TEST" or "exemptions" not in d or
                               {r["substance"]:r["code"] for r in rows(db,"select substance,code from evidence_exemption where evidence_id=?",previous["id"])}==d["exemptions"])
                same_content = same_sample and same_fields and same_notes and same_claims
            if previous and (same_content or not (replacing_current and previous["id"] == current["id"])):
                selected=one(db,"select sample from evidence_sample where evidence_id=?",previous["id"])
                require(sample is None or selected and selected["sample"]==sample,
                        "同编号报告已归档，所选样品与归档不一致")
                require((issued,expires,filename,digest,values)==(previous["issued"],previous["expires"],
                        previous["filename"],previous["sha"],json.loads(previous["values_json"] or "{}")),
                        "本修订已存同编号报告，请另用报告编号或发起新修订")
                if "use_notes" in d:
                    require(read_use_notes(db,previous["id"])==notes,"同编号报告的用途备注不一致，请在原草稿中修正")
                if kind=="TEST" and "exemptions" in d:
                    claimed={r["substance"]:r["code"] for r in rows(db,"select substance,code from evidence_exemption where evidence_id=?",previous["id"])}
                    require(claimed==d["exemptions"],"同编号报告的豁免条款不一致，请核对原记录")
                if not archived_sha:
                    store_file(db,data)
                result["id"] = previous["id"]
            else:
                if kind=="TEST":
                    preextracted = user.get("_preextracted_samples")
                    if preextracted is not None and digest in preextracted:
                        samples = preextracted[digest]
                    else:
                        from supplier_draft import extract_draft
                        samples=extract_draft(data,kind)["samples"]
                    require(len(samples)<=1 or sample is not None,"此报告包含多个样品，请选择本次申报的样品列")
                    if sample is not None and sample not in samples:
                        verify=user.get("verify_report_sample")
                        require(verify and verify(digest,sample,d.get("sample_proof")),
                                "所选样品无法在本份原件中核实")
                if not archived_sha:
                    validated = user.get("_validated_pdfs")
                    if not (validated and digest in validated):
                        require(validate_pdf(data),"PDF 原件损坏、需要打开密码或无法读取，请检查后重传")
                if not replacing_current:
                    require(not current or not current["issued"] or issued>=current["issued"],
                            "上传报告的生效日期早于本修订当前报告，请核对后上传")
                if previous and replacing_current and previous["id"] == current["id"]:
                    # Preserve the prior draft evidence row and its immutable PDF bytes while freeing the report number.
                    db.execute("update evidence set number=? where id=?",
                               (f"{report_number}（已替换#{previous['id']}）", previous["id"]))
                stored_digest = archived_sha or store_file(db, data)
                result["id"] = db.execute("""insert into evidence(material,revision,kind,number,issued,expires,filename,sha,data,values_json)
                         values(?,?,?,?,?,?,?,?,?,?)""",(*mr,kind,report_number,issued,expires,filename,stored_digest,b"",values_json)).lastrowid
                if replacing_current and current:
                    db.execute("""insert into evidence_superseded(evidence_id,replaced_by,original_number,actor,superseded_at)
                                  values(?,?,?,?,?) on conflict(evidence_id) do nothing""",
                               (current["id"], result["id"], current["number"], actor,
                                datetime.now(timezone.utc).isoformat(timespec="seconds")))
                    audit(db, actor, "替换草稿报告原件", {"material":m["id"],"revision":m["revision"],"kind":kind,
                           "replaced_evidence_id":current["id"],"evidence_id":result["id"]})
                if "use_notes" in d and notes:
                    save_use_notes(db,result["id"],notes)
                if kind=="TEST":
                    save_policy(db,result["id"],m["class"],values,d.get("exemptions",{}))
                    if "claim_details" in d:
                        from material_policy import update_claims
                        update_claims(db,result["id"],m,d.get("exemptions",{}),d["claim_details"],actor)
                    if sample is not None:
                        db.execute("insert into evidence_sample values(?,?)",(result["id"],sample))
            if "issuer" in d or "conclusion" in d:
                previous_metadata=one(db,"select issuer,conclusion from report_metadata where evidence_id=?",result["id"]) or {}
                issuer=d.get("issuer",previous_metadata.get("issuer","")).strip()
                conclusion=d.get("conclusion",previous_metadata.get("conclusion","")).strip()
                db.execute("""insert into report_metadata(evidence_id,issuer,conclusion) values(?,?,?)
                              on conflict(evidence_id) do update set issuer=excluded.issuer,conclusion=excluded.conclusion""",
                           (result["id"],issuer,conclusion))
            result["retention"] = retention_metadata()
    elif action=="batch_link":
        result=batch_link(db,d,user)
    elif action=="link":
        result=save_link(db,d,user)
    elif action=="confirm_link":
        link_id=int(d["link_id"])
        previous=one(db,"select * from link where id=?",link_id)
        require(previous and previous["valid_revision"]==0,"关联无需复核或材料必须重新认证")
        material=get_material(db,previous["material"],user)
        require(material["state"]=="PUBLISHED","请先审核材料")
        if user.get("require_review_token") or "review_token" in d:
            require(d.get("review_token")==material_review_token(db,material), "关联资料已变化，请重新打开档案")
        _,issues=checked_reports(db,material["id"],material["revision"],{})
        require(not issues,"；".join(issues))
        db.execute("update link set valid_revision=? where id=?",(material["revision"],link_id))
        capture_link(db,link_id,previous,actor,"内部确认关联变更")
        flow_review.sync_linked_reviewers(db,[material])
    elif action=="standard":
        rules = d.get("rules")
        require(isinstance(rules,list) and rules,"判据不能为空")
        for r in rules:
            require(isinstance(r,dict), "每条判据需指定物质、适用范围与限值")
            qualitative=(d.get("customer")==COMPANY and d.get("version")==a18_policy.VERSION
                         and r.get("path")=="test" and r.get("op") in ("ND","禁用") and r.get("ppm") is None)
            require(r.get("path") in ("test","composition") and (qualitative or r.get("op") in ("<=","<",">",">=")),"比较方式无效")
            chemicals = r.get("substances")
            require(isinstance(chemicals,list) and chemicals and all(isinstance(s,str) and s.strip() for s in chemicals),"物质组合无效")
            r["substances"] = [s.strip() for s in chemicals]
            keys = [test_key(key) for key in r["substances"]] if r["path"]=="test" else r["substances"]
            require(len(set(keys)) == len(chemicals), "同一判据的物质或其同义名称不得重复")
            if r["path"]=="composition":
                require(all(cas_ok(s) for s in r["substances"]),"成分判据以 CAS 号为键")
            r["scope"] = string(r,"scope")
            if not qualitative:
                r["ppm"] = number(r["ppm"],ceiling=1e6)
        customer=string(d,"customer")
        if customer==COMPANY and string(d,"version") in a18_policy.CONTROLLED_VERSIONS:
            official=(a18_policy.company_standard() if d["version"]==a18_policy.VERSION else a17_company_standard())
            require(string(d,"anchor")==official["anchor"] and rules==official["rules"],
                    f"公司 {d['version']} 版本只允许使用受控原件对应的完整判据")
            if d["version"]==a18_policy.VERSION:
                try:
                    a18_policy.catalogue()
                except (OSError,ValueError):
                    require(False,"请先安装并核对 A18 受控规范原件")
        db.execute("update standard set active=0 where customer=?",(customer,))
        db.execute("insert into standard values(?,?,?,?,?,1)",(customer,string(d,"version"),string(d,"anchor"),js(rules),actor))
    elif action=="template":
        mapping=d.get("mapping")
        require(isinstance(mapping,dict) and mapping and all(isinstance(k,str) and k.strip() and
                isinstance(v,str) and v in MAPPING for k,v in mapping.items()),"模板列名或字段映射无效")
        names=d.get("surveys",[])
        require(isinstance(names,list) and all(one(db,"select 1 from survey_type where name=?",n) for n in names),"调查项未登记")
        customer=string(d,"customer")
        db.execute("update template set active=0 where customer=?",(customer,))
        db.execute("insert into template values(?,?,?,?,1)",(customer,string(d,"version"),json.dumps(mapping,ensure_ascii=False),js(names)))
        if d.get("preset"):
            from customer_layouts import layouts
            if d["preset"] in layouts():
                require(d["preset"]==customer,"客户样表与交付客户不一致")
                db.execute("insert into customer_template_layout(customer,version,layout) values(?,?,?)",
                           (customer,string(d,"version"),customer))
    elif action=="evaluate":
        result = assess(db,string(d,"item"),string(d,"customer"),actor)
    elif action=="remind":
        generate_reminders(db)
    else:
        raise ValueError("未知操作")
    # Legacy ingestion archives every input row and its result in this same transaction.
    if action in ("item","relation") and user.get("erp_legacy_archive_id"):
        return result
    audit_fields = {k:v for k,v in d.items() if k not in ("data","sample_proof")}
    if action=="batch_receive":
        audit_fields={"received_count":result["received_count"],"already_received":result["already_received"],
                      "skipped_count":result.get("skipped_count",0),
                      "sample_ids":result["task_ids"][:20]}
    audit_fields.pop("approval_versions",None)
    if action=="approve" and result.get("approval_versions"):
        audit_fields["approval_versions"]=result["approval_versions"]
    if action=="close":
        audit_fields["approval_versions"]=result["versions"]
    if action in ("submit","approve","reject"):
        audit_fields["revision"] = rev
    if action == "revise":
        # When the same request is retried, retain the original source revision.
        audit_fields["revision"] = result["diff"][0]["before"]
        audit_fields["event_id"]="material-revision:"+js([result["material"],result["revision"]-1])
    if action=="relation" and user.get("mes_vendor_sync") and user.get("mes_change"):
        audit(db,actor,"MES分销关系同步",{**user["mes_change"],**audit_fields})
    else:
        audit(db,actor,action,audit_fields)
    return result
