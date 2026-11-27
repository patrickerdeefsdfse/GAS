"""Compatibility inbox. Receive old interface payloads independently of native ERP batches."""
import hashlib
import json
import re
import sqlite3

from core import Problem, audit, js, one, require
from history import utc_now


ACTIONS = {name.lower(): name for name in (
    "SyncSupplier", "SyncPart", "SyncPartMpnRel", "SyncPartSupplierRel", "SyncBom",
    "SyncFlow", "SyncPartCategory", "SyncUser",
)}
MAX_REQUEST_BYTES = 12 * 1024 * 1024
SYNC_ROWS = 1000


def wrapper(data="", status=200, message="成功"):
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
        raise Problem("旧接口请求需要有效的 UTF-8 JSON 对象") from None
    require(isinstance(data, dict), "旧接口请求需要 JSON 对象")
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


def _result(db, kind, records, user):
    from erp_legacy_mapping import project_row

    if len(records) > SYNC_ROWS:
        return {"applied": 0, "pending": len(records), "failed": 0, "rows": [],
                "reason":"原始报文已保存，大批量数据待内部导入"}
    results = []
    invalid = (ValueError, TypeError, KeyError, OverflowError) + _integrity_errors(db)
    for index, row in enumerate(records, 1):
        db.execute("savepoint erp_legacy_row")
        try:
            require(isinstance(row, dict), "报文行必须为 JSON 对象")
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
        results.append({"row":index,"status":status,"reason":reason})
    applied = sum(row["status"] in ("APPLIED", "SKIPPED") for row in results)
    failed = sum(row["status"] == "ERROR" for row in results)
    return {"applied":applied,"pending":len(records)-applied-failed,"failed":failed,"rows":results}


def receive(db, kind, raw, header, user):
    require(kind in ACTIONS, "未支持的旧接口")
    text, body, digest = payload_from(raw)
    records = body.get("REQUESTS")
    require(isinstance(records, list), "请保留旧报文中的 REQUESTS 数组")
    value = _header(body, header)
    generated = value is None or isinstance(value, str) and not value.strip()
    message_id = "GAS-" + digest if generated else message_key(value)
    found = one(db, "select 1 from erp_legacy_message where kind=? and message_id=? and digest=?", kind, message_id, digest)
    if not found:
        # The original and per-row status commit together. Replayed identical messages have no new side effects.
        result = _result(db,kind,records,user)
        db.execute("""insert into erp_legacy_message(kind,message_id,digest,raw_payload,received_at,row_count,result)
                      values(?,?,?,?,?,?,?)""", (kind,message_id,digest,text,utc_now(),len(records),js(result)))
        audit(db,user["name"],"ERP 旧协议接收",{"event_id":message_id,"kind":ACTIONS[kind],"count":len(records)})
    return wrapper({"MESSAGE_ID":message_id} if generated else "")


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
    require(kind in ACTIONS, "请提供旧同步接口的 API_NAME")
    message_id = message_key(body.get("MESSAGE_ID"))
    found = one(db, """select kind,message_id,digest,received_at,row_count,result from erp_legacy_message
                        where kind=? and message_id=? order by id desc limit 1""", kind, message_id)
    if found is None:
        return None
    entry = _entry(found, detail=True)
    # Public receipt contains processing metadata only, never returns original input or business record contents.
    def status(row):
        return 1 if row["status"] in ("APPLIED", "SKIPPED") else 2 if row["status"]=="ERROR" else 0
    return wrapper({"API_NAME":body["API_NAME"],"MESSAGE_ID":message_id,"TOTAL_STATUS":entry["total_status"],
                    "TOTAL_ERROR":"有记录待处理" if entry["total_status"]==0 else "有记录处理失败" if entry["total_status"]==2 else "",
                    "ITEMS":[{"ROW":row["row"],"STATUS":status(row),
                              "ERROR": "校验未通过" if status(row)==2 else "待内部核对" if status(row)==0 else ""}
                             for row in entry["rows"]]})


def console(db, query):
    if not query.get("kind"):
        return {"messages":[_entry(row) for row in db.execute("""select kind,message_id,digest,received_at,row_count,result
                                                                  from erp_legacy_message order by id desc limit 100""")]}
    kind = query["kind"].lower()
    require(kind in ACTIONS, "未支持的旧接口")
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
    row = one(db,"""select kind,message_id,digest,received_at,row_count,result from erp_legacy_message
                     where kind=? and message_id=? and digest=?""",kind,mid,digest)
    return {"message":_entry(row,detail=True)} if row else None
