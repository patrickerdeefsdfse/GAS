"""Employee-only approval history and pending review hints, without reading report bodies."""
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone

import flow_review
from core import one, require, rows
from material_auto import ACTOR, category_reason, supported_category


def annotate_approvals(db, tasks, materials):
    """Employee overview: bind a decision to the exact supplier, subject and approved version.

    Never classify a suggestion, an assignment or a missing historical event as a decision.
    Only the newest past publication is displayed while a replacement is being prepared.
    """
    targets = {"task":{}, "material":{}}
    for task in tasks:
        if task["state"] == "CLOSED" and task["kind"] != "环保调查":
            targets["task"][str(task["id"]),task["supplier"],None] = task
    for material in materials:
        shown = material if material["state"] == "PUBLISHED" else next(iter(material.get("published_flows", ())),None)
        if shown:
            targets["material"][material["id"],material["supplier"],shown["revision"]] = shown
    for subject, group in targets.items():
        refs = [k[0] for k in group]
        for offset in range(0,len(refs),400):
            batch = refs[offset:offset+400]
            marks = ",".join("?" for _ in batch)
            for row in db.execute(f"""select ref,supplier,revision,actor from flow_review_archive
                       where subject=? and ref in ({marks}) and action='approve' order by id""",
                       (subject,*batch)):
                target = group.get((row["ref"],row["supplier"],row["revision"]))
                if target is not None and row["actor"]:
                    target["approved_by"] = "automatic" if row["actor"] == ACTOR else "manual"


def _history(db, today):
    # utc_now writes UTC ISO timestamps. Include the first and exclude the last
    # midnight in Beijing. A submission may predate the reporting window.
    start = today - timedelta(days=29)
    def utc(day):
        return (datetime.combine(day, time.min) - timedelta(hours=8)).isoformat()

    groups = {key: dict(subject=key, label=label, approved=0, automatic=0, manual=0, rejected=0)
              for key, label in (("material", "均质材料"), ("task", "物料"))}
    seconds = timed = 0
    recent = []
    for row in db.execute("""select a.subject,a.action,a.actor,a.captured_at,a.ref,a.supplier,
               p.action as previous,p.captured_at as submitted,a.revision,p.revision as preceding_revision
          from flow_review_archive a
          left join flow_review_archive p on p.id=(
              select b.id from flow_review_archive b
              where b.subject=a.subject and b.ref=a.ref and b.supplier=a.supplier and b.id<a.id
              order by b.id desc limit 1)
          where a.subject in ('material','task') and a.action in ('approve','reject')
          and a.captured_at>=? and a.captured_at<? order by a.captured_at desc,a.id desc""",
          (utc(start), utc(today+timedelta(days=1)))):
        group = groups[row["subject"]]
        if row["action"] == "reject":
            group["rejected"] += 1
            continue
        group["approved"] += 1
        group["automatic" if row["actor"] == ACTOR else "manual"] += 1
        if row["actor"] == ACTOR and len(recent)<50:
            recent.append(dict(subject=row["subject"],code=row["ref"],supplier=row["supplier"],
                               revision=row["revision"],approved_at=row["captured_at"]))
        if row["previous"] != "submit" or row["preceding_revision"] != row["revision"]:
            continue
        try:
            delta = datetime.fromisoformat(row["captured_at"]) - datetime.fromisoformat(row["submitted"])
        except (ValueError,TypeError):
            continue
        if delta.total_seconds() >= 0:
            timed += 1
            seconds += delta.total_seconds()
    totals = {k:sum(g[k] for g in groups.values()) for k in ("approved","automatic","manual","rejected")}
    pending_codes = {int(r["code"]):r for r in recent if r["subject"]=="task" and r["code"].isascii()
                     and r["code"].isdigit() and len(r["code"])<=19 and int(r["code"])<2**63}
    if pending_codes:
        marks = ",".join("?" for _ in pending_codes)
        for num in db.execute(f"select task_id,flow_no from task_flow_number where task_id in ({marks})",
                              tuple(pending_codes)):
            pending_codes[num["task_id"]]["code"] = num["flow_no"]
    return dict(**totals, recent_automatic=recent,from_date=start.isoformat(), through_date=today.isoformat(),
                auto_percent=round(totals["automatic"]*100/totals["approved"],1) if totals["approved"] else None,
                avg_hours=round(seconds/(3600*timed),2) if timed else None, timed=timed,
                approvals_by_type=list(groups.values()))


