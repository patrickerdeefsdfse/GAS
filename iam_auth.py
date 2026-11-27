"""Company IAM authorization-code login. Credentials and IAM tokens stay server-side."""
import hashlib
import json
import math
import os
import secrets
import ssl
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from flask import Blueprint, jsonify, redirect, request, session

from core import audit, connect, one


CALLBACK_PATH = "/api/iam/callback"
STATE_LIFETIME = 300
MAX_RESPONSE_BYTES = 256 * 1024


class IAMFailure(Exception):
    def __init__(self, code, message, status=502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def configuration_error():
    return IAMFailure("iam_not_configured", "公司 IAM 接入参数尚未配置完成，请联系管理员。", 503)


def https_origin(value):
    parsed = urlsplit(value)
    parsed.port
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise configuration_error()
    return value.rstrip("/")


@dataclass(frozen=True)
class IAMConfig:
    base_url: str
    client_id: str
    client_secret: str = field(repr=False)
    public_origin: str
    redirect_uri: str
    ca_file: str | None

    @classmethod
    def load(cls):
        try:
            base = https_origin(os.environ.get("ENV_IAM_BASE_URL", ""))
            public = https_origin(os.environ.get("ENV_IAM_PUBLIC_ORIGIN", ""))
            client_id = os.environ.get("ENV_IAM_CLIENT_ID", "").strip()
            secret_file = os.environ.get("ENV_IAM_CLIENT_SECRET_FILE", "")
            if not client_id or len(client_id) > 1000 or not secret_file:
                raise configuration_error()
            secret = Path(secret_file).read_text(encoding="utf-8").rstrip("\r\n")
            if not secret.strip() or len(secret) > 8192:
                raise configuration_error()
            callback = os.environ.get("ENV_IAM_REDIRECT_URI", public + CALLBACK_PATH)
            if callback != public + CALLBACK_PATH:
                raise configuration_error()
            ca_file = os.environ.get("ENV_IAM_CA_FILE") or None
            # Validate the trusted CA at configuration time, even for the status endpoint.
            ssl.create_default_context(cafile=ca_file)
            return cls(base, client_id, secret, public, callback, ca_file)
        except (OSError, UnicodeError, ValueError, ssl.SSLError):
            raise configuration_error() from None


def get_iam_options():
    try:
        IAMConfig.load()
    except IAMFailure as error:
        return {"configured": False, "login_url": "/api/iam/login", "message": error.message}
    return {"configured": True, "login_url": "/api/iam/login", "message": "使用公司 IAM 身份进入工作台。"}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def request_json(config, outgoing):
    context = ssl.create_default_context(cafile=config.ca_file)
    opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context))
    try:
        with opener.open(outgoing, timeout=12) as response:
            if response.status != 200:
                raise ValueError("unexpected IAM status")
            body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise ValueError("oversized IAM response")
        result = json.loads(body)
        if not isinstance(result, dict):
            raise ValueError("unexpected IAM JSON")
        return result
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        # HTTP errors may contain a credential-bearing URL. Never expose or log the original error.
        raise IAMFailure("iam_unavailable", "公司 IAM 登录服务暂时不可用，请重新发起登录。") from None


def identity_from_code(config, code):
    fields = {
        "grant_type": "authorization_code",
        "oauth_timestamp": str(int(time.time() * 1000)),
        "client_id": config.client_id,
        "client_secret": config.client_secret,
        "code": code,
        "redirect_uri": config.redirect_uri,
    }
    token_request = Request(config.base_url + "/esc-sso/oauth2.0/accessToken",
                            data=urlencode(fields).encode("utf-8"),
                            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                            method="POST")
    token = request_json(config, token_request)
    access = token.get("access_token")
    expires = token.get("expires_in")
    if (not isinstance(access, str) or not access or len(access) > 16384
            or isinstance(expires, bool) or not isinstance(expires, (int, float))
            or not math.isfinite(expires) or expires <= 0
            or str(token.get("token_type", "bearer")).lower() != "bearer"):
        raise IAMFailure("iam_unavailable", "公司 IAM 返回的登录凭据无效，请重新登录。")
    deadline = time.monotonic() + expires
    profile_url = config.base_url + "/esc-sso/oauth2.0/profile?" + urlencode({"access_token": access})
    profile = request_json(config, Request(profile_url, headers={"Accept": "application/json"}, method="GET"))
    if time.monotonic() >= deadline:
        raise IAMFailure("iam_token_expired", "公司 IAM 登录凭据已过期，请重新登录。")
    attributes = profile.get("attributes")
    username = attributes.get("username") if isinstance(attributes, dict) else None
    if (not isinstance(username, str) or not 0 < len(username) <= 196
            or username.strip() != username or not username.isprintable()):
        raise IAMFailure("iam_invalid_profile", "公司 IAM 未返回有效的应用账号，请联系管理员。")
    display = next((attributes[k].strip() for k in ("displayName","realName","realname","cn","name")
                    if isinstance(attributes.get(k),str) and 0 < len(attributes[k].strip()) <= 120
                    and attributes[k].strip().isprintable()
                    and attributes[k].strip().casefold() not in (username.casefold(),"iam:"+username.casefold())), "")
    return username, display


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_login_state(database_path):
    state = secrets.token_urlsafe(32)
    binding = session.get("iam_browser_binding")
    if not isinstance(binding, str) or len(binding) < 32:
        binding = secrets.token_urlsafe(32)
        session["iam_browser_binding"] = binding
    now = int(time.time())
    with closing(connect(database_path)) as db, db:
        db.execute("begin immediate")
        db.execute("delete from iam_login_state where expires_epoch<=?", (now,))
        db.execute("""insert into iam_login_state(digest,browser_digest,created_epoch,expires_epoch)
                      values(?,?,?,?)""", (digest(state), digest(binding), now, now + STATE_LIFETIME))
    return state


