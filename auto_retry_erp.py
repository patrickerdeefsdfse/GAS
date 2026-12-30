"""Recheck archived ERP rows and safely fill missing BOMs and supply sources.

No flow projection, task creation or supplier communication.  The default is a
read-only preview. An apply run uses a short transaction per business identity.
"""
import argparse
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
import json
import os
from pathlib import Path
import sqlite3

from core import Problem, audit, js, one, require, rows
from database import connect, postgres
import erp_legacy_bom as bom
from erp_legacy import payload_from
from erp_legacy_mapping import project_row
from erp_legacy_source import planning_resolver
from erp_pending_review import _assess, _lookup_parts, _tokens


SOURCE = "syncpartsupplierrel"
BOM = "syncbom"
FLOW = "syncflow"
SUCCESS = {"APPLIED", "SKIPPED", "REUSED"}
MAX_GROUP = 1000
MAX_DELTA_BATCHES = 512
MAX_DELTA_BYTES = 64 * 1024 * 1024
MAX_DELTA_ROWS = 40000


def _checked(message):
    """The receipt index and payload digest must still describe the same rows."""
    _, body, digest = payload_from(message["raw_payload"].encode("utf-8"))
    result = json.loads(message["result"])
    records = body.get("REQUESTS")
    results = result["rows"]
    require(digest == message["digest"] and isinstance(records, list)
            and isinstance(results, list) and len(records) == len(results) == message["row_count"]
            and all(r["row"] == i and r["status"] in SUCCESS | {"PENDING", "ERROR"}
                    for i, r in enumerate(results, 1))
            and sum(r["status"] == "PENDING" for r in results) == result["pending"]
            and sum(r["status"] == "ERROR" for r in results) == result["failed"]
            and sum(r["status"] in SUCCESS for r in results) == result["applied"],
            "历史报文或回执完整性校验失败")
    return records, result


def _qa(value):
    return str(value).strip().upper().startswith("QA-")


def _assessment(db, kind, record, known, resolve=None):
    keys = _tokens(kind, record)
    item = keys[0]
    if any(_qa(k) for k in keys) or _qa(record.get("MPN_MODEL")):
        return "test", None
    if not item or not known.get(item):
        return "item", None
    if kind == BOM:
        try:
            parent, _, members = bom._prepare(db, record)
        except (Problem, bom.NeedMaster):
            return "dependency", None
        if any(_qa(m["item"]) or any(_qa(v) for v in m.get("replacement_list", ())) for m in members):
            return "test", None
        identity = (bom.PROJECT, parent)
        if (one(db, "select 1 from erp_bom_snapshot where project=? and bom=?", *identity)
                or one(db, "select 1 from bom where project=? and bom=?", *identity)
                or bom.reference(db, "bom", identity) or bom.reference(db, bom.OWNER_KIND, identity)):
            # A newer numbered, complete snapshot may replace only a previous
            # legacy-owned one. The projector checks ownership again on write.
            meta=bom.reference(db,bom.OWNER_KIND,identity)
            current=bom.job_number((meta or {}).get("job_id"))
            newer=bom.job_number(bom.value(record,"ID"))
            if current is None or newer is None or newer<=current:
                return "existing", None
            try:
                bom._apply_bom(db,record,{},None,preview=True)
            except (Problem,bom.NeedMaster):
                return "dependency", None
        return "ready", identity
    status, _, identity = _assess(db, kind, record, keys, known, resolve)
    if status == "ready" and kind == SOURCE:
        if any(_qa(token) for token in identity):
            return "test", identity
        if (bom.reference(db, "sources", identity)
                or bom.reference(db, "legacy-source-identities", identity)):
            return "existing", identity
    return status, identity


def _signature(kind, record):
    # Different ERP organization notes do not create different supply keys.
    # Keep all originals. Only remarks may differ within a deduplicated group.
    if kind == SOURCE:
        record = {k:v for k,v in record.items() if k not in ("REMARK1","REMARK2","REMARK3")}
    return bom.digest(record)