def _materials(db):
    return rows(db, """select m.id,m.supplier,m.revision,m.class,a.action,a.revision as submitted_revision,
               e.id as report,
               exists(select 1 from evidence_exemption x where x.evidence_id=e.id) as claimed,
               exists(select 1 from evidence_pdf_comparison c
                      where c.evidence_id=e.id and c.sha=e.sha) as compared,
               exists(select 1 from supplier_report_reading r where r.evidence_id=e.id) as has_reading
          from material m
          left join flow_review_archive a on a.id=(select h.id from flow_review_archive h
               where h.subject='material' and h.ref=m.id and h.supplier=m.supplier order by h.id desc limit 1)
          left join evidence e on e.id=(select f.id from evidence f
               where f.material=m.id and f.revision=m.revision and f.kind='TEST'
               order by f.issued desc nulls last, f.id desc limit 1)
          where m.state='REVIEW' order by m.id""")


def _tasks(db):
    return rows(db, """select t.id,t.kind,t.supplier,n.flow_no,a.action,
               count(m.id) as linked,
               count(case when m.state='REVIEW' then 1 end) as waiting,
               count(case when m.state='PUBLISHED' and l.valid_revision=m.revision then 1 end) as confirmed
          from task t left join task_flow_number n on n.task_id=t.id
          left join flow_review_archive a on a.id=(select h.id from flow_review_archive h
               where h.subject='task' and h.ref=cast(t.id as text) and h.supplier=t.supplier
               order by h.id desc limit 1)
          left join link l on l.item=t.item
          left join material m on m.id=l.material and m.supplier=t.supplier
          where t.state='REVIEW' and t.kind<>'环保调查'
          group by t.id,t.kind,t.supplier,n.flow_no,a.action order by t.id""")


def _hint(row):
    # These are metadata checks, not retrospective decisions. An existing
    # snapshot, issuer comparison or link is not proof of a positive verdict.
    if row["started"]:
        return "员工已开始审核"
    if not row["round_exists"]:
        return "待核对送审轮次"
    if row["subject"] == "material" and not supported_category(row["class"]):
        return category_reason(row["class"])
    if row["action"] != "submit" or row.get("submitted_revision") != row.get("revision"):
        return "缺少本轮送审归档"
    if row["subject"] == "task":
        if not row["linked"]:
            return "缺少均质材料关联"
        if row["waiting"]:
            return "等待关联均质材料审核"
        if row["confirmed"] != row["linked"]:
            return "待核实均质材料状态或关联版本"
    else:
        if not row["report"]:
            return "缺少本版 RoHS 报告"
        if row["claimed"]:
            return "豁免需人工核对"
        if not row["compared"]:
            return "尚无机构原件比对记录"
        if not row["has_reading"]:
            return "缺少 RoHS 识别记录"
    return "需查看流程核实其余审核条件"


