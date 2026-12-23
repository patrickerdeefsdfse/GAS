"""Keep immutable weighing evidence per item certification, including prior uploads."""
import hashlib
import io
import re
import struct
import unicodedata
import zlib

from flask import g, jsonify, request, send_file

from core import Problem, audit, one, require
from history import utc_now


MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 25_000_000
FORMATS = {"jpg":"JPEG", "jpeg":"JPEG", "png":"PNG", "webp":"WEBP"}
_META = "version,sha,filename,byte_size as size,uploaded_at"
_INVALID = "请上传可正常打开、格式与扩展名一致的单张称重照片。"
_DAMAGED = "物料称重照片与存档摘要不一致，请联系管理员。"


def photo(db, task_id):
    """Metadata only. Caller must already have authorized this task."""
    return one(db, f"""select {_META} from task_weighing_photo
                    where task_id=? order by version desc limit 1""", task_id)


def _original(db, task_id, sha=None):
    where = "task_id=?" if sha is None else "task_id=? and sha=?"
    args = (task_id,) if sha is None else (task_id, sha)
    return one(db, f"""select {_META},content,mime from task_weighing_photo
                    where {where} order by version desc limit 1""", *args)


def _intact(row):
    return len(row["content"]) == row["size"] and hashlib.sha256(row["content"]).hexdigest() == row["sha"]


def require_photo(db, task_id):
    """Verify the current bytes inside the same transaction that archives the submission."""
    row = _original(db, task_id)
    require(row, "请上传物料称重照片后再提交认证。")
    require(_intact(row), _DAMAGED)
    return {k:v for k,v in row.items() if k not in ("content","mime")}


def _image(upload):
    name = (upload.filename or "").strip()
    require(0 < len(name) <= 220 and not any(c in '/\\:' or unicodedata.category(c).startswith("C") for c in name),
            "请使用有效的称重照片文件名。")
    stem, _, suffix = name.rpartition(".")
    kind = FORMATS.get(suffix.lower())
    content = upload.stream.read(MAX_BYTES + 1)
    require(stem.strip(". ") and kind and 0 < len(content) <= MAX_BYTES,
            "请上传不超过 10 MB 的 JPG、PNG 或 WebP 称重照片。")
    validate_still_image(content, kind, _INVALID)
    return name, "image/" + kind.lower(), content


def validate_still_image(content, kind, invalid):
    from PIL import Image

    # Verify the container and fully decode pixels. Never rewrite the audit original.
    try:
        with Image.open(io.BytesIO(content), formats=[kind]) as image:
            require(image.width * image.height <= MAX_PIXELS, "照片像素过高，请压缩至 2500 万像素以内。")
            require(image.format == kind and getattr(image, "n_frames", 1) == 1 and not getattr(image, "is_animated", False), invalid)
            image.verify()
        with Image.open(io.BytesIO(content), formats=[kind]) as image:
            image.load()
    except Problem:
        raise
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError, IndexError, RuntimeError,
            struct.error, zlib.error, Image.DecompressionBombError):
        raise Problem(invalid) from None


def _task(task_id):
    from portal import task_for
    task = task_for(g.db, task_id, g.user) if 0 < task_id < 2**63 else None
    return task if task and task["item"] and task["kind"] != "环保调查" else None


def register(app, employee):
    @app.post("/api/tasks/<int:task_id>/weighing-photo")
    def upload_weighing_photo(task_id):
        if g.user["role"] != "supplier" or not g.user["supplier"]:
            return jsonify(error="仅供应商可上传物料称重照片。"),403
        task = _task(task_id)
        if not task:
            return jsonify(error="任务不存在"),404
        require(task["received"] and task["state"] == "OPEN", "仅已签收且待提交的物料认证任务可上传称重照片。")
        g.db.commit()
        uploads = request.files.getlist("file")
        require(request.mimetype == "multipart/form-data" and len(uploads) == 1 and not request.form,
                "请选择一张物料称重照片。")
        filename, mime, content = _image(uploads[0])
        digest = hashlib.sha256(content).hexdigest()
        # Decode outside the writer transaction. Check ownership and state again
        # under the same lock used by task_submit and task_edit.
        g.db.execute("begin immediate")
        task = _task(task_id)
        if not task:
            return jsonify(error="任务不存在"),404
        require(task["received"] and task["state"] == "OPEN", "仅已签收且待提交的物料认证任务可上传称重照片。")
        previous = photo(g.db, task_id)
        if previous and previous["sha"] == digest and previous["filename"] == filename:
            require_photo(g.db, task_id)
            return jsonify(weighing_photo=previous)
        version = previous["version"] + 1 if previous else 1
        g.db.execute("""insert into task_weighing_photo
                     (task_id,version,sha,filename,mime,byte_size,content,actor,uploaded_at)
                     values(?,?,?,?,?,?,?,?,?)""",
                     (task_id,version,digest,filename,mime,len(content),content,g.user["name"],utc_now()))
        audit(g.db, g.user["name"], "上传物料称重照片",
              dict(task_id=task_id, version=version, sha=digest, size=len(content)))
        return jsonify(weighing_photo=photo(g.db, task_id))

    @app.get("/api/tasks/<int:task_id>/weighing-photo")
    def download_weighing_photo(task_id):
        if not employee() and not (g.user["role"] == "supplier" and g.user["supplier"]):
            return jsonify(error="仅公司员工和任务所属供应商可下载称重照片。"),403
        digests = request.args.getlist("sha")
        if not _task(task_id) or (digests and (len(digests) != 1 or not re.fullmatch(r"[0-9a-f]{64}",digests[0]))):
            return jsonify(error="物料称重照片不存在。"),404
        row = _original(g.db, task_id, digests[0] if digests else None)
        if not row:
            return jsonify(error="物料称重照片不存在。"),404
        if not _intact(row):
            return jsonify(error=_DAMAGED),409
        return send_file(io.BytesIO(row["content"]), mimetype=row["mime"],
                         as_attachment=True, download_name=row["filename"])
