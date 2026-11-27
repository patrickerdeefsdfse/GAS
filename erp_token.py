"""Short-lived bearer tokens for the legacy ERP integration only."""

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
from erp_legacy import payload_from, wrapper


TOKEN_PATH = "/Authentication/GetToken"
TOKEN_LIFETIME = 20 * 60
TOKEN_AUDIENCE = "gas-erp-legacy"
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

    def issue(self):
        now = int(time.time())
        claims = {"sub": self.username, NAME_IDENTIFIER: self.username, "aud": TOKEN_AUDIENCE,
                  "iat": now, "nbf": now, "exp": now + TOKEN_LIFETIME, "jti": secrets.token_urlsafe(16)}
        message = json_segment(JWT_HEADER) + "." + json_segment(claims)
        signature = hmac.digest(self.signing_key, message.encode("ascii"), hashlib.sha256)
        return message + "." + encode_segment(signature)

    def authorization_status(self, authorization):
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
            if not isinstance(claims, dict) or claims.get("sub") != self.username or claims.get("aud") != TOKEN_AUDIENCE:
                return "invalid"
            issued, expires = claims.get("iat"), claims.get("exp")
            if type(issued) is not int or type(expires) is not int or expires - issued != TOKEN_LIFETIME:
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
        db.execute("begin immediate")
        db.execute("delete from login_attempt where at_epoch<=?", (now - 60,))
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


def issue_response(database_path, config, configured):
    if config is None:
        code = 503 if configured else 404
        return jsonify(wrapper(None, code, "ERP 令牌服务尚未启用")), code
    if request.mimetype != "application/json":
        return jsonify(wrapper(None, 400, "请发送 JSON 对象")), 400
    try:
        if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
            raise RequestEntityTooLarge()
        raw = request.stream.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            raise RequestEntityTooLarge()
        _, fields, _ = payload_from(raw)
    except RequestEntityTooLarge:
        return jsonify(wrapper(None, 413, "请求内容过大")), 413
    except Problem:
        return jsonify(wrapper(None, 400, "请发送 JSON 对象")), 400
    supplied_name, supplied_password = fields.get("UserName"), fields.get("PassWord")
    if not (isinstance(supplied_name, str) and 0 < len(supplied_name) <= 160
            and isinstance(supplied_password, str) and 0 < len(supplied_password) <= 1024):
        return jsonify(wrapper(None, 401, "ERP 账号或密码错误")), 401
    attempt = reserve_attempt(database_path)
    if attempt is None:
        return jsonify(wrapper(None, 429, "请稍后重新获取令牌")), 429, {"Retry-After": "60"}
    try:
        password_ok = check_password_hash(config.password_hash, supplied_password)
    except (ValueError, TypeError, OverflowError):
        return jsonify(wrapper(None, 503, "ERP 令牌服务尚未启用")), 503
    if not (hmac.compare_digest(config.username.encode("utf-8"), supplied_name.encode("utf-8")) and password_ok):
        return jsonify(wrapper(None, 401, "ERP 账号或密码错误")), 401
    with closing(connect(database_path)) as db, db:
        db.execute("delete from login_attempt where token=?", (attempt,))
    g.user = dict(TOKEN_ACTOR)
    return jsonify(wrapper(config.issue(), message="请求成功"))