def material_conditions(db, material, reports, attachments, stage, case, surveys, composition):
    """Live hints for one employee detail, never an audit result or a request to review.

    The detail already has versioned readings and issuer badges. Only fetch the
    submission header and account/standard flags; never open a PDF or call a model.
    """
    from a17_policy import _key
    from core import COMPANY
    mid, rev = material["id"], material["revision"]
    meta = one(db, """select a.action, a.revision,
                exists(select 1 from gate where supplier=? and frozen=1) as frozen,
                exists(select 1 from supplier_master where code=? and active=0) as disabled,
                exists(select 1 from standard where customer=? and version='A18' and active=1) as active
             from material m left join flow_review_archive a on a.id=(
               select h.id from flow_review_archive h where h.subject='material'
               and h.ref=m.id and h.supplier=m.supplier order by h.id desc limit 1)
             where m.id=?""", material["supplier"], material["supplier"], COMPANY, mid)
    issues = []

    def add(reason, next_step):
        issues.append(dict(reason=reason, next_step=next_step))

    category = material.get("class") or ""
    key = _key(category)
    if not supported_category(category):
        if key in ("油漆油墨","塑胶/油墨等"):
            step = "查看 RoHS 原件中的样品描述，确认是否单独取涂层送检，以及干燥或固化后的形态是否与实际使用一致。"
        elif key in ("胶粘剂","胶水"):
            step = "对照 MSDS 和 RoHS 原件，确认送检的是原胶还是固化后的胶层，再与实际使用状态核对。"
        elif key=="表面金属镀层":
            step = "查看报告中的镀层取样方式、六价铬检测方法和面积单位，按镀层要求核对。"
        else:
            step = "对照 MSDS 的成分和物料使用位置，确定具体材料类别、实际用途和适用条款。类别填错时请退回更正。"
        add(f"类别「{category or '未填写'}」 · {category_reason(category)}", step)
    if case:
        add("本轮涉及整改", "对照上次驳回原因和本次修改记录逐项核实。")
    if not stage or not stage.get("round_token") or meta["action"]!="submit" or meta["revision"]!=rev:
        add("本版送审轮次或送审归档待核对", "核对本次送审记录与原件。缺少本版送审资料时请联系供应商补充。")
    if meta["disabled"] or meta["frozen"]:
        add("供应商已停用或冻结", "请联系供应商管理员核对账号和供货状态。")
    if not meta["active"]:
        add("公司 A18 标准未启用", "请联系标准维护人员核对当前生效版本。")

    latest, extra = {}, {}
    # Use the latest issued version and skip deleted supplemental attachments.
    for report in reports:
        if report["revision"]==rev:
            latest.setdefault(report["kind"],report)
    for row in attachments:
        if row["revision"]==rev and row["slot"]!="primary":
            extra.setdefault((row["kind"],row["slot"]),row["sha"])
    missing = [title for kind,title in (("TEST","RoHS"),("MSDS","MSDS")) if kind not in latest]
    if missing:
        add("本版缺少 "+"、".join(missing)+" 报告", "请核对本版报告，确实缺件时退回供应商补传。")
    no_code = []
    for kind, title in (("TEST","RoHS"),("REACH","REACH"),("HALOGEN","卤素")):
        badge = latest.get(kind,{}).get("issuer_check") or {}
        if badge.get("reason_code")=="NO_CODE" and badge.get("status")=="UNVERIFIABLE":
            no_code.append(title)
    if no_code:
        add("、".join(no_code)+" 无二维码，需人工核验",
            "请通过检测机构官网或书面回执核对报告编号、日期和样品。无法自动下载机构原档，其余检查继续。")
    if (set(latest)-{"TEST","MSDS"} or any(extra.values()) or any(r["revision"]==rev for r in surveys)):
        add("涉及专项要求或补充资料", "核对专项要求、补充报告和对应材料是否一致。")
    if not any(r["revision"]==rev for r in composition):
        add("本版未找到成分明细", "请对照 MSDS 核对成分、CAS 号与质量占比。")

    test = latest.get("TEST")
    waiting = False
    if test:
        badge = test.get("issuer_check") or {}
        status = badge.get("status")
        waiting = status in ("QUEUED","RUNNING","RETRY")
        if not waiting and "RoHS" not in no_code and status not in ("IDENTICAL","STAMP_VERIFIED","PREVIEW_MATCH"):
            reason = {"DIFFERENT":"RoHS 与机构记录存在差异", "ISSUER_MATCH":"机构回执一致，仍缺原件比对",
                      "AWAITING_COMPARISON":"已取得机构原件，尚未完成比对"}.get(status,"RoHS 尚未与机构原件核验一致")
            add(reason,"查看下方二维码核验结果，对照机构原件核对报告编号、签发日期、样品及检测结果。")
        if test.get("exemptions"):
            add("RoHS 涉及豁免条款", "核实豁免条款的适用范围、证明材料及有效期。")
        reading = test.get("supplier_reading") or {}
        if reading.get("additional_readings") or len(reading.get("available_samples") or [])>1:
            add("RoHS 有多个样品或附加检测项", "确认本材料对应的样品编号，逐项核对该样品检测结果。")
        elif (not reading.get("whole_report") or reading.get("unread_pages")
              or reading.get("source_sha")!=test.get("sha")):
            add("RoHS 原件缺少完整的本版识别记录", "请对照原件逐页核对样品、十项读数和单位。")
    if stage and stage.get("started_at") is not None:
        status="IN_REVIEW"
    elif issues:
        status="MANUAL"
    else:
        status="VERIFYING" if waiting else "PENDING"
    return dict(status=status, revision=rev, issues=issues)


