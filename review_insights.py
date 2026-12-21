"""Employee-only approval history and pending review hints, without reading report bodies."""
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone

import flow_review
from core import rows
from material_auto import ACTOR, supported_category


def _history(db, today):
    # utc_now writes UTC ISO timestamps. Include the first and exclude the last
    # midnight in Beijing. A submission may predate the reporting window.
    start = today - timedelta(days=29)
    def utc(day):
        return (datetime.combine(day, time.min) - timedelta(hours=8)).isoformat()

    groups = {key: dict(subject=key, label=label, approved=0, automatic=0, manual=0, rejected=0)
              for key, label in (("material", "均质材料"), ("task", "物料"))}
    seconds = timed = 0
    for row in db.execute("""select a.subject,a.action,a.actor,a.captured_at,
               p.action as previous,p.captured_at as submitted,a.revision,p.revision as preceding_revision
          from flow_review_archive a
          left join flow_review_archive p on p.id=(
              select b.id from flow_review_archive b
              where b.subject=a.subject and b.ref=a.ref and b.supplier=a.supplier and b.id<a.id
              order by b.id desc limit 1)
          where a.subject in ('material','task') and a.action in ('approve','reject')
          and a.captured_at>=? and a.captured_at<?""", (utc(start), utc(today+timedelta(days=1)))):
        group = groups[row["subject"]]
        if row["action"] == "reject":
            group["rejected"] += 1
            continue
        group["approved"] += 1
        group["automatic" if row["actor"] == ACTOR else "manual"] += 1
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
    return dict(**totals, from_date=start.isoformat(), through_date=today.isoformat(),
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
        if not supported_category(row["class"]):
            return "类别或测试形态需人工核对"
        if not row["report"]:
            return "缺少本版 RoHS 报告"
        if row["claimed"]:
            return "豁免需人工核对"
        if not row["compared"]:
            return "尚无机构原件比对记录"
        if not row["has_reading"]:
            return "缺少 RoHS 识别记录"
    return "需查看流程核实其余审核条件"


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
    for row in waiting:
        reason = _hint(row)
        reasons[reason] += 1
        account = row["current_reviewer"]
        owner = row.get("reviewer_name") or account or "未分派"
        workload = owners.setdefault(account, dict(owner=owner,materials=0,tasks=0,pending=0,started=0))
        workload[row["subject"]+"s"] += 1
        workload["pending"] += 1
        workload["started"] += int(row["started"])
        if len(cases) < 100:
            cases.append(dict(subject=row["subject"],code=row.get("flow_no") or str(row["id"]),
                              supplier=row["supplier"],revision=row.get("revision"),owner=owner,reason=reason))
    return dict(**history,pending=len(waiting),cases=cases,
                owners=sorted(owners.values(),key=lambda x:(-x["pending"],x["owner"])),
                reasons=[dict(reason=reason,count=n) for reason,n in reasons.most_common()])
