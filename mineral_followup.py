"""Track commitments separately from editable CMRTs and immutable submissions."""
from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4

from core import rows


# Only confirmed, early clearances wait for the calendar without a supplier action.
WAITING = """(exists(select 1 from mineral_plan_followup pf where pf.task=t.id and pf.phase='CONFIRMED')
    and not exists(select 1 from mineral_plan_followup pf where pf.task=t.id and pf.phase<>'CONFIRMED'))"""
DAILY_SCAN = "矿产调查计划跟踪"


def _reschedule(db):
    # A same-day approval may land after the worker's 09:00 scan.
    db.execute("delete from reminder_schedule where kind=? and ref='daily'",(DAILY_SCAN,))


def _system_event(db, ident, action, note):
    stamp = datetime.now(timezone.utc).isoformat()
    db.execute("insert into mineral_event(id,task,at,actor,action,note) values(?,?,?,'system',?,?)",
               (uuid4().hex,ident,stamp,action,note))
    db.execute("update mineral_task set updated=? where id=?", (stamp,ident))


def backfill(db, ident=None):
    """Reopen legacy approvals with outstanding plans without editing their original evidence."""
    tasks = rows(db, """select t.id,min(f.submitted_due) deadline from mineral_task t
        join mineral_file f on f.task=t.id where t.state='COMPLETE' and f.submitted=1
        and f.kind='CMRT' and f.submitted_plan<>'' and f.submitted_due<>'' and f.plan_scope<>''
        and (?='' or t.id=?) group by t.id""",ident or "",ident or "")
    if tasks:
        _reschedule(db)
    for task in tasks:
        ident = task["id"]
        db.execute("""insert into mineral_plan_followup(task,file_id,due,revision,phase)
            select task,id,submitted_due,id,'ACTIVE' from mineral_file where task=? and submitted=1
            and kind='CMRT' and submitted_plan<>'' and submitted_due<>'' and plan_scope<>''
            on conflict(task,file_id) do nothing""",(ident,))
        db.execute("update mineral_task set state='REMEDIATION',correction_due=? where id=?",
                   (task["deadline"],ident))
        _system_event(db,ident,"恢复移除计划跟踪","原审批保留，更新报告并确认清零后方可完成。")
    return len(tasks)


def pause(db, ident):
    # Returned submissions have their own correction deadline and mail cadence.
    db.execute("update mineral_plan_followup set phase='PAUSED',reminder='' where task=?",(ident,))


def annotate(db, tasks):
    """Attach the same plan state to detail, ledger and exports in one query."""
    index = {t["id"]:t for t in tasks if t["state"]=="REMEDIATION"}
    if not index:
        return
    ids = list(index)
    for pos in range(0,len(ids),500):
        page = ids[pos:pos+500]
        marks = ",".join("?" for _ in page)
        # Keep the notice paired with the next open deadline. Once all plans
        # are cleared, the last confirmed deadline governs completion.
        for row in db.execute(f"""select task,due,phase,reminder from (
            select task,due,phase,reminder,row_number() over (partition by task order by
                case when phase='ACTIVE' then 0 else 1 end,
                case when phase='ACTIVE' then due end, due desc, reminder desc) seq
            from mineral_plan_followup where task in ({marks}) and phase<>'PAUSED'
            ) ranked where seq=1""",page):
            t = index[row["task"]]
            t.update(plan_tracking=True,plan_confirmed=row["phase"]=="CONFIRMED",
                     plan_due=row["due"],plan_reminder=row["reminder"])


def cannot_submit(db, tasks):
    """A note or an unrelated edit cannot stand in for a replacement or updated plan."""
    ids=[t["id"] for t in tasks if t["state"]=="REMEDIATION"]
    if not ids:
        return {}
    marks=",".join("?" for _ in ids)
    blocked={}
    for row in db.execute(f"""select p.task,p.phase,old.active,
        ((old.removal_plan<>'' and (old.plan_due<>old.submitted_due or old.removal_plan<>old.submitted_plan))
          or (old.active=1 and old.submitted=1 and old.submitted_plan<>'' and old.plan_scope='')) revised,
        exists(select 1 from mineral_file n where n.task=p.task and n.kind='CMRT' and n.active=1
            and n.submitted=0 and n.factory=old.factory and n.sha<>old.sha) replacement
        from mineral_plan_followup p join mineral_file old on old.id=p.file_id and old.task=p.task
        where p.task in ({marks}) and p.phase<>'PAUSED'""",ids):
        item=blocked.setdefault(row["task"],{"changed":False,"missing":False,"active":False})
        if row["phase"]=="ACTIVE":
            item["active"]=True
            if not row["active"] and not row["replacement"]:
                item["missing"]=True
            if (not row["active"] and row["replacement"]) or row["revised"]:
                item["changed"]=True
    return {k:("已确认清零，等待计划到期" if not v["active"] else "请更新对应原厂的 CMRT 报告或移除计划后再送审")
            for k,v in blocked.items() if not v["active"] or v["missing"] or not v["changed"]}