def material_progress(links):
    """Count materials, not placements or messages. No approval state is changed."""
    linked = {r["material"] for r in links}
    unpublished = {r["material"] for r in links if r["state"]!="PUBLISHED"}
    waiting = {r["material"] for r in links if r["state"]=="REVIEW"}
    unconfirmed = {r["material"] for r in links if r["state"]=="PUBLISHED"
                   and (r["revision"]<=0 or r["valid_revision"]!=r["revision"])}
    return dict(linked=len(linked), unapproved=len(unpublished), reviewing=len(waiting),
                unconfirmed=len(unconfirmed))


def check_pending(db, subject, ref, revision):
    """On-demand only. Recheck one pending case without taking ownership or applying a decision."""
    require(subject in ("material","task") and 0 < len(ref) <= 160 and "\0" not in ref,"请指定待审核流程")
    if subject == "material":
        from material_auto import review_material
        row = one(db,"select revision from material where id=? and state='REVIEW'",ref)
        require(row and str(row["revision"])==revision,"均质材料已更新，请刷新待审列表")
        decision = review_material(db,ref,apply=False)
    else:
        from certification_auto import review_one
        require(ref.isascii() and ref.isdigit() and len(ref)<=19 and 0<int(ref)<2**63,"物料流程编号无效")
        decision = review_one(db,int(ref),apply=False)
    status = decision["status"]
    reasons = decision.get("reasons") or []
    if status == "SKIPPED" and not reasons:
        reasons = ["审核轮次已变化、已由员工接手或已不在待审核状态，请刷新列表。"]
    return dict(status=status,reasons=reasons)


def summary(db, today):
    """Read-only summary. The caller must enforce employee access."""
    history = _history(db, date.fromisoformat(today))
    stages = {(r["subject"],r["ref"]):r for r in db.execute("""
        select subject,ref,reviewer,started_at,case when round_token<>'' then 1 else 0 end present
        from flow_review_stage where subject in ('material','task')""")}
    waiting = _materials(db) + _tasks(db)
    for row in waiting:
        key = flow_review.subject(row)
        stage = stages.get(key)
        row.update(subject=key[0],current_reviewer=stage["reviewer"] if stage else None,
                   started=bool(stage and stage["started_at"] is not None),
                   round_exists=bool(stage and stage["present"]))
    flow_review.fill_reviewers(db, waiting)
    reasons, owners, cases = Counter(), {}, []
    from portal import reconfirmable_submissions
    archive_gaps = []
    eligible = reconfirmable_submissions(db, (r for r in waiting if r["subject"]=="material"
                    and (r["action"]!="submit" or r["submitted_revision"]!=r["revision"])))
    for row in waiting:
        reason = _hint(row)
        reasons[reason] += 1
        account = row["current_reviewer"]
        owner = row.get("reviewer_name") or account or "未分派"
        workload = owners.setdefault(account, dict(owner=owner,materials=0,tasks=0,pending=0,started=0))
        workload[row["subject"]+"s"] += 1
        workload["pending"] += 1
        workload["started"] += int(row["started"])
        missing = row["subject"]=="material" and (
            row["action"]!="submit" or row["submitted_revision"]!=row["revision"])
        case = dict(subject=row["subject"],ref=str(row["id"]),code=row.get("flow_no") or str(row["id"]),
                    supplier=row["supplier"],revision=row.get("revision"),owner=owner,reason=reason)
        if missing:
            # Count this separately even if a category or an existing claim takes precedence.
            case["archive_gap"] = True
            case["follow_up"] = ("请供应商在均质库核对送审资料" if row["id"] in eligible
                                 else "由审核员核对原件")
            archive_gaps.append(case)
        if len(cases) < 100:
            cases.append(case)
    return dict(**history,pending=len(waiting),cases=cases,
                missing_material_archives=len(archive_gaps),archive_cases=archive_gaps[:100],
                owners=sorted(owners.values(),key=lambda x:(-x["pending"],x["owner"])),
                reasons=[dict(reason=reason,count=n) for reason,n in reasons.most_common()])
