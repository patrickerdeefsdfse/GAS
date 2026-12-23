"""Short-lived, employee-owned download sets. Business originals are never pruned here."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time

from flask import g, jsonify, send_file, url_for

from core import require
from files import attachment_root

LIFETIME = 30 * 60
# The browser spaces requests 750 ms apart. Allow for background-tab throttling
# while keeping an absolute limit even if an old tab keeps asking for extensions.
SECONDS_PER_FILE = 2
_ID = re.compile(r"[0-9a-f]{32}")
_TYPES = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
    ".json": "application/json",
}


def _root(db):
    configured = os.environ.get("ENV_EXPORT_DIR")
    base = Path(configured) if configured else attachment_root(db).parent / "exports"
    return base / "employee-downloads-v1"


def _purge(root):
    # New exports live in a private directory unrelated to uploaded originals.
    # Only remove our own expired entries, including interrupted generations.
    now = time.time()
    for entry in root.iterdir():
        if not _ID.fullmatch(entry.name) or entry.is_symlink():
            continue
        try:
            if entry.stat().st_mtime + LIFETIME <= now:
                shutil.rmtree(entry)
        except OSError:
            continue  # Another worker may already have cleaned up this entry.


class EmployeeFiles:
    def __init__(self, root, user):
        self.key = secrets.token_hex(16)
        self.path = root / self.key
        self.path.mkdir(mode=0o700)
        self.owner = user["name"]
        self.role = user["role"]
        self.items = []
        self.used = set()

    def writestr(self, name, data):
        """Return the actual flat filename so workbook references stay accurate."""
        if isinstance(data, str):
            data = data.encode("utf-8")
        suffix = Path(name).suffix.lower()
        require(suffix in _TYPES, "该资料无法单独下载，请联系管理员。")
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", name[:-len(suffix)]).strip(" .")
        stem = stem.encode("utf-8")[:205].decode("utf-8", "ignore") or "资料"
        filename = stem + suffix
        index = len(self.items)
        while filename.casefold() in self.used:
            index += 1
            filename = f"{stem}-{index}{suffix}"
        self.used.add(filename.casefold())
        position = len(self.items)
        with (self.path / str(position)).open("xb") as out:
            size = out.write(data)
        self.items.append(dict(name=filename, size=size, position=position))
        return filename

    def response(self, warnings=0):
        require(self.items, "暂无可下载的资料。")
        expires = int(time.time()) + LIFETIME
        record = dict(owner=self.owner, role=self.role, expires=expires, items=self.items,
                      limit=expires + (SECONDS_PER_FILE * len(self.items) if len(self.items)>1 else 0))
        # A directory is not accessible as an export before every file is ready.
        with (self.path / "index.json").open("x", encoding="utf-8") as out:
            json.dump(record, out, ensure_ascii=False)
        files = [dict(name=r["name"], size=r["size"], url=url_for("employee_download",
                      batch=self.key, position=r["position"], filename=r["name"]))
                 for r in sorted(self.items, key=lambda x:not x["name"].lower().endswith((".xlsx",".xls")))]
        reply = jsonify(files=files, warnings=warnings, expires=expires, lease=_lease(self.key, record))
        reply.headers["Cache-Control"] = "private, no-store"
        return reply


@contextmanager
def file_set(db, user):
    root = _root(db)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _purge(root)
    files = EmployeeFiles(root, user)
    try:
        yield files
    except BaseException:
        shutil.rmtree(files.path, ignore_errors=True)
        raise
    if not (files.path / "index.json").is_file():
        shutil.rmtree(files.path, ignore_errors=True)


def _lease(batch, record):
    return dict(seconds=max(0, int(record["expires"] - time.time())),
                batch=batch if record["expires"] < record["limit"] else None)


def register(app, employee):
    def unavailable():
        return jsonify(error="下载链接已失效或资料不可用，请重新导出。"), 404

    def owned_batch(batch):
        if not _ID.fullmatch(batch):
            return None, None
        folder = _root(g.db) / batch
        try:
            record = json.loads((folder / "index.json").read_text(encoding="utf-8"))
            if record["owner"] != g.user["name"] or record["role"] != g.user["role"]:
                return None, None
            if record["expires"] <= time.time():
                shutil.rmtree(folder, ignore_errors=True)
                return None, None
            return folder, record
        except (OSError, ValueError, KeyError, TypeError):
            return None, None

    @app.post("/api/employee-downloads/<batch>/renew")
    def renew_employee_download(batch):
        if not employee():
            return jsonify(error="仅员工可下载这些资料"), 403
        folder, record = owned_batch(batch)
        if not record or "limit" not in record:
            return unavailable()
        # A paused batch never renews. Atomic replacement also refreshes the
        # directory timestamp used by _purge without touching any originals.
        expires = min(record["limit"], int(time.time()) + LIFETIME)
        if expires > record["expires"]:
            record["expires"] = expires
            temp = folder / (secrets.token_hex(16) + ".tmp")
            try:
                with temp.open("x", encoding="utf-8") as out:
                    json.dump(record, out, ensure_ascii=False)
                temp.replace(folder / "index.json")
            finally:
                temp.unlink(missing_ok=True)
        reply = jsonify(expires=record["expires"], lease=_lease(batch, record))
        reply.headers["Cache-Control"] = "private, no-store"
        return reply

    @app.get("/api/employee-downloads/<batch>/<int:position>/<filename>")
    def employee_download(batch, position, filename):
        if not employee():
            return jsonify(error="仅员工可下载这些资料"), 403
        folder, record = owned_batch(batch)
        if not record:
            return unavailable()
        try:
            entry = record["items"][position]
            path = folder / str(position)
            if entry["name"] != filename or entry["size"] != path.stat().st_size:
                return unavailable()
            response = send_file(path.resolve(), as_attachment=True, download_name=filename,
                                 mimetype=_TYPES[Path(filename).suffix.lower()], etag=False,
                                 conditional=False, max_age=0)
        except (OSError, ValueError, IndexError, KeyError, TypeError):
            return unavailable()
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
