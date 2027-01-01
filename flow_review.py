"""Review ownership, controlled decisions and comparable correction evidence."""
import json
import random
from collections import defaultdict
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


def _material_routes(db, materials, current):
    """Direct parent > category. Borrow only from valid links of this supplier.

    A borrowed owner is never evidence for another assignment. One person has
    one chance regardless of how many materials, usages or tasks they own.
    """
    from rd_config import reviewers_for_items
    if not materials:
        return {}
    suppliers = sorted({m["supplier"] for m in materials if m.get("supplier")})
    if not suppliers:
        return {}
    links = []
    for offset in range(0,len(suppliers),400):
        batch = suppliers[offset:offset+400]
        marks = ",".join("?" for _ in batch)
        links.extend(rows(db,f"""select distinct m.id,m.supplier,m.state,m.revision,l.item,l.valid_revision,
                 s.reviewer,s.started_at,s.round_token,t.id as task_id
            from material m join link l on l.material=m.id
            left join task t on t.item=l.item and t.supplier=m.supplier
                         and t.kind<>'环保调查' and t.state='REVIEW'
            left join flow_review_stage s on s.subject='task' and s.ref=cast(t.id as text)
            where m.supplier in ({marks})""",*batch))
    active = active_employees(db,local=_local())
    linked, live, category = set(),defaultdict(list),defaultdict(set)
    by_supplier = defaultdict(set)
    valid = [l for l in links if l["item"] and l["valid_revision"]==l["revision"] and l["revision"]>0]
    owned = {(l["id"],l["item"]) for l in valid if l["reviewer"] in active}
    configured = reviewers_for_items(db,sorted({l["item"] for l in valid}))
    for link in valid:
        mid = link["id"]
        linked.add(mid)
        owner = link["reviewer"]
        if owner in active:
            live[mid].append((not link["started_at"],link["started_at"] or link["round_token"],
                              link["task_id"],owner))
        elif (mid,link["item"]) not in owned and configured.get(link["item"]):
            category[mid].add(configured[link["item"]])
        if link["state"] in ("REVIEW","PUBLISHED"):
            by_supplier[link["supplier"]].add(mid)

    # When the supplier is still filling the parent task, a linked material
    # may already be under review. Its claimant is an actual owner. A mere
    # provisional assignment is never used as new evidence.
    claimed = {}
    refs = {subject(l)[1]:l["id"] for l in valid if l["state"]=="REVIEW" and not live[l["id"]]}
    keys = list(refs)
    for offset in range(0,len(keys),400):
        batch = keys[offset:offset+400]
        marks = ",".join("?" for _ in batch)
        for s in rows(db,f"""select ref,reviewer from flow_review_stage where subject='material'
                         and ref in ({marks}) and started_at is not null""",*batch):
            if s["reviewer"] in active:
                claimed[refs[s["ref"]]] = s["reviewer"]

    direct = {}
    for mid in linked:
        if live[mid]:
            direct[mid] = (min(live[mid])[-1],"跟随物料审核人")
        elif mid in claimed:
            direct[mid] = (claimed[mid],"保留已开始审核的负责人")
        elif category[mid]:
            choices = category[mid]
            direct[mid] = (current[mid] if current.get(mid) in choices else min(choices),"按关联物料分类")
    pools = defaultdict(set)
    for supplier,mids in by_supplier.items():
        for mid in mids:
            # Keep all distinct parent owners, including when one published
            # material is shared by multiple part types. Only use a category
            # for a part that has no active parent reviewer of its own.
            if mid in claimed:
                pools[supplier].add(claimed[mid])
            else:
                pools[supplier].update(entry[-1] for entry in live[mid])
                pools[supplier].update(category[mid])

    assignments = {}
    stale = {l["id"] for l in links} - linked
    for m in materials:
        mid = m["id"]
        before = current.get(mid)
        if mid in direct:
            assignments[mid] = direct[mid]
            continue
        pool = pools[m.get("supplier")]
        if mid in linked or not pool or (mid in stale and before in active):
            # A stale revision is not a supplier reference. An existing active
            # reviewer can keep their round while there is no usable evidence.
            assignments[mid] = (before if before in active else None, "待明确物料负责人")
        elif len(pool)==1:
            assignments[mid] = (next(iter(pool)), "跟随同供应商关联物料负责人")
        else:
            owner = before if before in pool else random.choice(sorted(pool))
            assignments[mid] = (owner, "同供应商关联物料负责人中随机分配")
    return assignments


def _route_audit(db, record, reviewer, previous=None, *, assignment=None):
    detail = ({"task_id":record["id"], "item":record["item"]} if "kind" in record else
              {"material":record["id"], "revision":record["revision"]})
    if assignment:
        detail["assignment"] = assignment
    audit(db, "系统自动下发", "研发配置自动分派", dict(detail, reviewer=reviewer, previous_reviewer=previous))


def _align_parent_groups(db, supplier=None):
    """Keep one owner for a group of live tasks sharing the same pending revisions.

    Prefer an active parent, first claimed then first submitted. A material
    claimed before its parent arrived keeps that claim but cannot transfer
    the parent or its other children to a different reviewer.
    """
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
        source = min(candidates,key=lambda k:(k[0]!="task",not stages[k]["started_at"],
                                              stages[k]["started_at"] or stages[k]["round_token"],k))
        owner = stages[source]["reviewer"]
        for key in sorted(group):
            entry = stages.get(key)
            if not entry or entry["started_at"] or entry["reviewer"]==owner:
                continue
            moved = db.execute("""update flow_review_stage set reviewer=? where subject=? and ref=?
                                  and round_token=? and started_at is null""",(owner,*key,entry["round_token"]))
            if moved.rowcount:
                _route_audit(db,records[key],owner,entry["reviewer"],assignment="同一物料及共用均质统一审核")
                changed += 1
    return changed