def _bom_group(db, positions, known, read, report):
    """Select one complete snapshot, never a union of children across jobs."""
    versions=[]
    parent_ids=set()
    if len(positions)>MAX_GROUP:
        report["conflicts"]+=len(positions)
        return
    for archive,index,digest,kind in positions:
        record=read(archive)[index-1]
        raw_key=_tokens(kind,record)
        if any(_qa(c.get("PART")) for c in (record.get("ITEMS") or []) if isinstance(c,dict)):
            return
        pid=bom.value(record,"PARENT_PART_ID")
        if pid:
            parent_ids.add(pid)
        job=bom.job_number(bom.value(record,"ID"))
        versions.append((job,(archive,index,digest,raw_key)))
    # Different job contents are orderable only by a reliable ERP job number.
    # Never fall back to an earlier job when the latest still lacks parts.
    numbered=all(job is not None for job,_ in versions)
    newest=max(job for job,_ in versions) if numbered else None
    selected=[m for job,m in versions if job==newest or not numbered]
    if (len(parent_ids)>1 or (not numbered and len({
            bom.value(read(a)[i-1],"ID") for a,i,_,_ in selected})>1)):
        report["conflicts"]+=len(versions)
        return
    if len(selected)>1:
        try:
            signatures={bom._business_digest(*bom._prepare(db,read(a)[i-1])[1:]) for a,i,_,_ in selected}
        except (Problem,bom.NeedMaster):
            return
        if len(signatures)!=1:
            report["conflicts"]+=len(versions)
            return
    chosen=selected[-1]
    state,identity=_assessment(db,BOM,read(chosen[0])[chosen[1]-1],known)
    if state=="ready":
        yield (BOM,*identity),[m for _,m in versions if m!=chosen]+[chosen]


def _groups(db, positions, known, read, report, resolve):
    """Resolve all versions and aliases for one item before applying the limit."""
    groups = defaultdict(list)
    first = {}
    conflict = set()
    source_checks = {}
    snapshots=[p for p in positions if p[3]==BOM]
    if snapshots:
        try:
            yield from _bom_group(db,snapshots,known,read,report)
        except (Problem,TypeError):
            # An old row may have failed on a missing master before validation
            # reached its job ID. Keep it pending without blocking other parents.
            report["conflicts"]+=len(snapshots)

    def remember(key, signature):
        if first.setdefault(key, signature) != signature:
            conflict.add(key)

    for archive_id, index, digest, kind in positions:
        if kind==BOM:
            continue
        record = read(archive_id)[index-1]
        raw_key = _tokens(kind, record)
        signature = _signature(kind, record)
        # Org copies with only remark differences use exactly the same source
        # lookup. Share it within one item and one read snapshot only. _write
        # still checks the current identity and all receipts under the lock.
        if kind == SOURCE:
            if signature not in source_checks:
                source_checks[signature] = _assessment(db, kind, record, known, resolve)
            state, identity = source_checks[signature]
        else:
            state, identity = _assessment(db, kind, record, known)
        # Contradictory supplier enable/default flags still require review.
        remember(raw_key, signature)
        if identity:
            remember((kind, *identity), signature)
        if state == "ready":
            groups[(kind, *identity)].append((archive_id, index, digest, raw_key))
    for key, members in groups.items():
        if (len(members) > MAX_GROUP or key in conflict
                or any(m[-1] in conflict for m in members)):
            report["conflicts"] += len(members)
            continue
        yield key, members


def _plan(db, report, limit, *, sources_only=False):
    # Keyset pages bound payload memory. Recheck the watermark under the live
    # API write lock before committing any group. Never replay a superseded ID.
    pending = ("json_extract(m.result,'$.pending')" if isinstance(db, sqlite3.Connection)
               else "(m.result::jsonb->>'pending')::int")
    # Filter before fetching payloads. The fast timer has no BOM or flow work,
    # but still needs all outstanding versions of each source to detect conflicts.
    scope = ("m.kind='syncpartsupplierrel'" if sources_only
             else "m.kind in ('syncpartsupplierrel','syncbom','syncflow')")
    last = 0
    high = one(db, "select coalesce(max(id),0) n from erp_legacy_message")["n"]
    by_item = defaultdict(list)
    known = {}
    # This resolver never escapes the planning transaction. _write checks
    # fresh master data again under the application lock before any change.
    resolve = planning_resolver(db)

    while True:
        batch = rows(db, f"""select m.* from erp_legacy_message m
            where m.id>? and {scope} and {pending}>0
            and not exists(select 1 from erp_legacy_message n
                where n.kind=m.kind and n.message_id=m.message_id and n.id>m.id)
            order by m.id limit 10""", last)
        if not batch:
            break
        page = defaultdict(list)
        for message in batch:
            last, kind = message["id"], message["kind"]
            records, result = _checked(message)
            indexes = [r["row"] for r in result["rows"] if r["status"] == "PENDING"]
            if kind == FLOW:
                _lookup_parts(db, known, {_tokens(kind, records[i-1])[0] for i in indexes})
            for i in indexes:
                report["checked"] += 1
                record = records[i-1]
                if kind == FLOW:
                    state, _ = _assessment(db, kind, record, known, resolve)
                    report["flow_ready"] += int(state == "ready")
                else:
                    item = _tokens(kind, record)[0]
                    page[item].append((last, i, message["digest"], kind))
        # Batch identity lookups by keyset page, retaining no decoded BOM bodies.
        _lookup_parts(db, known, page)
        for item, positions in page.items():
            if known.get(item):
                by_item[item].extend(positions)

    # Read only bounded sets of pending payloads from this same consistent
    # snapshot. Retain pointers, never the complete backlogged BOMs.
    @lru_cache(maxsize=2)
    def read(archive_id):
        payload = one(db,"select raw_payload from erp_legacy_message where id=?",archive_id)
        return json.loads(payload["raw_payload"].lstrip("\ufeff"))["REQUESTS"]

    safe = []
    for positions in by_item.values():
        if len(safe) >= limit:
            report["deferred"] += len(positions)
        else:
            safe.extend(_groups(db, positions, known, read, report, resolve))
    return high, safe


