"""Short-lived, employee-owned download sets. Business originals are never pruned here."""
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import time

from flask import g, jsonify, send_file, url_for, session

from core import require
from files import MAX_REPORT_BYTES, attachment_root, evidence_bytes

LIFETIME = 30 * 60
# The browser spaces requests 750 ms apart. Allow for background-tab throttling
# while keeping an absolute limit even if an old tab keeps asking for extensions.
SECONDS_PER_FILE = 2
MAX_ACTIVE_PER_EMPLOYEE = 20
MAX_TEMP_BYTES = 1024 * 1024 * 1024
MAX_BATCH_BYTES = 64 * 1024 * 1024
MAX_BATCH_FILES = 20000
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


@contextmanager
def _allocation_lock(root):
    """Coordinate short reservations and index replacements across workers."""
    with (root / ".allocation.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield  # Closing this descriptor releases the lock.


def _reserve(root, owner):
    # An in-flight batch counts at its full allowance until its index is published.
    # This avoids holding a global lock while generating Excel or reading reports.
    used = active = 0
    for entry in root.iterdir():
        if not _ID.fullmatch(entry.name) or entry.is_symlink() or not entry.is_dir():
            continue
        try:
            marker = entry / "owner"
            index = entry / "index.json"
            if marker.is_file():
                active += marker.read_text("utf-8") == owner
            elif index.is_file():  # Still-valid downloads created before this upgrade.
                active += json.loads(index.read_text("utf-8")).get("owner") == owner
            if not index.is_file():
                used += MAX_BATCH_BYTES
            else:
                used += sum(p.stat().st_size for p in entry.iterdir() if p.is_file())
        except FileNotFoundError:
            continue  # A failed or expired export is being removed.
        except (ValueError, OSError):
            used += MAX_BATCH_BYTES
    require(active < MAX_ACTIVE_PER_EMPLOYEE, "当前有效的下载批次已达上限，请使用已有下载链接，或待链接过期后重新导出。")
    require(used + MAX_BATCH_BYTES <= MAX_TEMP_BYTES and shutil.disk_usage(root).free >= 2 * MAX_BATCH_BYTES,
            "下载暂存空间不足，请稍后再试或联系管理员。")


class EmployeeFiles:
    def __init__(self, root, user):
        self.key = secrets.token_hex(16)
        self.path = root / self.key
        self.path.mkdir(mode=0o700)
        self.owner = user["name"]
        self.role = user["role"]
        self.items = []
        self.used = set()
        self.staged_bytes = 0

    def _name(self, name):
        require(len(self.items) < MAX_BATCH_FILES, "单次下载文件数过多，请缩小范围后分批导出。")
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
        return filename

    def _stage(self, key, data):
        self.staged_bytes += len(data)
        require(self.staged_bytes <= MAX_BATCH_BYTES, "单次导出的清单过大，请缩小范围后分批导出。")
        with (self.path / key).open("xb") as out:
            out.write(data)

    def writestr(self, name, data):
        """Return the actual flat filename so workbook references stay accurate."""
        if isinstance(data, str):
            data = data.encode("utf-8")
        filename = self._name(name)
        position = len(self.items)
        self._stage(str(position), data)
        self.items.append(dict(name=filename, size=len(data), position=position))
        return filename

    @contextmanager
    def workbook(self, name):
        """Write an XLSX directly to its reserved position. No in-memory copy."""
        filename = self._name(name)
        position = len(self.items)
        path = self.path / str(position)
        with path.open("xb") as output:
            yield output
        size = path.stat().st_size
        self.staged_bytes += size
        require(self.staged_bytes <= MAX_BATCH_BYTES, "单次导出的清单过大，请缩小范围后分批导出。")
        self.items.append(dict(name=filename, size=size, position=position))

    def original(self, name, sha, size, evidence_id=None):
        """Reference only an original already verified for this export's scope."""
        require(re.fullmatch("[0-9a-f]{64}", sha or "") and name.lower().endswith(".pdf")
                and 0 < size <= MAX_REPORT_BYTES, "报告原件无法下载，请联系管理员。")
        filename = self._name(name)
        self.items.append(dict(name=filename, size=size, position=len(self.items), sha=sha, evidence_id=evidence_id))
        return filename

    def publish(self, warnings=0, credential_version=None):
        require(self.items, "暂无可下载的资料。")
        expires = int(time.time()) + LIFETIME
        record = dict(owner=self.owner, role=self.role, expires=expires, items=self.items,
                      limit=expires + (SECONDS_PER_FILE * len(self.items) if len(self.items)>1 else 0))
        record.update(warnings=warnings, credential_version=credential_version)
        # A directory is not accessible as an export before every file is ready.
        self._stage("index.tmp", json.dumps(record, ensure_ascii=False).encode("utf-8"))
        with _allocation_lock(self.path.parent):
            (self.path / "index.tmp").replace(self.path / "index.json")
        return record

    def response(self, warnings=0):
        return manifest_response(self.key, self.publish(warnings))


def manifest_response(batch, record):
    files = [dict(name=r["name"], size=r["size"], url=url_for("employee_download",
                  batch=batch, position=r["position"], filename=r["name"]))
             for r in sorted(record["items"], key=lambda x:not x["name"].lower().endswith((".xlsx",".xls")))]
    reply = jsonify(files=files, warnings=record.get("warnings",0), expires=record["expires"], lease=_lease(batch, record))
    reply.headers["Cache-Control"] = "private, no-store"
    return reply


@contextmanager
def file_set(db, user):
    root = _root(db)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _allocation_lock(root):
        _purge(root)
        _reserve(root, user["name"])
        files = EmployeeFiles(root, user)
        try:
            files._stage("owner", files.owner.encode("utf-8"))
        except BaseException:
            shutil.rmtree(files.path, ignore_errors=True)
            raise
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


def _original(db, entry):
    """Return the same verified open stream. Legacy inline PDFs stay in the DB."""
    digest, size = entry["sha"], entry["size"]
    if not re.fullmatch("[0-9a-f]{64}", digest) or not 0 < size <= MAX_REPORT_BYTES:
        raise ValueError("报告索引无效")
    eid = entry.get("evidence_id")
    if eid is not None:
        row = db.execute("select sha,length(data) from evidence where id=?", (eid,)).fetchone()
        if not row or row[0] != digest:
            raise ValueError("报告原件已变更")
        if row[1]:
            if row[1] != size:
                raise ValueError("报告原件大小不符")
            return BytesIO(evidence_bytes(db, eid))
    path = attachment_root(db) / digest[:2] / (digest + ".pdf")
    stream = path.open("rb")
    try:
        if os.fstat(stream.fileno()).st_size != size or hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("报告原件摘要不一致")
        stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise


def owned_batch(batch):
    if not _ID.fullmatch(batch):
        return None, None
    folder = _root(g.db) / batch
    try:
        record = json.loads((folder / "index.json").read_text(encoding="utf-8"))
        if record["owner"] != g.user["name"] or record["role"] != g.user["role"]:
            return None, None
        if record.get("credential_version") not in (None,session.get("credential_version",1)):
            return None, None
        if record["expires"] <= time.time():
            shutil.rmtree(folder, ignore_errors=True)
            return None, None
        return folder, record
    except (OSError, ValueError, KeyError, TypeError):
        return None, None

def register(app, employee):
    def unavailable():
        return jsonify(error="下载链接已失效或资料不可用，请重新导出。"), 404

    @app.post("/api/employee-downloads/<batch>/renew")
    def renew_employee_download(batch):
        if not employee():
            return jsonify(error="仅员工可下载这些资料"), 403
        try:
            with _allocation_lock(_root(g.db)):
                return renew(batch)
        except OSError:
            return unavailable()

    def renew(batch):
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
        stream = None
        try:
            entry = record["items"][position]
            if entry["name"] != filename:
                return unavailable()
            if "sha" in entry:
                stream = _original(g.db, entry)
                source = stream
            else:
                source = (folder / str(position)).resolve()
                if entry["size"] != source.stat().st_size:
                    return unavailable()
            response = send_file(source, as_attachment=True, download_name=filename,
                                 mimetype=_TYPES[Path(filename).suffix.lower()], etag=False,
                                 conditional=False, max_age=0)
            response.content_length = entry["size"]
        except (OSError, ValueError, IndexError, KeyError, TypeError):
            if stream is not None:
                stream.close()
            return unavailable()
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
