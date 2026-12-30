"""Compatibility inbox. Receive old interface payloads independently of native ERP batches."""
import hashlib
import json
import re
import sqlite3
from datetime import date, datetime, time, timedelta, timezone

from core import Problem, audit, js, one, require, rows
from history import audit_timestamp, utc_now


ACTIONS = {name.lower(): name for name in (
    "SyncSupplier", "SyncPart", "SyncPartMpnRel", "SyncPartSupplierRel", "SyncBom",
    "SyncFlow", "SyncPartCategory", "SyncUser",
)}
MAX_REQUEST_BYTES = 12 * 1024 * 1024
SYNC_ROWS = 1000


def wrapper(data="", status=200, message="请求成功"):
    return {"STATUSCODE": status, "MESSAGE": message, "DATA": data}


def _pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate field")
        result[k] = v
    return result


def _bad_constant(_):
    raise ValueError("invalid number")


def payload_from(raw):
    require(0 < len(raw) <= MAX_REQUEST_BYTES, "请发送 12 MB 以内的 JSON 报文")
    try:
        text = raw.decode("utf-8")
        data = json.loads(text.lstrip("\ufeff"), object_pairs_hook=_pairs, parse_constant=_bad_constant)
        # Escaped control characters and lone surrogates are not valid identifiers or text fields.
        normalized = js(data).encode("utf-8")
    except (ValueError, OverflowError, RecursionError):
        raise Problem("接口请求需要有效的 UTF-8 JSON 对象") from None
    require(isinstance(data, dict), "接口请求需要 JSON 对象")
    return text, data, hashlib.sha256(normalized).hexdigest()


def message_key(value):
    if type(value) is int:
        value = str(value)
    require(isinstance(value, str) and 0 < len(value.strip()) <= 240 and value.strip().isprintable(),
            "MESSAGE_ID 格式无效")
    return value.strip()


def _header(data, fallback):
    head = data.get("MESSAGE_HEADER", fallback)
    if isinstance(head, str) and head.lstrip().startswith("{"):
        if re.fullmatch(r"\{[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\}",head.strip()):
            return head.strip()
        try:
            head = json.loads(head)
        except (ValueError, RecursionError):
            raise Problem("MESSAGE_HEADER 格式无效") from None
    return head.get("MESSAGE_ID") if isinstance(head, dict) else head


def _integrity_errors(db):
    if isinstance(db, sqlite3.Connection):
        return (sqlite3.IntegrityError,)
    import psycopg
    return (psycopg.IntegrityError, psycopg.errors.CharacterNotInRepertoire)


def predates_retry(user, stamp, *, seconds=False):
    """A pending row may only replace state known to predate the original receipt."""
    received = audit_timestamp(user["erp_replay_received_at"])
    changed = audit_timestamp(stamp)
    if received is None or changed is None:
        return False
    if seconds:  # supplier_master.synced_at is only accurate to the second.
        received = received.replace(microsecond=0)
    return changed < received


def _result(db, kind, records, user, archive_id, previous=None):
    from erp_legacy_mapping import project_row

    prior = {r["row"]: r for r in (previous or {}).get("rows", [])}
    user = {**user, "erp_legacy_archive_id": archive_id}
    results = []
    invalid = (ValueError, TypeError, KeyError, OverflowError) + _integrity_errors(db)
    for index, row in enumerate(records, 1):
        if index in prior and prior[index]["status"] != "PENDING":
            results.append(prior[index])
            continue
        db.execute("savepoint erp_legacy_row")
        try:
            require(isinstance(row, dict), "报文行必须为 JSON 对象")
            if kind == "syncbom":
                from erp_legacy_bom import project_bom
                item = project_bom(db, row, user, sequence=archive_id * (1 << 32) + index)
            else:
                item = project_row(db, kind, row, user)
            status = item["status"]
            reason = str(item.get("reason") or "")[:240]
        except Problem as error:
            db.execute("rollback to savepoint erp_legacy_row")
            status, reason = "ERROR", str(error)[:240]
        except invalid:
            db.execute("rollback to savepoint erp_legacy_row")
            status, reason = "ERROR", "未能写入这一行，请核对字段类型或已有主数据"
        db.execute("release savepoint erp_legacy_row")
        outcome={"row":index,"status":status,"reason":reason}
        if kind=="syncflow" and status in ("APPLIED","REUSED","SKIPPED") and item.get("task_id"):
            outcome["task_id"]=item["task_id"]
        results.append(outcome)
    applied = sum(row["status"] in ("APPLIED", "SKIPPED", "REUSED") for row in results)
    failed = sum(row["status"] == "ERROR" for row in results)
    return {"applied":applied,"pending":len(records)-applied-failed,"failed":failed,"rows":results}


