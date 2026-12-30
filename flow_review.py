"""Review ownership, controlled decisions and comparable correction evidence."""
import json
from flask import current_app, has_app_context

from core import COMPANY, audit, js, latest, one, other_component_lines, require, rows, standards_for
from history import utc_now
from iam_auth import active_employee, active_employees
from flow_review_archive import capture


TARGETS = ("基础资料", "成分与 MSDS", "检测报告", "物料关联与用量", "调查反馈", "其他资料")
CATEGORIES = ("资料缺失", "数据不一致", "报告无效或过期", "关联或用量错误", "说明不充分", "其他")


def subject(record):
    if "kind" in record:
        return "task", str(record["id"])
    return "material", js([record["id"], record["revision"]])


def _local():
    return not has_app_context() or current_app.config.get("AUTH_MODE") == "local"


def fill_reviewers(db, records):
    """Resolve active reviewers in bulk with the same IAM rules as a single claim."""
    assigned = [entry for entry in records if entry.get("current_reviewer")]
    if not assigned:
        return
    if len(assigned)==1:
        person = active_employee(db,assigned[0]["current_reviewer"],local=_local())
        employees = {person["name"]:person["display_name"]} if person else {}
    else:
        employees = active_employees(db,local=_local())
    configured = None
    for entry in assigned:
        owner = entry["current_reviewer"]
        entry["can_reassign"] = owner not in employees
        label = employees.get(owner) or entry.get("reviewer_name")
        if not label and owner.startswith("iam:"):
            if configured is None:
                configured = {r["employee"]:r["display_name"] for r in db.execute("select employee,display_name from rd_owner")}
            label = configured.get(owner[4:])
        entry["reviewer_name"] = label


def stage(db, record, *, internal=True):
    if not internal:
        public=one(db,"""select round_token,(started_at is not null) as under_review from flow_review_stage
                         where subject=? and ref=?""",*subject(record))
        if public:
            public["under_review"]=bool(public["under_review"])
        return public
    current = one(db, """select round_token,reviewer,started_at from flow_review_stage
                        where subject=? and ref=?""", *subject(record))
    if current:
        reviewer = current["reviewer"]
        owner = {"current_reviewer":reviewer}
        fill_reviewers(db,[owner])
        current["can_reassign"] = owner.get("can_reassign",False)
        current["reviewer_name"] = owner.get("reviewer_name")
    return current


def _linked_reviewers(db, materials):
    """A shared material only has an owner if every linked part points to the same person."""
    from rd_config import reviewers_for_items
    marks = ",".join("?" for _ in materials)
    links = rows(db, f"select distinct material,item from link where material in ({marks})", *materials)
    items = sorted({row["item"] for row in links if row["item"]})
    assignments = reviewers_for_items(db, items) if items else {}
    groups = {mid:set() for mid in materials}
    for row in links:
        groups[row["material"]].add(assignments.get(row["item"]))
    return {mid:owners.pop() if len(owners)==1 else None for mid,owners in groups.items()}


def _route_audit(db, record, reviewer, previous=None, *, rotated=False):
    detail = ({"task_id":record["id"], "item":record["item"]} if "kind" in record else
              {"material":record["id"], "revision":record["revision"]})
    if rotated:
        detail["assignment"] = "轮流分派"
    audit(db, "系统自动下发", "研发配置自动分派", dict(detail, reviewer=reviewer, previous_reviewer=previous))


