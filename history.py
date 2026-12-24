"""Published material snapshots, association changes and event chronology."""
import json
from datetime import datetime, timedelta, timezone

from core import js, one, rows


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def read_object(text):
    try:
        value = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def audit_timestamp(value):
    try:
        timestamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if timestamp.tzinfo is None:  # SQLite CURRENT_TIMESTAMP is UTC.
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc)


def capture_material(db, material_id, actor, action):
    material = one(db, "select * from material where id=?", material_id)
    if not material or material["state"] != "PUBLISHED":
        return
    links = rows(db, "select * from link where material=? order by id", material_id)
    captured = None if action == "既有发布档案" else utc_now()
    snapshot = {"material": material, "links": links}
    db.execute("""insert into material_revision(material,revision,snapshot,actor,action,captured_at)
                  values(?,?,?,?,?,?) on conflict(material,revision) do nothing""",
               (material_id, material["revision"], js(snapshot), actor, action, captured))


def capture_link(db, link_id, before, actor, action):
    after = one(db, "select * from link where id=?", link_id)
    if before == after:
        return
    ref = after or before
    db.execute("""insert into link_history(link_id,material,actor,action,occurred_at,before_json,after_json)
                  values(?,?,?,?,?,?,?)""", (link_id, ref["material"], actor, action, utc_now(),
                                              js(before) if before else None, js(after) if after else None))


def draft_deletion_options(db, materials):
    """Find blocking references and the published details to restore, for visible drafts only."""
    ids = [m["id"] for m in materials if m["state"] == "DRAFT"]
    options = {}
    for offset in range(0,len(ids),400):
        group=ids[offset:offset+400]
        marks=",".join("?" for _ in group)
        records=rows(db,f"""select m.id,m.supplier,m.revision,
            exists(select 1 from link l where l.material=m.id and
                   (m.revision=1 or l.valid_revision=m.revision)) as referenced,
            exists(select 1 from material_revision h where h.material=m.id and h.revision=m.revision) as already_published,
            r.revision as published_revision,r.snapshot
            from material m left join material_revision r on r.material=m.id and r.revision=(
                select max(h.revision) from material_revision h where h.material=m.id and h.revision<m.revision)
            where m.state='DRAFT' and m.id in ({marks})""",*group)
        for r in records:
            published=read_object(r["snapshot"]).get("material") or {}
            reason=""
            if r["referenced"]:
                reason="这份草稿仍关联物料，请先解除此版本的使用位置关联。"
            elif r["already_published"]:
                reason="该版本已有发布记录，请联系环保审核员核对。"
            elif r["revision"]>1 and (not isinstance(published,dict) or published.get("id")!=r["id"]
                    or published.get("supplier")!=r["supplier"] or published.get("state")!="PUBLISHED"
                    or published.get("revision")!=r["published_revision"]
                    or not all(key in published for key in ("name","class","model","maker"))):
                reason="缺少可恢复的已发布版本，请联系环保审核员核对。"
            options[r["id"]]=(reason,published)
    return options


def material_history(db, material_id):
    revisions = rows(db, """select revision,actor,action,captured_at,snapshot from material_revision
                         where material=? order by revision desc""", material_id)
    for row in revisions:
        row["snapshot"] = json.loads(row["snapshot"])
    links = rows(db, """select id,link_id,actor,action,occurred_at,before_json,after_json from link_history
                     where material=? order by id desc""", material_id)
    for row in links:
        for field in ("before", "after"):
            value = row.pop(field + "_json")
            row[field] = json.loads(value) if value else None
    return dict(revisions=revisions, link_history=links)


def event_kind(event_id, payload):
    if event_id.startswith("material-revision:"):
        return "revision"
    if isinstance(payload, dict) and "before" in payload and "after" in payload:
        return "change"
    if isinstance(payload, dict) and "order_no" in payload and "line" in payload:
        return "order"
    return "unknown"


def record_event(db, event_id):
    event = one(db, "select payload from event where id=?", event_id)
    kind = event_kind(event_id, json.loads(event["payload"]))
    db.execute("""insert into event_order(event_id,kind,occurred_at,source) values(?,?,?,?)
                  on conflict(event_id) do nothing""", (event_id, kind, utc_now(), "recorded"))


