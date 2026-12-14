"""Preview or retry pending ERP envelopes after their dependencies arrive."""
import argparse
from contextlib import closing
import getpass
import json
import os
from pathlib import Path
import sqlite3

from core import Problem, audit, one, require, rows
from database import connect, postgres
from erp_legacy import payload_from, receive


KINDS = ("syncpart", "syncsupplier", "syncpartmpnrel", "syncpartsupplierrel", "syncbom", "syncflow")


def candidates(db, limit=100):
    require(limit is None or 1 <= limit <= 1000, "显示数量须在 1 到 1000 之间")
    pending = ("json_extract(m.result, '$.pending')" if isinstance(db, sqlite3.Connection)
               else "(m.result::jsonb->>'pending')::int")
    marks = ",".join("?" for _ in KINDS)
    priority = " ".join(f"when '{kind}' then {index}" for index, kind in enumerate(KINDS))
    return rows(db, f"""select m.id, m.kind, m.message_id, m.received_at, {pending} as pending
        from erp_legacy_message m where m.kind in ({marks}) and {pending}>0
          and not exists (select 1 from erp_legacy_message n
             where n.kind=m.kind and n.message_id=m.message_id and n.id>m.id)
        order by case m.kind {priority} end, m.id""" + (" limit ?" if limit is not None else ""),
        *KINDS, *((limit,) if limit is not None else ()))


def retry(db, archive_id, actor, *, bulk=False):
    # Caller holds the same write transaction as a live legacy API request.
    row = one(db, "select * from erp_legacy_message where id=?", archive_id)
    require(row and row["kind"] in KINDS, "批次不存在，或此接口的待处理记录需人工映射")
    latest = one(db, """select id from erp_legacy_message where kind=? and message_id=?
                        order by id desc limit 1""", row["kind"], row["message_id"])
    require(latest["id"] == archive_id, "已有更新版本，不能重试此旧批次")
    before = json.loads(row["result"])
    after = before
    if before["pending"]:
        raw = row["raw_payload"].encode("utf-8")
        _, body, digest = payload_from(raw)
        require(digest == row["digest"], "原报文摘要不一致，未重试")
        records, results = body.get("REQUESTS"), before.get("rows")
        require(isinstance(records, list) and isinstance(results, list)
                and len(results) == len(records) == row["row_count"]
                and all(isinstance(r, dict) and r.get("row") == i
                        and r.get("status") in ("APPLIED","SKIPPED","REUSED","ERROR","PENDING")
                        for i, r in enumerate(results, 1))
                and sum(r["status"] == "PENDING" for r in results) == before["pending"],
                "历史批次缺少完整的逐行结果，未重试")
        receive(db, row["kind"], raw, row["message_id"], {"role":"integration", "name":actor, "bulk_replay":bulk})
        after = json.loads(one(db, "select result from erp_legacy_message where id=?", archive_id)["result"])
        audit(db, actor, "ERP 待处理行重试", {"archive_id":archive_id, "event_id":row["message_id"],
            "kind":row["kind"], "pending_before":before["pending"], "pending_after":after["pending"]})
    return {"id": archive_id, "kind": row["kind"], "message_id": row["message_id"],
            "retried": before["pending"], "applied": after["applied"], "pending": after["pending"],
            "failed": after["failed"], "newly_applied":after["applied"]-before["applied"],
            "newly_failed":after["failed"]-before["failed"]}


def retry_all(db, actor, *, dry_run):
    with db:
        db.execute("begin")
        planned = candidates(db, limit=None)
    counts = {kind: {"batches":0, "pending_rows":0} for kind in KINDS}
    for batch in planned:
        counts[batch["kind"]]["batches"] += 1
        counts[batch["kind"]]["pending_rows"] += batch["pending"]
    output = {"dry_run":dry_run,"batches":len(planned),"plan":counts}
    if dry_run:
        return output
    output.update(applied_rows=0,pending_rows=0,error_rows=0,failed_batches=[],completed_batches=0)
    for batch in planned:
        try:
            with db:
                db.execute("begin immediate")
                result = retry(db,batch["id"],actor,bulk=True)
        except Exception as exc:
            # Do not print driver errors: diagnostics can include original row values.
            output["failed_batches"].append({"id":batch["id"],"kind":batch["kind"],
                                            "reason":str(exc) if isinstance(exc,Problem) else type(exc).__name__})
            continue
        output["applied_rows"] += result["newly_applied"]
        output["pending_rows"] += result["pending"]
        output["error_rows"] += result["newly_failed"]
        output["completed_batches"] += int(not result["pending"] and not result["failed"])
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=os.environ.get("ENV_DATABASE_URL"), help="默认使用服务的 ENV_DATABASE_URL")
    action = parser.add_mutually_exclusive_group()
    parser.add_argument("--dry-run", action="store_true", help="只预览，可与 --apply-all 配合查看全部候选汇总")
    action.add_argument("--apply", type=int, metavar="ARCHIVE_ID", help="重试指定批次的待处理行，可能下发待办")
    action.add_argument("--apply-all",action="store_true",help="按依赖顺序重试当前全部候选，每批独立提交，可能下发待办")
    parser.add_argument("--limit", type=int, default=100, help="最多显示多少个候选批次")
    args = parser.parse_args()
    if not args.db or not (postgres(args.db) or Path(args.db).is_file()):
        parser.error("请指定已有的数据库或设置 ENV_DATABASE_URL")
    try:
        actor = f"erp-replay:{getpass.getuser()}"
        if args.apply is not None and args.dry_run:
            parser.error("--apply 和 --dry-run 不能同时使用，请用 --apply-all --dry-run 查看候选汇总")
        with closing(connect(args.db)) as db:
            if args.apply_all:
                result = retry_all(db,actor,dry_run=args.dry_run)
            else:
                with db:
                    db.execute("begin" if args.apply is None else "begin immediate")
                    result = candidates(db,args.limit) if args.apply is None else retry(db,args.apply,actor)
    except Problem as error:
        parser.exit(1, str(error) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