def align_certification_reviews(db, supplier=None):
    """Keep one owner for a group of live tasks sharing the same pending revisions.

    Run in the submission/claim transaction. A claimed round takes precedence,
    otherwise inherit the first submitted parent, including its rotation result.
    A shared revision is one review, never a copy per parent.
    """
    from collections import defaultdict
    scope = " and t.supplier=?" if supplier else ""
    links = rows(db, """select distinct t.id,t.item,t.kind,t.supplier,m.id as mid,m.revision
        from task t join link l on l.item=t.item
        join material m on m.id=l.material and m.supplier=t.supplier and m.revision=l.valid_revision
        where t.state='REVIEW' and t.kind<>'环保调查' and m.state='REVIEW'""" + scope,
        *((supplier,) if supplier else ()))
    if not links:
        return 0
    graph,records = defaultdict(set),{}
    for row in links:
        material = dict(id=row["mid"],revision=row["revision"])
        parent,child = subject(row),subject(material)
        graph[parent].add(child)
        graph[child].add(parent)
        records[parent],records[child] = row,material
    stages = {}
    for kind in ("task","material"):
        refs = [ref for k,ref in graph if k==kind]
        for i in range(0,len(refs),400):
            batch = refs[i:i+400]
            marks = ",".join("?" for _ in batch)
            for entry in rows(db,f"""select ref,round_token,reviewer,started_at from flow_review_stage
                                 where subject=? and ref in ({marks})""",kind,*batch):
                stages[kind,entry["ref"]] = entry
    active = active_employees(db,local=_local())
    visited = set()
    changed = 0
    for root in graph:
        if root in visited:
            continue
        group,stack = set(),[root]
        while stack:
            node = stack.pop()
            if node not in group:
                group.add(node)
                stack.extend(graph[node]-group)
        visited.update(group)
        candidates = [key for key in group if key in stages and stages[key]["reviewer"] in active
                      and (key[0]=="task" or stages[key]["started_at"])]
        if not candidates:
            continue
        source = min(candidates,key=lambda k:(not stages[k]["started_at"],k[0]!="task",
                                              stages[k]["started_at"] or stages[k]["round_token"],k))
        owner = stages[source]["reviewer"]
        for key in sorted(group):
            entry = stages.get(key)
            if not entry or entry["started_at"] or entry["reviewer"]==owner:
                continue
            moved = db.execute("""update flow_review_stage set reviewer=? where subject=? and ref=?
                                  and round_token=? and started_at is null""",(owner,*key,entry["round_token"]))
            if moved.rowcount:
                _route_audit(db,records[key],owner,entry["reviewer"])
                changed += 1
    return changed


def _assignments(db, records, *, team=None, existing=None):
    """Prefer a single category owner. Never rotate a pending review on a repeated link edit."""
    from rd_config import eligible_owners, reviewers_for_items, rotate_reviewers
    materials = [m["id"] for m in records if "kind" not in m]
    linked = {}
    for start in range(0,len(materials),400):
        linked.update(_linked_reviewers(db,materials[start:start+400]))
    tasks = reviewers_for_items(db,[t["item"] for t in records if "kind" in t and t.get("item")])
    owners = []
    for record in records:
        owner = tasks.get(record.get("item")) if "kind" in record else linked.get(record["id"])
        if not owner and existing:
            owner = existing.get(subject(record)[1])
        owners.append(owner)
    missing = owners.count(None)
    if missing and team is None:
        team = eligible_owners(db)
    rotation = iter(rotate_reviewers(db,team,missing))
    return [(record,owner or next(rotation,None),not owner) for record,owner in zip(records,owners)]


def assign_pending_reviewers(db):
    """Backfill only open, unclaimed certification rounds under the caller's write lock."""
    from rd_config import eligible_owners
    team = eligible_owners(db)
    if not team:
        return align_certification_reviews(db)
    reserved = {(r["subject"],r["ref"]) for r in db.execute("""select subject,ref from flow_review_stage
                where coalesce(reviewer,'')<>'' or started_at is not null""")}
    tasks = rows(db,"""select id,item,kind from task where state='REVIEW' and kind<>'环保调查' order by id""")
    materials = rows(db,"select id,revision from material where state='REVIEW' order by id")
    waiting = [record for record in tasks+materials if subject(record) not in reserved]
    count = 0
    for record,reviewer,rotated in _assignments(db,waiting,team=team):
        result = db.execute("""insert into flow_review_stage(subject,ref,round_token,reviewer) values(?,?,?,?)
            on conflict(subject,ref) do update set reviewer=excluded.reviewer
            where flow_review_stage.started_at is null and coalesce(flow_review_stage.reviewer,'')=''""",
            (*subject(record),utc_now(),reviewer))
        if result.rowcount:
            count += 1
            _route_audit(db,record,reviewer,rotated=rotated)
    return count + align_certification_reviews(db)


def sync_linked_reviewers(db, materials):
    # A supplier may submit a material before linking it. Never transfer a claimed review.
    waiting = {subject(m)[1]:m for m in materials if m["state"]=="REVIEW"}
    if not waiting:
        return
    marks = ",".join("?" for _ in waiting)
    stages = rows(db, f"""select ref,reviewer,round_token from flow_review_stage where subject='material'
                        and started_at is null and ref in ({marks}) order by ref""",*waiting)
    if not stages:
        return
    assigned = _assignments(db,[waiting[s["ref"]] for s in stages],
                            existing={s["ref"]:s["reviewer"] or None for s in stages})
    for active,(material,reviewer,rotated) in zip(stages,assigned):
        if active["reviewer"] == reviewer:
            continue
        result = db.execute("""update flow_review_stage set reviewer=?
                               where subject='material' and ref=? and round_token=? and started_at is null""",
                            (reviewer,active["ref"],active["round_token"]))
        if result.rowcount:
            _route_audit(db, material, reviewer, active["reviewer"],rotated=rotated)
    for supplier in {m.get("supplier") for m in waiting.values() if m.get("supplier")}:
        align_certification_reviews(db,supplier)


