"""Review ownership, controlled decisions and comparable correction evidence."""
import json

from core import COMPANY, audit, js, latest, one, other_component_lines, require, rows, standards_for
from history import utc_now


TARGETS = ("基础资料", "成分与 MSDS", "检测报告", "物料关联与用量", "调查反馈", "其他资料")
CATEGORIES = ("资料缺失", "数据不一致", "报告无效或过期", "关联或用量错误", "说明不充分", "其他")


def subject(record):
    if "kind" in record:
        return "task", str(record["id"])
    return "material", js([record["id"], record["revision"]])


def stage(db, record, *, internal=True):
    if not internal:
        public=one(db,"""select round_token,(reviewer is not null) as under_review from flow_review_stage
                         where subject=? and ref=?""",*subject(record))
        if public:
            public["under_review"]=bool(public["under_review"])
        return public
    return one(db, """select s.round_token,s.reviewer,s.started_at,
                        (s.reviewer is not null and a.name is null) as can_reassign
                      from flow_review_stage s left join account a
                        on a.name=s.reviewer and a.enabled=1 and a.role='reviewer'
                      where s.subject=? and s.ref=?""", *subject(record))


def set_submitted(db, record):
    db.execute("""insert into flow_review_stage(subject,ref,round_token) values(?,?,?)
                  on conflict(subject,ref) do update set round_token=excluded.round_token,reviewer=null,started_at=null""",
               (*subject(record), utc_now()))


def clear_stage(db, record):
    db.execute("delete from flow_review_stage where subject=? and ref=?", subject(record))


def check_round(db, record, data, actor=None):
    active = stage(db, record) or {}
    if "expected_round" in data:
        require(data["expected_round"] == active.get("round_token"), "送审批次已变化，请刷新后再办理")
    if actor:
        require(not active.get("reviewer") or active["reviewer"] == actor, "已有其他员工开始审核")
    return active


def start_review(db, record, data, user):
    require(user["role"] == "reviewer" and record["state"] == "REVIEW", "仅审核员可开始办理待审核流程")
    active = check_round(db, record, data)
    reviewer = active.get("reviewer")
    require(not reviewer or reviewer == user["name"] or active.get("can_reassign"), "已有其他员工开始审核")
    if not active:
        set_submitted(db, record)
    if reviewer != user["name"]:
        db.execute("update flow_review_stage set reviewer=?,started_at=? where subject=? and ref=?",
                   (user["name"], utc_now(), *subject(record)))
        detail = {subject(record)[0]:record["id"]}
        if reviewer:
            detail["previous_reviewer"] = reviewer
        audit(db,user["name"],"开始审核",detail)
    return stage(db, record)


def approval_versions(db, data):
    customer = data.get("customer") or COMPANY
    require(isinstance(customer, str) and len(customer) <= 200, "客户名称无效")
    _, versions, gaps = standards_for(db, customer)
    require(not gaps, "；".join(gaps))
    if "expected_versions" in data:
        require(data["expected_versions"] == versions, "判据版本已经变化，请刷新后重新审核")
    return versions


def material_fields(db, m):
    fields = {label:m.get(key) for key,label in (("name","材料名称"),("class","材料类别"),("maker","生产厂家"),("model","材料型号"),("color","均质材料颜色"))}
    mr = (m["id"],m["revision"])
    for row in rows(db,"select cas,ppm from composition where material=? and revision=?",*mr):
        fields["成分 / "+row["cas"]+" (ppm)"] = row["ppm"]
    other = one(db,"select remark from draft_other_detail where material=? and revision=?",*mr)
    if other:
        fields["其他成分说明"] = other["remark"]
    for line in other_component_lines(db,*mr):
        prefix=f"无 CAS 成分 {line['line_no']} / "
        fields[prefix+"名称"]=line["name"]
        fields[prefix+"含量 (ppm)"]=line["ppm"]
        fields[prefix+"备注"]=line["remark"]
    fields["符合性调查"] = "、".join(r["name"] for r in rows(db,
        "select name from survey where material=? and revision=? order by name",*mr))
    files=rows(db,"""select kind,slot,sha,filename from material_file_version f where material=? and revision=?
                    and version=(select max(version) from material_file_version v where v.material=f.material
                    and v.revision=f.revision and v.kind=f.kind and v.slot=f.slot)""",*mr)
    for f in files:
        if f["sha"]:
            fields[f"{f['kind']} 附件 / {f['slot']}"] = f["filename"]+" · "+f["sha"]
    for kind, report in latest(db,*mr).items():
        prefix = {"TEST":"RoHS","MSDS":"MSDS","REACH":"REACH","HALOGEN":"卤素"}.get(kind,kind)+" / "
        for key,label in (("number","报告编号"),("issued","签发日"),("expires","到期日"),("sha","原件指纹")):
            fields[prefix+label] = report[key]
        metadata = one(db,"select issuer,conclusion from report_metadata where evidence_id=?", report["id"]) or {}
        fields[prefix+"机构"] = metadata.get("issuer")
        fields[prefix+"结论"] = metadata.get("conclusion")
        for k,v in json.loads(report["values_json"] or "{}").items():
            fields[prefix+k+("" if str(v).endswith(" µg/cm²") else " (ppm)")] = v
        for row in rows(db,"select substance,code from evidence_exemption where evidence_id=?",report["id"]):
            fields[prefix+row["substance"]+" 豁免"] = row["code"]
        for row in rows(db,"select substance,basis_sha,rationale,expires,customer,customer_acceptance from rohs_claim_review where evidence_id=?",report["id"]):
            for key,title in (("basis_sha","依据指纹"),("rationale","适用性说明"),("expires","到期日"),("customer","客户"),("customer_acceptance","客户接受情况")):
                fields[prefix+row["substance"]+" 豁免 "+title]=row[key]
    return fields


