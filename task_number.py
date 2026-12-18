"""Persistent display numbers for item certifications. ERP references remain numeric task ids."""
from collections import defaultdict
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo


def _allocate(db, business_day, task_ids):
    # One atomic reservation per day, in the same transaction as the task or the migration.
    day = business_day.strftime("%Y%m%d")
    last = db.execute("""insert into task_flow_counter(business_day,last_number) values(?,?)
        on conflict(business_day) do update set last_number=task_flow_counter.last_number+excluded.last_number
        returning last_number""", (day,len(task_ids))).fetchone()[0]
    first = last-len(task_ids)+1
    db.executemany("insert into task_flow_number(task_id,flow_no) values(?,?)",
                   [(key,f"PN-{day}{i:04d}") for i,key in enumerate(task_ids,first)])


def assign_task_number(db, task_id, instant=None):
    now = instant if instant is not None else datetime.now(timezone.utc)
    _allocate(db,now.astimezone(ZoneInfo("Asia/Shanghai")).date(),[task_id])


def backfill_task_numbers(db):
    """The historical dispatch day has day precision. Task ids preserve order within each day."""
    days = defaultdict(list)
    for row in db.execute("""select t.id,t.issued from task t left join task_flow_number n on n.task_id=t.id
            where n.task_id is null and t.kind<>'环保调查' and t.issued is not null and t.issue_source<>'unknown'
            order by t.id"""):
        try:
            issued = date.fromisoformat(row["issued"])
        except (TypeError,ValueError):
            continue
        if issued.isoformat() == row["issued"]:
            days[issued].append(row["id"])
    for issued,task_ids in days.items():
        _allocate(db,issued,task_ids)