def _assignments(db, records, *, team=None, existing=None):
    from rd_config import eligible_owners, reviewers_for_items, rotate_reviewers
    materials = [m for m in records if "kind" not in m]
    linked = _material_routes(db,materials,existing or {})
    tasks = reviewers_for_items(db,[t["item"] for t in records if "kind" in t and t.get("item")])
    routing = []
    for record in records:
        if "kind" in record:
            routing.append((tasks.get(record.get("item")), "按物料分类"))
        else:
            routing.append(linked.get(record["id"],(None,"")))
    # Keep the existing team rotation for unclassified part certifications
    # and legacy records without a supplier. Never use it for a supplier's
    # standalone material while waiting for the supplier's first valid link.
    def fallback(record,owner):
        return not owner and ("kind" in record or not record.get("supplier"))
    missing = sum(fallback(r,o) for r,(o,_) in zip(records,routing))
    if missing and team is None:
        team = eligible_owners(db)
    rotation = iter(rotate_reviewers(db,team,missing))
    return [(r,next(rotation,None),"轮流分派") if fallback(r,o) else (r,o,why)
            for r,(o,why) in zip(records,routing)]


def align_certification_reviews(db, supplier=None):
    """Resolve shared parent rounds before assigning standalone material reviews."""
    changed = _align_parent_groups(db,supplier)
    scope = " and supplier=?" if supplier else ""
    pending = rows(db,"""select id,supplier,revision from material
        where state='REVIEW' and coalesce(supplier,'')<>''"""+scope,*((supplier,) if supplier else ()))
    if not pending:
        return changed
    by_ref = {subject(m)[1]:m for m in pending}
    refs = list(by_ref)
    stages = []
    for offset in range(0,len(refs),400):
        batch = refs[offset:offset+400]
        marks = ",".join("?" for _ in batch)
        stages.extend(rows(db,f"""select ref,reviewer,round_token from flow_review_stage
             where subject='material' and started_at is null and ref in ({marks}) order by ref""",*batch))
    current = {by_ref[s["ref"]]["id"]:s["reviewer"] for s in stages}
    routes = _material_routes(db,[by_ref[s["ref"]] for s in stages],current)
    for entry in stages:
        material = by_ref[entry["ref"]]
        owner,reason = routes[material["id"]]
        if not owner or owner==entry["reviewer"]:
            continue
        moved = db.execute("""update flow_review_stage set reviewer=? where subject='material'
            and ref=? and round_token=? and started_at is null and coalesce(reviewer,'')=coalesce(?,'')""",
            (owner,entry["ref"],entry["round_token"],entry["reviewer"]))
        if moved.rowcount:
            _route_audit(db,material,owner,entry["reviewer"],assignment=reason)
            changed += 1
    return changed


def assign_pending_reviewers(db):
    """Backfill only open, unclaimed certification rounds under the caller's write lock."""
    from rd_config import eligible_owners
    team = eligible_owners(db)
    reserved = {(r["subject"],r["ref"]) for r in db.execute("""select subject,ref from flow_review_stage
                where coalesce(reviewer,'')<>'' or started_at is not null""")}
    tasks = rows(db,"""select id,item,kind from task where state='REVIEW' and kind<>'环保调查' order by id""")
    materials = rows(db,"select id,revision,supplier from material where state='REVIEW' order by id")
    waiting = [record for record in tasks+materials if subject(record) not in reserved]
    count = 0
    for record,reviewer,assignment in _assignments(db,waiting,team=team):
        if not reviewer:
            if record.get("supplier") and "kind" not in record:
                # Old pending revisions may predate flow_review_stage. Keep
                # them in the public queue until the first usable link arrives.
                db.execute("""insert into flow_review_stage(subject,ref,round_token,reviewer)
                              values(?,?,?,null) on conflict(subject,ref) do nothing""",
                           (*subject(record),utc_now()))
            continue
        result = db.execute("""insert into flow_review_stage(subject,ref,round_token,reviewer) values(?,?,?,?)
            on conflict(subject,ref) do update set reviewer=excluded.reviewer
            where flow_review_stage.started_at is null and coalesce(flow_review_stage.reviewer,'')=''""",
            (*subject(record),utc_now(),reviewer))
        if result.rowcount:
            count += 1
            _route_audit(db,record,reviewer,assignment=assignment)
    return count + align_certification_reviews(db)


def sync_linked_reviewers(db, materials):
    # A link on one material can also give other unlinked materials a first
    # supplier-specific owner. Reconcile the affected suppliers once per batch.
    for supplier in sorted({m["supplier"] for m in materials if m.get("supplier")}):
        align_certification_reviews(db,supplier)


def set_submitted(db, record, *, route=False):
    reviewer = None
    assignment = None
    if route and record.get("kind") != "环保调查":
        _,reviewer,assignment = _assignments(db,[record])[0]
    db.execute("""insert into flow_review_stage(subject,ref,round_token,reviewer) values(?,?,?,?)
                  on conflict(subject,ref) do update set round_token=excluded.round_token,
                  reviewer=excluded.reviewer,started_at=null""", (*subject(record), utc_now(), reviewer))
    if reviewer:
        _route_audit(db, record, reviewer,assignment=assignment)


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


def resubmit(db, record, data, *, legacy_return=False, route=True):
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
    set_submitted(db,record,route=route)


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
    if record.get("supplier") and record.get("kind")!="环保调查":
        align_certification_reviews(db,record["supplier"])
    return {"state":"DRAFT" if kind=="material" else "OPEN"}
