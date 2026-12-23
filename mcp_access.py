"""Employee-issued, revocable access to the workbench's DSH workflow tools."""
import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from contextlib import closing
from datetime import datetime, timezone

from flask import Response, g, jsonify, request, session

from core import audit, connect, one
from iam_auth import _external_origin, active_employee
from mcp_platform import SUPPORTED_VERSIONS, TOOLS, catalogue, dispatch
from monitoring import MCP_AUDIT_ACTION, request_id

ORIGIN = "https://gpm.megmeet.com"
ENDPOINT = ORIGIN + "/mcp"
TTL = 30 * 24 * 3600


def _public_origin():
    configured = os.environ.get("ENV_IAM_PUBLIC_ORIGIN", "").strip().rstrip("/") or ORIGIN
    employee = ORIGIN + ":7443"
    if configured in (ORIGIN, ORIGIN + ":443") and (
            os.environ.get("ENV_GPM_SPLIT_PORTS") == "1" or _external_origin() == "single:" + employee):
        return employee
    return configured


class _RequestBudget:
    """Worker-local token buckets. Never retain credentials or create an entry per invalid token."""
    def __init__(self):
        self._lock = threading.Lock()
        self._buckets = OrderedDict()

    def allow(self, key, per_minute):
        with self._lock:
            now = time.monotonic()
            while self._buckets and next(iter(self._buckets.values()))[0] <= now - 60:
                self._buckets.popitem(last=False)
            if key not in self._buckets and len(self._buckets) >= 8192:
                return False
            last, left = self._buckets.get(key, (now, per_minute))
            left = min(per_minute, left + (now-last)*per_minute/60)
            allowed = left >= 1
            self._buckets[key] = (now, left - int(allowed))
            self._buckets.move_to_end(key)
            return allowed


def _limited():
    return jsonify(error="MCP 请求较多，请稍后再试"),429,{"Retry-After":"5"}


def _dsh_patch(endpoint):
    return f"""- insert:
    - id: mcp-gas
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: gas
        transport: streamable-http
        url: {endpoint}
        headers:
          Authorization: 'Bearer YOUR_MCP_TOKEN'
"""


PATCH = _dsh_patch(ENDPOINT)


def iam_employee(user):
    return bool(user and user["role"] in ("reader", "reviewer") and not user["supplier"]
                and user["name"].startswith("iam:") and session.get("auth_method") == "iam")


def credential_info(db, name):
    entry = one(db, """select k.issued_epoch,k.expires_epoch from mcp_employee_credential k join account a
                     on a.name=k.name and a.credential_version=k.account_version where k.name=?""", name)
    if entry is None:
        return None
    return {key: datetime.fromtimestamp(entry[col], timezone.utc).isoformat().replace("+00:00","Z")
            for key,col in (("issued_at","issued_epoch"),("expires_at","expires_epoch"))}


