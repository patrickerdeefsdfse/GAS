"""Keep immutable weighing evidence per item certification, including prior uploads."""
import hashlib
import io
import re
import struct
import threading
import unicodedata
import zlib

from flask import current_app, g, jsonify, request, send_file

from core import Problem, audit, one, require
from history import utc_now
from monitoring import request_id


# Suggestion attachments use the original strict decoder below. Only task
# photos may be converted, before assigning a version and its immutable SHA.
MAX_PIXELS = 25_000_000
FORMATS = {"jpg":"JPEG", "jpeg":"JPEG", "png":"PNG", "webp":"WEBP"}
_PHOTO_BYTES = 30 * 1024 * 1024
_PHOTO_PIXELS = 64_000_000
_PHOTO_EDGE = 3200
_STORE_LIMIT = 10 * 1024 * 1024
_CONVERT_AT = 2 * 1024 * 1024
_SUFFIXES = {"JPEG":"jpg", "PNG":"png", "WEBP":"webp"}
_INPUT_EXTENSIONS = set(FORMATS) | {"jfif","jpe","heic","heif","avif","bmp","tiff","tif","gif"}
# Limit the number of simultaneous full-resolution decodes per web worker.
_DECODER = threading.BoundedSemaphore(1)
_META = "version,sha,filename,byte_size as size,uploaded_at"
_INVALID = "无法读取这张照片，请用看图软件打开后另存为 JPG 或 PNG 再上传。"
_UNSUPPORTED = "请上传常见图片格式的称重照片，可另存为 JPG 或 PNG 后重试。"
_MULTIPLE = "请上传单张静态称重照片，暂不支持动图或多页图片。"
_OVERSIZE = "照片像素过高，请缩小至 6400 万像素以内。"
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


def _open_photo(content):
    from PIL import Image

    stream = io.BytesIO(content)
    if content[4:8] == b"ftyp":
        from pillow_heif import HeifImageFile, get_file_mimetype
        mime = get_file_mimetype(content)
        require(not mime.endswith("-sequence"), _MULTIPLE)
        if mime in ("image/heic", "image/heif"):
            # Do not register a process-wide opener for unrelated uploads.
            return HeifImageFile(stream)
    return Image.open(stream, formats=("JPEG","PNG","WEBP","GIF","BMP","TIFF","AVIF"))


def _check_photo(image):
    require(0 < image.width * image.height <= _PHOTO_PIXELS, _OVERSIZE)
    require(image.format != "MPO" and not getattr(image, "is_animated", False)
            and getattr(image, "n_frames", 1) == 1, _MULTIPLE)


def _jpeg(image):
    from PIL import Image, ImageOps

    # Direct RGB conversion clips 16-bit scanner samples above 255 to white.
    if image.mode.startswith("I;16"):
        with image.convert("I") as samples:
            samples.thumbnail((_PHOTO_EDGE, _PHOTO_EDGE), Image.Resampling.LANCZOS)
            with samples.point(lambda value: value / 257 + 0.5).convert("L") as gray:
                return _jpeg(gray)
    # Transpose the pixels before dropping EXIF. Never crop the item or reading.
    image.thumbnail((_PHOTO_EDGE, _PHOTO_EDGE), Image.Resampling.LANCZOS)
    ImageOps.exif_transpose(image, in_place=True)
    if image.has_transparency_data:
        with image.convert("RGBA") as rgba:
            rgb = Image.new("RGB", image.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
    else:
        rgb = image.convert("RGB")
    with rgb:
        rgb.info.clear()
        for quality in (92, 85, 78):
            out = io.BytesIO()
            rgb.save(out, format="JPEG", quality=quality)
            if out.tell() <= _STORE_LIMIT:
                return out.getvalue()
    raise Problem(_OVERSIZE)


def _prepare(content):
    from PIL import Image

    try:
        with _open_photo(content) as image:
            _check_photo(image)
            if image.format == "PNG":
                # PNG verifies chunk integrity separately from decoding pixels.
                with _open_photo(content) as verifier:
                    verifier.verify()
            kind = image.format
            large = max(image.size) > _PHOTO_EDGE
            if large and kind == "JPEG":
                longest = max(image.size)
                target = tuple((n * _PHOTO_EDGE + longest - 1) // longest for n in image.size)
                image.draft("RGB", target)
            image.load()
            _check_photo(image)
            if kind not in _SUFFIXES or large or len(content) > _CONVERT_AT:
                encoded = _jpeg(image)
                if kind not in _SUFFIXES or large or len(encoded) < len(content):
                    return "JPEG", encoded
            return kind, content
    except Problem:
        raise
    except Image.DecompressionBombError:
        raise Problem(_OVERSIZE) from None
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError, IndexError, RuntimeError,
            TypeError, KeyError, struct.error, zlib.error) as exc:
        # Record only a diagnostic class, never filenames, image bytes or EXIF.
        current_app.logger.info("Photo decode failed (%s), request_id=%s", type(exc).__name__, request_id())
        raise Problem(_INVALID) from None


def _image(upload):
    name = (upload.filename or "").strip()
    require(0 < len(name) <= 220 and not any(c in '/\\:' or unicodedata.category(c).startswith("C") for c in name),
            "请使用有效的称重照片文件名。")
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    require(stem.strip(". ") and (not dot or suffix.lower() in _INPUT_EXTENSIONS), _UNSUPPORTED)
    require(_DECODER.acquire(timeout=8), "照片正在处理中，请稍后重试。")
    try:
        raw = upload.stream.read(_PHOTO_BYTES + 1)
        require(0 < len(raw) <= _PHOTO_BYTES, "请上传不超过 30 MB 的单张称重照片。")
        kind, content = _prepare(raw)
    finally:
        _DECODER.release()
    filename = name if FORMATS.get(suffix.lower()) == kind else stem[:215] + "." + _SUFFIXES[kind]
    return filename, "image/" + kind.lower(), content, content is not raw or filename != name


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
        filename, mime, content, adjusted = _image(uploads[0])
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
            return jsonify(weighing_photo=previous, photo_adjusted=adjusted)
        version = previous["version"] + 1 if previous else 1
        g.db.execute("""insert into task_weighing_photo
                     (task_id,version,sha,filename,mime,byte_size,content,actor,uploaded_at)
                     values(?,?,?,?,?,?,?,?,?)""",
                     (task_id,version,digest,filename,mime,len(content),content,g.user["name"],utc_now()))
        audit(g.db, g.user["name"], "上传物料称重照片",
              dict(task_id=task_id, version=version, sha=digest, size=len(content), server_adjusted=adjusted))
        return jsonify(weighing_photo=photo(g.db, task_id), photo_adjusted=adjusted)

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
