"""Short-lived, bounded employee dossier jobs, shared across gunicorn workers."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
import logging
import secrets
import time

from flask import g, jsonify, session

from core import Problem, connect, js, one, require
from employee_downloads import (_allocation_lock, _ID, _purge, _root, file_set,
                                manifest_response, owned_batch, LIFETIME)
from item_dossier import dossier_package, dossier_sources

_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix="item-dossier")
MAX_PENDING = 8  # Includes both queued and running jobs across all web workers.
MAX_RUNNING = 2
STALE = 300
_log = logging.getLogger(__name__)


def _directory():
    return _root(g.db).parent / "item-jobs-v1"


def _key(user, version):
    return hashlib.sha256(js([user["name"], user["role"], version]).encode()).hexdigest()


def _save(path, state):
    state["updated"] = time.time()
    temporary = path / "status.tmp"
    temporary.write_text(js(state), encoding="utf-8")
    temporary.replace(path / "status.json")


def _read(path):
    # Only call under the allocation lock. Workers which crash, or never start
    # after a reload, must not consume capacity or leave users polling forever.
    try:
        state = json.loads((path / "status.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if state["state"] in ("queued","running"):
        now = time.time()
        if now-state["updated"] > STALE or now-state["created"] >= LIFETIME:
            state.update(state="failed", error="导出已中断或超时，请重新导出。")
            _save(path,state)
    return state


def _active(root):
    for path in root.iterdir():
        if _ID.fullmatch(path.name) and not path.is_symlink():
            state = _read(path)
            if state and state["state"] in ("queued","running"):
                yield path,state


def _claim(path):
    while True:
        with _allocation_lock(path.parent):
            jobs = dict(_active(path.parent))
            if path not in jobs:
                return False
            state = jobs[path]
            if sum(j["state"] == "running" for j in jobs.values()) < MAX_RUNNING:
                state.update(state="running", stage="读取物料资料")
                _save(path, state)
                return True
            # A queued job waiting on a different process is still alive.
            if time.time()-state["updated"] > 15:
                _save(path,state)
        time.sleep(.5)


def _update(path, **changes):
    with _allocation_lock(path.parent):
        state = _read(path)
        require(state and state["state"] in ("queued","running"), "导出已中断，请重新导出。")
        _save(path, {**state, **changes})


def _authorized(db,user,version):
    row = one(db, """select role from account where name=? and enabled=1
                     and credential_version=?""", user["name"], version)
    if row and user["name"].startswith("iam:") and row["role"] in ("reader","reviewer"):
        from iam_auth import active_employee
        if active_employee(db,user["name"],include_legacy=True):
            return user["role"]=="reviewer"
        return False
    return bool(row and row["role"]==user["role"] and row["role"] in ("reader","reviewer"))


def _produce(path, database, user, version, code, scope, options):
    last, previous = 0, ""

    def progress(stage, count=0):
        nonlocal last, previous
        now = time.monotonic()
        if previous!=stage or now-last >= 1:
            _update(path,stage=stage,count=count)
            last, previous = now,stage

    try:
        if not _claim(path):
            return
        with closing(connect(database)) as db:
            db.execute("begin")
            require(_authorized(db,user,version), "当前账号权限已变更，请重新登录。")
            item, suppliers = {"code": ""}, []
            if code:
                from product_bom import supplement
                item = one(db,"select code,description from item where code=?",code) or supplement(db,code,scope)
                require(item, "料号已变更，请刷新查询结果。")
                suppliers = dossier_sources(db,code,scope)
            with file_set(db,user) as files:
                issues = []
                dossier_package(db,item,suppliers,issues,scope,files=files,progress=progress,
                                release_snapshot=db.rollback,**options)
                db.rollback()
                db.execute("begin")
                require(_authorized(db,user,version), "当前账号权限已变更，请重新登录。")
                progress("核对下载文件")
                files.publish(len(issues),credential_version=version)
                _update(path,state="ready",batch=files.key)
    except Exception as exc:
        _log.exception("Unable to create dossier %s",path.name)
        try:
            _update(path,state="failed",error=str(exc) if isinstance(exc,Problem)
                    else "资料生成失败，请重试。若仍未成功，请联系管理员。")
        except (OSError,Problem):
            _log.warning("Export %s is no longer available",path.name)


def _pending(path,state):
    response = jsonify(job=path.name,state=state["state"],stage=state["stage"],count=state["count"])
    response.headers["Cache-Control"] = "private, no-store"
    return response,202


def start(database, code, scope, options):
    root = _directory()
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    version = session.get("credential_version",1)
    user = {k:g.user[k] for k in ("name","role")}
    owner = _key(user,version)
    query = hashlib.sha256(js([code,scope,options]).encode()).hexdigest()
    with _allocation_lock(root):
        _purge(root)
        jobs = list(_active(root))
        mine = [(p,s) for p,s in jobs if s["owner"]==owner]
        for path,state in mine:
            if state["query"]==query:
                return _pending(path,state)
        if len(mine)>=2 or len(jobs)>=MAX_PENDING:
            return jsonify(error="导出任务较多，请等待当前任务完成后重试。"),429,{"Retry-After":"15"}
        path = root / secrets.token_hex(16)
        path.mkdir(mode=0o700)
        state = dict(owner=owner,query=query,created=time.time(),state="queued",stage="等待导出",count=0)
        _save(path,state)
        try:
            _POOL.submit(_produce,path,database,user,version,code,scope,options)
        except RuntimeError:
            _save(path,{**state,"state":"failed"})
            return jsonify(error="暂时无法启动导出，请稍后重试。"),503
    return _pending(path,state)


def register(app,employee):
    @app.get("/api/item-exports/<ident>")
    def item_export_status(ident):
        if not employee():
            return jsonify(error="仅员工可下载物料明细及报告"),403
        root = _directory()
        expired = (jsonify(error="下载任务已过期或不可用，请重新导出。"),404)
        if not _ID.fullmatch(ident) or not root.is_dir():
            return expired
        path = root / ident
        with _allocation_lock(root):
            state = None if path.is_symlink() else _read(path)
        if not state or state["owner"]!=_key(g.user,session.get("credential_version",1)):
            return expired
        if state["state"]=="failed":
            return jsonify(error=state.get("error","导出已中断，请重新导出。")),409
        if state["state"]!="ready":
            return _pending(path,state)
        _,record = owned_batch(state["batch"])
        if not record:
            return expired
        return manifest_response(state["batch"],record)