def receive(db, kind, raw, header, user):
    require(kind in ACTIONS, "未支持的接口")
    text, body, digest = payload_from(raw)
    records = body.get("REQUESTS")
    require(isinstance(records, list), "请保留报文中的 REQUESTS 数组")
    value = _header(body, header)
    generated = value is None or isinstance(value, str) and not value.strip()
    message_id = "GAS-" + digest if generated else message_key(value)
    stored = one(db, "select id,result,received_at from erp_legacy_message where kind=? and message_id=? and digest=?",
                 kind, message_id, digest)
    previous = json.loads(stored["result"]) if stored else None
    if stored:
        if not previous.get("pending"):
            return wrapper()
        latest = one(db, "select id from erp_legacy_message where kind=? and message_id=? order by id desc limit 1", kind, message_id)
        if latest["id"] != stored["id"]:
            return wrapper()
        # Exact ERP retransmits and single-archive retries share this branch.
        # Updating a different MESSAGE_ID may already have changed the same key.
        user = {**user, "erp_replay_received_at":stored["received_at"], "erp_replayed_sources":set()}
    else:
        # Previously accepted messages keep their original retry and receipt semantics.
        require(len(records) <= SYNC_ROWS, f"每个新报文的 REQUESTS 最多 {SYNC_ROWS} 行，请分批推送")
        db.execute("""insert into erp_legacy_message(kind,message_id,digest,raw_payload,received_at,row_count,result)
                      values(?,?,?,?,?,?,?)""", (kind,message_id,digest,text,utc_now(),len(records),"{}"))
        stored = one(db, "select id from erp_legacy_message where kind=? and message_id=? and digest=?", kind, message_id, digest)
    result = _result(db, kind, records, user, stored["id"], previous)
    if result != previous:
        db.execute("update erp_legacy_message set result=? where id=?", (js(result), stored["id"]))
    if previous is None:
        audit(db,user["name"],"ERP 旧协议接收",{"event_id":message_id,"kind":ACTIONS[kind],"count":len(records),
                                             "archive_id":stored["id"],"digest":digest})
    return wrapper()


def _entry(row, *, detail=False):
    result = json.loads(row["result"])
    entry = {k:row[k] for k in ("kind","message_id","digest","received_at","row_count")}
    entry.update(api_name=ACTIONS[row["kind"]], **{k:result[k] for k in ("applied","pending","failed")})
    entry["total_status"] = 2 if entry["failed"] else 0 if entry["pending"] else 1
    if detail:
        entry["rows"] = result["rows"]
        entry["reason"] = result.get("reason")
    return entry


def receipt(db, body):
    kind = str(body.get("API_NAME") or "").lower()
    require(kind in ACTIONS, "请提供同步接口的 API_NAME")
    message_id = message_key(body.get("MESSAGE_ID"))
    found = one(db, """select kind,message_id,digest,received_at,row_count,result from erp_legacy_message
                        where kind=? and message_id=? order by id desc limit 1""", kind, message_id)
    if found is None:
        return None
    entry = _entry(found, detail=True)
    # Public receipt contains processing metadata only, never returns original input or business record contents.
    def status(row):
        return 1 if row["status"] in ("APPLIED", "SKIPPED", "REUSED") else 2 if row["status"]=="ERROR" else 0
    return wrapper({"API_NAME":body["API_NAME"],"MESSAGE_ID":message_id,"TOTAL_STATUS":entry["total_status"],
                    "TOTAL_ERROR":"有记录待处理" if entry["total_status"]==0 else "有记录处理失败" if entry["total_status"]==2 else "",
                    "ITEMS":[{"ID":None,"STATUS":status(row),
                              "ERROR": "校验未通过" if status(row)==2 else "待内部核对" if status(row)==0 else ""}
                             for row in entry["rows"]]})