def snapshot(db, record):
    if "kind" not in record:
        return material_fields(db, record)
    if record["kind"] == "环保调查":
        fields={"调查反馈":record.get("survey_response")}
        files=rows(db,"""select filename,sha from survey_reply_attachment where task_id=? and round_number=(
                   select max(round_number) from survey_reply_submission where task_id=?) order by filename,sha""",record["id"],record["id"])
        if files:
            fields["调查反馈附件"]="、".join(f["filename"]+" · "+f["sha"] for f in files)
        return fields
    fields = {"认证反馈":record.get("supplier_feedback")}
    links = rows(db,"""select l.id,l.path,l.weight,l.unit,l.quantity,m.id as material,m.revision,m.name,m.class,m.maker,m.model
                       from link l join material m on m.id=l.material where l.item=? and m.supplier=? order by l.id""",
                 record["item"],record["supplier"])
    seen = set()
    for l in links:
        mid = l["material"]
        for key,label in (("path","位置"),("weight","单重"),("unit","单位"),("quantity","数量")):
            fields[f"{mid} / 关联 {l['id']} / {label}"] = l[key]
        if mid not in seen:
            fields[mid+" / 版本"] = l["revision"]
            fields.update({mid+" / "+key:value for key,value in material_fields(db,{**l,"id":mid}).items()})
            seen.add(mid)
    return fields


def return_case(db, record, data, user):
    check_round(db,record,data,user["name"])
    case = data.get("rectification")
    # Earlier local integration clients did not supply a structured return.
    if case is None and not data.get("material_return_note_only") and not user.get("require_review_token"):
        clear_stage(db,record)
        return
    if subject(record)[0]=="material" and data.get("material_return_note_only") is True:
        reason=data.get("reason")
        require(isinstance(reason,str) and 0<len(reason.strip())<=1000,"请填写有效的驳回意见")
        case={"target":"","category":"","checklist":[reason.strip()]}
    else:
        require(isinstance(case,dict) and case.get("target") in TARGETS and case.get("category") in CATEGORIES,
            "请选择退回对象与原因分类")
    items = case.get("checklist")
    require(isinstance(items,list) and 1 <= len(items) <= 30 and
            all(isinstance(i,str) and 0<len(i.strip())<=(1000 if not case["target"] else 400) for i in items), "请逐项填写需要供应商补充的内容")
    prev = one(db,"select max(cycle) as cycle from flow_rectification where subject=? and ref=?",*subject(record))
    db.execute("""insert into flow_rectification(subject,ref,cycle,returned_at,actor,target,category,checklist,baseline)
                  values(?,?,?,?,?,?,?,?,?)""", (*subject(record),(prev["cycle"] or 0)+1,utc_now(),user["name"],
                                                case["target"],case["category"],js([i.strip() for i in items]),js(snapshot(db,record))))
    clear_stage(db,record)


def case_info(db, record, *, internal=True):
    case = one(db,"""select cycle,target,category,checklist,correction_note,differences from flow_rectification
                     where subject=? and ref=? order by cycle desc limit 1""",*subject(record))
    if case:
        case["checklist"] = json.loads(case["checklist"])
        case["differences"] = json.loads(case["differences"] or "[]")
        if not internal:
            case["differences"]=[change for change in case["differences"] if " 豁免 " not in change["field"]]
    return case


def resubmit(db, record, data, *, legacy_return=False):
    old = one(db,"""select cycle,baseline from flow_rectification where subject=? and ref=?
                    order by cycle desc limit 1""", *subject(record))
    if old or legacy_return:
        note = data.get("correction_note")
        require(isinstance(note,str) and 0<len(note.strip())<=4000, "请填写本次整改说明，再提交审核")
        if old:
            before, after = json.loads(old["baseline"]), snapshot(db,record)
            diff = [{"field":k,"before":before.get(k),"after":after.get(k)} for k in sorted(before.keys()|after.keys())
                    if before.get(k) != after.get(k)]
            db.execute("""update flow_rectification set correction_note=?,differences=? where subject=? and ref=? and cycle=?""",
                       (note.strip(), js(diff), *subject(record),old["cycle"]))
    set_submitted(db,record)


def withdraw(db, record, data, user):
    require(user["role"]=="supplier" and record["supplier"]==user["supplier"] and record["state"]=="REVIEW",
            "仅可撤回本厂待审核的送审记录")
    active = check_round(db,record,data)
    kind, _ = subject(record)
    if kind=="material":
        # Older callers could withdraw only before an employee claimed the submission.
        if active.get("reviewer"):
            require("expected_round" in data, "请刷新后确认要撤回的送审批次")
        db.execute("update material set state='DRAFT' where id=?",(record["id"],))
        audit(db,user["name"],"撤回材料审核",{"material":record["id"],"revision":record["revision"],
             "round_token":active.get("round_token"),"reviewer":active.get("reviewer")})
    else:
        require(not active.get("reviewer"), "审核员已开始办理，请联系审核员处理")
        db.execute("update task set state='OPEN' where id=?",(record["id"],))
        if record["kind"]!="环保调查":
            db.execute("update task_submission set submitted_at='',review_note='' where task_id=?",(record["id"],))
        else:
            db.execute("update survey_task set review_note='' where task_id=?",(record["id"],))
        action="撤回调查审核" if record["kind"]=="环保调查" else "撤回认证审核"
        audit(db,user["name"],action,{"task_id":record["id"],"reason":"供应商撤回本次送审"})
    clear_stage(db,record)
    return {"state":"DRAFT" if kind=="material" else "OPEN"}
