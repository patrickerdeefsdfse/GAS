"""Refresh IAM directory status and revoke access on deactivation without granting roles."""
import base64
import hashlib
import hmac
import json
import os
import re
import ssl
import stat
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, ProxyHandler, Request, build_opener

from iam_auth import IAMFailure, NoRedirect, https_origin


STATUS = {-1: "已删除", 0: "已停用", 1: "已启用", 2: "已锁定", 3: "申请中",
          4: "审批未通过", 5: "等待中", 7: "已关闭"}
ACCOUNT_PATH = "/esc-idm/api/v1/account/listAll"
TOKEN_PATH = "/esc-idm/api/v1/getToken"
OVERLAP_MS = 300_000
MAX_PAGE_BYTES = 16 * 1024 * 1024


class DirectoryError(Exception):
    """Only fixed messages without response bodies or account identifiers are suitable for logs."""


class DirectoryClient:
    def __init__(self, config):
        try:
            self.origin = https_origin(config["base_url"])
            self.key = config["api_key"]
            self.secret = config["api_secret"]
            self.auth_mode = config.get("auth_mode", "signed")
            if (not all(isinstance(s, str) and 0 < len(s) <= 8192 and s.isprintable()
                        for s in (self.key, self.secret)) or self.auth_mode not in ("signed", "token_endpoint")):
                raise ValueError
            tls = ssl.create_default_context(cafile=config.get("ca_file"))
            self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=tls))
        except (AttributeError, IAMFailure, KeyError, TypeError, ValueError, OSError):
            raise DirectoryError("IAM 目录配置无效") from None

    @classmethod
    def from_file(cls):
        try:
            path = Path(os.environ["ENV_IAM_DIRECTORY_CONFIG_FILE"])
            info = path.stat()
            if (not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024
                    or os.name == "posix" and (info.st_mode & 0o027)):
                raise ValueError
            return cls(json.loads(path.read_text(encoding="utf-8-sig")))
        except (KeyError, ValueError, TypeError, OSError):
            raise DirectoryError("IAM 目录密钥文件不可用或权限过宽") from None

    def post(self, path, payload, authorization=None):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if authorization:
            headers["Authorization"] = "Bearer " + authorization
        try:
            request = Request(self.origin + path, data=json.dumps(payload).encode(), headers=headers, method="POST")
            with self.opener.open(request, timeout=20) as response:
                if response.status != 200:
                    raise ValueError
                content = response.read(MAX_PAGE_BYTES + 1)
            if len(content) > MAX_PAGE_BYTES:
                raise ValueError
            reply = json.loads(content)
            if not isinstance(reply, dict):
                raise ValueError
            if str(reply.get("code")) != "0" or reply.get("msg") != "操作成功":
                code = str(reply.get("code", ""))
                safe_code = code if re.fullmatch(r"-?[0-9]{1,8}",code) else "未知"
                raise DirectoryError("IAM 目录服务拒绝请求，业务状态码 " + safe_code)
            return reply
        except HTTPError as exc:
            raise DirectoryError("IAM 目录服务返回 HTTP " + str(exc.code)) from None
        except URLError as exc:
            message = "IAM 目录 TLS 验证失败" if isinstance(exc.reason, ssl.SSLError) else "IAM 目录网络连接失败"
            raise DirectoryError(message) from None
        except (OSError, ValueError, RecursionError):
            raise DirectoryError("IAM 目录请求失败或返回格式无效") from None

    def token(self):
        if self.auth_mode == "token_endpoint":
            token = self.post(TOKEN_PATH, {"appId": self.key, "appSecret": self.secret}).get("data")
            if not isinstance(token, str) or not token.isascii() or not token.isprintable() or len(token)>16384:
                raise DirectoryError("IAM 未返回有效目录令牌")
            if token.startswith("Bearer "):
                token = token[7:]
            if not token or any(ch.isspace() for ch in token):
                raise DirectoryError("IAM 未返回有效目录令牌")
            return token
        def encode(data):
            return base64.urlsafe_b64encode(data).rstrip(b"=")
        header = encode(b'{"alg":"HS256","typ":"JWT"}')
        claims = {"iss": self.key, "iat": int(time.time()), "jti": str(uuid.uuid4())}
        body = encode(json.dumps(claims, separators=(",", ":")).encode())
        signed = header + b"." + body
        signature = encode(hmac.digest(self.secret.encode(), signed, hashlib.sha256))
        return (signed + b"." + signature).decode("ascii")

    def page(self, number, size, since):
        payload = {"page": str(number), "size": str(size)}
        if since is not None:
            payload["startTime"] = str(since)
        return self.post(ACCOUNT_PATH, payload, self.token())


