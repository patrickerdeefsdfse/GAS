"""Small, private operational logs. Request contents and credentials never enter this log."""
import json
import ipaddress
import logging
import math
import os
import re
import secrets
import shutil
import time
from contextlib import closing, contextmanager, nullcontext
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path

from flask import g, has_request_context, request

from core import require, rows
from database import connect, postgres
from paging import log_page
from files import attachment_root, retention_metadata


LOGGER = logging.getLogger(__name__)
REQUEST_COLUMNS = "id,occurred_at,actor,role,supplier,peer,method,path,status,duration_ms,request_id,outcome"
AI_PROVIDER = "麦米模型网关"
AI_COLUMNS = "occurred_at,model,outcome,http_status,duration_ms,request_id"
MCP_AUDIT_ACTION = "MCP 工具调用"
HIDDEN = "[已隐藏]"
SENSITIVE = re.compile(r"password|passwd|pwd|secret|token|authorization|cookie|credential|digest|salt|session|(?:^|_)(?:code|state|ticket|body|query|headers|data)(?:$|_)", re.I)
# Workflow audit payloads can contain extra input keys. Only known business fields
# are exposed, including recursively; a new input field is private by default.
BUSINESS_KEYS = set("""item supplier material kind number issued expires filename values revision task id
    name class model maker role account method source source_version customer version anchor rules
    scope path op ppm substances mapping surveys names cas aliases term description project bom
    mpn brand active exempt event_id order_no line reason before after type quantity weight unit
    valid_revision link_id link_ids materials items links removed added actor action allowed operation
    frozen until days email phone job address retry notices count customers reports ready gaps issue
    verdict assessment task_id result status supplier_code seq updated created approved_at fingerprint
    grams percent total_g group survey received due issue_source selected_at selected_supplier
    received_count already_received skipped_count task_ids sample_ids replaced_evidence_id evidence_id
    retention retention_policy delete_after original_immutable expiry_deletes_original history_retained
""".split())


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def audit_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        # SQLite CURRENT_TIMESTAMP is UTC without a suffix; PostgreSQL includes its offset.
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (ValueError, TypeError, OverflowError):
        return None


def safe_text(value, limit=240):
    text = str(value or "")
    # Links, bearer credentials and assignments can be embedded in free-form reasons.
    text = re.sub(r"https?://\S+", HIDDEN, text, flags=re.I)
    text = re.sub(r"\bBearer\s+\S+", HIDDEN, text, flags=re.I)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b", HIDDEN, text)
    text = re.sub(r"\b(password|passwd|pwd|secret|token|code|state|ticket|authorization|cookie)\s*[=:]\s*[^\s,;，；]+", HIDDEN, text, flags=re.I)
    text = "".join(c for c in text if c >= " " or c == "\n")
    return text if len(text) <= limit else text[:limit] + "…"


def redact_detail(value, depth=0):
    if depth > 6:
        return HIDDEN
    if isinstance(value, dict):
        result = {}
        for key, child in list(value.items())[:100]:
            key = str(key)
            if SENSITIVE.search(key) or key not in BUSINESS_KEYS:
                # Unknown field names are also input: they may themselves carry a secret.
                result["其他字段"] = HIDDEN
            else:
                result[key] = redact_detail(child, depth + 1)
        return result
    if isinstance(value, list):
        return [redact_detail(v, depth + 1) for v in value[:100]]
    if isinstance(value, str):
        return safe_text(value, 1000)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return HIDDEN


def audit_detail(action, value):
    if not isinstance(value, dict):
        return {"notice": "详细内容无法解析"}
    if action != MCP_AUDIT_ACTION:
        return redact_detail(value)
    from mcp_platform import TOOLS, audit_target

    tool, rid, success = (value.get(key) for key in ("tool", "request_id", "success"))
    target = audit_target(tool, value.get("target"))
    return {
        **({"target":target} if target else {}),
        "tool": tool if isinstance(tool, str) and tool in TOOLS else HIDDEN,
        "request_id": rid if isinstance(rid, str) and re.fullmatch(r"[0-9a-f]{32}", rid) else HIDDEN,
        "success": success if type(success) is bool else None,
    }