def recent_events(db, kinds=()):
    if kinds:
        # Read bounded windows from event_order_recent before fetching any payloads.
        # Legacy events can lack timestamps. Separate them so PostgreSQL can scan
        # the same index backwards without sorting the entire category for NULLS LAST.
        windows,params = [],[]
        for kind in dict.fromkeys(kinds):
            for condition in ("is not null", "is null"):
                windows.append(f"""select * from (
                    select event_id,kind,occurred_at,seq,source from event_order
                    where kind=? and occurred_at {condition}
                    order by occurred_at desc,seq desc limit 100) as recent""")
                params.append(kind)
        return rows(db, f"""with candidates as ({" union all ".join(windows)}),
                          latest as (select * from candidates order by occurred_at desc nulls last,seq desc limit 100)
                          select e.*,o.kind,o.occurred_at,o.source as order_source from latest o
                          join event e on e.id=o.event_id
                          order by o.occurred_at desc nulls last,o.seq desc""", *params)
    return rows(db, """select e.*,o.kind,o.occurred_at,o.source as order_source from event e
                      left join event_order o on o.event_id=e.id
                      order by case when o.occurred_at is null then 1 else 0 end,
                      o.occurred_at desc,o.seq desc,e.id desc limit 100""")


def backfill_history(db):
    for material in rows(db, "select id from material where state='PUBLISHED' order by id"):
        capture_material(db, material["id"], None, "既有发布档案")
    pending = {row["id"]: event_kind(row["id"], read_object(row["payload"]))
               for row in rows(db, "select id,payload from event order by id")}
    # On older databases the first exact audit entry is the only reliable event timestamp.
    for old in rows(db, """select created,action,detail from audit where action in ('order','change','revise')
                        order by id"""):
        detail = read_object(old["detail"])
        eid = detail.get("event_id")
        if not eid and old["action"] == "revise" and isinstance(detail.get("revision"), int):
            eid = "material-revision:" + js([detail.get("material"), detail["revision"]])
        if not isinstance(eid, str) or eid not in pending:
            continue
        timestamp = audit_timestamp(old["created"])
        if timestamp is None:
            continue
        recorded = timestamp.isoformat(timespec="microseconds")
        db.execute("""insert into event_order(event_id,kind,occurred_at,source) values(?,?,?,'audit')
                      on conflict(event_id) do nothing""", (eid, pending.pop(eid), recorded))
    for eid, kind in pending.items():
        db.execute("""insert into event_order(event_id,kind,source) values(?,?,'unknown')
                      on conflict(event_id) do nothing""", (eid, kind))


def backfill_task_dates(db):
    tasks = {t["id"]: t for t in rows(db, "select * from task where issued is null and account_hold=0")}
    if not tasks:
        return
    origins = {}
    for event in rows(db, """select e.result,e.payload,o.kind,o.occurred_at,o.source from event e
                          join event_order o on e.id=o.event_id where o.kind in ('order','change','revision')"""):
        result = read_object(event["result"])
        ids = [result["task"]] if "task" in result else result.get("tasks", [])
        for key in ids if isinstance(ids, list) else []:
            if not isinstance(key, int) or key not in tasks:
                continue
            if event["kind"] == "revision":
                # A material revision may reuse a task initially opened by a different change.
                reason = read_object(event["payload"]).get("reason")
                if not reason or not (tasks[key]["reason"] or "").startswith(reason):
                    continue
            origins.setdefault(key, []).append((audit_timestamp(event["occurred_at"]), event["source"]))
    sla_log = {}
    for audit in rows(db, "select created,detail from audit where action='sla' order by id"):
        entry = read_object(audit["detail"])
        recorded = audit_timestamp(audit["created"])
        try:
            days = int(entry["days"])
        except (TypeError, KeyError, ValueError):
            continue
        if recorded and 0 < days <= 365:
            sla_log.setdefault(entry.get("kind"), []).append((recorded, days))
    for key, task in tasks.items():
        evidence = origins.get(key, [])
        if not evidence or any(stamp is None for stamp, _ in evidence):
            db.execute("update task set issue_source='unknown' where id=?", (key,))
            continue
        recorded, source = min(evidence)
        issued = recorded.astimezone(timezone(timedelta(hours=8))).date()
        if task["received"] and task["received"] < issued.isoformat():
            db.execute("update task set issue_source='unknown' where id=?", (key,))
            continue
        # Both original SLA types were seeded with 15 days; apply logged changes up to dispatch.
        days = 15 if task["kind"] in ("首次认证", "变更重认证") else None
        for changed, value in sla_log.get(task["kind"], []):
            if changed <= recorded:
                days = value
        due = (issued + timedelta(days=days)).isoformat() if days else None
        db.execute("update task set issued=?,issue_source=?,due=coalesce(due,?) where id=?",
                   (issued.isoformat(), source, due, key))
