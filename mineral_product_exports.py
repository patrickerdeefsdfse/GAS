"""Staff-owned product workbooks, visible to all web workers through the export directory."""
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError
from contextlib import closing
import json
import logging
import re
import secrets
import sqlite3
import time

from flask import abort, g, jsonify, request, send_file, url_for

from core import Problem, connect, js, require
from employee_downloads import _allocation_lock, _purge, _reserve, _root, LIFETIME, MAX_BATCH_BYTES
from mineral_bom import product_rows, product_workbook, resolve_bom
from mineral_survey import _text


_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mineral-export")
_log = logging.getLogger(__name__)


def _directory(db):
    return _root(db).parent / "mineral-products-v1"


def _create(db, user):
    root = _directory(db)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _allocation_lock(root):
        _purge(root)
        _reserve(root, user["name"])
        path = root / secrets.token_hex(16)
        path.mkdir(mode=0o700)
        (path / "owner").write_text(user["name"], "utf-8")
        (path / "role").write_text(user["role"], "utf-8")
    return path


def _produce(database, path, project, bom, started):
    def large():
        if not started.done():
            started.set_result("pending")

    try:
        # The worker must not retain the web request or its connection.
        with closing(connect(database)) as db:
            db.execute("begin")
            tables = product_rows(db, project, bom, on_large=large)
        data = product_workbook(*tables)
        require(len(data) <= MAX_BATCH_BYTES, "清单过大，请分子件导出")
        (path / "product.xlsx").write_bytes(data)
        status = dict(state="ready", error="")
    except Exception as error:
        _log.exception("Product workbook generation failed")
        status = dict(state="failed", error=str(error) if isinstance(error, Problem)
                      else "产品清单生成失败，请重新导出或联系管理员")
    # Publish the completion marker only after the entire file has closed.
    try:
        (path / "index.tmp").write_text(js(status), "utf-8")
        (path / "index.tmp").replace(path / "index.json")
        if not started.done():
            started.set_result(status["state"])
    except OSError:
        _log.exception("Cannot publish product workbook status")
        if not started.done():
            started.set_exception(Problem("导出暂存目录不可用，请联系管理员"))


def _status(ident):
    if not re.fullmatch("[0-9a-f]{32}", ident):
        abort(404)
    path = _directory(g.db) / ident
    try:
        if (path.is_symlink() or path.stat().st_mtime + LIFETIME <= time.time()
                or (path / "owner").read_text("utf-8") != g.user["name"]
                or (path / "role").read_text("utf-8") != g.user["role"]):
            abort(404)
        index = path / "index.json"
        if not index.is_file():
            return dict(state="pending", error="")
        return json.loads(index.read_text("utf-8"))
    except FileNotFoundError:
        abort(404)


def _response(ident, status, code=200):
    url = url_for("mineral_product_download", ident=ident) if status["state"] == "ready" else ""
    response = jsonify(id=ident, download_url=url, **status)
    response.headers["Cache-Control"] = "private, no-store"
    return response, code


def _download(ident):
    if _status(ident)["state"] != "ready":
        abort(404)
    response = send_file(_directory(g.db) / ident / "product.xlsx", as_attachment=True,
                         download_name="产品冶炼厂清单.xlsx", conditional=False)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _start(params, direct=False):
    project = _text(params.get("project", ""), "项目", 500, optional=True)
    bom = _text(params.get("bom", ""), "BOM", 500)
    project, bom = resolve_bom(g.db, project, bom)
    database = (g.db.execute("pragma database_list").fetchone()[2]
                if isinstance(g.db, sqlite3.Connection) else g.db.url)
    path = _create(g.db, g.user)
    started = Future()
    _workers.submit(_produce, database, path, project, bom, started)
    try:
        state = started.result(timeout=3)
    except TimeoutError:
        state = "pending"
    if state == "pending":
        return _response(path.name, dict(state="pending", error=""), 202)
    if direct and state == "ready":
        return _download(path.name)
    return _response(path.name, _status(path.name))


def register_product_exports(app, staff):
    @app.post("/api/minerals/product-exports")
    def mineral_product_start():
        staff()
        return _start(request.get_json())

    @app.get("/api/minerals/product-exports/<ident>")
    def mineral_product_status(ident):
        staff()
        return _response(ident, _status(ident))

    @app.get("/api/minerals/product-exports/<ident>.xlsx")
    def mineral_product_download(ident):
        staff()
        return _download(ident)

    @app.get("/api/minerals/product.xlsx")
    def mineral_product_excel():
        staff()
        return _start(request.args, direct=True)