def start_request():
    if (request.path.startswith(("/api/", "/SyncService/")) or request.path == "/Authentication/GetToken"
            or request.endpoint == "mcp_rpc"):
        g.monitor_request_id = secrets.token_hex(16)
        g.monitor_started = time.perf_counter()
        g.monitor_occurred_at = utc_now()
        g.monitor_epoch = int(time.time())


def request_id():
    return getattr(g, "monitor_request_id", None)


def write_request_log(database, record, *, connection=None):
    """Called only after the business transaction ends; never takes its global lock."""
    with (nullcontext(connection) if connection is not None else closing(connect(database, timeout=0.15))) as db:
        try:
            if postgres(database):
                db.execute("SET LOCAL lock_timeout = '150ms'")
                db.execute("SET LOCAL statement_timeout = '500ms'")
            columns = list(record)
            db.execute("insert into request_log(" + ",".join(columns) + ") values(" +
                       ",".join("?" for _ in columns) + ")", tuple(record.values()))
            db.commit()
        except Exception:
            db.rollback()
            raise


@contextmanager
def capture_ai_calls(database, *, verification=False, linked_request_id=None):
    """Persist actual remote calls, separately from response and business transactions."""
    from ai_review import measure_calls

    rid = request_id() if has_request_context() else linked_request_id

    activity={"attempted":False,"calls":0}
    def record(model, outcome, http_status, duration_ms, called_at, metrics):
        activity["attempted"]=True
        activity["calls"]+=1
        activity["last_outcome"]=outcome
        activity["last_http_status"]=http_status
        try:
            if type(http_status) is not int or not 100 <= http_status <= 599:
                http_status = None
            with closing(connect(database, timeout=0.15)) as log:
                if postgres(database):
                    log.execute("SET LOCAL lock_timeout = '150ms'")
                    log.execute("SET LOCAL statement_timeout = '500ms'")
                inserted=log.execute("""insert into ai_provider_call(occurred_at,occurred_epoch,provider,model,outcome,http_status,duration_ms,request_id)
                               values(?,?,?,?,?,?,?,?)""",
                            (called_at.isoformat(timespec="microseconds").replace("+00:00", "Z"), int(called_at.timestamp()),
                             AI_PROVIDER, model, outcome, http_status, duration_ms, rid))
                if verification:
                    metrics={**metrics,"feature":"verification"}
                names=("feature","served_model","request_bytes","response_bytes","input_tokens","output_tokens",
                       "total_tokens","cache_hit_tokens","cache_miss_tokens","reasoning_tokens")
                log.execute("insert into ai_call_usage(call_id,"+",".join(names)+") values("+",".join(["?"]*(len(names)+1))+")",
                            (inserted.lastrowid,*(metrics.get(name) for name in names)))
                log.commit()
        except Exception as exc:
            # No key, network response, exception message, prompt or document goes into telemetry.
            LOGGER.warning("AI provider metrics unavailable (%s), request_id=%s", type(exc).__name__, rid)

    with measure_calls(record):
        yield activity


def record_local_ai(database,feature,mode):
    try:
        with closing(connect(database,timeout=.15)) as log:
            if postgres(database):
                log.execute("SET LOCAL statement_timeout = '500ms'")
            log.execute("insert into ai_local_use(occurred_epoch,feature,mode) values(?,?,?)",
                        (int(time.time()),feature,mode))
            log.commit()
    except Exception as exc:
        LOGGER.warning("AI local metrics unavailable (%s)",type(exc).__name__)


_REPORT_LIMIT = 200
_SUMMARY_CHAR_LIMIT = 4_000_000


def _report_issuer(summary, fallback):
    # Match the model/submission comparison groups. Never return free-form issuer text.
    fields = summary.get("fields")
    issuer = fields.get("issuer") if isinstance(fields, dict) else None
    name = issuer.get("value") if isinstance(issuer, dict) else None
    name = (name.strip() if isinstance(name, str) else "") or fallback or ""
    if re.search(r"\bSGS\b|通标", name, re.I):
        return "SGS"
    if re.search(r"\bCTI\b|华测", name, re.I):
        return "CTI"
    return "OTHER"