def _superseded(db, ident, old, plans):
    """Match revised commitments without mistaking an independent clearance for a date change."""
    removed={key:(r["factory"],r["plan_scope"]) for key,r in old.items()
             if not r["submitted"] and r["phase"]=="ACTIVE"}
    if any(r["phase"]=="PAUSED" for r in old.values()):
        # Returning a submission pauses even earlier, confirmed clearances.
        # Only plans still outstanding in the last approved round can be revised.
        for r in rows(db,"""select file_id,factory,plan_scope from mineral_submission_snapshot
                     where task=? and kind='CMRT' and plan_scope<>'' and event_id=(
                         select id from mineral_event where task=? and action in ('供应商送审','整改资料复验后送审')
                         and at <= (select max(at) from mineral_event where task=?
                             and action in ('移除计划审核通过','恢复移除计划跟踪','整改清零已确认，待到期'))
                         order by at desc,id desc limit 1)""",ident,ident,ident):
            key=r["file_id"]
            if key in old and old[key]["phase"]=="PAUSED" and not old[key]["submitted"]:
                removed[key]=(r["factory"],r["plan_scope"])
    if not removed:
        return set()
    # Reserve explicit replacements first. A clean replacement keeps its original deadline.
    revised=set()
    added=Counter()
    for r in rows(db,"""select id,replaces,factory,plan_scope from mineral_file
                  where task=? and submitted=1 and kind='CMRT'""",ident):
        source=r["replaces"]
        if source in removed and removed[source][0]==r["factory"]:
            removed.pop(source)
            if r["id"] in plans:
                revised.add(source)
        elif not source and r["id"] not in old and r["id"] in plans and r["plan_scope"]:
            added[r["factory"],r["plan_scope"]]+=1
    # Delete + append leaves no replacement ID. Only infer a one-to-one match.
    counts=Counter(removed.values())
    revised.update(key for key,scope in removed.items() if counts[scope]==added[scope]==1)
    return revised


def approve(db, ident, factories, today):
    """Preserve the due date of each cleared report including partial, early replacements."""
    old={r["file_id"]:r for r in rows(db,"""select p.*,f.factory,f.plan_scope,f.submitted
          from mineral_plan_followup p left join mineral_file f on f.id=p.file_id and f.task=p.task
          where p.task=?""",ident)}
    plans={r["id"]:r["plan_due"] for f in factories for r in f["reports"]
           if r["kind"]=="CMRT" and any(e["verdict"]=="unlisted" for e in r["rows"])}
    if plans:
        _reschedule(db)
        if old:
            for file_id in _superseded(db,ident,old,plans):
                old.pop(file_id)
                db.execute("delete from mineral_plan_followup where task=? and file_id=?",(ident,file_id))
    for file_id,due in plans.items():
        previous=old.pop(file_id,None)
        if previous and previous["due"]==due:
            db.execute("update mineral_plan_followup set phase='ACTIVE' where task=? and file_id=?",(ident,file_id))
        else:
            db.execute("""insert into mineral_plan_followup(task,file_id,due,revision,phase)
                       values(?,?,?,?,'ACTIVE') on conflict(task,file_id) do update set due=excluded.due,
                       revision=excluded.revision,phase='ACTIVE',reminder=''""",(ident,file_id,due,uuid4().hex))
    for previous in old.values():
        db.execute("update mineral_plan_followup set phase='CONFIRMED',reminder='' where task=? and file_id=?",
                   (ident,previous["file_id"]))
    deadline=min(plans.values()) if plans else max((r["due"] for r in old.values()),default="")
    if plans or deadline>today.isoformat():
        db.execute("update mineral_task set state='REMEDIATION',correction_due=? where id=?",(deadline,ident))
        return "REMEDIATION", ("移除计划审核通过" if plans else "整改清零已确认，待到期")
    db.execute("delete from mineral_plan_followup where task=?",(ident,))
    db.execute("update mineral_task set state='COMPLETE' where id=?",(ident,))
    return "COMPLETE", "审核通过"


def finish_confirmed(db, today):
    """Re-check the current list before closing an early employee-confirmed clearance."""
    from mineral_survey import _evaluate_task
    for task in rows(db,f"""select t.* from mineral_task t where t.state='REMEDIATION'
                        and t.correction_due<=? and {WAITING}""",today.isoformat()):
        factories,_,_,allowed=_evaluate_task(db,task,submitted=True)
        clear=allowed and task["dispute_state"]!="PENDING" and not any(
            e["verdict"]=="unlisted" for f in factories for r in f["reports"] for e in r["rows"])
        if clear:
            db.execute("update mineral_task set state='COMPLETE' where id=?",(task["id"],))
            db.execute("delete from mineral_plan_followup where task=?",(task["id"],))
            _system_event(db,task["id"],"移除计划到期完成","整改报告已审核，复核未收录冶炼厂为零。")
        else:
            pause(db,task["id"])
            db.execute("update mineral_task set state='SUBMITTED' where id=?",(task["id"],))
            _system_event(db,task["id"],"移除计划到期需复核","当前判定已发生变化，请重新审核整改报告。")
