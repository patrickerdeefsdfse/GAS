import argparse
import base64
import getpass
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
import webbrowser
import zipfile
from contextlib import closing, nullcontext
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from threading import Timer

from upload_gateway import check_upload, upload_payload, upload_route
from flask import Flask, Response, g, jsonify, request, send_file, session
from werkzeug.exceptions import HTTPException
from auth_sessions import LIFETIME_SECONDS, SLIDE_THRESHOLD_SECONDS, new_session, revoke_session, session_expiry, session_is_active, touch_session
from portal_ports import check_entry, portal_mode, register_portals, role_allowed
from core import (ROOT, COMPANY, Problem, assess, audit, bom_sources, catalog_links, connect, hide_internal_actors, initialize, js, one, require, rows, string)
from workflow import apply, get_material
from delivery import impact, package, spreadsheet
from database import postgres
from erp_token import TOKEN_ACTOR, TOKEN_PATH, issue_response, load_config as load_erp_token_config, reject_authorization
from erp_response import HTTP_MESSAGES, LEGACY, VERSIONED, format_erp_response, matches_path
from files import evidence_bytes, retention_metadata
from reports import PDFValidationUnavailable
from history import material_history, recent_events
from monitoring import finish_request, read_monitoring, request_id, start_request
from mcp_access import iam_employee, log_tool_call, register_mcp
import portal

DEFAULT_DB = ROOT / "data" / "workbench.sqlite"
ERP_ACTIONS = {"order", "change", "supplier_sync", "relation", "item", "bom"}
READ_MACHINE_ROUTES = {"overview", "item_detail", "material_detail", "cas", "judge_preview", "read_bom_sources",
                       "chemical_lookup", "logout"}
ERP_V1_ROUTES = {"erp_batch", "erp_batch_result", "erp_certifications", "erp_control", "erp_reference"}
ERP_MACHINE_ROUTES = ERP_V1_ROUTES | {"overview", "action", "logout"}


def supplier_access(db, user, strict):
    if user["role"] == "supplier_portal":
        return False
    if user["role"] != "supplier" or not strict:
        return True
    return user["name"] == user["supplier"] and bool(one(
        db, "select code from supplier_master where code=? and active=1", user["supplier"]))


def password_hash(password, minimum=12):
    require(isinstance(password, str) and minimum <= len(password) <= 1024,
            f"密码长度应为 {minimum} 至 1024 位")
    salt=os.urandom(16)
    digest=hashlib.pbkdf2_hmac("sha256",password.encode(),salt,310000)
    return salt, digest


def account(db, name, password, role, supplier=""):
    require(isinstance(name,str) and 0 < len(name.strip()) <= 200 and name.strip() == name, "账号名称无效")
    require(role in ("reviewer","supplier","integration","reader","supplier_portal")
            and (role!="supplier" or supplier) and (role!="supplier_portal" or not supplier),
            "账号角色或供应商无效")
    salt,digest = password_hash(password, minimum=6 if role=="supplier_portal" else 12)
    db.execute("insert into account(name,role,supplier,salt,digest) values(?,?,?,?,?)",(name,role,supplier,salt,digest))


def seed(db, path):
    # Original workbook import interchanged item_code and seq. Split rows carry the real item code.
    with tempfile.TemporaryDirectory() as td:
        with zipfile.ZipFile(path) as z:
            matches=[n for n in z.namelist() if n.replace("\\", "/").rsplit("/", 1)[-1]=="envkb.sqlite"]
            require(len(matches)==1,"原型包中数据库不唯一")
            temp=Path(td)/"source.sqlite"
            temp.write_bytes(z.read(matches[0]))
        with closing(connect(temp)) as src:
            for r in rows(src,"select * from item"):
                code=str(r["seq"])
                db.execute("insert into item values(?,?) on conflict(code) do nothing",(code,r["descr"] or ""))
                if r["bom_level"]:
                    db.execute("insert into bom values(?,?,?) on conflict(project,bom,item) do nothing",("原型拆分清单",r["bom_level"],code))
            for r in rows(src,"select * from split"):
                mid=f"SPLIT-{r['id']:04}"
                db.execute("""insert into material(id,name,class,model,maker,supplier,state) values(?,?,?,'','',?,'DRAFT')
                              on conflict(id) do nothing""",
                           (mid,r["material_name"] or "",r["material_class"] or "",r["vendor"] or ""))
                path=js([dict(name=r["sub_part"],qty=1.0)]) if r["sub_part"] else "[]"
                db.execute("""insert into link(item,material,path,quantity,valid_revision) values(?,?,?,1,1)
                              on conflict(item,material,path) do nothing""",(r["item_code"],mid,path))