def _valid_reading_keys(summary, kind, sample):
    from engineer_report import _saved_reading, _unit
    from reports import ROHS_KEYS, rohs_not_detected
    from supplemental_results import KEYS

    expected = ROHS_KEYS if kind == "TEST" else KEYS[kind]
    records = summary.get("readings")
    if (not isinstance(records, list) or (summary.get("sample") or "") != sample
            or summary.get("readings_by_sample")):
        return set()
    preliminary = summary.get("preliminary")
    reasons = preliminary.get("reasons") if isinstance(preliminary, dict) else None
    if not isinstance(reasons, list):
        reasons = []
    blocked = {r["key"] for r in reasons if isinstance(r, dict) and isinstance(r.get("key"), str)
               and r.get("reason") in ("unverified_bound", "detection_limit", "loq_above_limit")}
    seen, valid = set(), set()
    for row in records:
        if not isinstance(row, dict) or (row.get("sample") or "") != sample:
            continue
        key = row.get("key")
        if not isinstance(key, str) or key not in expected:
            continue
        if key in seen:
            valid.discard(key)
            continue
        seen.add(key)
        value, issue = _saved_reading(kind, key, row)
        if issue or key in blocked:
            continue
        unit = _unit(row.get("unit"))
        if unit != "ppm" and not (key == "Cr6+" and unit in ("ug/cm2", "ug/cm^2")):
            continue
        if (type(value) in (int, float) and 0 <= value <= 1_000_000
                or value == "ND" or kind == "TEST" and rohs_not_detected(key, value)):
            valid.add(key)
    return valid


def report_reading_coverage(db):
    """Bounded snapshot by evidence ID. Saved readings have no timestamp or attempt history."""
    from reports import ROHS_KEYS
    from supplier_interpretation import KINDS

    # Bound the response from the database before loading potentially large summaries.
    sizes = db.execute("""select evidence_id,length(summary_json) as chars from supplier_report_reading
                          order by evidence_id desc limit ?""", (_REPORT_LIMIT + 1,))
    ids, remaining, truncated = [], _SUMMARY_CHAR_LIMIT, False
    for row in sizes:
        if len(ids) == _REPORT_LIMIT or row["chars"] > remaining:
            truncated = True
            break
        ids.append(row["evidence_id"])
        remaining -= row["chars"]
    groups = {}
    if ids:
        marks = ",".join("?" for _ in ids)
        records = db.execute(f"""select e.kind,e.sha,s.sample,m.issuer,r.summary_json
            from supplier_report_reading r join evidence e on e.id=r.evidence_id
            left join evidence_sample s on s.evidence_id=r.evidence_id
            left join report_metadata m on m.evidence_id=r.evidence_id
            where r.evidence_id in ({marks})""", tuple(ids))
        for row in records:
            kind = row["kind"]
            if kind not in KINDS:
                continue
            try:
                summary = json.loads(row["summary_json"])
            except (ValueError, RecursionError):
                summary = {}
            if (not isinstance(summary, dict) or summary.get("kind") != kind or not row["sha"]
                    or summary.get("source_sha") != row["sha"]):
                summary = {}
            issuer = _report_issuer(summary, row["issuer"])
            sample = (row["sample"] or "") if kind == "TEST" else (summary.get("sample") or "")
            keys = _valid_reading_keys(summary, kind, sample)
            group = groups.setdefault((kind, issuer), dict(kind=kind, issuer_group=issuer,
                saved=0, without_readings=0, rohs_complete=0 if kind == "TEST" else None))
            group["saved"] += 1
            if not keys:
                group["without_readings"] += 1
            if kind == "TEST" and len(keys) == len(ROHS_KEYS):
                group["rohs_complete"] += 1
    return dict(groups=[groups[k] for k in sorted(groups)], limit=_REPORT_LIMIT, truncated=truncated)