def consume_login_state(database_path, state):
    binding = session.get("iam_browser_binding")
    if not isinstance(state, str) or not 20 <= len(state) <= 200 or not isinstance(binding, str):
        raise IAMFailure("iam_invalid_state", "IAM 登录已失效，请重新发起登录。", 400)
    with closing(connect(database_path)) as db, db:
        db.execute("begin immediate")
        used = db.execute("""delete from iam_login_state
                            where digest=? and browser_digest=? and expires_epoch>?""",
                          (digest(state), digest(binding), int(time.time()))).rowcount
    if used != 1:
        raise IAMFailure("iam_invalid_state", "IAM 登录已失效，请重新发起登录。", 400)


def bind_employee(database_path, username, display=""):
    from auth_sessions import new_session
    name = "iam:" + username
    salt = secrets.token_bytes(16)
    # IAM identities receive an opaque verifier; local employee login is controlled by AUTH_MODE.
    password_digest = secrets.token_bytes(32)
    with closing(connect(database_path)) as db, db:
        db.execute("begin immediate")
        db.execute("""insert into account(name,role,supplier,salt,digest)
                      values(?,'reader','',?,?) on conflict(name) do nothing""",
                   (name, salt, password_digest))
        account = one(db, "select name,role,supplier,enabled,credential_version from account where name=?", name)
        if not account["enabled"]:
            raise IAMFailure("iam_account_disabled", "该工作台账号已停用，请联系管理员。", 403)
        if account["role"] not in ("reviewer", "reader") or account["supplier"]:
            raise IAMFailure("iam_account_role", "该账号的工作台身份配置异常，请联系管理员。", 403)
        if display and display.casefold() not in (username.casefold(), name.casefold()):
            db.execute("""insert into employee_display(account_name,display_name,name_source) values(?,?,'iam')
                on conflict(account_name) do update set display_name=excluded.display_name,name_source='iam'""",(name,display))
        audit(db, name, "IAM员工登录", {"account": username, "method": "iam"})
        token = new_session(db, name, session.get("sid"))
    session.clear()
    session["name"] = account["name"]
    session["credential_version"] = account["credential_version"]
    session["auth_method"] = "iam"
    session["sid"] = token
    session.permanent = True


def register_iam(app, database_path):
    blueprint = Blueprint("iam", __name__)
    app.config["IAM_CONFIGURED"] = get_iam_options()["configured"]

    @blueprint.before_request
    def enabled():
        if app.config.get("AUTH_MODE") != "iam_supplier":
            return jsonify(error="当前部署未启用公司 IAM 登录。", configured=False), 404

    @blueprint.get("/api/iam/status")
    def status():
        options = get_iam_options()
        app.config["IAM_CONFIGURED"] = options["configured"]
        return jsonify(options), 200 if options["configured"] else 503

    @blueprint.get("/api/iam/login")
    def login():
        try:
            config = IAMConfig.load()
            actual_host = urlsplit("//" + request.host)
            public_host = urlsplit(config.public_origin)
            actual_address = ((actual_host.hostname or "").lower(), actual_host.port or 443)
            public_address = (public_host.hostname.lower(), public_host.port or 443)
            if actual_address != public_address:
                return redirect(config.public_origin + "/api/iam/login", code=303)
            state = create_login_state(database_path)
        except IAMFailure as error:
            return jsonify(error=error.message, code=error.code), error.status
        authorization = config.base_url + "/esc-sso/oauth2.0/authorize?" + urlencode({
            "client_id": config.client_id, "response_type": "code", "redirect_uri": config.redirect_uri,
            "state": state, "oauth_timestamp": str(int(time.time() * 1000)),
        })
        return redirect(authorization, code=303)

    @blueprint.get(CALLBACK_PATH)
    def callback():
        try:
            if len(request.args.getlist("state")) != 1:
                raise IAMFailure("iam_invalid_state", "IAM 登录已失效，请重新发起登录。", 400)
            consume_login_state(database_path, request.args["state"])
            config = IAMConfig.load()
            if "error" in request.args:
                raise IAMFailure("iam_login_denied", "IAM 登录未完成，请重新发起登录。", 400)
            codes = request.args.getlist("code")
            if len(codes) != 1 or not codes[0] or len(codes[0]) > 4096:
                raise IAMFailure("iam_missing_code", "IAM 授权码无效，请重新发起登录。", 400)
            identity = identity_from_code(config, codes[0])
            bind_employee(database_path, *(identity if isinstance(identity,tuple) else (identity,)))
            return redirect("/", code=303)
        except IAMFailure as error:
            return redirect("/?" + urlencode({"iam_error": error.code}), code=303)
        except Exception as error:
            app.logger.error("IAM callback failed (%s)", type(error).__name__)
            return redirect("/?iam_error=iam_unavailable", code=303)

    app.register_blueprint(blueprint)