def app_for(path, ticket=None):
    from report_capacity import ReportCapacity
    from rohs_jobs import QueueBusy
    capacity=ReportCapacity()
    app=Flask(__name__, static_folder="static",static_url_path="/assets")
    if os.environ.get("ENV_TRUST_PROXY") == "1":
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=0)
    erp_auth = os.environ.get("ENV_ERP_V1_AUTH", "session")
    if erp_auth not in ("session", "direct"):
        raise RuntimeError("ENV_ERP_V1_AUTH 配置无效")
    erp_token_file = os.environ.get("ENV_ERP_TOKEN_CONFIG_FILE", "")
    erp_token_config = load_erp_token_config(erp_token_file)
    if erp_token_file and erp_token_config is None:
        app.logger.warning("ERP token configuration unavailable")
    secret_path = Path(os.environ.get("ENV_SECRET_FILE", ROOT / "data" / "session.key")) if postgres(path) else Path(path).with_suffix(".session-key")
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    if not secret_path.exists():
        fd, staging = tempfile.mkstemp(dir=secret_path.parent, prefix=".session-")
        try:
            with os.fdopen(fd, "wb") as key_file:
                key_file.write(secrets.token_bytes(32))
                key_file.flush()
                os.fsync(key_file.fileno())
            try:
                os.link(staging, secret_path)
            except FileExistsError:
                pass
        finally:
            os.unlink(staging)
    app.secret_key = secret_path.read_bytes()
    if len(app.secret_key) != 32:
        raise RuntimeError("工作台会话密钥文件不完整，请从备份恢复或重新生成")
    app.config.update(MAX_CONTENT_LENGTH=36*1024*1024,SESSION_COOKIE_HTTPONLY=True,SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=os.environ.get("ENV_HTTPS") == "1",
                      AUTH_MODE=os.environ.get("ENV_AUTH_MODE", "local"),
                      PERMANENT_SESSION_LIFETIME=timedelta(seconds=LIFETIME_SECONDS),
                      SESSION_REFRESH_EACH_REQUEST=False)
    if app.config["AUTH_MODE"] not in ("local","iam_supplier"):
        raise RuntimeError("ENV_AUTH_MODE 配置无效")
    register_portals(app)
    initialize(path)
    from flow_review import assign_pending_reviewers
    with closing(connect(path)) as db, db:
        db.execute("begin immediate")
        assign_pending_reviewers(db)
    from iam_auth import active_employee, register_iam
    register_iam(app, path)
    from erp_v2_http import register_erp_v2
    v2_file = os.environ.get("ENV_ERP_V2_TOKEN_CONFIG_FILE", erp_token_file)
    register_erp_v2(app, path, erp_token_config if v2_file == erp_token_file else load_erp_token_config(v2_file))
    from communications import register_communications
    register_communications(app, lambda: role_admin())
    from supplier_access import protect, register_supplier_access, record_device, verification_mail_configured
    from supplier_learning import register_learning
    register_supplier_access(app,password_hash,lambda:role_admin(),lambda:authorize_account())
    register_learning(app,lambda: employee())
    register_mcp(app,path)
    from help_center import guide_role, register_help
    register_help(app)
    tickets={ticket:time.monotonic()+180} if ticket else {}

    def authorize_direct_erp(*, legacy):
        actor = "erp-legacy-direct" if legacy else "erp-direct"
        authorization = request.headers.get("Authorization")
        if erp_token_file or app.config["AUTH_MODE"] == "iam_supplier":
            if erp_token_config is None:
                if not legacy:
                    return jsonify(error="ERP 令牌服务尚未启用"),503
                from erp_legacy import wrapper
                return jsonify(wrapper(None,503,"ERP 令牌服务尚未启用")),503
            if authorization is None:
                return reject_authorization("invalid", legacy=legacy)
            status = erp_token_config.authorization_status(authorization)
            if status != "accepted":
                return reject_authorization(status, legacy=legacy)
            actor = TOKEN_ACTOR["name"] if legacy else "erp-token"
        g.user = {"name": actor, "role": "integration", "supplier": ""}

    @app.before_request
    def before():
        start_request()
        refusal = check_entry()
        if refusal is not None:
            return refusal
        if request.blueprint == "erp_v2" or (request.endpoint is None and request.path.startswith("/api/erp/v2/")):
            return  # v2 validates its own service token, independent of browser sessions and v1 mode.
        if request.endpoint in ("legacy_sync", "erp_get_token"):
            if erp_auth != "direct":
                return jsonify(error="ERP 直连接入尚未启用"),404
            if "Origin" in request.headers or "Sec-Fetch-Site" in request.headers:
                return jsonify(error="ERP 接口仅接受服务端调用", request_id=request_id()),403
            if request.endpoint=="erp_get_token":
                return
            return authorize_direct_erp(legacy=True)
        if not request.path.startswith("/api/"):
            return
        if request.path=="/api/auth/options" or request.path.startswith("/api/iam/"):
            return
        erp_direct = erp_auth == "direct" and request.path.startswith("/api/erp/v1/")
        multipart_report=request.mimetype=="multipart/form-data" and upload_route()
        # The company gateway's URL mode carries one original file in the body.
        # Keep this exception confined to the two authenticated staff imports.
        mineral_binary=(request.mimetype=="application/octet-stream" and
                        request.endpoint in ("mineral_suppliers_preview","mineral_resource_upload"))
        if erp_direct:
            if "Origin" in request.headers or "Sec-Fetch-Site" in request.headers:
                return jsonify(error="ERP 接口仅接受服务端调用", request_id=request_id()),403
            if request.endpoint is None:
                return  # Let Flask return the usual 404 or 405.
            if request.endpoint not in ERP_V1_ROUTES:
                return jsonify(error="此接口不在 ERP 直连授权范围", request_id=request_id()),403
            rejection = authorize_direct_erp(legacy=False)
            if rejection is not None:
                return rejection
            g.erp_scope = None
            if request.method == "POST":
                require(request.mimetype == "application/json", "POST 须使用 Content-Type: application/json")
        elif request.method=="POST" and (not (request.is_json or multipart_report or mineral_binary) or request.headers.get("X-Workbench")!="1"):
            return jsonify(error="请求格式或来源无效"),403
        if request.method == "POST" and not (multipart_report or mineral_binary):
            require(isinstance(request.get_json(silent=erp_direct), dict), "请求内容须为对象")
        g.db=connect(path)
        writable = (request.method=="POST" and request.endpoint not in ("download_supplier_directory", "deliver", "delivery_advice", "report_review", "report_review_ai", "engineer_report_advice", "certification_ai_brief", "correction_advice", "msds_review", "preview_supplier_report", "preview_customer_headers", "report_identity", "report_comparison", "automatic_issuer_check", "import_components", "stage_material_pdf", "rd_import",
            "upload_weighing_photo", "report_job", "renew_employee_download", "merge_supplier_page",
            "mineral_product_start", "bulk_preview"))
        if request.endpoint=="certification_batch" and request.view_args.get("mode")=="preview":
            writable=False
        if request.endpoint=="action" and request.view_args.get("action") in ("material_packet","evidence","a17_review"):
            writable=False  # Validate and extract PDFs before acquiring the global write lock.
        if request.endpoint=="leave_suggestion" and multipart_report:
            writable=False  # The receiver validates attachments before taking a write lock.
        g._db_writable=writable
        g.db.execute("begin immediate" if writable else "begin")
        if erp_direct or request.endpoint in ("login","supplier_request_code","supplier_verify_code"):
            return
        refusal=authorize_account()
        if refusal is not None:
            return refusal
        if multipart_report:
            return check_upload()

    def authorize_account():
        user=one(g.db,"""select name,role,supplier from account where name=? and enabled=1 and credential_version=?""",
                 session.get("name"),session.get("credential_version",1))
        if not user:
            if session.get("name"):
                session.clear()
            return jsonify(error="请登录"),401
        if not role_allowed(user["role"]):
            session.clear()
            return jsonify(error="请从对应的登录入口重新登录"),401
        production = app.config["AUTH_MODE"] == "iam_supplier"
        sid = session.get("sid")
        if production or sid:
            now_epoch = int(time.time())
            expiry = session_expiry(g.db, user["name"], sid, now_epoch)
            if expiry is None:
                session.clear()
                return jsonify(error="请登录"),401
            if getattr(g, "_db_writable", False):
                if expiry <= now_epoch + LIFETIME_SECONDS - SLIDE_THRESHOLD_SECONDS:
                    if touch_session(g.db, user["name"], sid, now_epoch):
                        session.modified = True
            elif expiry <= now_epoch + LIFETIME_SECONDS // 2:
                # Active read-only browsing past halfway: refresh session in a brief write transaction.
                g.db.rollback()
                g.db.execute("begin immediate")
                if touch_session(g.db, user["name"], sid, now_epoch):
                    session.modified = True
                g.db.commit()
                g.db.execute("begin")
        if not supplier_access(g.db,user,app.config["AUTH_MODE"]=="iam_supplier"):
            return jsonify(error="请使用有效的厂商代码账号重新登录"),401
        iam_identity=user["name"].startswith("iam:") or user["role"]=="reviewer"
        if app.config["AUTH_MODE"]=="iam_supplier" and iam_identity and session.get("auth_method")!="iam":
            return jsonify(error="公司员工请通过 IAM 登录"),401
        if user["name"].startswith("iam:") and user["role"] in ("reviewer","reader"):
            identity=active_employee(g.db,user["name"],include_legacy=True)
            if not identity:
                session.clear()
                return jsonify(error="当前账号未获员工端授权或已停用，请联系管理员。"),403
            # Covers previous sessions signed by IAM before the employee role migration.
            user.update(role="reviewer",display_name=identity["display_name"])
        if user["role"]=="supplier" and app.config["AUTH_MODE"]=="iam_supplier":
            user["require_rohs10"]=True
            policy=one(g.db,"select changed_at,first_contacts from supplier_password_policy where name=?",user["name"])
            if policy and request.endpoint!="logout":
                if user["name"]!="QA-GPCM-SUPPLIER" and policy["changed_at"]+90*86400<=time.time():
                    session.clear()
                    return jsonify(error="请重新登录并更新已满 90 天的密码。"),401
                if policy["first_contacts"] and request.method=="POST" and request.endpoint not in (
                        "supplier_role_contact","supplier_contact_preference","confirm_contact","supplier_change_password",
                        "supplier_login_devices",) and not (request.endpoint=="action" and
                        request.view_args.get("action") in ("contact","remove_contact")):
                    return jsonify(error="首次使用请先在账户信息保存并确认三组负责人资料。"),403
        if user["role"]=="reviewer" and production:
            user["require_review_token"]=True
            user["require_task_submission"]=True
        g.user=user
        scope = one(g.db,"select prefix from erp_account_scope where name=?",user["name"]) if user["role"]=="integration" else None
        g.erp_scope = scope["prefix"] if scope else None
        if g.erp_scope and request.endpoint is not None:
            if request.endpoint not in ERP_MACHINE_ROUTES or request.endpoint=="action" or (
                    request.endpoint=="erp_control" and not request.path.startswith("/api/erp/v1/")):
                return jsonify(error="此接口不在当前演示对接账号的授权范围"),403
        if production and session.get("auth_method")=="service" and request.endpoint is not None:
            read_access = request.endpoint in READ_MACHINE_ROUTES and request.args.get("export")!="1"
            erp_access = request.endpoint in ERP_MACHINE_ROUTES
            if request.endpoint=="erp_control":
                erp_access=request.path.startswith("/api/erp/v1/")
            elif request.endpoint=="action":
                erp_access=request.view_args.get("action")=="change"
            if not (user["role"]=="reader" and read_access or user["role"]=="integration" and erp_access):
                return jsonify(error="此接口不在当前对接账号的授权范围"),403

        if request.method=="POST" and not capacity.allow(request.endpoint,user):
            return jsonify(error="当前请求较多，请稍后再试。"),429,{"Retry-After":"60"}

    @app.errorhandler(QueueBusy)
    def report_queue_busy(exc):
        return jsonify(error="识别队列繁忙，请稍后重试，仍可对照原件手动填写。"),429,{"Retry-After":"60"}

    @app.after_request
    def finish(response):
        response = format_erp_response(response)
        if hasattr(g,"db"):
            if response.status_code<400:
                g.db.commit()
            else:
                # End rejected business transactions before the independent log write.
                g.db.rollback()
        if request.endpoint=="iam.callback" and response.status_code<400 and session.get("auth_method")=="iam":
            # The IAM module has already verified the code and committed the account.
            # Resolve only that signed-session identity, never callback parameters.
            try:
                with closing(connect(path,timeout=0.15)) as identity_db:
                    g.monitor_user=one(identity_db,"""select name,role,supplier from account
                                      where name=? and enabled=1 and credential_version=?""",
                                       session.get("name"),session.get("credential_version"))
            except Exception:
                pass
        log_tool_call(path,app.logger)
        finish_request(path, response)
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["Referrer-Policy"]="no-referrer"
        response.headers["Cache-Control"]="no-store"
        response.headers["Content-Security-Policy"]="default-src 'self'; connect-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
        return response

    @app.teardown_request
    def cleanup(error):
        if hasattr(g,"db"):
            g.db.close()

    def log_failure(exc, level):
        # Capture only application code locations. Messages, SQL values and request data may be sensitive.
        locations = []
        tb = exc.__traceback__
        while tb is not None:
            code = tb.tb_frame.f_code
            source = Path(code.co_filename)
            if source.parent == ROOT:
                locations.append(f"{source.name}:{tb.tb_lineno} {code.co_name}")
            tb = tb.tb_next
        level("Request failed (%s), request_id=%s, frames=%s",type(exc).__name__,request_id(),
              " > ".join(locations[-6:]) or "external")

    @app.errorhandler(PDFValidationUnavailable)
    def pdf_validation_busy(exc):
        return jsonify(error=str(exc)),503,{"Retry-After":"5"}

    @app.errorhandler(Problem)
    @app.errorhandler(ValueError)
    @app.errorhandler(TypeError)
    @app.errorhandler(KeyError)
    @app.errorhandler(sqlite3.IntegrityError)
    def invalid(exc):
        if isinstance(exc,(KeyError,TypeError)) or isinstance(exc,ValueError) and not isinstance(exc,Problem):
            log_failure(exc,app.logger.warning)
        msg=str(exc) if isinstance(exc,Problem) else "字段格式、主数据引用或唯一性校验失败"
        if request.mimetype=="multipart/form-data" and request.endpoint in ("stage_material_pdf","preview_supplier_report"):
            return jsonify(error=msg,request_id=request_id()),400
        return jsonify(error=msg),400

    @app.errorhandler(Exception)
    def unexpected(exc):
        if isinstance(exc, HTTPException):
            if matches_path(request.path, LEGACY + VERSIONED):
                response = exc.get_response()
                response.set_data(app.json.dumps({"error": HTTP_MESSAGES.get(exc.code, "接口请求未能完成"),
                                                  "request_id": request_id()}))
                response.mimetype = "application/json"
                return response
            if request.path.startswith("/api/"):
                return jsonify(error="接口请求未能完成",request_id=request_id()),exc.code
            return exc
        log_failure(exc,app.logger.error)
        return jsonify(error="服务暂时无法处理请求，请联系管理员",request_id=request_id()),500

    if postgres(path):
        import psycopg
        app.register_error_handler(psycopg.IntegrityError, invalid)

    @app.get("/health")
    def health():
        with closing(connect(path)) as database:
            database.execute("select 1")
        return jsonify(status="ok")

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/favicon.ico")
    def favicon():
        return app.send_static_file("favicon.ico")

    @app.get("/api/auth/options")
    def auth_options():
        from iam_auth import get_iam_options
        mode=portal_mode()
        options=get_iam_options() if mode!="supplier" else {}
        return jsonify(mode=app.config["AUTH_MODE"],iam_configured=bool(options.get("configured")),
                       supplier_verification_mail_configured=mode!="employee" and verification_mail_configured(),
                       iam_login_url="/api/iam/login" if mode!="supplier" else "",iam_message=options.get("message",""),
                       **({"portal_mode":mode} if mode else {}))

    @app.get("/api/monitoring")
    def monitoring_log():
        if (g.user["role"] not in ("reviewer","reader") or
                app.config["AUTH_MODE"]=="iam_supplier" and session.get("auth_method")!="iam"):
            return jsonify(error="仅公司员工可以查看监控日志"),403
        return jsonify(read_monitoring(g.db,request.args))

    @app.get("/api/monitoring/ai-usage")
    def model_usage():
        if not employee():
            return jsonify(error="仅公司员工可以查看模型用量"),403
        if request.args.get("view")=="report-coverage":
            from monitoring import report_reading_coverage
            return jsonify(report_reading_coverage(g.db))
        from ai_usage import usage_dashboard
        return jsonify(usage_dashboard(g.db,request.args.get("period","24h"),request.args.get("before"),
                                       request.args.get("page"),request.args.get("through")))

    @app.post("/api/login")
    def login():
        d=request.get_json()
        if portal_mode()=="employee" and d.get("entry")=="supplier":
            return jsonify(error="请从供应商入口登录"),403
        if "ticket" in d:
            if portal_mode()=="supplier":
                return jsonify(error="此入口仅允许供应商登录"),403
            require(app.config["AUTH_MODE"]=="local","公司员工请通过 IAM 登录")
            exp=tickets.pop(d["ticket"],0)
            require(exp>time.monotonic() and request.remote_addr in ("127.0.0.1","::1"),"本机登录链接已失效")
            name="本机试用"
            row=one(g.db,"select credential_version,role from account where name=? and enabled=1",name)
            require(row and role_allowed(row["role"]),"本机试用账号不可用")
        else:
            name, password = d.get("name",""), d.get("password","")
            require(isinstance(name,str) and "\x00" not in name and isinstance(password,str) and 0<len(name)<=200,
                    "登录信息格式无效")
            from supplier_access import normalize_supplier_name
            name = normalize_supplier_name(g.db, name)
            require(0<len(name)<=200,"登录信息格式无效")
            peer = request.remote_addr or "unknown"
            now = int(time.time())
            g.db.execute("delete from login_attempt where at_epoch<=?",(now-60,))
            attempts = one(g.db,"select count(*) as n from login_attempt where peer=?",peer)["n"]
            if attempts>=12:
                return jsonify(error="当前网络一分钟内已尝试 12 次，请等待一分钟后再登录，或使用忘记密码。"),429
            attempt=secrets.token_hex(16)
            owner=protect("account:"+name)
            g.db.execute("delete from supplier_password_attempt where at_epoch<=?",(now-900,))
            count=one(g.db,"select count(*) as n from supplier_password_attempt where owner=?",owner)["n"]
            if count>=5:
                return jsonify(error="该账号 15 分钟内已连续尝试 5 次。请稍后再登录，或使用忘记密码重置。"),429
            g.db.execute("insert into supplier_password_attempt(token,owner,at_epoch) values(?,?,?)",(attempt,owner,now))
            failure_tip=f"账号或密码错误。15 分钟内还可尝试 {4-count} 次，累计 5 次后暂时限制登录。"
            row=one(g.db,"select * from account where name=?",name)
            g.db.execute("insert into login_attempt(token,peer,at_epoch) values(?,?,?)",(attempt,peer,now))
            # Reserve the attempt across workers; release the writer lock while hashing.
            g.db.commit()
            if not 0<len(password)<=1024:
                return jsonify(error=failure_tip),401
            digest=hashlib.pbkdf2_hmac("sha256",password.encode(),bytes(row["salt"]) if row else bytes(16),310000)
            if not row or not hmac.compare_digest(bytes(row["digest"]),digest) or not row["enabled"] or not role_allowed(row["role"]):
                return jsonify(error=failure_tip),401
            if app.config["AUTH_MODE"]=="iam_supplier":
                supplier_entry=row["role"]=="supplier" and row["name"]==row["supplier"]
                service_entry=row["role"] in ("reader","integration") and d.get("entry")!="supplier"
                if name.startswith("iam:") or not (supplier_entry or service_entry):
                    return jsonify(error=failure_tip),401
            # As for login itself, do the expensive rotation hash outside the
            # writer lock. Both account version and expiry are rechecked below.
            rotation=None
            if row["role"]=="supplier" and name!="QA-GPCM-SUPPLIER" and d.get("new_password"):
                allowed_supplier=supplier_access(g.db,row,app.config["AUTH_MODE"]=="iam_supplier")
                policy=one(g.db,"select changed_at from supplier_password_policy where name=?",name) if allowed_supplier else None
                g.db.rollback()
                if policy and policy["changed_at"]+90*86400<=now:
                    try:
                        require(d["new_password"]!=password,"新密码须与当前密码不同")
                        rotation=password_hash(d["new_password"])
                    except Problem:
                        g.db.execute("begin immediate")
                        g.db.execute("delete from login_attempt where token=?",(attempt,))
                        g.db.execute("delete from supplier_password_attempt where owner=?",(owner,))
                        g.db.commit()
                        raise
            g.db.execute("begin immediate")
            current=one(g.db,"select credential_version from account where name=? and enabled=1",name)
            if not current or current["credential_version"]!=row["credential_version"]:
                return jsonify(error="账号状态已更新，请重新登录"),401
            if not supplier_access(g.db,row,app.config["AUTH_MODE"]=="iam_supplier"):
                return jsonify(error=failure_tip),401
            if row["role"]=="supplier":
                from supplier_access import updated_supplier_password
                policy=one(g.db,"select changed_at from supplier_password_policy where name=?",name)
                if not policy:
                    updated_supplier_password(g.db,name)
                elif name!="QA-GPCM-SUPPLIER" and policy["changed_at"]+90*86400<=now:
                    # The current password was verified above. Clear this successful attempt even when prompting for rotation.
                    g.db.execute("delete from login_attempt where token=?",(attempt,))
                    g.db.execute("delete from supplier_password_attempt where owner=?",(protect("account:"+name),))
                    if rotation is None:
                        g.db.commit()
                        return jsonify(error="密码已满 90 天，请设置新密码后继续。"),428
                    salt,digest=rotation
                    g.db.execute("update account set salt=?,digest=?,credential_version=credential_version+1 where name=?",(salt,digest,name))
                    updated_supplier_password(g.db,name)
                    g.db.execute("delete from auth_session where name=?",(name,))
                    row["credential_version"]+=1
                    audit(g.db,name,"供应商到期修改密码",{"supplier":name})
            g.db.execute("delete from login_attempt where token=?",(attempt,))
            g.db.execute("delete from supplier_password_attempt where owner=?",(owner,))
        token = new_session(g.db, name, session.get("sid"))
        session.clear()
        session["name"]=name
        session["credential_version"]=row["credential_version"]
        session["sid"]=token
        if row.get("role") in ("supplier","supplier_portal"):
            session["auth_method"]="supplier"
            record_device(g.db,name)
        elif row.get("role") in ("reader","integration"):
            session["auth_method"]="service"
        else:
            session["auth_method"]="local"
        session.permanent=True
        logged_in=one(g.db,"select name,role,supplier from account where name=?",name)
        if logged_in:
            g.monitor_user=logged_in
        return jsonify(ok=True)

    @app.post("/api/logout")
    def logout():
        revoke_session(g.db,session.get("sid"))
        session.clear()
        return jsonify(ok=True)

    @app.post("/api/supplier/context")
    def supplier_context():
        return jsonify(error="厂商代码账号已绑定供应商"),403

    @app.get("/api/catalog/<kind>")
    def read_catalog(kind):
        if not employee() or g.erp_scope:
            return jsonify(error="仅员工可查看 ERP 目录"),403
        if kind in ("item-clues","item-clues.xlsx"):
            from item_clues import item_clues, reference_sheet
            if kind=="item-clues":
                return jsonify(item_clues(g.db,request.args))
            return send_file(io.BytesIO(reference_sheet(g.db,request.args)),as_attachment=True,
                             download_name="BOM-待核对.xlsx")
        if kind=="active-supplier-codes" and g.user["role"]=="reviewer":
            from erp_catalog import active_supplier_codes
            return jsonify(active_supplier_codes(g.db,request.args))
        if any(k in request.args for k in ("activity","login","login_from","login_to")) and g.user["role"]!="reviewer":
            return jsonify(error="需要供应商账号管理权限"),403
        from erp_catalog import page
        return jsonify(page(g.db,kind,request.args,manage=g.user["role"]=="reviewer"))

    @app.post("/api/catalog/supplier-names")
    def lookup_supplier_names():
        if not employee() or g.erp_scope:
            return jsonify(error="仅员工可查询供应商名称"),403
        data=request.get_json()
        require(isinstance(data,dict) and set(data)=={"codes"},"请提供厂商代码列表")
        from erp_catalog import supplier_names
        return jsonify(names=supplier_names(g.db,data["codes"]))

    @app.get("/api/admin/supplier-activity")
    def supplier_activity_detail():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="需要供应商账号管理权限"),403
        from supplier_activity import detail
        result=detail(g.db,string(request.args,"supplier"))
        return jsonify(result) if result else (jsonify(error="未找到该供应商"),404)

    def delivery_notices(db):
        from notification_worker import notice_owners
        notices=rows(db,"""select n.*,d.attempts,d.retry_at,d.sent_at,d.last_error from notice n
                           left join notice_delivery d on d.notice_id=n.id order by n.id desc limit 200""")
        notice_owners(db,notices)
        return notices

    @app.get("/api/admin/notice-deliveries")
    def read_notice_deliveries():
        if not role_admin() or g.erp_scope:
            return jsonify(error="仅管理员可查看通知投递记录"),403
        return jsonify(notices=delivery_notices(g.db))

    @app.get("/api/staff/tasks")
    def staff_task_page():
        if not employee() or g.erp_scope or g.user["supplier"]:
            return jsonify(error="仅员工可查询物料认证任务"),403
        from staff_tasks import page
        return jsonify(page(g.db,g.user,request.args))

    @app.get("/api/overview")
    def overview():
        if g.erp_scope or app.config["AUTH_MODE"]=="iam_supplier" and session.get("auth_method")=="service":
            return jsonify(user=g.user,today=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat())
        db=g.db
        scoped=g.user["role"]=="supplier"
        # IAM browser requests default to the paged catalog even without a query string.
        slim=employee() and (app.config["AUTH_MODE"]=="iam_supplier" or request.args.get("slim")=="1")
        suffix=" where supplier=?" if scoped else ""
        args=[g.user["supplier"]] if scoped else []
        task_paging=None
        # Old clients and small accounts can continue using the original task list.
        # At scale the employee UI fetches certifications only when a page is requested.
        if slim and not scoped and not g.user["supplier"] and one(db,
                "select 1 as present from task where kind<>'环保调查' limit 1 offset 299"):
            import staff_tasks, flow_review
            tasks,task_paging=staff_tasks.overview(db,g.user)
            surveys_only=rows(db,portal.task_query(False)+" where t.kind='环保调查' order by t.id desc")
            for entry in surveys_only:
                entry["submitted_at_local"]=portal.local_minute(entry.get("submitted_at"))
            flow_review.fill_reviewers(db,surveys_only)
            tasks.extend(surveys_only)
        else:
            tasks=portal.task_list(db,g.user["supplier"] if scoped else None)
        if scoped:
            from history import draft_deletion_options
            material=rows(db,"select * from material where state<>'DELETED' and supplier=? order by id",*args)
            deletion=draft_deletion_options(db,material)
        elif employee():
            material=rows(db,"""select m.*,s.name as supplier_name from material m
                            left join supplier_master s on s.code=m.supplier
                            where m.state<>'DELETED' order by m.id""")
        else:
            material=rows(db,"select * from material where state<>'DELETED' order by id")
        from reports import add_library_status
        add_library_status(db, material)
        portal.material_flow_context(db,material,g.user["supplier"] if scoped else None)
        if employee() and not scoped:
            from review_insights import annotate_approvals
            annotate_approvals(db,tasks,material)
        surveys=rows(db,"""select s.material,s.name from survey s join material m on m.id=s.material and m.revision=s.revision"""+
                        (" where m.supplier=?" if scoped else ""),*args)
        flags={}
        for r in surveys:
            flags.setdefault(r["material"],[]).append(r["name"])
        for r in material:
            r["surveys"]=flags.get(r["id"],[])
            if scoped:
                option=deletion.get(r["id"])
                r["can_delete"]=bool(option and not option[0])
                if option and option[0]:
                    r["delete_block_reason"]=option[0]
        from substances import list_chemicals
        chemicals=list_chemicals(db, "", limit=100)
        help_enabled=guide_role(app,g.user) is not None
        help_scope=None
        if help_enabled and session.get("sid"):
            message=js(["help-history-v1",g.user["name"],session["sid"]])
            help_scope=hmac.new(app.secret_key,message.encode(),hashlib.sha256).hexdigest()
        from communications import company_directory, contacts_with_preferences
        contact_scope=g.user["supplier"] if scoped else None
        out=dict(user={**g.user,"mcp_platform":iam_employee(g.user),"help_enabled":help_enabled,
                       "can_manage_accounts":role_admin(),
                       "help_history_scope":help_scope},
             tasks=tasks,materials=material,contacts=[] if slim else contacts_with_preferences(db,contact_scope),
             surveys=[r["name"] for r in rows(db,"select name from survey_type order by name")],
             suppliers=[] if slim else rows(db,"select * from supplier_master" + (" where code=?" if scoped else ""),*args),
             chemicals=chemicals,can_add_chemical=employee(),today=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
             announcements=portal.active_announcements(db, supplier_account=g.user["name"] if scoped else None))
        if task_paging is not None:
            out["task_paging"]=task_paging
        if scoped or employee():
            directory=company_directory(db)
            out["company_contacts"]=directory
            out["company_contact"]={key:directory[0][key] for key in ("name","email","phone")} if directory else None
            out["role_contacts"]=[] if slim else contacts_with_preferences(db,contact_scope,role_contacts=True)
        if scoped:
            out["contact_confirmation"]=portal.contact_confirmation(db,g.user["supplier"],account_name=g.user["name"])
            out["mineral_pending_count"]=pending_mineral_count(db,g.user["supplier"])
        if not scoped:
            from customer_templates import published_templates
            if employee():
                out["mineral_review_count"]=one(db,"""select count(*) n from mineral_task
                    where state='SUBMITTED' or dispute_state='PENDING'""")["n"]
                from mes_pcn_sync import pending_environmental
                out["mes_pending_environmental"]=pending_environmental(db)
            if slim:
                from erp_catalog import catalog_availability
                out["catalog_available"]=catalog_availability(db)
            out.update(items=[] if slim else rows(db,"select * from item"),boms=[] if slim else rows(db,"select distinct project,bom from bom"),
                relations=[] if slim else rows(db,"select * from relation"),events=[] if slim else recent_events(db),
                order_events=recent_events(db,("order",)),change_events=recent_events(db,("change","revision")),
                rules=rows(db,"select customer,version,anchor,active,rules from standard order by active desc,customer,version"),sla=rows(db,"select * from sla"),
                templates=published_templates(db),
                notices=[] if slim or not role_admin() else delivery_notices(db),
                audits=rows(db,"select id,created,actor,action from audit order by id desc limit 80"),
                assessments=rows(db,"select id,item,customer,created,verdict from assessment order by id desc limit 200"))
        if scoped or slim:
            # Keep the complete overview while avoiding repeated key sorting
            # and six-byte ASCII escapes for each Chinese character in large lists.
            body=app.json.dumps(out,ensure_ascii=False,sort_keys=False,separators=(",",":"))
            return app.response_class(body+"\n",mimetype=app.json.mimetype)
        return jsonify(out)

    def report_sample_proof(source_sha, sample):
        message=js(["report-sample-v1",g.user["name"],g.user["supplier"],source_sha,sample])
        return hmac.new(app.secret_key,message.encode(),hashlib.sha256).hexdigest()

    def verified_report_sample(source_sha, sample, proof):
        return (isinstance(proof,str) and proof.isascii() and len(proof)==64 and
                hmac.compare_digest(proof,report_sample_proof(source_sha,sample)))

    @app.post("/api/action/<action>")
    def action(action):
        if action in {"sla","survey_type","freeze","exception","remind","template"} and employee() and not role_admin():
            return jsonify(error="仅管理员可维护系统设置"),403
        data=upload_payload()
        original=None
        if action=="template" and ("preset" in data or "blank_original" in data or app.config["AUTH_MODE"]=="iam_supplier"):
            if not employee() or g.user["role"]!="reviewer":
                return jsonify(error="需要模板维护权限"),403
            from customer_templates import check_trial
            if "blank_original" in data:
                from template_original import checked_original
                g.db.commit()
                original=checked_original(data.pop("blank_original"),string(data,"customer"))
                g.db.execute("begin immediate")
                if authorize_account() is not None or not role_admin():
                    return jsonify(error="系统设置权限已变化，请重新登录"),403
                data["blank_original_sha"]=original[1]
            check_trial(g.db,g.user["name"],data)
        if action=="chemical":
            if not employee():
                return jsonify(error="仅公司员工可以新增 CAS 条目"),403
            from substances import add_chemical
            result = add_chemical(g.db,data,g.user["name"])
            return jsonify(result), 409 if "error" in result else 200
        if app.config["AUTH_MODE"]=="iam_supplier":
            if action in ERP_ACTIONS and g.user["role"]!="integration":
                return jsonify(error="此业务由 ERP 接口推送，请使用对应的内部办理入口"),403
            if action in ("receive","batch_receive") and g.user["role"]!="supplier":
                return jsonify(error="请由供应商确认收到需求"),403
        if action=="survey_reply":
            return jsonify(portal.reply(g.db,data,g.user))
        if action=="task_submit":
            return jsonify(portal.submit_certification(g.db,data,g.user))
        if action=="task_edit":
            return jsonify(portal.edit_certification(g.db,data,g.user))
        if action=="task_material_weights":
            return jsonify(portal.save_task_weights(g.db,data,g.user))
        if action=="task_material_detach":
            return jsonify(portal.detach_task_material(g.db,data,g.user))
        preextracted_samples = None
        validated_pdfs = None
        evidence_page_counts = None
        if action in ("material_packet", "evidence", "a17_review") and not getattr(g, "_db_writable", False):
            if action in ("material_packet", "evidence"):
                from files import stored_file_bytes
                from reports import validate_pdf
                from supplier_draft import decode_pdf, extract_draft
                preextracted_samples = {}
                validated_pdfs = set()
                if action == "evidence":
                    if isinstance(data, dict) and isinstance(data.get("data"), str):
                        try:
                            raw = decode_pdf(data["data"])
                        except Exception:
                            raw = None
                        if raw is not None:
                            digest = hashlib.sha256(raw).hexdigest()
                            if validate_pdf(raw):
                                validated_pdfs.add(digest)
                                if data.get("kind") == "TEST":
                                    preextracted_samples[digest] = extract_draft(raw, "TEST")["samples"]
                else:
                    if isinstance(data, dict):
                        staged_files = {}
                        if data.get("material"):
                            try:
                                from packet import load_draft_form
                                mat = get_material(g.db, string(data, "material"), g.user, draft=True)
                                staged_files = (load_draft_form(g.db, mat) or {}).get("_files", {})
                            except Exception:
                                staged_files = {}
                        for upload in (data.get("draft_uploads") or []):
                            if isinstance(upload, dict) and isinstance(upload.get("data"), str):
                                try:
                                    raw = decode_pdf(upload["data"])
                                except Exception:
                                    raw = None
                                if raw is not None and validate_pdf(raw):
                                    validated_pdfs.add(hashlib.sha256(raw).hexdigest())
                        for rep in (data.get("reports") or []):
                            if not isinstance(rep, dict):
                                continue
                            raw = None
                            digest = None
                            try:
                                if "staged_pdf" in rep:
                                    from material_intake import staged_pdf
                                    f = staged_pdf(g.db, g.user["name"], rep["staged_pdf"])
                                    digest = f["sha"]
                                    raw = stored_file_bytes(g.db, digest)
                                elif "draft_source_sha" in rep:
                                    f = staged_files.get(rep.get("kind"))
                                    if f and f.get("sha") == rep["draft_source_sha"]:
                                        digest = f["sha"]
                                        raw = stored_file_bytes(g.db, digest)
                                elif isinstance(rep.get("data"), str):
                                    raw = decode_pdf(rep["data"])
                                    digest = hashlib.sha256(raw).hexdigest()
                                    if validate_pdf(raw):
                                        validated_pdfs.add(digest)
                            except PDFValidationUnavailable:
                                raise
                            except Exception:
                                raw = None
                            if raw is not None and digest and rep.get("kind") == "TEST" and digest not in preextracted_samples:
                                preextracted_samples[digest] = extract_draft(raw, "TEST")["samples"]
            elif action == "a17_review" and isinstance(data, dict) and data.get("material"):
                try:
                    from core import latest
                    from reports import document_page_count
                    mat = get_material(g.db, string(data, "material"), g.user)
                    evidence_page_counts = {}
                    for rep in latest(g.db, mat["id"], mat["revision"]).values():
                        if rep.get("sha"):
                            evidence_page_counts[rep["id"]] = document_page_count(evidence_bytes(g.db, rep["id"]))
                except PDFValidationUnavailable:
                    raise
                except Exception:
                    evidence_page_counts = None
            g.db.rollback()
            g._db_writable = True
            g.db.execute("begin immediate")
            refusal = authorize_account()
            if refusal is not None:
                return refusal
        user={**g.user,"verify_report_sample":verified_report_sample} if action in ("material_packet","evidence") else dict(g.user)
        if preextracted_samples is not None:
            user["_preextracted_samples"] = preextracted_samples
        if validated_pdfs is not None:
            user["_validated_pdfs"] = validated_pdfs
        if evidence_page_counts is not None:
            user["_evidence_page_counts"] = evidence_page_counts
        if action=="material_packet":
            from supplier_interpretation import verify
            user["verify_supplier_reading"]=lambda reading:verify(reading,app.secret_key)
        if action == "material_packet":
            from packet import save_packet
            return jsonify(save_packet(g.db, data, user))
        if action=="close":
            task=one(g.db,"select kind,state from task where id=?",int(data["task"]))
            require(not task or task["kind"]!="环保调查","请从环保调查审核入口办理")
            if app.config["AUTH_MODE"]=="iam_supplier":
                require(task and task["state"]=="REVIEW","请等待供应商提交认证审核")
        result=apply(g.db,action,data,user)
        if original is not None:
            g.db.execute("""insert into customer_template_original(customer,version,filename,sha,content)
                values(?,?,?,?,?)""",(string(data,"customer"),string(data,"version"),*original))
        if action=="receive":
            portal.record_activity(g.db,result,"确认收到需求",g.user)
        elif action=="batch_receive" and result.get("task_ids"):
            portal.record_activities(g.db,result["task_ids"],"确认收到需求",g.user)
        return jsonify(result)

    def employee():
        return (g.user["role"] in ("reader","reviewer") and
                (app.config["AUTH_MODE"]=="local" or session.get("auth_method")=="iam"))

    def business_reviewer():
        return employee() and g.user["role"]=="reviewer" and not g.user["supplier"]

    def role_admin():
        if not business_reviewer():
            return False
        if not g.user["name"].startswith("iam:"):
            return app.config["AUTH_MODE"]=="local"
        return portal.employee_administrator(g.db,g.user["name"])

    from mail_ledger import register as register_mail_ledger
    register_mail_ledger(app,role_admin)
    from operations import register as register_operations
    register_operations(app,employee,role_admin)
    from employee_downloads import file_set, register as register_employee_downloads
    register_employee_downloads(app,employee)
    from item_export_jobs import register as register_item_exports
    register_item_exports(app,employee)
    from weighing_photo import register as register_weighing_photo
    register_weighing_photo(app,employee)
    from supplier_issuer import register as register_supplier_issuer
    register_supplier_issuer(app)
    from iam_directory import register_iam_directory
    register_iam_directory(app,role_admin)
    from supplier_suggestions import register_suggestions
    register_suggestions(app,business_reviewer,authorize_account)
    from rd_config import register_rd_config
    register_rd_config(app,business_reviewer,authorize_account)
    from erp_pending_review import register_pending_review
    register_pending_review(app, employee)
    from erp_manual_batch import register as register_manual_batch
    register_manual_batch(app, employee)
    from bulk_jobs import register as register_bulk
    register_bulk(app, path, business_reviewer, role_admin)
    from erp_readiness import register as register_readiness
    register_readiness(app, employee)

    from pcn import register_pcn
    from customer_templates import register_templates
    from audit_register import register_audits
    register_pcn(app,employee,path)
    register_templates(app,employee)
    register_audits(app,employee)
    from mineral_survey import pending_mineral_count, register_minerals
    register_minerals(app,employee,authorize_account)
    import legacy_reports
    legacy_reports.register(app)

    def review_record(data):
        if data.get("material"):
            record=get_material(g.db,string(data,"material"),g.user)
            require(type(data.get("revision")) is int and data["revision"]==record["revision"],
                    "材料版本已经变化，请刷新")
            return record
        require(type(data.get("task_id")) is int and 0<data["task_id"]<2**63,"流程编号无效")
        record=portal.task_for(g.db,data["task_id"],g.user)
        require(record,"流程不存在或无权限")
        return record

    @app.post("/api/reviews/archive")
    def review_archive():
        from flow_review_archive import history
        require(business_reviewer(),"仅内部审核员可查看审核归档")
        data=request.get_json()
        return jsonify(history(g.db,review_record(data),g.user,archive_id=data.get("archive_id")))

    @app.post("/api/reviews/start")
    def start_flow_review():
        import flow_review
        data=request.get_json()
        return jsonify(flow_review.start_review(g.db,review_record(data),data,g.user))

    @app.post("/api/reviews/withdraw")
    def withdraw_flow():
        import flow_review
        data=request.get_json()
        return jsonify(flow_review.withdraw(g.db,review_record(data),data,g.user))

    @app.post("/api/reviews/correction-advice")
    def correction_advice():
        import flow_review
        from ai_review import AIUnavailable, correction_advice as suggest
        from monitoring import capture_ai_calls
        require(employee() and g.user["role"]=="reviewer","仅员工审核员可复核整改")
        case=flow_review.case_info(g.db,review_record(request.get_json()))
        require(case and case["correction_note"],"尚无重提后的整改对照")
        g.db.commit()
        try:
            with capture_ai_calls(path):
                return jsonify(suggest(case))
        except AIUnavailable as exc:
            return jsonify(error=str(exc)+"，可继续逐项核对差异"),503

    @app.post("/api/templates/preview-headers")
    def preview_customer_headers():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅公司模板维护人员可读取客户样表"),403
        from template_preview import preview
        g.db.commit()
        return jsonify(preview(upload_payload()))

    from material_policy import register_rohs
    register_rohs(app,employee)
    from material_intake import register_intake
    register_intake(app,employee,authorize_account)

    @app.post("/api/chemical-labels")
    def update_chemical_labels():
        if not employee():
            return jsonify(error="仅公司员工可维护物质名称"),403
        from substances import label_chemical
        return jsonify(label_chemical(g.db,request.get_json(),g.user["name"]))

    @app.get("/api/admin/workspace")
    def read_admin():
        if not employee():
            return jsonify(error="仅公司员工可查看管理工作台"),403
        section=request.args.get("section")
        result=portal.workspace(g.db,g.user["role"]=="reviewer",role_admin(),section,
                                paged=request.args.get("paged")=="1")
        if section=="home" and not g.user.get("supplier"):
            from datetime import datetime as check_clock
            from operations_check import current, BEIJING
            result["inspection"]=current(check_clock.now(BEIJING),brief=True)
        return jsonify(result)

    @app.get("/api/admin/supplier-gaps")
    def supplier_master_gaps():
        if not employee() or g.erp_scope or g.user["role"]!="reviewer":
            return jsonify(error="需要供应商账号管理权限"),403
        from erp_catalog import missing_supplier_masters
        return jsonify(missing_supplier_masters(g.db,request.args.get("q","")))

    @app.get("/api/admin/supplier-onboarding")
    def supplier_onboarding():
        if not employee() or g.erp_scope or g.user["role"]!="reviewer":
            return jsonify(error="需要供应商账号管理权限"),403
        from supplier_onboarding import directory
        response=jsonify(directory(g.db,request.args))
        response.headers["Cache-Control"]="private, no-store"
        return response

    @app.post("/api/admin/suppliers.xlsx")
    def download_supplier_directory():
        if not employee() or g.erp_scope or g.user["role"]!="reviewer":
            return jsonify(error="需要供应商账号管理权限"),403
        from supplier_export import export_supplier_directory
        return export_supplier_directory(g.db,request.get_json())

    @app.post("/api/admin/<operation>")
    def update_admin(operation):
        if not business_reviewer():
            return jsonify(error="需要内部审核权限"),403
        if operation not in {"manual_issue","survey","survey_review","task_return","chemical_import"} and not role_admin():
            return jsonify(error="仅管理员可维护系统设置、公告和账号"),403
        from chemical_upload import chemical_import_data
        data=chemical_import_data(request) if operation=="chemical_import" else upload_payload()
        if operation=="mail-check":
            from notification_worker import configured_sender
            import smtplib
            try:
                sender=configured_sender(os.environ)
                if sender is None:
                    return jsonify(error="尚未配置邮件通道，请提供 SMTP 主机、端口、加密方式和发件账号。"),503
                g.db.commit()
                sender.check()
            except (ValueError,OSError,smtplib.SMTPException) as exc:
                return jsonify(error="邮件连接、加密或认证自检失败（"+type(exc).__name__+"）"),503
            return jsonify(ok=True)
        if operation=="chemical_import":
            from substances import import_chemicals
            return jsonify(import_chemicals(g.db,data,g.user["name"]))
        if operation=="supplier_account" and app.config["AUTH_MODE"]=="iam_supplier":
            require(not data.get("password"),"请发送密码设置链接，由供应商自行设置密码")
        return jsonify(portal.admin_action(g.db,operation,data,g.user,password_hash,role_admin(),portal.iam_admins()))

    @app.post("/api/supplier/contact-confirmation")
    def confirm_contact():
        return jsonify(portal.confirm_contact(g.db,g.user,request.remote_addr or ""))

    @app.post("/api/supplier/role-contact")
    def supplier_role_contact():
        if g.user["role"]!="supplier":
            return jsonify(error="仅供应商可维护本厂负责人"),403
        from communications import save_supplier_contact
        return jsonify(save_supplier_contact(g.db,request.get_json(),g.user))

    @app.get("/api/tasks/certification-reviews")
    def pending_certification_reviews():
        if not employee():
            return jsonify(error="仅员工可查看物料认证分析"),403
        from certification_review import pending_summaries
        return jsonify(reviews=pending_summaries(g.db,request.args.get("ids")))

    @app.get("/api/tasks/<int:task_id>/certification-review")
    def certification_review_detail(task_id):
        if not employee():
            return jsonify(error="仅员工可查看物料认证分析"),403
        task=portal.task_for(g.db,task_id,g.user)
        if not task:
            return jsonify(error="任务不存在"),404
        from certification_review import review_data
        return jsonify(review_data(g.db,task)[2])

    def task_for_activity(task_id, action):
        # Employee views and previously recorded supplier visits are read-only.
        # A first visit must recheck account and task ownership after upgrading.
        if g.user["role"]!="supplier" and not employee():
            return None,(jsonify(error="仅公司员工和任务所属供应商可"+action),403)
        if not 0 < task_id < 2**63:
            return None,(jsonify(error="任务不存在"),404)
        first = g.user["role"]=="supplier" and one(g.db, """select 1 as present from task t
                 where t.id=? and t.supplier=? and t.account_hold=0 and not exists
                 (select 1 from task_activity a where a.task_id=t.id and a.action=?)""",
                 task_id,g.user["supplier"],action)
        if first:
            supplier = g.user["supplier"]
            g.db.rollback()
            g._db_writable = True
            g.db.execute("begin immediate")
            refusal = authorize_account()
            if refusal is not None:
                return None,refusal
            if g.user["role"]!="supplier" or g.user["supplier"]!=supplier:
                return None,(jsonify(error="账号权限已变化，请重新登录"),403)
        task=portal.task_for(g.db,task_id,g.user)
        if not task:
            return None,(jsonify(error="任务不存在"),404)
        if first:
            portal.record_activity(g.db,task,action,g.user)
            g.db.commit()
            g._db_writable = False
            g.db.execute("begin")
        return task,None

    @app.get("/api/tasks/<int:task_id>")
    def view_task(task_id):
        task,refusal=task_for_activity(task_id,"查看需求")
        if refusal is not None:
            return refusal
        return jsonify(portal.task_detail(g.db,task,g.user))

    @app.route("/api/tasks/<int:task_id>/material-checks",methods=["GET","POST"])
    def task_material_checks(task_id):
        if not employee():
            return jsonify(error="仅员工可核对认证判据"),403
        task=portal.task_for(g.db,task_id,g.user)
        if not task:
            return jsonify(error="任务不存在"),404
        customer=request.args.get("customer") or "公司"
        if request.method=="POST":
            if g.user["role"]!="reviewer":
                return jsonify(error="仅审核员可登记材料结论"),403
            return jsonify(portal.save_material_decision(g.db,task,customer,g.user,request.get_json()))
        checks=portal.task_material_checks(g.db,task,customer)
        if checks.get("employee_decision"):
            from iam_auth import attach_actor_names
            attach_actor_names(g.db,[checks["employee_decision"]])
        return jsonify(checks)

    @app.post("/api/reviews/ai-brief")
    def certification_ai_brief():
        if not employee():
            return jsonify(error="仅公司员工可查看物料认证分析"),403
        from certification_brief import get_brief
        from certification_review import review_data
        data=request.get_json()
        ident=data.get("task")
        require(type(ident) is int and 0<ident<2**63,"流程编号无效")
        task=portal.task_for(g.db,ident,g.user)
        if not task:
            return jsonify(error="任务不存在"),404
        require(task["kind"]!="环保调查","请选择物料认证流程")
        if task["state"]!="REVIEW":
            return jsonify(error="流程当前不在待审核状态，请刷新待办列表"),409
        _,_,review=review_data(g.db,task)
        if review["decision_token"]!=data.get("basis"):
            return jsonify(error="审核资料已更新，请刷新流程"),409
        return jsonify(get_brief(g.db,path,review))

    @app.post("/api/tasks/<int:task_id>/report-advice")
    def engineer_report_advice(task_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅公司审核员可请求审核提示"),403
        from ai_review import AIUnavailable
        from engineer_report import model_review_guide
        from monitoring import capture_ai_calls
        data=request.get_json()
        task=portal.task_for(g.db,task_id,g.user)
        require(task and task["state"]=="REVIEW","请选择待审核的认证流程")
        checks=portal.task_material_checks(g.db,task,data.get("customer") or COMPANY)
        card=next((card for card in checks["materials"] if card["material"]==data.get("material")),None)
        require(card and card["basis"]==data.get("basis"),"报告依据已变化，请重新打开审核")
        report=next((r for r in card.get("engineer_reports",[]) if r["id"]==data.get("evidence")),None)
        require(report,"本轮没有这份报告的审核依据")
        g.db.commit()
        try:
            with capture_ai_calls(path):
                return jsonify(capacity.advice(g.user["name"],card["basis"],report,model_review_guide))
        except AIUnavailable:
            return jsonify(error="模型暂时不可用，可继续按页面的报告差异和原件依据审核"),503

    @app.get("/api/tasks/<int:task_id>/download")
    def download_task(task_id):
        task,refusal=task_for_activity(task_id,"下载需求")
        if refusal is not None:
            return refusal
        description=one(g.db,"select description from item where code=?",task["item"])
        fields=[("任务编号",task_id),("流程类型",task["kind"]),("厂商代码",task["supplier"]),("截止日期",task["due"])]
        if task["kind"]=="环保调查":
            fields.extend([("环保调查主题",task["survey_title"]),("调查要求",task["survey_prompt"])])
        else:
            fields.extend([("物料编号",task["item"]),("物料描述",description["description"] if description else ""),
                           ("需求",task["reason"])])
        data=spreadsheet(["字段","内容"],fields)
        return send_file(io.BytesIO(data),as_attachment=True,download_name=f"task-{task_id}.xlsx")

    @app.get("/api/tasks/<int:task_id>/files/<digest>")
    @app.get("/api/tasks/<int:task_id>/replies/<int:round_number>/files/<digest>")
    def download_survey_attachment(task_id, digest, round_number=None):
        if g.user["role"]!="supplier" and not employee():
            return jsonify(error="仅公司员工和任务所属供应商可下载调查附件"),403
        filename=request.args.get("name","")
        if not (0<task_id<2**63 and re.fullmatch(r"[a-f0-9]{64}",digest) and 0<len(filename)<=220):
            return jsonify(error="调查附件不存在"),404
        task=portal.task_for(g.db,task_id,g.user)
        if not task or task["kind"]!="环保调查":
            return jsonify(error="调查附件不存在"),404
        if round_number is None:
            record=one(g.db,"""select f.filename,f.content from survey_attachment f
                          join survey_task s on s.batch_id=f.batch_id where s.task_id=? and f.sha=? and f.filename=?""",
                       task_id,digest,filename)
        elif 0<round_number<2**31:
            record=one(g.db,"""select filename,content from survey_reply_attachment where task_id=?
                              and round_number=? and sha=? and filename=?""",task_id,round_number,digest,filename)
        else:
            record=None
        if not record:
            return jsonify(error="调查附件不存在"),404
        content=bytes(record["content"])
        if hashlib.sha256(content).hexdigest()!=digest:
            return jsonify(error="调查附件与存档摘要不一致，请联系管理员"),409
        return send_file(io.BytesIO(content),mimetype="application/octet-stream",
                         as_attachment=True,download_name=record["filename"])

    @app.get("/api/chemicals")
    def chemical_lookup():
        from substances import browse_chemicals, list_chemicals, resolve_chemical
        if request.args.get("browse")=="1":
            if not employee():
                return jsonify(error="仅公司员工可分页查看 CAS 字典"),403
            limit=request.args.get("limit","100")
            require(limit in {"10","20","50","100"},"字典每页可选 10、20、50 或 100 条")
            return jsonify(browse_chemicals(g.db,request.args.get("after",""),int(limit),request.args.get("page")))
        query=request.args.get("q","")
        if request.args.get("resolve")=="1":
            return jsonify(resolve_chemical(g.db, query))
        return jsonify(chemicals=list_chemicals(g.db,query))

    @app.get("/api/standard-reference/a17")
    def a17():
        if not employee():
            return jsonify(error="仅公司员工可查看标准原文"),403
        source=Path(os.environ.get("ENV_A17_REFERENCE",str(ROOT/"references"/"standard-a17.pdf")))
        if not source.is_file():
            return jsonify(error="A17 原文尚未配置"),404
        return send_file(source,mimetype="application/pdf",download_name="M-3-WI-QA-019_A17.pdf")

    @app.get("/api/standard-reference/a18")
    def a18():
        from a18_policy import SHA256, reference_path
        if not employee():
            return jsonify(error="仅公司员工可查看标准原文"),403
        try:
            document=reference_path().read_bytes()
        except FileNotFoundError:
            return jsonify(error="A18 原文尚未配置"),404
        if hashlib.sha256(document).hexdigest()!=SHA256:
            return jsonify(error="A18 原文校验失败，请联系标准管理员"),503
        return send_file(io.BytesIO(document),as_attachment=True,download_name="M-3-WI-QA-019_A18.docx",
                         mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    def recognition_owner():
        if not (g.user["role"]=="reviewer" and employee() or g.user["role"]=="supplier" and g.user["supplier"]):
            return None
        identity=js(["rohs-full-v1",g.user["name"],g.user["role"],g.user["supplier"]])
        return hmac.new(app.secret_key,identity.encode(),hashlib.sha256).hexdigest()

    def sign_report_samples(draft):
        samples={row["sample"] for row in draft["records"] if row.get("read_source")=="MODEL"
                 and row.get("sample") and row.get("value") is not None and not row.get("issue")}
        draft["sample_proofs"]={sample:report_sample_proof(draft["source_sha"],sample) for sample in sorted(samples)}

    @app.post("/api/supplier/report-draft/merge-page")
    def merge_supplier_page():
        if recognition_owner() is None:
            return jsonify(error="当前账号不可识别报告"),403
        from supplier_interpretation import merge_supplemental_readings
        data=request.get_json()
        require(isinstance(data,dict),"请提供报告识别参数")
        return jsonify(merge_supplemental_readings(data.get("kind"),data.get("source_sha"),data.get("prior"),
                                                   data.get("page"),app.secret_key,g.db))

    @app.get("/api/supplier/report-draft/jobs/<job_id>")
    @app.post("/api/supplier/report-draft/jobs/<job_id>/retry")
    @app.post("/api/supplier/report-draft/jobs/<job_id>/cancel")
    def report_job(job_id):
        import rohs_jobs
        owner=recognition_owner()
        if owner is None:
            return jsonify(error="当前账号不可识别报告"),403
        if not re.fullmatch(r"[a-f0-9]{64}",job_id):
            return jsonify(error="识别任务不存在或已过期"),404
        g.db.commit()
        if request.path.endswith("/cancel"):
            state=rohs_jobs.cancel(path,owner,job_id)
        elif request.method=="POST":
            state=rohs_jobs.retry(path,owner,job_id,request_id())
        else:
            state=rohs_jobs.status(path,owner,job_id)
        if state is None:
            return jsonify(error="识别任务不存在或已过期，请重新打开报告"),404
        if "result" in state:
            sign_report_samples(state["result"])
            from supplier_interpretation import attach
            attach(state["result"],"TEST",app.secret_key,db=g.db)
        return jsonify(state)

    @app.post("/api/supplier/report-draft")
    def preview_supplier_report():
        import report_vision
        from material_intake import read_multipart_report
        from reports import REPORT_KINDS
        from supplier_draft import decode_pdf, extract_draft
        reviewer=g.user["role"]=="reviewer" and employee()
        if not reviewer and (g.user["role"]!="supplier" or not g.user["supplier"]):
            return jsonify(error="仅公司审核员或已绑定厂商的供应商可辅助填报"),403
        multipart=request.mimetype=="multipart/form-data"
        if multipart:
            fields=request.form.getlist("metadata")
            require(len(fields)==1 and len(fields[0])<=4096,"请提供报告识别参数")
            try:
                payload=json.loads(fields[0])
            except (ValueError,RecursionError):
                raise Problem("报告识别参数格式无效") from None
            require(isinstance(payload,dict) and set(payload)<={"kind","mode","page","vision_token","confirmed"},
                    "报告识别参数无效")
        else:
            payload=request.get_json()
        require(isinstance(payload,dict),"请提供报告识别参数")
        kind=payload.get("kind")
        require(kind in REPORT_KINDS,"报告类别无效")
        mode=payload.get("mode","local")
        require(mode in ("local","vision","vision_auto") or mode=="full" and kind=="TEST","报告读取方式无效")
        enabled=kind in report_vision.KINDS and report_vision.configured()
        if mode in ("vision","vision_auto"):
            if not enabled:
                return jsonify(error="报告模型补读尚未启用，可使用系统读取和手工填报"),403
            page=payload.get("page")
            provided_token=payload.get("vision_token")
            require(payload.get("confirmed") is True, "请确认所选原件页用于模型补读")
            require(mode=="vision_auto" or type(page) is int and page>=1 and
                    (kind=="TEST" or page<=report_vision.MAX_PAGES),"报告补读页码无效")
            require(isinstance(provided_token,str) and provided_token.isascii() and len(provided_token)==64,
                    "请先读取当前原件再进行补读")
        require(int(multipart)+sum(key in payload for key in ("evidence_id","data","draft_material","staged_pdf"))==1,"请选择单份报告原件")
        if multipart:
            _,raw=read_multipart_report()
        elif "staged_pdf" in payload:
            from files import stored_file_bytes
            from material_intake import staged_pdf
            require(g.user["role"]=="supplier" and kind=="TEST","请重新选择报告原件")
            staged=staged_pdf(g.db,g.user["name"],payload["staged_pdf"])
            try:
                raw=stored_file_bytes(g.db,staged["sha"])
            except ValueError as exc:
                raise Problem(str(exc)) from None
        elif "evidence_id" in payload:
            report_id=payload["evidence_id"]
            require(type(report_id) is int and 0<report_id<2**63 and "data" not in payload,"原件编号无效")
            owned=one(g.db,"""select e.id,s.sample from evidence e join material m on m.id=e.material
                               left join evidence_sample s on s.evidence_id=e.id
                               where e.id=? and e.kind=? and (?=1 or m.supplier=?) and m.state<>'DELETED'""",
                      report_id,kind,int(reviewer),g.user["supplier"])
            if not owned:
                return jsonify(error="原件不可用"),404
            try:
                raw=evidence_bytes(g.db,report_id)
            except ValueError as exc:
                raise Problem(str(exc)) from None
        elif "draft_material" in payload:
            from files import stored_file_bytes
            from packet import supplier_draft_attachment
            require("data" not in payload,"请选择单份草稿附件")
            file, fields=supplier_draft_attachment(g.db,string(payload,"draft_material"),kind,g.user)
            require(file["sha"]==payload.get("draft_sha"),"草稿附件已变更，请重新打开档案核对")
            try:
                raw=stored_file_bytes(g.db,file["sha"])
            except ValueError as exc:
                raise Problem(str(exc)) from None
        else:
            try:
                raw=decode_pdf(payload.get("data"))
            except ValueError as exc:
                raise Problem(str(exc)) from None
        g.db.commit()
        def consent_token(source_sha):
            message=js(["report-vision-v1",g.user["name"],session.get("sid"),kind,source_sha])
            return hmac.new(app.secret_key,message.encode(),hashlib.sha256).hexdigest()
        if mode in ("vision","vision_auto"):
            from ai_review import AIUnavailable
            from monitoring import capture_ai_calls, record_local_ai
            digest=hashlib.sha256(raw).hexdigest()
            require(hmac.compare_digest(provided_token,consent_token(digest)),
                    "原件已变更，请重新读取后确认补读")
            with capture_ai_calls(path) as activity:
                try:
                    if mode=="vision_auto":
                        local=extract_draft(raw,kind)
                        require(local.get("vision_auto_allowed"), "该原件无法用于自动补读，请核对 PDF 权限或文件格式")
                        from rohs_jobs import read_automatically
                        draft=read_automatically(path,recognition_owner(),raw,kind,local)
                    else:
                        draft=report_vision.extract_vision(raw,kind,page)
                except (AIUnavailable,ValueError) as exc:
                    count=activity["calls"]
                    if not count:
                        record_local_ai(path,"report_vision","not_sent")
                    response=jsonify(error=str(exc),model_call_count=count)
                    return (response,503,{"Retry-After":"5"}) if isinstance(exc,AIUnavailable) else (response,400)
                draft["model_call_count"]=activity["calls"]
                if draft.get("recognition_cached"):
                    record_local_ai(path,"report_vision","cache")
                if not activity["calls"] and draft.get("model_error"):
                    record_local_ai(path,"report_vision","not_sent")
        else:
            from monitoring import record_local_ai
            draft=extract_draft(raw,kind)
            draft["read_source"]="local"
            record_local_ai(path,"supplier_draft","local")
            draft["vision"]={"available":False,"auto_available":False,"auto_approved":False}
            if draft.get("vision_page_allowed") is False:
                draft["vision"]["block_reason"]="page_permission"
            elif not enabled and draft.get("page_count"):
                draft["vision"]["block_reason"]="model_disabled"
            elif enabled and draft.get("source_sha") and draft.get("page_count"):
                pages=report_vision.recommended_pages(draft,kind,legacy=kind=="TEST" and mode=="local")
                draft["vision"]={"available":True,"pages":list(range(1,draft["page_count"]+1)),
                                 "auto_available":bool(pages),"auto_approved":bool(pages) and report_vision.auto_approved(kind),
                                 "recommended_pages":pages,"token":consent_token(draft["source_sha"])}
            if kind=="TEST" and draft.get("source_sha"):
                import rohs_jobs
                owner=recognition_owner()
                if mode=="full" and enabled and draft.get("vision_auto_allowed") and draft.get("page_count"):
                    preflight={key:value for key,value in draft.items() if key!="vision"}
                    tenant=owner
                    if g.user.get("supplier"):
                        tenant=hmac.new(app.secret_key,js(["rohs-tenant",g.user["supplier"]]).encode(),hashlib.sha256).hexdigest()
                    try:
                        job=rohs_jobs.start(path,owner,raw,preflight,request_id(),tenant=tenant)
                    except rohs_jobs.QueueBusy as exc:
                        job=None
                        draft["vision"]["queue_busy"]=True
                        draft["vision"]["queue_message"]=str(exc)
                elif "draft_material" in payload:
                    job=rohs_jobs.current(path,owner,draft["source_sha"])
                else:
                    job=None
                if job:
                    draft["vision"]["job"]=job
        draft.pop("vision_auto_allowed",None)
        draft.pop("vision_page_allowed",None)
        draft.pop("vision_candidates",None)
        if "evidence_id" in payload:
            draft["selected_sample"]=owned["sample"]
        elif "draft_material" in payload:
            draft["selected_sample"]=fields.get("sample")
            draft["selected_sample_proof"]=fields.get("sample_proof")
            draft["selected_part"]=fields.get("part")
        if kind=="TEST" and mode in ("vision","vision_auto"):
            sign_report_samples(draft)
        if kind=="MSDS":
            ids=sorted({r["cas"] for r in draft["records"] if r.get("cas")})
            draft["chemicals"]=rows(g.db,"""select c.cas,c.name,l.name_zh,l.name_en from chemical c
                left join chemical_labels l on l.cas=c.cas where c.cas in ("""+",".join("?" for _ in ids)+")",*ids) if ids else []
        from supplier_interpretation import attach
        attach(draft,kind,app.secret_key,db=g.db)
        return jsonify(draft)

    @app.post("/api/report-identity/<int:report_id>")
    def report_identity(report_id):
        if not employee() and g.user["role"]!="supplier":
            return jsonify(error="当前账号无权识别报告信息"),403
        from rohs_identity import read_identity
        try:
            from monitoring import capture_ai_calls
            with capture_ai_calls(path):
                fields=read_identity(g.db,g.user,report_id)
        except ValueError as exc:
            raise Problem("未能读取报告，请核对原件。") from exc
        return jsonify(fields=fields)

    @app.post("/api/report-review/<int:report_id>")
    def report_review(report_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅内部审核员可辅助核对报告"),403
        from ai_review import return_message, review_configured
        from reports import compare_report
        result=compare_report(g.db,report_id)
        g.db.commit()
        configured=review_configured()
        advice={}
        if (request.get_json(silent=True) or {}).get("include_advice") is True and configured:
            from ai_review import AIUnavailable
            try:
                advice["ai_advice"]=report_guidance(report_id,result)
            except AIUnavailable as exc:
                advice["ai_error"]=str(exc)
            g.db.commit()
        g.db.execute("begin immediate")
        audit(g.db,g.user["name"],"辅助核对报告",{"evidence_id":report_id})
        return jsonify({**result, "ai_configured":configured, "return_draft":return_message(result), **advice})

    @app.route("/api/evidence/<int:report_id>/authenticity",methods=["GET","POST"])
    def report_authenticity(report_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅公司审核员可以查阅和登记机构核验"),403
        from report_authenticity import record, report_state
        if request.method=="POST":
            result,status=record(g.db,report_id,request.get_json(),g.user["name"])
            return jsonify(result),status
        return jsonify(report_state(g.db,report_id))

    @app.post("/api/evidence/<int:report_id>/authenticity/automatic")
    def automatic_issuer_check(report_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅公司审核员可发起机构查询"),403
        from report_issuer import run_check
        from report_comparison import ComparisonUnavailable
        data=request.get_json()
        actor=g.user["name"]
        def still_authorized():
            return authorize_account() is None and g.user["role"]=="reviewer" and actor==g.user["name"]
        try:
            result,status=run_check(g.db,report_id,data.get("sha"),data.get("version"),actor,authorize=still_authorized)
        except ComparisonUnavailable as exc:
            return jsonify(error=str(exc)),503
        except ValueError:
            return jsonify(error="无法读取原件，请改用机构回执核验。"),400
        return jsonify(result),status

    @app.get("/api/evidence/<int:report_id>/authenticity/official")
    def official_issuer_page(report_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅公司审核员可查阅机构验真页面"),403
        from report_issuer import open_url
        from report_comparison import ComparisonUnavailable
        try:
            destination=open_url(g.db,report_id)
        except ComparisonUnavailable as exc:
            return jsonify(error=str(exc)),503
        except ValueError:
            return jsonify(error="未找到可用的机构链接，请重新扫码"),400
        return Response(status=302,headers={"Location":destination})

    @app.get("/api/evidence/<int:report_id>/authenticity/original")
    def issuer_original(report_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅公司审核员可核对机构原件"),403
        version=request.args.get("version","")
        require(re.fullmatch("[1-9][0-9]{0,8}",version),"请选择比对版本")
        source=one(g.db,"""select i.data,i.official_sha from evidence_pdf_comparison c
            join evidence e on e.id=c.evidence_id and e.sha=c.sha
            join evidence_issuer_pdf i on i.official_sha=c.official_sha
            where c.evidence_id=? and c.version=?""",report_id,int(version))
        require(source and hashlib.sha256(source["data"]).hexdigest()==source["official_sha"],"机构原件不可用")
        return send_file(io.BytesIO(source["data"]),mimetype="application/pdf",
                         download_name=f"issuer-{report_id}-{version}.pdf",conditional=False)

    @app.post("/api/evidence/<int:report_id>/authenticity/confirm-stamp")
    def confirm_issuer_stamp(report_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅公司审核员可确认附加盖章"),403
        from report_authenticity import confirm_stamp
        result,status=confirm_stamp(g.db,report_id,request.get_json(),g.user["name"])
        return jsonify(result),status

    @app.post("/api/evidence/<int:report_id>/authenticity/qr",defaults={"mode":"qr"})
    @app.post("/api/evidence/<int:report_id>/authenticity/compare",defaults={"mode":"compare"})
    def report_comparison(report_id,mode):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅公司审核员可以识别二维码或比对机构原件"),403
        from report_authenticity import comparison_preflight, comparison_submission, note_official_received, rohs_report, save_comparison
        from report_comparison import ComparisonUnavailable, InvalidOfficialPDF, compare_pdfs, find_qr
        from monitoring import record_local_ai
        actor=g.user["name"]
        data=upload_payload()
        report=rohs_report(g.db,report_id)
        sha=report["sha"]
        if data.get("sha")!=sha:
            return jsonify(error="原件已更新，请重新打开核验记录"),409
        if mode=="compare":
            version,official,reference,reason=comparison_submission(data)
            official_sha=hashlib.sha256(official).hexdigest() if official else None
            if official_sha:
                g.db.commit()
                g.db.execute("begin immediate")
                if authorize_account() is not None or g.user["role"]!="reviewer" or g.user["name"]!=actor:
                    return jsonify(error="审核权限已变更，请重新登录"),403
                report=rohs_report(g.db,report_id)
                if report["sha"]!=sha:
                    return jsonify(error="原件已更新，请重新打开核验记录"),409
            existing=comparison_preflight(g.db,report,version,official_sha,reference,reason,g.user["name"])
            if existing is not None:
                result,status=existing
                return jsonify(result),status
            if official_sha:
                note_official_received(g.db,report,official_sha,reference,g.user["name"])
        submitted=None if mode=="compare" and reason else evidence_bytes(g.db,report_id)
        g.db.commit()
        try:
            if mode=="qr":
                codes=find_qr(submitted)
                result={"codes":codes}
                if not codes:
                    result["warning"]="在已扫描页面中未读到网页二维码，可按报告上的说明向机构查询。"
                record_local_ai(path,"report_qr","local")
                return jsonify(result)
            details=(dict(status="NOT_OBTAINED",summary=reason,differences=[]) if reason
                     else compare_pdfs(submitted,official))
        except ComparisonUnavailable as exc:
            return jsonify(error=str(exc)),503,{"Retry-After":"5"}
        except InvalidOfficialPDF as exc:
            # Undo only this unreadable upload. Unfinished comparisons and prior findings still apply.
            g.db.execute("begin immediate")
            g.db.execute("delete from evidence_official_pending where evidence_id=? and sha=? and official_sha=?",
                         (report_id,sha,official_sha))
            audit(g.db,g.user["name"],"机构原件不可读取",{"evidence_id":report_id,"official_sha":official_sha,"reference":reference})
            g.db.commit()
            return jsonify(error=str(exc)),400
        except ValueError as exc:
            raise Problem(str(exc)) from None
        if official:
            record_local_ai(path,"report_compare","local")
        g.db.execute("begin immediate")
        if authorize_account() is not None or g.user["role"]!="reviewer" or g.user["name"]!=actor:
            return jsonify(error="审核权限已变更，请重新登录"),403
        result,status=save_comparison(g.db,report_id,sha,version,details,official_sha,reference,g.user["name"],official)
        return jsonify(result),status

    def report_guidance(report_id,comparison):
        from ai_review import AIUnavailable, match_review
        from monitoring import capture_ai_calls, record_local_ai
        try:
            with capture_ai_calls(path) as call:
                advice = match_review(comparison)
            if advice["mode"]=="PREGENERATED" or not call["attempted"]:
                record_local_ai(path,"report","saved" if advice["mode"]=="PREGENERATED" else "reuse")
        except AIUnavailable:
            record_local_ai(path,"report","unavailable")
            raise
        g.db.execute("begin immediate")
        audit(g.db, g.user["name"], "AI 核对建议", {"evidence_id":report_id,"model":advice["model"],"mode":advice["mode"]})
        return advice

    @app.post("/api/report-review/<int:report_id>/ai")
    def report_review_ai(report_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅内部审核员可使用 AI 核对建议"),403
        from ai_review import AIUnavailable, review_configured
        from monitoring import record_local_ai
        from reports import compare_report
        if not review_configured():
            g.db.commit()
            record_local_ai(path,"report","unavailable")
            return jsonify(error="未配置 AI 核对建议，可以继续使用系统核对表"),503
        comparison=compare_report(g.db,report_id)
        g.db.commit()
        try:
            return jsonify(report_guidance(report_id,comparison))
        except AIUnavailable as exc:
            return jsonify(error=str(exc)),503

    def msds_token(report_id, source_sha):
        message = js(["msds-review-v1", g.user["name"], session.get("sid"), report_id, source_sha])
        return hmac.new(app.secret_key, message.encode(), hashlib.sha256).hexdigest()

    @app.post("/api/msds-review/<int:report_id>")
    def msds_review(report_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅内部审核员可以辅助识别 MSDS"),403
        from msds_review import review_msds
        result = review_msds(g.db, report_id)
        source_sha = result["source_sha"]
        result["acknowledged"] = bool(one(g.db, """select 1 from msds_review_ack
            where evidence_id=? and source_sha=? and actor=?""", report_id, source_sha, g.user["name"]))
        # Release the read transaction before creating the audit event.
        g.db.commit()
        g.db.execute("begin immediate")
        audit(g.db, g.user["name"], "辅助识别 MSDS", {"id":report_id,"kind":"MSDS","count":len(result["records"])})
        if result["records"]:
            result["review_token"] = msds_token(report_id, source_sha)
        return jsonify(result)

    @app.post("/api/msds-review/<int:report_id>/acknowledge")
    def msds_review_acknowledge(report_id):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅内部审核员可以确认 MSDS 核对"),403
        report = one(g.db, "select sha from evidence where id=? and kind='MSDS'", report_id)
        if not report:
            return jsonify(error="MSDS 原件不存在"),404
        token = request.get_json().get("review_token")
        require(isinstance(token, str) and len(token)==64 and token.isascii() and
                hmac.compare_digest(token, msds_token(report_id, report["sha"])), "请先查看当前原件的识别结果后再确认")
        inserted = g.db.execute("""insert into msds_review_ack(evidence_id,source_sha,actor) values(?,?,?)
            on conflict(evidence_id,source_sha,actor) do nothing""", (report_id,report["sha"],g.user["name"]))
        if inserted.rowcount:
            audit(g.db,g.user["name"],"已核对 MSDS 原件",{"id":report_id,"kind":"MSDS"})
        return jsonify(acknowledged=True)

    @app.get("/api/erp-console")
    def erp_console():
        if not employee():
            return jsonify(error="仅公司员工可查看 ERP 接收回执"),403
        from erp import receipt_console
        result = receipt_console(g.db,request.args)
        return jsonify(result) if result is not None else (jsonify(error="批次不存在"),404)

    @app.post(TOKEN_PATH)
    def erp_get_token():
        return issue_response(path, erp_token_config, bool(erp_token_file))

    @app.post("/SyncService/<verb>")
    def legacy_sync(verb):
        from erp_legacy import ACTIONS, MAX_REQUEST_BYTES, payload_from, receipt, receive, wrapper
        kind=verb.lower()
        if kind not in ACTIONS and kind not in ("getsyncresult","returnflow"):
            return jsonify(wrapper(None,404,"未支持的接口")),404
        try:
            if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
                return jsonify(wrapper(None,413,"报文超过服务上传大小")),413
            raw=request.stream.read(MAX_REQUEST_BYTES+1)
            if len(raw)>MAX_REQUEST_BYTES:
                return jsonify(wrapper(None,413,"报文超过服务上传大小")),413
            g.db=connect(path)
            g.db.execute("begin" if kind in ("getsyncresult","returnflow") else "begin immediate")
            if kind=="returnflow":
                from erp_legacy_returnflow import return_flow
                _, data, _ = payload_from(raw)
                return jsonify(return_flow(g.db,data))
            if kind=="getsyncresult":
                _, data, _ = payload_from(raw)
                result=receipt(g.db,data)
                return jsonify(result) if result is not None else (jsonify(wrapper(None,500,"未收到该消息")),500)
            return jsonify(receive(g.db,kind,raw,request.headers.get("MESSAGE_HEADER"),g.user))
        except Problem as exc:
            return jsonify(wrapper(None,500,str(exc))),500

    @app.get("/api/erp-console/legacy")
    def erp_legacy_console():
        if not employee():
            return jsonify(error="仅公司员工可查看 ERP 接口收件箱"),403
        from erp_legacy import console
        result=console(g.db,request.args)
        if result is None:
            return jsonify(error="未收到该消息"),404
        if isinstance(result,str):
            return send_file(io.BytesIO(result.encode("utf-8")),mimetype="application/json",
                             as_attachment=True,download_name="erp-original.json")
        return jsonify(result)

    @app.post("/api/erp/v1/batches/<kind>")
    def erp_batch(kind):
        if g.user["role"]!="integration":
            return jsonify(error="仅 ERP 对接账号可推送数据"),403
        from erp import SCOPE_ERROR, receive_batch, scoped_batch
        data = request.get_json()
        if (erp_auth=="direct" and kind=="suppliers" and "REQUESTS" in data
                and "batch_id" not in data and "records" not in data):
            from erp_legacy import receive, wrapper
            denied = authorize_direct_erp(legacy=True)
            if denied is not None:
                return denied
            try:
                return jsonify(receive(g.db,"syncsupplier",request.get_data(),request.headers.get("MESSAGE_HEADER"),g.user))
            except Problem as exc:
                return jsonify(wrapper(None,500,str(exc))),500
        if not scoped_batch(g.erp_scope,kind,data):
            return jsonify(error=SCOPE_ERROR),403
        return jsonify(receive_batch(g.db,kind,data,g.user))

    @app.get("/api/erp/v1/batches/<kind>")
    def erp_batch_result(kind):
        if g.user["role"]!="integration":
            return jsonify(error="仅 ERP 对接账号可查询批次结果"),403
        from erp import SCOPE_ERROR, result_for, scoped_keys
        if not scoped_keys(g.erp_scope,request.args.get("batch_id")):
            return jsonify(error=SCOPE_ERROR),403
        result=result_for(g.db,kind,string(request.args,"batch_id"))
        return jsonify(result) if result is not None else (jsonify(error="批次不存在"),404)

    @app.get("/api/erp-console/reference/<kind>")
    @app.get("/api/erp/v1/reference/<kind>")
    def erp_reference(kind):
        from erp import SCOPE_ERROR, scoped_keys
        from erp_reference import REFERENCE_SCOPE_FIELDS, reference_record
        versioned = request.path.startswith("/api/erp/v1/")
        if (versioned and g.user["role"]!="integration") or (not versioned and not employee()):
            return jsonify(error="此账号无 ERP 资料查询权限"),403
        if g.erp_scope and not scoped_keys(g.erp_scope,*(request.args.get(key) for key in REFERENCE_SCOPE_FIELDS.get(kind,()))):
            return jsonify(error=SCOPE_ERROR),403
        result = reference_record(g.db,kind,request.args)
        return jsonify(result) if result is not None else (jsonify(error="未收到此 ERP 资料"),404)

    @app.get("/api/erp/v1/certifications")
    def erp_certifications():
        if g.user["role"]!="integration":
            return jsonify(error="仅 ERP 对接账号可查询认证状态"),403
        from erp import SCOPE_ERROR, certification_status, scoped_keys
        if not scoped_keys(g.erp_scope,request.args.get("item"),request.args.get("supplier")):
            return jsonify(error=SCOPE_ERROR),403
        return jsonify(certification_status(g.db,request.args,for_erp=True))

    def internal():
        require(g.user["role"]!="supplier","需内部账号")

    @app.get("/api/bom/sources")
    def read_bom_sources():
        internal()
        project,code=string(request.args,"project"),string(request.args,"bom")
        if employee() and not g.erp_scope:
            from product_bom import PRODUCT, product_detail
            if project==PRODUCT:
                result=product_detail(g.db,code)
                if result:
                    return jsonify(result)
        result = bom_sources(g.db,project,code)
        if employee():
            from erp_reference import reference_record
            reference = reference_record(g.db,"bom",request.args)
            if reference:
                result["erp"] = reference["record"]
        return jsonify(result)

    @app.get("/api/item")
    def item_detail():
        if request.args.get("export")=="dossier":
            from item_dossier import dossier_package, dossier_sources
            if not employee():
                return jsonify(error="仅员工可下载物料明细及报告"),403
            scope=request.args.get("scope","all")
            require(scope in ("formal","demo","all") and all(len(request.args.getlist(k))<=1 for k in
                    ("scope","item","supplier","export","project","bom","download")),"物料导出参数无效。")
            require(request.args.get("download") in (None,"files"),"物料下载方式无效。")
            background=(request.method=="GET" and request.args.get("download")=="files"
                        and "supplier" not in request.args and request.headers.get("Prefer")=="respond-async")
            project=bom=""
            if "project" in request.args or "bom" in request.args:
                require("item" not in request.args and "supplier" not in request.args,"请选择项目和 BOM 或单个料号导出。")
                project,bom=string(request.args,"project"),string(request.args,"bom")
                item,suppliers={"code":""},[]
            else:
                code=string(request.args,"item")
                item=one(g.db,"select code,description from item where code=?",code)
                if not item and "supplier" not in request.args:
                    from product_bom import supplement
                    item=supplement(g.db,code,scope)
                if not item:
                    return jsonify(error="料号不存在"),404
                require(scope=="all" or code.startswith("QA-")== (scope=="demo"),"此料号不在当前数据范围内。")
                suppliers=[] if background else dossier_sources(g.db,code,scope)
            if "supplier" in request.args:
                selected=string(request.args,"supplier")
                suppliers=[s for s in suppliers if s["code"]==selected]
                if not suppliers:
                    return jsonify(error="此料号未关联所选供应商，请刷新供货关系后重新选择。"),409
            issues=[]
            options=dict(single_supplier="supplier" in request.args,project=project,bom=bom)
            if background:
                from item_export_jobs import start
                return start(path,item["code"],scope,options)
            if request.args.get("download")=="files":
                with file_set(g.db,g.user) as files:
                    dossier_package(g.db,item,suppliers,issues,scope,files=files,**options)
                    return files.response(len(issues))
            package,filename=dossier_package(g.db,item,suppliers,issues,scope,**options)
            response=send_file(package,as_attachment=True,download_name=filename,mimetype="application/zip")
            response.headers["X-Item-Export-Warnings"]=str(len(issues))
            response.call_on_close(package.close)
            return response
        internal()
        item=string(request.args,"item")
        if request.args.get("export")=="1":
            from delivery import item_export
            data=item_export(g.db,item)
            return send_file(io.BytesIO(data),as_attachment=True,download_name="item-environmental-data.xlsx")
        return jsonify(catalog_links(g.db,item))

    @app.get("/api/judge")
    def judge_preview():
        internal()
        return jsonify(assess(g.db,request.args["item"],request.args["customer"]))

    @app.post("/api/control/<operation>")
    @app.post("/api/erp/v1/control/<operation>")
    def erp_control(operation):
        from core import control, string
        from erp import SCOPE_ERROR, scoped_keys
        versioned = request.path.startswith("/api/erp/v1/")
        if versioned and g.user["role"]!="integration":
            return jsonify(error="仅 ERP 对接账号可执行采购门禁"),403
        require(g.user["role"] in ("reviewer","integration"),"需内部或接口账号")
        data=request.get_json()
        if not scoped_keys(g.erp_scope,data.get("supplier")):
            return jsonify(error=SCOPE_ERROR,allowed=False),403
        supplier=string(data,"supplier")
        require(operation in ("purchase","promise"),"未知采购动作")
        master=one(g.db,"select active from supplier_master where code=?",supplier) if versioned else None
        if versioned and master is None:
            return jsonify(error="供应商尚未同步",allowed=False),404
        result=control(g.db,supplier,operation)
        if master and not master["active"]:
            result.update(allowed=False,supplier_inactive=True)
        audit(g.db,g.user["name"],"业务卡控",dict(supplier=supplier,operation=operation,allowed=result["allowed"]))
        if not result["allowed"]:
            # A denial is an auditable business result, even with HTTP 409.
            g.db.commit()
        return jsonify(result), 200 if result["allowed"] else 409

    @app.get("/api/material")
    def material_detail():
        from packet import draft_token,load_draft_form
        from material_intake import file_history
        from workflow import next_material_revision
        mid=request.args["material"]
        m=get_material(g.db,mid,g.user)
        if m["state"]=="PUBLISHED":
            m["next_revision"]=next_material_revision(g.db,mid,m["revision"])
        discarded={r["revision"] for r in rows(g.db,"select revision from discarded_material_revision where material=?",mid)}
        def retained(records):
            return [r for r in records if r["revision"] not in discarded]
        items=rows(g.db,"select distinct item from link where material=?",mid)
        files=rows(g.db,"""select e.id,e.revision,e.kind,e.number,e.issued,e.expires,e.filename,e.values_json,e.sha,
                                 coalesce(i.issuer,'') as issuer,coalesce(i.conclusion,'') as conclusion,r.summary_json,r.supplier_note
                          from evidence e left join report_metadata i on i.evidence_id=e.id
                          left join supplier_report_reading r on r.evidence_id=e.id
                          where e.material=?
                            and not exists(select 1 from evidence_superseded s where s.evidence_id=e.id)
                          order by e.issued desc nulls last,e.id desc""",mid)
        if m["revision"] > 1 and m["state"] == "DRAFT":
            rev_event = one(g.db, "select payload from event where id=?",
                            "material-revision:" + js([mid, m["revision"] - 1]))
            if rev_event:
                rk = json.loads(rev_event["payload"]).get("report_kind")
                if rk:
                    m["renewal_report_kind"] = rk
        attachments=file_history(g.db,mid)
        events=portal.material_review_events(g.db,mid)
        archived={}
        if discarded and employee():
            archived["discarded_drafts"]=[
                {"revision":rev,
                 "reports":[{k:r[k] for k in ("id","filename","kind")} for r in files if r["revision"]==rev],
                 "attachments":[r for r in attachments if r["revision"]==rev and r["slot"]!="primary" and r["sha"]],
                 "events":[e for e in events if e["revision"]==rev]}
                for rev in sorted(discarded,reverse=True)]
        files=retained(files)
        from supplemental_results import attach_use_notes
        attach_use_notes(g.db,files)
        from reports import add_library_status, effective_expiry
        from supplier_interpretation import saved_summary
        from substances import material_components
        from material_policy import attach_exemptions
        review_evidence=None
        if g.user["role"]=="reviewer" and m["state"]=="REVIEW":
            review_evidence=next((r["id"] for r in files if r["revision"]==m["revision"] and r["kind"]=="TEST"),None)
        attach_exemptions(g.db,files,internal=employee(),review_evidence=review_evidence,category=m["class"])
        add_library_status(g.db,[m])
        for report in files:
            report["effective_expires"]=effective_expiry(report)
            report["supplier_reading"]=saved_summary(report.pop("summary_json"),report.pop("supplier_note"))
        review_token=None
        if g.user["role"]=="reviewer" and m["state"] in ("REVIEW","PUBLISHED"):
            from workflow import material_review_token
            review_token=material_review_token(g.db,m)
        draft=load_draft_form(g.db,m) if m["state"]=="DRAFT" else None
        draft_files=draft.pop("_files",{}) if draft is not None else {}
        if draft is not None and not employee():
            draft.pop("claim_details",None)
        if m["state"]=="REVIEW" and g.user["role"]=="supplier":
            from workflow import reconfirmation_basis
            if basis:=reconfirmation_basis(g.db,m,g.user):
                archived["reconfirmation_basis"]=basis
        review_events=retained(events)
        material_records=material_history(g.db,mid)
        if g.user["role"]=="supplier":
            for records in (review_events,material_records["revisions"],material_records["link_history"]):
                hide_internal_actors(records,g.user)
        elif employee():
            from iam_auth import attach_actor_names
            attach_actor_names(g.db,events,material_records["revisions"],material_records["link_history"])
        m["returned"]=portal.material_returned(m,review_events)
        if employee():
            owner=one(g.db,"select name from supplier_master where code=?",m["supplier"])
            m["supplier_name"]=owner["name"] if owner else None
        from core import legacy_a17_reviews
        import flow_review
        stage=flow_review.stage(g.db,m,internal=g.user["role"]!="supplier")
        rectification=flow_review.case_info(g.db,m,internal=employee())
        surveys=retained(rows(g.db,"select revision,name from survey where material=? order by revision,name",mid))
        composition=retained(material_components(g.db,mid))
        if employee() and m["state"]=="REVIEW":
            from review_insights import material_conditions
            archived["automatic_review_hint"]=material_conditions(
                g.db,m,files,attachments,stage,rectification,surveys,composition)
        return jsonify(material=m,items=items,reports=files,additional_files=retained(attachments),retention=retention_metadata(),
                       review_token=review_token,review_stage=stage,rectification=rectification,
                       draft_fields=draft,draft_files=draft_files if g.user["role"]=="supplier" else {},
                       draft_token=draft_token(g.db,m) if m["state"]=="DRAFT" and g.user["role"] in ("supplier","reviewer") else None,
                       surveys=surveys,
                       links=rows(g.db,"select * from link where material=? order by id",mid),
                       composition=composition,review_events=review_events,
                       **({"legacy_a17_reviews":retained(legacy_a17_reviews(g.db,m))} if employee() else {}),
                       **archived,**material_records)

    @app.get("/api/assessment/<int:id>")
    def read_assessment(id):
        internal()
        r=one(g.db,"select detail from assessment where id=?",id)
        require(r,"记录不存在")
        return jsonify(json.loads(r["detail"]))

    @app.get("/api/evidence/<int:id>")
    def fetch_file(id):
        require(g.user["role"] in ("reviewer","reader","supplier"),"材料不存在或无权限")
        r=one(g.db,"select material,filename,kind,sha from evidence where id=?",id)
        require(r,"附件不存在")
        get_material(g.db,r["material"],g.user)
        if "sha" in request.args:
            require(request.args["sha"]==r["sha"],"附件已变更，请重新打开档案核对")
        # Browser navigation gets a local page viewer. API clients and the explicit
        # native viewer still receive the original PDF, including its permissions.
        if (request.args.get("inline")=="1" and request.args.get("native")!="1"
                and "preview" not in request.args and
                (request.headers.get("Sec-Fetch-Dest")=="document" or
                 any(mime=="text/html" and q>0 for mime,q in request.accept_mimetypes))):
            return app.send_static_file("index.html")
        filename=(r["filename"] or "").replace("\\","/").rsplit("/",1)[-1]
        if not filename.isprintable() or not filename.lower().endswith(".pdf"):
            filename=f"evidence-{id}.pdf"
        try:
            raw=evidence_bytes(g.db,id)
        except ValueError as exc:
            raise Problem(str(exc)) from None
        if "preview" in request.args:
            from evidence_preview import preview_response
            g.db.commit()
            return preview_response(raw,r["kind"],r["sha"],filename)
        return send_file(io.BytesIO(raw),mimetype="application/pdf",download_name=filename,
                         as_attachment=request.args.get("inline")!="1",etag=False,max_age=0)

    @app.get("/api/material-draft-file")
    def fetch_material_draft_file():
        from files import stored_file_bytes
        from packet import supplier_draft_attachment
        file,_=supplier_draft_attachment(g.db,request.args["material"],request.args["kind"],g.user)
        require(file["sha"]==request.args.get("sha"),"草稿附件已变更，请重新打开档案核对")
        try:
            raw=stored_file_bytes(g.db,file["sha"])
        except ValueError as exc:
            raise Problem(str(exc)) from None
        return send_file(io.BytesIO(raw),mimetype="application/pdf",
                         download_name=file["filename"],etag=False,max_age=0)

    @app.get("/api/cas")
    def cas():
        internal()
        found=impact(g.db,request.args["q"],export=request.args.get("export")=="1",
                     preview=request.args.get("preview")=="1")
        if request.args.get("export")=="1":
            headers=["cas","substance","material","name","supplier","revision","current_revision","history",
                     "state","ppm","item","bom","project"]
            data=spreadsheet(headers,[[r[h] for h in headers] for r in found])
            return Response(data,mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",headers={"Content-Disposition":"attachment; filename=cas-impact.xlsx"})
        return jsonify(found)

    @app.post("/api/delivery")
    def deliver():
        internal()
        require(g.user["role"]=="reviewer","需要内部审核权限")
        d=request.get_json()
        mode=d.get("mode","formal")
        require(d.get("download") in (None,"files"),"资料下载方式无效。")
        preview=d.get("preview",True)
        direct=d.get("download")=="files" and not preview
        if direct and not employee():
            return jsonify(error="仅员工可下载客户资料"),403
        with file_set(g.db,g.user) if direct else nullcontext(None) as files:
            summary,data=package(g.db,string(d,"project"),string(d,"bom"),d.get("customers"),preview,
                                 g.user["name"],record_audit=False,mode=mode,files=files)
            if data is None:
                return jsonify(summary), 200 if preview else 409
            try:
                g.db.commit()
                g.db.execute("begin immediate")
                audit(g.db,g.user["name"],"下载客户资料工作稿" if mode=="working" else "客户资料交付",summary)
                if direct:
                    return files.response(len(summary.get("gaps",[])))
                response = send_file(data,mimetype="application/zip",download_name="delivery-working.zip" if mode=="working" else "delivery.zip",
                                     as_attachment=True,etag=False,max_age=0)
                response.call_on_close(data.close)
                return response
            except BaseException:
                if not direct:
                    data.close()
                raise

    @app.post("/api/delivery/advice")
    def delivery_advice():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅内部审核员可整理交付补件清单"),403
        from ai_review import AIUnavailable, delivery_guide
        from delivery import delivery_actions
        from monitoring import capture_ai_calls, record_local_ai
        d=request.get_json()
        summary,_=package(g.db,string(d,"project"),string(d,"bom"),d.get("customers"),True,g.user["name"],record_audit=False)
        g.db.commit()
        if summary["ready"]:
            return jsonify(ready=True,groups=[],mode="local")
        with capture_ai_calls(path) as call:
            try:
                guide=delivery_guide()
            except AIUnavailable:
                guide=None
        if guide is None or not call["attempted"]:
            record_local_ai(path,"delivery","reuse" if guide else "fallback")
        groups=delivery_actions(summary,guide)
        return jsonify(ready=False,groups=groups,mode="model" if guide else "local",
                       model=guide["model"] if guide else None, generated_at=guide["generated_at"] if guide else None)

    import rohs_jobs
    rohs_jobs.wake(path)
    return app


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--db",default=str(DEFAULT_DB))
    parser.add_argument("--port",type=int,default=8765)
    parser.add_argument("--local",action="store_true",help="本机一次性启动链接，仅回环访问")
    parser.add_argument("--seed",type=Path)
    parser.add_argument("--add-user")
    parser.add_argument("--role",choices=["reviewer","supplier","integration","reader"],default="reviewer")
    parser.add_argument("--supplier",default="")
    args=parser.parse_args()
    initialize(args.db)
    ticket=secrets.token_urlsafe(32) if args.local else None
    with closing(connect(args.db)) as db,db:
        if args.add_user:
            account(db,args.add_user,getpass.getpass("Password (12+ characters): "),args.role,args.supplier)
            return
        if args.seed:
            seed(db,args.seed)
        if ticket and not one(db,"select name from account where name='本机试用'"):
            account(db,"本机试用",secrets.token_urlsafe(48),"reviewer")
    app=app_for(args.db,ticket)
    if ticket:
        Timer(1.2,lambda:webbrowser.open(f"http://127.0.0.1:{args.port}/#ticket={ticket}")).start()
    app.run(host="127.0.0.1",port=args.port,threaded=True,debug=False)


if __name__=="__main__":
    main()