def ai_call_status(db):
    from ai_review import MODEL, credential_state

    key_status, changed_at = credential_state()
    period = int(time.time()) - 86400
    args = (AI_PROVIDER, MODEL)
    stats = rows(db, """select count(*) as calls,coalesce(sum(case when outcome='SUCCESS' then 1 else 0 end),0) as successes,
                               coalesce(avg(duration_ms),0) as average
                        from ai_provider_call where provider=? and model=? and occurred_epoch>=?""", *args, period)[0]
    recent = rows(db, "select " + AI_COLUMNS + """
                     from ai_provider_call where provider=? and model=? order by occurred_at desc,id desc limit 10""", *args)
    success = rows(db, """select occurred_at from ai_provider_call where provider=? and model=?
                          and outcome='SUCCESS' order by occurred_at desc,id desc limit 1""", *args)
    latest = recent[0] if recent else None
    status = "NOT_CONFIGURED" if key_status == "NOT_CONFIGURED" else "DEGRADED" if key_status == "INVALID_FORMAT" else "UNVERIFIED"
    if key_status == "UNVERIFIED" and latest:
        at = datetime.fromisoformat(latest["occurred_at"].replace("Z", "+00:00")).timestamp()
        # A new key must pass a real remote call. Do not borrow health from an older key.
        if at >= changed_at:
            if latest["outcome"] == "SUCCESS":
                key_status, status = "HEALTHY", "HEALTHY" if int(at) >= period else "STALE"
            elif latest["outcome"] == "AUTH_ERROR":
                key_status, status = "AUTH_FAILED", "DEGRADED"
            else:
                key_status, status = "DEGRADED", "DEGRADED"
    return dict(provider=AI_PROVIDER, model=MODEL, key_configured=key_status != "NOT_CONFIGURED",
                key_status=key_status, status=status, period_hours=24, calls_24h=stats["calls"],
                success_count=stats["successes"], failure_count=stats["calls"] - stats["successes"],
                avg_duration_ms=round(float(stats["average"]), 3), last_success_at=success[0]["occurred_at"] if success else None,
                latest_call=latest, recent_calls=recent)


def finish_request(database, response):
    rid = request_id()
    if not rid:
        return response
    response.headers["X-Request-ID"] = rid
    # Reading the log must not generate a stream of more successful log reads.
    if request.method == "GET" and request.endpoint in ("monitoring_log","model_usage") and response.status_code < 400:
        return response
    user = getattr(g, "monitor_user", None) or getattr(g, "user", {})
    try:
        peer = str(ipaddress.ip_address(request.remote_addr or ""))
    except ValueError:
        peer = "unknown"
    method = request.method if request.method in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT") else "OTHER"
    outcome = "异常" if response.status_code >= 500 else "拒绝" if response.status_code >= 400 else "成功"
    if outcome == "成功" and request.endpoint == "mcp_rpc" and getattr(g, "mcp_rpc_failed", False):
        # MCP uses HTTP 200 for JSON-RPC errors and valid tool responses with isError=true.
        outcome = "异常"
    if request.endpoint == "iam.callback" and response.headers.get("Location", "").startswith("/?iam_error="):
        # IAM rejection uses a browser redirect. Inspect only its fixed prefix;
        # neither the URL nor any authorization/error parameters are retained.
        outcome = "拒绝"
    record = dict(occurred_at=g.monitor_occurred_at, occurred_epoch=g.monitor_epoch,
                  actor=safe_text(user.get("name", "未登录")), role=safe_text(user.get("role", "anonymous"), 40),
                  supplier=safe_text(user.get("supplier", "")), peer=peer, method=method,
                  path=request.url_rule.rule if request.url_rule else "未匹配接口",
                  status=response.status_code, duration_ms=round(max(0, time.perf_counter() - g.monitor_started) * 1000, 3),
                  request_id=rid, outcome=outcome)
    try:
        # after_request has already committed or rolled back the business transaction.
        # Keep SQLite's separately configured short lock timeout.
        connection = getattr(g,"db",None) if postgres(database) else None
        write_request_log(database, record, connection=connection)
    except Exception as exc:
        # Database errors can contain bound values. Preserve only the class and our ID.
        LOGGER.warning("Request log unavailable (%s), request_id=%s", type(exc).__name__, rid)
    return response


