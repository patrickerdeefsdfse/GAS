"""Explicit offline repair for a single legacy SyncBom receipt rejected by the old precision cap.

Dry run by default. Never resubmit an envelope, send a notice, or replace a BOM.
"""
import argparse
from contextlib import closing
import getpass
import json
import os
from pathlib import Path

from auto_retry_erp import _checked
from core import Problem, audit, js, one, require, rows
from database import connect, postgres
import erp_legacy_bom as bom
from erp_record_details import _quantity

OLD_ERROR = "BOM 子件数量最多 38 位数字"


def _candidate(db, archive, line, parent):
    message = one(db, "select * from erp_legacy_message where id=? and kind='syncbom'", archive)
    require(message, "请指定已有的 SyncBom 档案")
    records, receipt = _checked(message)
    require(1 <= line <= len(records), "行号超出原报文范围")
    row, old = records[line - 1], receipt["rows"][line - 1]
    require(isinstance(row, dict) and bom.value(row, "PARENT_PART") == parent and parent
            and not parent.upper().startswith("QA-"), "请选择指定正式母件对应的行")
    if old["status"] != "ERROR":
        return None
    require(old.get("reason") == OLD_ERROR, "仅能处理旧版 BOM 数量精度错误")
    require(not one(db, """select 1 from erp_legacy_message
                          where kind='syncbom' and message_id=? and id>? limit 1""",
                    message["message_id"], archive), "该批次已有更新版本")
    key = (bom.PROJECT, parent)
    require(not (one(db, "select 1 from erp_bom_snapshot where project=? and bom=?", *key)
                 or one(db, "select 1 from bom where project=? and bom=?", *key)
                 or bom.reference(db, "bom", key) or bom.reference(db, bom.OWNER_KIND, key)),
            "已有母件版本，未覆盖")
    source = row.get("ITEMS")
    require(isinstance(source, list) and 0 < len(source) <= bom.MAX_BOM_ITEMS
            and all(isinstance(c, dict) for c in source), "原始子件快照无效")
    # Check every quantity independently, even if a missing part stops normal projection early.
    values = [_quantity(bom.qty(c.get("NUM"))) for c in source]
    require(any(len(v.replace(".", "")) > 38 for v in values), "原始用量与错误类型不匹配")
    try:
        resolved, _, children = bom._prepare(db, row)
        require(resolved == parent and all(not code.upper().startswith("QA-") for c in children
                for code in (c["item"], *c.get("replacement_list", []))), "涉及演练料号，不处理")
        status = "APPLIED"
    except bom.NeedMaster as exc:
        require(str(exc).startswith("物料 ") and str(exc).endswith(" 尚未同步，保留原 BOM。"),
                "BOM 存在映射歧义或数据冲突，不处理")
        status = "PENDING"
    return message, row, receipt, status


def _exclusive(db, archive, line, parent, row):
    """Reject other versions, including unresolved and ID-only snapshots, outside the writer lock."""
    high = one(db, "select max(id) n from erp_legacy_message where kind='syncbom'")["n"]
    erp_id = (bom.reference(db, "items", parent) or {}).get("details", {}).get("erp_id")
    ids = {str(v) for v in (bom.value(row, "PARENT_PART_ID"), erp_id) if v}
    last = 0
    while True:
        batch = rows(db, """select id,raw_payload from erp_legacy_message
                          where kind='syncbom' and id>? and id<=? order by id limit 10""", last, high)
        if not batch:
            return high
        for item in batch:
            last = item["id"]
            text = item["raw_payload"]
            if parent not in text and not any(k in text for k in ids) and "\\u" not in text:
                continue
            for n, other in enumerate(json.loads(text.lstrip("\ufeff"))["REQUESTS"], 1):
                if (last, n) == (archive, line) or not isinstance(other, dict):
                    continue
                require(str(other.get("PARENT_PART", "")).strip() != parent
                        and str(other.get("PARENT_PART_ID", "")).strip() not in ids,
                        "同一母件还有其他报文行，请人工核对版本")


def repair(db, archive, line, parent, *, actor, apply=False):
    result = {"archive": archive, "row": line, "apply": apply}
    with db:
        db.execute("begin")
        candidate = _candidate(db, archive, line, parent)
        if candidate is None:
            return dict(result, status="UNCHANGED")
        message, row, _, status = candidate
        high = _exclusive(db, archive, line, parent, row)
        if not apply:
            return dict(result, status=status)
    with db:
        db.execute("begin immediate")
        require(high == one(db, "select max(id) n from erp_legacy_message where kind='syncbom'")["n"],
                "核对期间收到新 BOM，请重新预检")
        current = _candidate(db, archive, line, parent)
        require(current and current[0]["digest"] == message["digest"] and current[3] == status,
                "原始快照或可用状态已变更，请重新预检")
        message, row, receipt, _ = current
        projected = bom.project_bom(db, row, {"name": actor, "role": "integration",
                                  "erp_legacy_archive_id": archive}, sequence=archive * (1 << 32) + line)
        require(projected["status"] == status, "写入结果与预检不一致")
        previous = receipt["rows"][line - 1]
        updated = {"row": line, "status": status, "reason": projected["reason"][:240]}
        receipt["rows"][line - 1] = updated
        receipt["failed"] -= 1
        receipt["applied" if status == "APPLIED" else "pending"] += 1
        require(db.execute("update erp_legacy_message set result=? where id=? and result=?",
                           (js(receipt), archive, message["result"])).rowcount == 1, "原回执已变更")
        audit(db, actor, "ERP 待处理行重试", {"mode": "bom_precision", "kind": "syncbom",
              "archive_id": archive, "event_id": message["message_id"], "digest": message["digest"],
              "before": previous, "after": updated, "rows": [line]})
    return dict(result, status=status)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default=os.environ.get("ENV_DATABASE_URL"))
    p.add_argument("--archive-id", type=int, required=True)
    p.add_argument("--row", type=int, required=True)
    p.add_argument("--parent", required=True)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    if not args.db or not (postgres(args.db) or Path(args.db).is_file()):
        p.error("请指定现有数据库")
    try:
        with closing(connect(args.db)) as db:
            print(json.dumps(repair(db, args.archive_id, args.row, args.parent,
                                   actor="erp-bom-repair:" + getpass.getuser(), apply=args.apply)))
    except Problem as exc:
        p.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