def _inbox(db, query):
    try:
        page = int(query.get("page", 1))
        limit = int(query.get("limit", 50))
    except (TypeError, ValueError):
        raise Problem("页码和每页条数须为整数") from None
    require(1 <= page <= 100000000 and 1 <= limit <= 100, "页码须大于零，每页最多 100 批")
    predicates, args = [], []
    method = query.get("method", "").strip().lower()
    if method:
        require(method in ACTIONS, "请选择有效的 ERP 接口")
        predicates.append("kind=?")
        args.append(method)
    if batch_id := query.get("batch_id", "").strip():
        predicates.append("message_id=?")
        args.append(batch_id)
    if term := query.get("q", "").strip():
        require(len(term) <= 240, "关键词最多 240 个字符")
        pattern = "%" + term.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        predicates.append("(lower(message_id) like ? escape '!' or kind like ? escape '!')")
        args.extend((pattern, pattern))
    bounds = []
    for field, op in (("from", ">="), ("to", "<")):
        if value := query.get(field):
            try:
                day = date.fromisoformat(value)
                bounds.append(day)
                if field == "to":
                    day += timedelta(days=1)
                local = datetime.combine(day,time.min,timezone(timedelta(hours=8)))
                args.append(local.astimezone(timezone.utc).isoformat(timespec="microseconds"))
            except (ValueError, OverflowError):
                raise Problem("请输入有效的起止日期") from None
            predicates.append(f"received_at{op}?")
    require(len(bounds)<2 or bounds[0]<=bounds[1], "结束日期须晚于或等于开始日期")
    status = query.get("status", "").upper()
    require(status in ("","PENDING","APPLIED","ERROR"), "请选择有效的处理状态")
    status_sql = {"PENDING":"pending>0", "ERROR":"failed>0", "APPLIED":"pending=0 and failed=0"}
    if status: predicates.append(status_sql[status])
    def counter(field):
        return (f"json_extract(result,'$.{field}')" if isinstance(db, sqlite3.Connection)
                else f"(result::jsonb->>'{field}')::integer")
    source = ("(select id,kind,message_id,digest,received_at,row_count," +
              ",".join(f"{counter(f)} as {f}" for f in ("applied","pending","failed")) + " from erp_legacy_message) m")
    where = (" where "+" and ".join(predicates)) if predicates else ""
    total = one(db,f"select count(*) n from {source}{where}",*args)["n"]
    messages = rows(db, f"""select kind,message_id,digest,received_at,row_count,applied,pending,failed
                            from {source}{where} order by id desc limit ? offset ?""", *args,limit,(page-1)*limit)
    for message in messages:
        message["api_name"] = ACTIONS[message["kind"]]
        message["total_status"] = 2 if message["failed"] else 0 if message["pending"] else 1
    summary = rows(db, f"""select kind,count(*) batches,
        count(case when pending>0 then 1 end) pending_batches,
        max(case when pending=0 and failed=0 then received_at end) last_success_at
        from {source} group by kind order by kind""")
    return dict(messages=messages,page=page,limit=limit,total=total,summary=summary)


def console(db, query):
    if not query.get("kind"):
        return _inbox(db, query)
    kind = query["kind"].lower()
    require(kind in ACTIONS, "未支持的接口")
    mid = message_key(query.get("message_id"))
    digest = query.get("digest","")
    require(re.fullmatch(r"[0-9a-f]{64}", digest) is not None, "原报文摘要无效")
    download = query.get("download") == "1"
    if download or query.get("preview") == "1":
        row = one(db, "select raw_payload from erp_legacy_message where kind=? and message_id=? and digest=?",kind,mid,digest)
        if not row:
            return None
        if download:
            return row["raw_payload"]
        from erp_legacy_preview import preview
        return {"preview": preview(db, kind, row["raw_payload"].lstrip("\ufeff"), query)}
    row = one(db,"""select id,kind,message_id,digest,received_at,row_count,result from erp_legacy_message
                     where kind=? and message_id=? and digest=?""",kind,mid,digest)
    if not row:
        return None
    entry = _entry(row,detail=True)
    if kind == "syncflow":
        from erp_flow_retry import annotate
        annotate(db, row, entry)
    elif kind == "syncpartsupplierrel" and entry["pending"]:
        from erp_pending_review import annotate_sources
        payload=one(db,"select raw_payload from erp_legacy_message where id=?",row["id"])
        annotate_sources(db,row["id"],payload["raw_payload"],entry["rows"])
    return {"message":entry}