def backup_status():
    unknown = dict(status="unknown", finished_at=None, backup_id=None, message="尚未获取备份结果")
    target = Path(os.environ.get("ENV_BACKUP_STATUS_FILE", "/var/lib/env-workbench-monitoring/backup-status.json"))
    try:
        with target.open("rb") as stream:
            raw = stream.read(16385)
        if len(raw) > 16384:
            return unknown
        record = json.loads(raw)
        if not isinstance(record, dict) or record.get("status") not in ("complete", "failed"):
            return unknown
        if not isinstance(record.get("finished_at"), str):
            return unknown
        stamp = datetime.fromisoformat(record["finished_at"].replace("Z", "+00:00"))
        if stamp.utcoffset() is None or stamp.utcoffset().total_seconds() != 0:
            return unknown
        name = record.get("backup_id")
        if name is None and record["status"] == "failed":
            pass
        elif not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}", name):
            return unknown
        age_hours = (datetime.now(timezone.utc) - stamp).total_seconds() / 3600
        if age_hours < -5 / 60:
            return unknown
        status = record["status"]
        if status == "complete" and age_hours > 36:
            status = "stale"
        message = {"complete": "备份完成并通过校验", "failed": "最近一次备份失败，请联系管理员",
                   "stale": "超过 36 小时没有新的成功备份，请检查备份任务"}
        mirror=record.get("mirror")
        if status=="complete" and mirror=="complete":
            message["complete"]="数据盘备份和系统盘副本均已通过校验"
        elif status=="complete" and mirror=="failed":
            status="degraded"
            message["degraded"]="数据盘备份已完成，但系统盘副本失败，请检查备份任务和系统盘剩余空间"
        return dict(status=status, finished_at=stamp.isoformat().replace("+00:00", "Z"), backup_id=name,
                    age_hours=round(max(0,age_hours),1), message=message[status])
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        return unknown


@lru_cache(maxsize=8)
def scan_storage(directory, minute):
    count = total = 0
    try:
        with os.scandir(directory) as folders:
            for folder in folders:
                if not re.fullmatch(r"[a-f0-9]{2}", folder.name) or not folder.is_dir(follow_symlinks=False):
                    continue
                with os.scandir(folder.path) as entries:
                    for entry in entries:
                        if re.fullmatch(folder.name + r"[a-f0-9]{62}\.pdf", entry.name) and entry.is_file(follow_symlinks=False):
                            count += 1
                            total += entry.stat(follow_symlinks=False).st_size
        return count, total, True
    except OSError:
        return count, total, False


def notification_summary(db):
    from notification_worker import configured_sender
    try:
        channel = "CONFIGURED" if configured_sender(os.environ) else "UNCONFIGURED"
    except ValueError:
        channel = "INVALID"
    counts = rows(db, """select status,count(*) as count from notice
                          where status in ('待投递','待重试','待核实','投递失败','缺联系人')
                          group by status""")
    return dict(channel=channel, counts={row["status"]:row["count"] for row in counts})


