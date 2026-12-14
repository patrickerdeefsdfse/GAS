"""Short-lived, audience-bound bearer tokens for ERP server integrations."""

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from flask import g, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash

from core import Problem, connect, one
from database import postgres
from erp_legacy import payload_from, wrapper


TOKEN_PATH = "/Authentication/GetToken"
TOKEN_LIFETIME = 12 * 60 * 60
# Tokens issued before the lifetime change remain valid until their signed expiry.
ISSUED_LIFETIMES = (20 * 60, TOKEN_LIFETIME)
TOKEN_AUDIENCE = "gas-erp-legacy"
TOKEN_V2_AUDIENCE = "gas-erp-v2"
MAX_TOKEN_BYTES = 4096
MAX_REQUEST_BYTES = 8192
JWT_HEADER = {"alg": "HS256", "typ": "JWT"}
NAME_IDENTIFIER = "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/nameidentifier"
TOKEN_ACTOR = {"name": "erp-legacy-token", "role": "integration", "supplier": ""}
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")


def encode_segment(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def decode_segment(value):
    if _BASE64URL.fullmatch(value) is None:
        raise ValueError("Invalid base64url segment")
    encoded = value.encode("ascii")
    decoded = base64.b64decode(encoded + b"=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
    if encode_segment(decoded) != value:
        raise ValueError("Invalid base64url encoding")
    return decoded


def json_segment(value):
    return encode_segment(json.dumps(value, separators=(",", ":")).encode("utf-8"))


@dataclass(frozen=True, repr=False)
class TokenConfig:
    username: str
    password_hash: str
    signing_key: bytes

    def issue(self, *, audience=TOKEN_AUDIENCE):
        now = int(time.time())
        claims = {"sub": self.username, NAME_IDENTIFIER: self.username, "aud": audience,
                  "iat": now, "nbf": now, "exp": now + TOKEN_LIFETIME, "jti": secrets.token_urlsafe(16)}
        message = json_segment(JWT_HEADER) + "." + json_segment(claims)
        signature = hmac.digest(self.signing_key, message.encode("ascii"), hashlib.sha256)
        return message + "." + encode_segment(signature)

    def authorization_status(self, authorization, *, audience=TOKEN_AUDIENCE):
        if len(authorization) > MAX_TOKEN_BYTES:
            return "invalid"
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.casefold() != "bearer":
            return "invalid"
        try:
            header, body, signature = token.strip().split(".")
            received = decode_segment(signature)
            expected = hmac.digest(self.signing_key, (header + "." + body).encode("ascii"), hashlib.sha256)
            if not hmac.compare_digest(received, expected):
                return "invalid"
            if json.loads(decode_segment(header)) != JWT_HEADER:
                return "invalid"
            claims = json.loads(decode_segment(body))
            if not isinstance(claims, dict) or claims.get("sub") != self.username or claims.get("aud") != audience:
                return "invalid"
            issued, expires = claims.get("iat"), claims.get("exp")
            if type(issued) is not int or type(expires) is not int or expires - issued not in ISSUED_LIFETIMES:
                return "invalid"
            now = int(time.time())
            if claims.get("nbf") != issued or issued > now:
                return "invalid"
            return "expired" if expires <= now else "accepted"
        except (ValueError, TypeError, OverflowError, binascii.Error, RecursionError):
            return "invalid"


def load_config(filename):
    if not filename:
        return None
    try:
        with Path(filename).open("rb") as stream:
            content = stream.read(MAX_REQUEST_BYTES + 1)
        if len(content) > MAX_REQUEST_BYTES:
            return None
        fields = json.loads(content)
        username, password_hash, signing_key = (fields[key] for key in ("username", "password_hash", "signing_key"))
        if not all(isinstance(value, str) for value in (username, password_hash, signing_key)):
            return None
        if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,160}", username):
            return None
        method, salt, digest = password_hash.split("$")
        if not method.startswith(("scrypt:", "pbkdf2:")) or not salt or not digest or len(password_hash) > 1024:
            return None
        key = decode_segment(signing_key.rstrip("="))
        return TokenConfig(username, password_hash, key) if len(key) >= 32 else None
    except (OSError, ValueError, TypeError, KeyError, binascii.Error, RecursionError):
        return None


def reserve_attempt(database_path):
    peer = "erp-token:" + (request.remote_addr or "unknown")
    now = int(time.time())
    with closing(connect(database_path)) as db, db:
        if postgres(database_path):
            # Both token endpoints share this short reservation, independent of ERP imports.
            db.execute("SELECT pg_advisory_xact_lock(27621119)").fetchone()
        else:
            db.execute("begin immediate")
        db.execute("delete from login_attempt where at_epoch<=? and peer like ?", (now - 60, "erp-token:%"))
        attempts = one(db, "select count(*) as n from login_attempt where peer=?", peer)["n"]
        if attempts >= 12:
            return None
        attempt = secrets.token_urlsafe(16)
        db.execute("insert into login_attempt(token,peer,at_epoch) values(?,?,?)", (attempt, peer, now))
        return attempt


def reject_authorization(status, *, legacy):
    headers = {"WWW-Authenticate": "Bearer"}
    if status == "expired":
        headers["expired"] = "true"
    message = "令牌无效或已过期"
    return jsonify(wrapper(None, 401, message) if legacy else {"error": message}), 401, headers


def issue_response(database_path, config, configured, *, v2=False):
    def failure(code, message, headers=None):
        data = {"error": message} if v2 else wrapper(None, code, message)
        return jsonify(data), code, headers or {}
    if config is None:
        code = 503 if configured or v2 else 404
        return failure(code, "ERP 令牌服务尚未启用")
    if request.mimetype != "application/json":
        return failure(415 if v2 else 400, "请发送 JSON 对象")
    try:
        if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
            raise RequestEntityTooLarge()
        raw = request.stream.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise RequestEntityTooLarge()
        _, fields, _ = payload_from(raw)
    except RequestEntityTooLarge:
        return failure(413, "请求内容过大")
    except Problem:
        return failure(400, "请发送 JSON 对象")
    name_key, password_key = "UserName", "PassWord"
    if v2 and ("client_id" in fields or "client_secret" in fields):
        if name_key in fields or password_key in fields:
            return failure(400, "请只使用一组 ERP 账号和密码字段")
        name_key, password_key = "client_id", "client_secret"
    supplied_name, supplied_password = fields.get(name_key), fields.get(password_key)
    if not (isinstance(supplied_name, str) and 0 < len(supplied_name) <= 160
            and isinstance(supplied_password, str) and 0 < len(supplied_password) <= 1024):
        return failure(401, "ERP 账号或密码错误")
    attempt = reserve_attempt(database_path)
    if attempt is None:
        return failure(429, "请稍后重新获取令牌", {"Retry-After": "60"})
    try:
        password_ok = check_password_hash(config.password_hash, supplied_password)
    except (ValueError, TypeError, OverflowError):
        return failure(503, "ERP 令牌服务尚未启用")
    if not (hmac.compare_digest(config.username.encode("utf-8"), supplied_name.encode("utf-8")) and password_ok):
        return failure(401, "ERP 账号或密码错误")
    with closing(connect(database_path)) as db, db:
        db.execute("delete from login_attempt where token=?", (attempt,))
    if v2:
        g.user = {"name": "erp-v2", "role": "integration", "supplier": ""}
        return jsonify(access_token=config.issue(audience=TOKEN_V2_AUDIENCE), token_type="Bearer", expires_in=TOKEN_LIFETIME)
    g.user = dict(TOKEN_ACTOR)
    return jsonify(wrapper(config.issue(), message="请求成功"))