class _Arrivals:
    """Keep only new message and part keys. Never decode a backlog under the write lock."""

    def __init__(self, high, *, sources_only=False):
        self.high = high
        self.kinds = (SOURCE,) if sources_only else (SOURCE, BOM)
        self.marks = ",".join("?" for _ in self.kinds)
        self.messages = set()
        self.items = set()
        self.parent_ids = set()
        self.batches = self.size = self.count = 0

    def refresh(self, db):
        """Advance a monotonic cursor in a fresh read-only snapshot."""
        with db:
            db.execute("begin")
            end = one(db, "select coalesce(max(id),0) n from erp_legacy_message")["n"]
            size = ("length(cast(raw_payload as blob))" if isinstance(db, sqlite3.Connection)
                    else "octet_length(raw_payload)")
            batch = rows(db, f"""select id,kind,message_id,row_count,{size} bytes
                from erp_legacy_message where id>? and id<=? and kind in ({self.marks})
                order by id limit ?""", self.high, end, *self.kinds, MAX_DELTA_BATCHES+1)
            self.batches += len(batch)
            self.size += sum(m["bytes"] for m in batch)
            self.count += sum(m["row_count"] for m in batch)
            if (self.batches > MAX_DELTA_BATCHES or self.size > MAX_DELTA_BYTES
                    or self.count > MAX_DELTA_ROWS):
                return False
            for message in batch:
                kind = message["kind"]
                self.messages.add((kind, message["message_id"]))
                raw = one(db,"select raw_payload from erp_legacy_message where id=?",message["id"])
                records = json.loads(raw["raw_payload"].lstrip("\ufeff"))["REQUESTS"]
                if not isinstance(records, list) or len(records) != message["row_count"]:
                    return False
                for record in records:
                    if not isinstance(record, dict):
                        continue
                    item = _tokens(kind, record)[0]
                    if item:
                        self.items.add((kind, item))
                    elif kind == BOM and record.get("PARENT_PART_ID") is not None:
                        parent_id = str(record["PARENT_PART_ID"]).strip()
                        if parent_id:
                            self.parent_ids.add(parent_id)
            self.high = end
            return True


def _write(db, arrivals, key, members, actor):
    """Re-read every contributing receipt and the resolved identity under lock."""
    kind, *identity = key
    require(kind in arrivals.kinds, "本轮不允许自动补齐此类数据")
    if one(db, f"select 1 from erp_legacy_message where id>? and kind in ({arrivals.marks}) limit 1",
           arrivals.high, *arrivals.kinds):
        return "refresh"
    chosen, index, _, tokens = members[-1]
    if (kind, tokens[0]) in arrivals.items:
        return "changed"
    batches = {}
    indexes = defaultdict(list)
    for archive_id, i, digest, _ in members:
        if archive_id not in batches:
            message = one(db, "select * from erp_legacy_message where id=?", archive_id)
            require(message and message["kind"] == kind and message["digest"] == digest,
                    "原批次已变化")
            if (kind, message["message_id"]) in arrivals.messages:
                return "changed"
            batches[archive_id] = _checked(message)
        records, result = batches[archive_id]
        if result["rows"][i-1]["status"] != "PENDING":
            return "stale"
        indexes[archive_id].append(i)
    # Equivalent copies share one transaction. Use the last original sequence
    # and record a deduplication outcome for all earlier copies.
    record = batches[chosen][0][index-1]
    if kind == BOM and arrivals.parent_ids:
        details = (bom.reference(db, "items", tokens[0]) or {}).get("details", {})
        if {bom.value(record, "PARENT_PART_ID"), details.get("erp_id")} & arrivals.parent_ids:
            return "changed"
    known = {}
    _lookup_parts(db, known, {tokens[0]})
    status, resolved = _assessment(db, kind, record, known)
    if status != "ready" or resolved != tuple(identity):
        return "stale"
    user = {"name":actor, "role":"integration", "bulk_replay":True, "erp_legacy_archive_id":chosen}
    outcome = project_row(db, kind, record, user, sequence=chosen * (1 << 32) + index)
    require(outcome["status"] == "APPLIED" or (kind==BOM and outcome["status"]=="SKIPPED"),
            "投影结果与预检不一致")
    for archive_id, (_, result) in batches.items():
        for i in indexes[archive_id]:
            wrote = (archive_id, i) == (chosen, index)
            reason=("已由最新完整母件快照取代，未重复写入" if kind==BOM else "同一资料已同步，未重复写入")
            result["rows"][i-1] = {"row":i, "status":outcome["status"] if wrote else "SKIPPED",
                                   "reason":(outcome["reason"] if kind==BOM else "已补齐主数据并同步") if wrote else reason}
        result["pending"] -= len(indexes[archive_id])
        result["applied"] += len(indexes[archive_id])
        db.execute("update erp_legacy_message set result=? where id=?", (js(result), archive_id))
        audit(db, actor, "ERP 待处理行重试", {"kind":kind, "archive_id":archive_id,
            "rows":indexes[archive_id], "applied_archive":chosen, "applied_row":index,
            "pending_after":result["pending"], "mode":"auto"})
    return outcome["status"].lower()