def summary(db):
    period = rows(db, """select count(*) as count,coalesce(sum(case when status>=400 or outcome<>'成功' then 1 else 0 end),0) as error_count,
                      coalesce(avg(duration_ms),0) as avg_duration_ms from request_log where occurred_epoch>=?""", int(time.time()) - 86400)[0]
    period["avg_duration_ms"] = round(float(period["avg_duration_ms"]), 3)
    period["latest_errors"] = rows(db, "select " + REQUEST_COLUMNS + " from request_log where occurred_epoch>=? and (status>=400 or outcome<>'成功') order by id desc limit 5", int(time.time()) - 86400)
    tasks = rows(db, """select count(*) as open,coalesce(sum(case when due<? then 1 else 0 end),0) as overdue
                         from task where state in ('OPEN','REVIEW')""", date.today().isoformat())[0]
    count = rows(db, "select count(*) as n from evidence")[0]["n"]
    attachment = dict(record_count=count, unique_files=0, stored_bytes=0, available=False,
                      retention="permanent", retention_label="供应商文件永久保留")
    disk = dict(label="附件存储盘", total_bytes=0, free_bytes=0, used_bytes=0, available=False, warning=False)
    try:
        directory = attachment_root(db)
        files, size, available = (scan_storage(str(directory), int(time.monotonic() // 60))
                                  if directory.is_dir() else (0, 0, False))
        # Legacy databases can still carry immutable PDF bytes in the database.
        legacy = rows(db, "select sha,max(length(data)) as size from evidence where length(data)>0 group by sha")
        attachment.update(unique_files=files + len(legacy), stored_bytes=size + sum(r["size"] for r in legacy), available=available)
        parent = directory
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        usage = shutil.disk_usage(parent)
        disk.update(total_bytes=usage.total, free_bytes=usage.free, used_bytes=usage.used, available=True,
                    warning=usage.free < 2 * 1024**3 or usage.free < usage.total * 0.1)
    except (OSError, ValueError):
        pass
    return dict(period_hours=24, requests_24h=period, tasks=tasks, attachments=attachment, disk=disk, ai=ai_call_status(db),
                notifications=notification_summary(db),
                storage=dict(retention=retention_metadata()), backup=backup_status())


def read_monitoring(db, params):
    kind = params.get("kind", "requests")
    status = params.get("status", "all")
    require(kind in ("requests", "audit") and status in ("all", "error"), "监控筛选条件无效")
    limit_raw, before_raw = params.get("limit", "50"), params.get("before_id")
    require(isinstance(limit_raw, str) and bool(re.fullmatch(r"[0-9]{1,3}", limit_raw)) and 1 <= int(limit_raw) <= 100,
            "每页数量应为 1 至 100")
    require(before_raw is None or isinstance(before_raw, str) and bool(re.fullmatch(r"[0-9]{1,18}", before_raw)) and int(before_raw) > 0,
            "分页位置无效")
    search = params.get("search", "")
    require(isinstance(search, str) and len(search) <= 200, "查询内容不能超过 200 字")
    clauses, args = [], []
    if before_raw is not None:
        clauses.append("id<?")
        args.append(int(before_raw))
    if status == "error":
        if kind == "requests":
            clauses.append("(status>=400 or outcome<>'成功')")
        else:
            clauses.append("""(action like ? or action like ? or action like ? or detail like ? or detail like ?
                             or (action=? and (detail like ? or detail like ?)))""")
            args.extend(["%失败%", "%拒绝%", "%异常%", '%"allowed":false%', '%"allowed": false%',
                         MCP_AUDIT_ACTION, '%"success":false%', '%"success": false%'])
    if search:
        # Literal substring matching; wildcards never change the query shape.
        needle = "%" + search.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        fields = ("actor", "role", "supplier", "peer", "method", "path", "request_id", "outcome") if kind == "requests" else ("actor", "action")
        clauses.append("(" + " or ".join("lower(" + field + ") like ? escape '!'" for field in fields) + ")")
        args.extend([needle] * len(fields))
    columns = REQUEST_COLUMNS if kind == "requests" else "id,created as occurred_at,actor,action,detail"
    table = "request_log" if kind == "requests" else "audit"
    found,paging=log_page(db,columns,table,"id",clauses,args,int(limit_raw),params.get("page"),params.get("through"),before_raw)
    more = len(found) > int(limit_raw)
    records = found[:int(limit_raw)]
    if kind == "audit":
        from audit_register import ACTIONS, actor_label
        identities = list({r["actor"] for r in records if r["actor"]})
        names = {r["account_name"]:r["display_name"] for r in rows(db,
            "select account_name,display_name from employee_display where account_name in ("+
            ",".join("?" for _ in identities)+")",*identities)} if identities else {}
        for record in records:
            record["actor_label"] = actor_label(record["actor"], names.get(record["actor"]))
            record["action_label"] = ACTIONS.get(record["action"],record["action"])
            record["occurred_at"] = audit_time(record["occurred_at"])
            record["actor"] = safe_text(record["actor"])
            record["action"] = safe_text(record["action"])
            try:
                value = json.loads(record["detail"]) if len(record["detail"] or "") <= 256000 else None
                record["detail"] = audit_detail(record["action"], value)
            except (ValueError, TypeError, RecursionError):
                record["detail"] = {"notice": "详细内容无法解析"}
    return dict(kind=kind, records=records, next_before=records[-1]["id"] if more else None, summary=summary(db), **paging)