def register_mcp(app, database):
    budget = _RequestBudget()
    app.config.setdefault("MCP_PER_IP_MINUTE", 300)
    app.config.setdefault("MCP_PER_EMPLOYEE_MINUTE", 60)
    app.config.setdefault("MCP_CERT_PER_EMPLOYEE_MINUTE", 12)

    @app.get("/api/mcp/platform")
    def mcp_catalog():
        if not iam_employee(g.user):
            return jsonify(error="请以公司 IAM 员工身份访问插件平台"),403
        endpoint = _public_origin() + "/mcp"
        return jsonify(endpoint=endpoint,dsh_config=_dsh_patch(endpoint),tools=catalogue(g.user),
                       credential=credential_info(g.db,g.user["name"]))

    @app.post("/api/mcp/credential")
    def mcp_credential():
        if not iam_employee(g.user):
            return jsonify(error="仅 IAM 员工可以管理自己的 DSH 凭据"),403
        operation = request.get_json().get("operation")
        name = g.user["name"]
        if operation == "revoke":
            g.db.execute("delete from mcp_employee_credential where name=?", (name,))
            audit(g.db,name,"撤销个人 MCP 凭据",{})
            return jsonify(credential=None)
        if operation != "issue":
            return jsonify(error="请选择签发或撤销"),400
        token = "gas_mcp_" + secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        now = int(time.time())
        g.db.execute("""insert into mcp_employee_credential(name,digest,account_version,issued_epoch,expires_epoch)
                     values(?,?,?,?,?) on conflict(name) do update set digest=excluded.digest,
                     account_version=excluded.account_version,issued_epoch=excluded.issued_epoch,expires_epoch=excluded.expires_epoch""",
                     (name,digest,session["credential_version"],now,now+TTL))
        audit(g.db,name,"签发个人 MCP 凭据",{})
        return jsonify(token=token,credential=credential_info(g.db,name))

    @app.route("/mcp",methods=["GET","POST"],provide_automatic_options=False)
    def mcp_rpc():
        if not budget.allow(("peer", request.remote_addr or "unknown"), app.config["MCP_PER_IP_MINUTE"]):
            return _limited()
        if "Origin" in request.headers and request.headers["Origin"] != _public_origin():
            return jsonify(error="来源无效"),403
        if request.query_string:
            return jsonify(error="MCP 凭据和参数须通过请求头和消息体传入"),400
        auth = re.fullmatch(r"(?i:Bearer) (gas_mcp_[A-Za-z0-9_-]{43})",request.headers.get("Authorization",""))
        user = None
        if auth:
            digest = hashlib.sha256(auth[1].encode("ascii")).hexdigest()
            g.db=connect(database)
            g.db.execute("begin")
            user=one(g.db,"""select a.name,a.role,a.supplier from mcp_employee_credential k join account a on k.name=a.name
                            where k.digest=? and k.expires_epoch>? and k.account_version=a.credential_version
                            and a.enabled=1 and a.role in ('reviewer','reader') and a.supplier=''""",digest,int(time.time()))
        if (not user or not user["name"].startswith("iam:")
                or not active_employee(g.db, user["name"], include_legacy=True)):
            return jsonify(error="个人 MCP 凭据无效、已撤销或已过期"),401,{"WWW-Authenticate":'Bearer realm="gas-mcp"'}
        g.user=user
        if not budget.allow(("employee", user["name"]), app.config["MCP_PER_EMPLOYEE_MINUTE"]):
            return _limited()
        if request.method != "POST":
            return Response(status=405,headers={"Allow":"POST"})
        version=request.headers.get("MCP-Protocol-Version")
        if version and version not in SUPPORTED_VERSIONS:
            return jsonify(error="MCP 协议版本不受支持"),400
        if request.mimetype!="application/json":
            return jsonify(error="请发送 application/json 消息"),415
        if request.content_length is not None and request.content_length>65536:
            return jsonify(error="MCP 请求超出大小限制"),413
        raw=request.stream.read(65537)
        if len(raw)>65536:
            return jsonify(error="MCP 请求超出大小限制"),413
        try:
            payload=json.loads(raw.decode("utf-8"))
        except (ValueError,RecursionError):
            return jsonify({"jsonrpc":"2.0","id":None,"error":{"code":-32700,"message":"无效的 JSON 消息"}}),400
        if isinstance(payload,dict) and payload.get("method")=="tools/call" and isinstance(payload.get("params"),dict):
            name=payload["params"].get("name")
            if isinstance(name,str) and name in TOOLS:
                g.mcp_activity={"tool":name,"success":False,"request_id":request_id()}
                if name == "env_certification_status" and not budget.allow(
                        ("certificate", user["name"]), app.config["MCP_CERT_PER_EMPLOYEE_MINUTE"]):
                    return _limited()
        result,status=dispatch(g.db,user,payload,activity=getattr(g,"mcp_activity",None))
        g.mcp_rpc_failed = bool(result and ("error" in result or result.get("result",{}).get("isError")))
        if hasattr(g,"mcp_activity"):
            g.mcp_activity["success"]=bool(result and "result" in result and not g.mcp_rpc_failed)
        return (jsonify(result),status) if result is not None else Response(status=status)


def log_tool_call(database,logger):
    activity=getattr(g,"mcp_activity",None)
    if activity:
        try:
            with closing(connect(database,timeout=.5)) as db,db:
                audit(db,g.user["name"],MCP_AUDIT_ACTION,activity)
        except Exception as exc:
            logger.warning("MCP usage log unavailable (%s)",type(exc).__name__)
