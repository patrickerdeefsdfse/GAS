"""Close clear A18 material certifications from verified readings. No model or supplier calls."""
import argparse
import json
import os
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from certification_decision import _finish
from certification_review import review_data
from core import one, rows
from database import connect, postgres

ACTOR = "GPM自动审核"
BATCH = 25
PAUSE_MARKER = Path("/etc/env-workbench-approval.paused")


def approval_paused():
    """The operator's pause file is shared by the scheduler, CLI and staff dashboard."""
    return PAUSE_MARKER.is_file()


def _lock_timeout(error):
    return (getattr(error,"sqlstate",None)=="55P03" or
            isinstance(error,sqlite3.OperationalError) and
            getattr(error,"sqlite_errorcode",0) & 255 in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED))


def review_one(db, task_id, *, apply=False):
    """The caller must hold the application write lock when applying a decision."""
    if apply and approval_paused():
        return dict(status="PAUSED")
    task = one(db, "select * from task where id=? and state='REVIEW' and kind<>'环保调查'", task_id)
    stage = one(db, """select round_token,started_at from flow_review_stage
                       where subject='task' and ref=?""", str(task_id))
    if not task or not stage or not stage["round_token"] or stage["started_at"] is not None:
        return dict(status="SKIPPED")
    assessment, checks, review = review_data(db, task)
    screen = review["screen"]
    if (not review["can_approve"] or review.get("material_blockers") or review["round_token"] != stage["round_token"]
            or screen["status"] != "ELIGIBLE" or screen["reasons"] or not screen["report_count"]):
        return dict(status="MANUAL", reasons=review.get("material_blockers") or screen["reasons"])
    if not apply:
        return dict(status="ELIGIBLE")
    note = (f"系统自动通过。关联的 {review['material_count']} 种均质材料均已通过，"
            f"{screen['report_count']} 份检测报告与填报内容核对通过，A18 判定符合，无需豁免。")
    # Screening can take time. Recheck under the write lock immediately before closing.
    if approval_paused():
        return dict(status="PAUSED")
    _finish(db, task, assessment, checks, review, ACTOR, note, automatic=True)
    return dict(status="CLOSED")


def run_materials(path, *, apply=False, cursor=None):
    """Check homogeneous materials before selecting certification tasks."""
    if apply and approval_paused():
        return {"PAUSED": 1}
    from material_auto import review_material
    after = cursor.read_text("utf8") if cursor and cursor.is_file() else ""
    counts = Counter()
    with closing(connect(path)) as db:
        batch = rows(db, """select id from material where state='REVIEW'
                         order by case when id>? then 0 else 1 end,id limit ?""", after, 12)
        db.rollback()
        for item in batch:
            if apply and approval_paused():
                counts["PAUSED"] += 1
                break
            try:
                preview = review_material(db,item["id"],release_preview=True)
                db.rollback()
                if apply and preview["status"] == "ELIGIBLE":
                    with db:
                        if postgres(path):
                            db.execute("set local lock_timeout='3s'")
                        db.execute("begin immediate")
                        preview = review_material(db,item["id"],apply=True)
                counts[preview["status"]] += 1
                if preview["status"] == "PAUSED":
                    break  # Do not advance the cursor past a deferred decision.
            except Exception as error:
                db.rollback()
                if _lock_timeout(error):
                    counts["DEFERRED"] += 1
                    break  # Keep the last successful cursor. Retry this item next time.
                counts["ERROR"] += 1
                print(json.dumps(dict(stage="material",error=type(error).__name__)), flush=True)
            if cursor and apply:
                tmp = cursor.with_suffix(".tmp")
                tmp.write_text(item["id"], encoding="utf8")
                tmp.replace(cursor)
    return dict(counts)


def run(path, *, apply=False, cursor=None):
    """Rotate pending rounds so a long-running manual case cannot starve the queue."""
    if apply and approval_paused():
        return {"PAUSED": 1}
    last = int(cursor.read_text("ascii")) if cursor and cursor.is_file() else 0
    counts = Counter()
    with closing(connect(path)) as db:
        todo = rows(db, """select t.id from task t join flow_review_stage s
                on s.subject='task' and s.ref=cast(t.id as text)
                where t.state='REVIEW' and t.kind<>'环保调查' and s.started_at is null
                order by case when t.id>? then 0 else 1 end, t.id limit ?""", last, BATCH)
        db.rollback()
        for task in todo:
            if apply and approval_paused():
                counts["PAUSED"] += 1
                break
            try:
                # Do not contend with interactive writers for tasks which clearly need staff.
                preview = review_one(db, task["id"])
                db.rollback()
                if apply and preview["status"] == "ELIGIBLE":
                    with db:
                        if postgres(path):
                            db.execute("set local lock_timeout='3s'")
                        db.execute("begin immediate")
                        preview = review_one(db, task["id"], apply=True)
                counts[preview["status"]] += 1
                if preview["status"] == "PAUSED":
                    break
            except Exception as error:
                db.rollback()
                if _lock_timeout(error):
                    counts["DEFERRED"] += 1
                    break
                counts["ERROR"] += 1
                print(json.dumps(dict(task=task["id"], error=type(error).__name__)), flush=True)
            if cursor and apply:
                tmp = cursor.with_suffix(".tmp")
                tmp.write_text(str(task["id"]), encoding="ascii")
                tmp.replace(cursor)
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    state = Path(os.environ["STATE_DIRECTORY"]) / "position" if args.apply else None
    materials = run_materials(os.environ["ENV_DATABASE_URL"], apply=args.apply, cursor=state.with_name("material") if state else None)
    result = run(os.environ["ENV_DATABASE_URL"], apply=args.apply, cursor=state)
    print(json.dumps(dict(materials=materials, tasks=result), sort_keys=True))
    raise SystemExit(1 if result.get("ERROR") or materials.get("ERROR") else 0)
