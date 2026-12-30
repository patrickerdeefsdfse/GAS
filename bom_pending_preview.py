"""Read one unambiguous, pending SyncBom snapshot for an absent parent master."""
import json
import sqlite3
from collections import OrderedDict
from functools import lru_cache
from threading import Lock

import erp_legacy_bom as bom
from auto_retry_erp import MAX_GROUP, _checked
from core import one, require, rows
from erp_record_details import MAX_BOM_ITEMS, _quantity, reference_key


# Only immutable parent keys are shared. Re-read which envelopes are still
# pending on every lookup: retries update result in place without changing id.
_parents = OrderedDict()
_lock = Lock()
_capacity = 8_000_000
_weight = 0


def _load_parents(db, ids):
    """A cold lookup reads only outstanding envelopes, in bounded batches."""
    sqlite = isinstance(db, sqlite3.Connection)
    # PostgreSQL can return just the parent array without sending any ITEMS.
    field = ("raw_payload" if sqlite else
             """array(select entry->>'PARENT_PART' from json_array_elements(
                    ltrim(raw_payload,chr(65279))::json->'REQUESTS') entry) as parents""")
    size = 4 if sqlite else 200
    for start in range(0, len(ids), size):
        batch = ids[start:start + size]
        marks = ",".join("?" for _ in batch)
        for msg in db.execute(f"select id,digest,{field} from erp_legacy_message where id in ({marks})", batch):
            if sqlite:
                records = json.loads(msg["raw_payload"].lstrip("\ufeff"))["REQUESTS"]
                values = (r.get("PARENT_PART") for r in records if isinstance(r, dict))
            else:
                values = msg["parents"]
            yield msg["id"], msg["digest"], frozenset(str(v).strip() for v in values if type(v) in (int, str))


def _candidates(db, code):
    """The PostgreSQL predicate matches the existing erp_auto_retry_pending index."""
    global _weight
    count = ("json_extract(m.result,'$.pending')" if isinstance(db, sqlite3.Connection)
             else "(m.result::jsonb->>'pending')::int")
    current = rows(db, f"""select m.id,m.digest from erp_legacy_message m
        where m.kind='syncbom' and {count}>0 and not exists(
            select 1 from erp_legacy_message n
            where n.kind=m.kind and n.message_id=m.message_id and n.id>m.id)""")
    matches = []
    # Serialize cold fills so concurrent searches don't all decode the backlog.
    with _lock:
        missing = []
        for msg in current:
            keys = _parents.get(msg["digest"])
            if keys is None:
                missing.append(msg["id"])
            elif code in keys:
                matches.append(msg["id"])
        for archive, digest, keys in _load_parents(db, missing):
            if code in keys:
                matches.append(archive)
            if digest not in _parents:
                _parents[digest] = keys
                _weight += _cost(keys)
                while _weight > _capacity:
                    _weight -= _cost(_parents.popitem(last=False)[1])
    return sorted(matches)


def _cost(keys):
    # Account for both many small receipts and unusually long identifiers.
    return 128 + sum(32 + len(key) for key in keys)


def _versions(archives, code, read):
    for archive in archives:
        msg, records, result = read(archive)
        for record, outcome in zip(records, result["rows"]):
            if outcome["status"] != "PENDING" or bom.value(record, "PARENT_PART") != code:
                continue
            job = bom.value(record, "ID")
            yield bom.job_number(job), dict(
                parent=code, parent_id=bom.value(record, "PARENT_PART_ID"), job_id=job,
                message_id=msg["message_id"], archive_id=archive, row=outcome["row"],
                received_at=msg["received_at"], reason=outcome["reason"])