def number(value, maximum):
    if type(value) not in (int, str) or not str(value).isascii() or not str(value).isdigit():
        raise DirectoryError("IAM 分页或时间信息无效")
    if len(str(value)) > 16 or int(value) > maximum:
        raise DirectoryError("IAM 分页或时间信息超出范围")
    return int(value)


def account_text(value, max_len):
    if not isinstance(value, str) or len(value) > max_len or value and not value.isprintable():
        raise DirectoryError("IAM 账号字段无效")
    return value.strip()


def source_time(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        raise DirectoryError("IAM 账号时间无效") from None


def account(row):
    if not isinstance(row, dict):
        raise DirectoryError("IAM 账号记录无效")
    code = account_text(row.get("app_account__account_no"), 196)
    if not code or code != row["app_account__account_no"]:
        raise DirectoryError("IAM 账号编码缺失或无效")
    name = account_text(row.get("app_account__account_name") or row.get("idt_user__user_name") or "", 120)
    raw = row.get("app_account__status")
    if str(raw) not in {str(s) for s in STATUS}:
        raise DirectoryError("IAM 账号状态无效")
    return (code, name, int(raw), source_time(row.get("app_account__create_time")),
            source_time(row.get("app_account__update_time") or row.get("idt_user__update_time")))


def collect(fetch, since=None, size=1000):
    collected = {}
    total = actual_size = first_ms = None
    page = 1
    while True:
        reply = fetch(page, size, since)
        if not isinstance(reply, dict) or str(reply.get("code")) != "0" or reply.get("msg") != "操作成功":
            raise DirectoryError("IAM 返回业务错误")
        info = reply.get("data")
        if not isinstance(info, dict) or not isinstance(info.get("list"), list):
            raise DirectoryError("IAM 目录页缺少记录")
        timestamp = number(reply.get("timestamp"), 9_999_999_999_999)
        count = number(info.get("total"), 1_000_000)
        per_page = number(info.get("size"), size)
        actual_page = number(info.get("page"), 1_000_001)
        if timestamp < 1_000_000_000_000:
            raise DirectoryError("IAM 页时间戳无效")
        # IAM represents an empty incremental result with both page and size set to zero.
        if (since is not None and page==1 and count==0 and per_page==0 and actual_page==0
                and not info["list"]):
            return [], timestamp, 1
        if not per_page or actual_page != page:
            raise DirectoryError("IAM 页码、分页大小或时间戳有误")
        if total is None:
            total, actual_size, first_ms = count, per_page, timestamp
        if total != count or actual_size != per_page:
            raise DirectoryError("IAM 分页期间总数或分页大小发生变化，请重试")
        if len(info["list"]) != min(actual_size, total - len(collected)):
            raise DirectoryError("IAM 返回了不完整的目录页")
        for raw in info["list"]:
            row = account(raw)
            if row[0] in collected:
                raise DirectoryError("IAM 目录页出现重复账号，请重试")
            collected[row[0]] = row
        if len(collected) == total:
            break
        page += 1
    if not collected and since is None:
        raise DirectoryError("IAM 全量目录为空，已保留原有目录")
    return list(collected.values()), first_ms, page


def install(db):
    ddl = Path(__file__).resolve().parent / "deploy" / "iam_directory.sql"
    for statement in ddl.read_text(encoding="utf-8").split(";"):
        if statement.strip():
            db.execute(statement)


def _employee_status(db, first_sync=False):
    """Only locally bound IAM accounts can have workbench credentials."""
    return {row[0]: (row[1] == 1 or (row[1] is None and first_sync), bool(row[2]))
            for row in db.execute("""
                select a.name,d.status,k.name as issued from account a
                left join iam_directory_account d on d.account_no=substr(a.name,5)
                left join mcp_employee_credential k on k.name=a.name and k.account_version=a.credential_version
                where substr(a.name,1,4)='iam:' and a.supplier='' and a.role in ('reader','reviewer')
            """)}


def synchronize(db, fetch, *, full=False, size=1000):
    # Fetch every page before beginning the write transaction.
    checkpoint = db.execute("select watermark_ms,last_sync_at from iam_directory_checkpoint where singleton=1").fetchone()
    previous, previous_sync = checkpoint[0], checkpoint[1] or ""
    db.commit()
    started = int(time.time() * 1000)
    since = max(0, previous - OVERLAP_MS) if previous and not full else None
    records, first_ms, pages = collect(fetch, since, size)
    with db:
        # Claim the observed generation before upserting. Concurrent importers retry cleanly.
        synced = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        watermark = max(previous, min(started, first_ms)) if records else previous
        if records and first_ms < previous - OVERLAP_MS:
            raise DirectoryError("IAM 时间未前进，请稍后重试")
        result = db.execute("""update iam_directory_checkpoint set watermark_ms=?,last_sync_at=?
                              where singleton=1 and watermark_ms=? and coalesce(last_sync_at,'')=?""",
                            (watermark, synced, previous, previous_sync))
        if result.rowcount != 1:
            raise DirectoryError("另一批 IAM 目录已同步，请重试")
        before = _employee_status(db, first_sync=not previous_sync)
        db.executemany("""insert into iam_directory_account(account_no,display_name,status,source_created_at,source_updated_at)
            values(?,?,?,?,?) on conflict(account_no) do update set
                display_name=coalesce(nullif(excluded.display_name,''),iam_directory_account.display_name),
                status=excluded.status,
                source_created_at=coalesce(excluded.source_created_at,iam_directory_account.source_created_at),
                source_updated_at=coalesce(excluded.source_updated_at,iam_directory_account.source_updated_at)
            where iam_directory_account.source_updated_at is null or excluded.source_updated_at is null
                  or excluded.source_updated_at>=iam_directory_account.source_updated_at""", records)
        # Compare the effective state after stale updates have been ignored. Also
        # retire pre-upgrade credentials held by already disabled accounts, even
        # if this refresh reactivates them. Repeated snapshots are idempotent.
        after = _employee_status(db)
        revoke = [(name,) for name, (active, issued) in before.items()
                  if (active and name in after and not after[name][0]) or (not active and issued)]
        if revoke:
            db.executemany("update account set credential_version=credential_version+1 where name=?", revoke)
    return {"mode": "full" if since is None else "incremental", "pages": pages,
            "received": len(records), "watermark_ms": watermark, "last_sync_at": synced}


def register_iam_directory(app, role_admin):
    from erp_catalog import literal_search
    from flask import g, jsonify, request

    @app.get("/api/admin/iam-directory")
    def iam_directory_list():
        if not role_admin():
            return jsonify(error="需要员工账号授权管理权限"), 403
        args = request.args
        try:
            page, limit = int(args.get("page", 1)), int(args.get("limit", 20))
            if not 1 <= page <= 1_000_000 or not 1 <= limit <= 100:
                raise ValueError
        except ValueError:
            return jsonify(error="页码或每页条数无效"), 400
        text, status = args.get("query", "").strip(), args.get("status", "").strip()
        conditions, params = [], []
        if len(text) > 200 or text and not text.isprintable():
            return jsonify(error="查询条件无效"), 400
        if text:
            like = literal_search(text)
            params.extend((like, like))
            matching = [value for value, label in STATUS.items() if text in label]
            status_match = (" or d.status in (" + ",".join("?" for _ in matching) + ")") if matching else ""
            conditions.append("(lower(d.account_no) like ? escape '!' or lower(d.display_name) like ? escape '!'"
                              + status_match + ")")
            params.extend(matching)
        for column in ("account_no", "display_name"):
            value = args.get(column, "").strip()
            if value:
                if len(value)>200 or not value.isprintable():
                    return jsonify(error="列筛选条件无效"), 400
                conditions.append("lower(d." + column + ") like ? escape '!'")
                params.append(literal_search(value))
        if status == "disabled":
            conditions.append("d.status<>1")
        elif status not in ("", "all"):
            selected = "1" if status == "enabled" else status
            if selected not in {str(s) for s in STATUS}:
                return jsonify(error="账号状态无效"), 400
            conditions.append("d.status=?")
            params.append(int(selected))
        platform = args.get("gpm_account_state", "")
        states = {"missing":"a.name is null", "enabled":"a.enabled=1", "disabled":"a.enabled=0"}
        if platform not in ("", "all"):
            if platform not in states:
                return jsonify(error="GPM 账号状态无效"), 400
            conditions.append(states[platform])
        where = (" where " + " and ".join(conditions)) if conditions else ""
        directory = " from iam_directory_account d"
        linked = directory + """ left join account a on a.name=('iam:' || d.account_no)
                                  and a.supplier='' and a.role in ('reader','reviewer')"""
        total = g.db.execute("select count(*)"+(linked if platform in states else directory)+where,params).fetchone()[0]
        rows = []
        for entry in g.db.execute("""select d.account_no,d.display_name,d.status,d.source_created_at,d.source_updated_at,
                case when a.name is null then 'missing'
                when a.enabled=1 then 'enabled' else 'disabled' end as gpm_account_state
                """ + linked + where
                + " order by d.account_no limit ? offset ?", [*params, limit, (page-1)*limit]):
            rows.append({**dict(entry), "status_label": STATUS[entry["status"]]})
        state = g.db.execute("select last_sync_at from iam_directory_checkpoint where singleton=1").fetchone()
        response = jsonify(rows=rows, total=total, page=page, limit=limit, last_sync_at=state[0] if state else None)
        response.headers["Cache-Control"] = "private, no-store"
        return response