def _attempt(db, arrivals, key, members, actor):
    for _ in range(4):
        with db:
            db.execute("begin immediate")
            outcome = _write(db, arrivals, key, members, actor)
        if outcome != "refresh":
            return outcome
        if not arrivals.refresh(db):
            return "overrun"
    return "overrun"


def run(db, *, apply=False, limit=400, actor="erp-auto-retry", sources_only=False):
    """Use an idle connection. Summary numbers contain no ERP payload values."""
    require(type(limit) is int and 1 <= limit <= 5000, "每轮最多补齐 1 到 5000 条资料")
    require(type(apply) is bool, "请选择预览或执行")
    require(type(sources_only) is bool, "请选择是否只补齐供货来源")
    report = dict(apply=apply, checked=0, ready=0, applied=0, skipped=0, held=0,
                  errors=0, flow_ready=0, conflicts=0, deferred=0, interrupted=False,
                  changed_groups=0, overrun=False)
    if sources_only:
        report["sources_only"] = True
    try:
        with db:
            db.execute("begin")
            high, groups = _plan(db, report, limit, sources_only=sources_only)
    except (Problem, ValueError, TypeError, KeyError, AttributeError):
        report.update(errors=1, held=report["checked"])
        return report
    report["ready"] = sum(len(lines) for _, lines in groups)
    report["entities"] = len(groups)
    if apply:
        arrivals = _Arrivals(high, sources_only=sources_only)
        for key, members in groups[:limit]:
            try:
                outcome = _attempt(db, arrivals, key, members, actor)
                if outcome == "overrun":
                    report["interrupted"] = report["overrun"] = True
                    break
                if outcome == "changed":
                    report["interrupted"] = True
                    report["changed_groups"] += 1
                elif outcome == "applied":
                    report["applied"] += 1
                    report["skipped"] += len(members) - 1
                elif outcome == "skipped":
                    report["skipped"] += len(members)
            except Exception:
                # Transaction rolled back. Do not disclose SQL or payloads.
                report["errors"] += 1
    report["held"] = report["checked"] - report["applied"] - report["skipped"]
    if not sources_only and not report["overrun"] and limit>len(groups):
        # Revisit only snapshots with a newly available R31 master. This path
        # shares the hourly write budget and never runs on the source timer.
        from repair_bom_quantities import run as reconcile
        refreshed=reconcile(db,apply=apply,limit=limit-len(groups),actor=actor,masters_only=True)
        report["masters_ready"]=refreshed["ready"]
        report["masters_applied"]=refreshed["applied"]
        report["errors"]+=refreshed["errors"]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=os.environ.get("ENV_DATABASE_URL"))
    parser.add_argument("--limit", type=int, default=400)
    parser.add_argument("--apply", action="store_true", help="仅补齐缺失的供货来源及 BOM，不下发认证任务")
    parser.add_argument("--sources-only", action="store_true", help="只核对供货来源，不读取 BOM 或认证申请报文")
    args = parser.parse_args()
    if not args.db or not (postgres(args.db) or Path(args.db).is_file()):
        parser.error("请指定已有的数据库或设置 ENV_DATABASE_URL")
    try:
        with closing(connect(args.db)) as db:
            report = run(db, apply=args.apply, limit=args.limit, sources_only=args.sources_only,
                         actor="erp-source-retry" if args.sources_only else "erp-auto-retry")
    except Exception as exc:
        parser.exit(1, type(exc).__name__ + "\n")
    print(json.dumps(report, sort_keys=True))
    if report["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