def _components(db, record):
    """Keep explicit child codes even if their masters are also missing."""
    source = record.get("ITEMS")
    require(isinstance(source, list) and 0 < len(source) <= MAX_BOM_ITEMS
            and all(isinstance(c, dict) for c in source), "缺少完整子件快照")
    parent = bom.value(record, "PARENT_PART")
    parent_id = bom.value(record, "PARENT_PART_ID")
    pairs = [(bom.value(c, "PART"), bom.value(c, "PART_ID")) for c in source]
    parts = bom.Parts(db, [(parent, parent_id), *pairs], set())
    require(not parent_id or parts.ids[parent_id] | parts.claimed[parent_id] == {parent},
            "母件 ERP ID 对应其他物料")
    children, lines = {}, {}
    for child, (code, old_id) in zip(source, pairs):
        if not code:
            code = parts.item(code, old_id, child=True)
        require(code != parent and (not old_id or parts.ids[old_id] | parts.claimed[old_id] == {code}),
                "子件料号或 ERP ID 冲突")
        item = dict(item=code, item_id=old_id, unit=bom.value(child, "UNIT") or "pcs",
                    quantity=_quantity(bom.qty(child.get("NUM"))),
                    replacement_list=bom.replacements(child.get("REPLACE")),
                    manufacturer_model=bom.value(child, "MPN_MODEL") or bom.value(child, "厂家型号"))
        for field in ("IS_PRO", "IS_TOUCH", "REMARK1", "REMARK2", "REMARK3"):
            if field in child:
                item[field] = child[field]
        line = next(((k, v) for k in ("LINE_ID", "COMPONENT_SEQUENCE_ID", "ROW_ID", "ID")
                     if (v := bom.value(child, k))), None)
        bom._combine(children, lines, item, line, legacy_max=False)
    return children


def _describe(db, children):
    descriptions = {}
    for codes in bom._chunks(children):
        marks = ",".join("?" for _ in codes)
        descriptions.update((r["code"], r["description"]) for r in db.execute(
            f"select code,description from item where code in ({marks})", codes))
    return [dict(item=c, item_id=r["item_id"], description=descriptions.get(c, ""), has_master=c in descriptions,
                 quantity=r["quantity"], unit=r["unit"]) for c, r in children.items()]


def pending_bom(db, code):
    """Preview a single complete snapshot. Never promote or merge ERP versions."""
    if not isinstance(code, str) or not (code := code.strip()) or len(code) > 1000 or "\x00" in code:
        return None
    identity = (bom.PROJECT, code)
    if (one(db, "select 1 from item where code=?", code)
            or one(db, "select 1 from erp_bom_snapshot where project=? and bom=?", *identity)
            or one(db, "select 1 from bom where project=? and bom=? limit 1", *identity)
            or one(db, "select 1 from erp_reference where kind in ('bom',?) and record_key=?",
                   bom.OWNER_KIND, reference_key(identity))):
        return None

    # Keep at most one decoded envelope in this request. Only positions and
    # identifiers are needed to order the jobs before validating the winner.
    @lru_cache(maxsize=1)
    def read(archive):
        msg = one(db, "select * from erp_legacy_message where kind='syncbom' and id=?", archive)
        return msg, *_checked(msg)

    def components(info):
        return _components(db, read(info["archive_id"])[1][info["row"] - 1])

    try:
        versions = []
        for version in _versions(_candidates(db, code), code, read):
            if len(versions) >= MAX_GROUP:
                return None
            versions.append(version)
        if not versions or len({i["parent_id"] for _, i in versions if i["parent_id"]}) > 1:
            return None
        if all(n is not None for n, _ in versions):
            newest = max(n for n, _ in versions)
            versions = [v for v in versions if v[0] == newest]
        elif len({i["job_id"] for _, i in versions}) > 1:
            return None
        _, info = versions[-1]
        children = components(info)
        for _, other in versions[:-1]:
            if other["parent_id"] != info["parent_id"] or components(other) != children:
                return None
        return dict(info, children=_describe(db, children))
    except (ValueError, TypeError, KeyError, OverflowError, bom.NeedMaster):
        # A malformed receipt or an unresolvable child cannot prove a full BOM.
        return None