def set_submitted(db, record, *, route=False):
    reviewer = None
    rotated = False
    if route and record.get("kind") != "环保调查":
        _,reviewer,rotated = _assignments(db,[record])[0]
    db.execute("""insert into flow_review_stage(subject,ref,round_token,reviewer) values(?,?,?,?)
                  on conflict(subject,ref) do update set round_token=excluded.round_token,
                  reviewer=excluded.reviewer,started_at=null""", (*subject(record), utc_now(), reviewer))
    if reviewer:
        _route_audit(db, record, reviewer,rotated=rotated)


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
    if reviewer != user["name"] or not active.get("started_at"):
        db.execute("update flow_review_stage set reviewer=?,started_at=? where subject=? and ref=?",
                   (user["name"], utc_now(), *subject(record)))
        detail = {subject(record)[0]:record["id"]}
        if reviewer and reviewer != user["name"]:
            detail["previous_reviewer"] = reviewer
        audit(db,user["name"],"开始审核",detail)
        if record.get("supplier") and record.get("kind")!="环保调查":
            align_certification_reviews(db,record["supplier"])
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
        if kind=="REACH":
            from supplemental_results import read_use_notes
            for key,note in read_use_notes(db,report["id"]).items():
                fields[prefix+key+" 用途备注"]=note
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
    # Preserve the old unstructured local API. The survey form always sends its round.
    survey_note = case is None and record.get("kind")=="环保调查" and (
        "expected_round" in data or user.get("require_review_token"))
    if case is None and not survey_note and not data.get("material_return_note_only") and not user.get("require_review_token"):
        capture(db,record,"reject",user["name"],note=data.get("reason"))
        clear_stage(db,record)
        return
    if survey_note or (subject(record)[0]=="material" and data.get("material_return_note_only") is True):
        reason=data.get("reason")
        limit=2000 if survey_note else 1000
        require(isinstance(reason,str) and 0<len(reason.strip())<=limit,"请填写有效的驳回意见")
        case={"target":"","category":"","checklist":[reason.strip()]}
    else:
        limit=400
        require(isinstance(case,dict) and case.get("target") in TARGETS and case.get("category") in CATEGORIES,
            "请选择退回对象与原因分类")
    items = case.get("checklist")
    require(isinstance(items,list) and 1 <= len(items) <= 30 and
            all(isinstance(i,str) and 0<len(i.strip())<=limit for i in items), "请逐项填写需要供应商补充的内容")
    prev = one(db,"select max(cycle) as cycle from flow_rectification where subject=? and ref=?",*subject(record))
    db.execute("""insert into flow_rectification(subject,ref,cycle,returned_at,actor,target,category,checklist,baseline)
                  values(?,?,?,?,?,?,?,?,?)""", (*subject(record),(prev["cycle"] or 0)+1,utc_now(),user["name"],
                                                case["target"],case["category"],js([i.strip() for i in items]),js(snapshot(db,record))))
    capture(db,record,"reject",user["name"],note=data.get("reason"),rectification=case)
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
    set_submitted(db,record,route=True)


def withdraw(db, record, data, user):
    require(user["role"]=="supplier" and record["supplier"]==user["supplier"] and record["state"]=="REVIEW",
            "仅可撤回本厂待审核的送审记录")
    active = check_round(db,record,data)
    kind, _ = subject(record)
    if kind=="material":
        # Older callers could withdraw only before an employee claimed the submission.
        if active.get("started_at"):
            require("expected_round" in data, "请刷新后确认要撤回的送审批次")
        db.execute("update material set state='DRAFT' where id=?",(record["id"],))
        audit(db,user["name"],"撤回材料审核",{"material":record["id"],"revision":record["revision"],
             "round_token":active.get("round_token"),"reviewer":active.get("reviewer")})
    else:
        require(not active.get("started_at"), "审核员已开始办理，请联系审核员处理")
        db.execute("update task set state='OPEN' where id=?",(record["id"],))
        if record["kind"]!="环保调查":
            db.execute("update task_submission set submitted_at='',review_note='' where task_id=?",(record["id"],))
        else:
            db.execute("update survey_task set review_note='' where task_id=?",(record["id"],))
        action="撤回调查审核" if record["kind"]=="环保调查" else "撤回认证审核"
        audit(db,user["name"],action,{"task_id":record["id"],"reason":"供应商撤回本次送审"})
    capture(db,record,"withdraw",user["name"])
    clear_stage(db,record)
    return {"state":"DRAFT" if kind=="material" else "OPEN"}
