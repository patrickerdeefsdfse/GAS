"""Browser uploads through the authorized IP-guard path. No local decryption."""
import base64
import json
import re

from flask import jsonify, request

from core import Problem, require

UI_ORIGIN = "https://gpm.megmeet.com:7443"
TSD = b"%TSD-Header-###%"
TSD_MESSAGE = ("服务器收到的仍是公司加密文件，IP-guard 尚未放行可读内容。"
               "请联系 IT 核对本机和 GPM 上传地址的解密授权，生效后重新上传原文件。")
_NATIVE = frozenset({
    "stage_material_pdf", "preview_supplier_report", "mineral_upload", "mineral_resource_upload",
    "mineral_unavailable", "mineral_dispute", "mineral_import_suppliers", "mineral_suppliers_preview",
    "rd_import",
})
# Routes that also accept legacy JSON. Only these fields may refer to a file.
_FIELDS = {
    ("update_admin", "announcement"): "new_attachments",
    ("update_admin", "survey"): "new_attachments",
    ("action", "survey_reply"): "attachments",
    ("action", "template"): "blank_original",
    ("preview_customer_headers", None): "data",
    ("import_components", None): "data",
    ("report_comparison", "compare"): "official_pdf",
}


def _operation():
    args = request.view_args or {}
    return request.endpoint, args.get("action") or args.get("operation") or args.get("mode")


def upload_route():
    key = _operation()
    return key[0] in _NATIVE or key in _FIELDS or key == ("update_admin", "chemical_import")


def _from_ui():
    return (request.host.lower() in ("gpm.megmeet.com", "gpm.megmeet.com:443")
            and request.headers.get("Origin") == UI_ORIGIN)


def preflight():
    if not _from_ui() or request.headers.get("Access-Control-Request-Method") != "POST":
        return "", 403
    headers = {h.strip().lower() for h in request.headers.get("Access-Control-Request-Headers", "").split(",")}
    if "x-workbench" not in headers or not headers <= {"x-workbench", "content-type"}:
        return "", 403
    return "", 204


def upload_headers(response):
    # Never enable credentialed CORS for any general-purpose JSON or download API.
    if not _from_ui():
        return
    if request.endpoint == "uploads_ready" and request.method == "GET":
        response.headers["Access-Control-Allow-Origin"] = UI_ORIGIN
    elif upload_route():
        if request.method == "OPTIONS" and response.status_code == 204:
            response.headers["Access-Control-Allow-Methods"] = "POST"
            response.headers["Access-Control-Allow-Headers"] = "X-Workbench, Content-Type"
            response.headers["Access-Control-Max-Age"] = "600"
        elif request.method != "POST" or request.mimetype != "multipart/form-data":
            return
        response.headers["Access-Control-Allow-Origin"] = UI_ORIGIN
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Access-Control-Expose-Headers"] = "X-Request-ID"
    else:
        return
    response.vary.add("Origin")


def check_upload():
    """Inspect only after session checks. Rewind, leaving format and size checks to the owner."""
    files = request.files.getlist("file")
    require(not set(request.files) - {"file"}, "上传文件请使用 file 字段")
    if "filename" in request.args or "size" in request.args:
        names, sizes = request.args.getlist("filename"), request.args.getlist("size")
        require(len(files) == len(names) == len(sizes), "请核对上传文件名称与大小")
        for upload, name, size in zip(files, names, sizes):
            require(name and upload.filename in (name, name.replace('"', "%22")),
                    "上传地址与所选文件名称不一致，请重新选择")
            require(re.fullmatch(r"[1-9][0-9]{0,15}", size), "上传地址的文件大小无效")
    for upload in files:
        marker = upload.stream.read(len(TSD))
        upload.stream.seek(0)
        if marker == TSD:
            return jsonify(code="company_encrypted_upload", upload_format="tsd", error=TSD_MESSAGE), 422


def upload_payload():
    """Reattach actual multipart bytes at known fields for existing, validated domain decoders."""
    if request.mimetype != "multipart/form-data":
        return request.get_json()
    field = _FIELDS.get(_operation())
    parts = request.form.getlist("payload")
    files = request.files.getlist("file")
    require(field and files and set(request.form) == {"payload"} and len(parts) == 1, "文件或上传参数不完整")
    try:
        data = json.loads(parts[0])
    except (ValueError, RecursionError):
        raise Problem("上传参数格式无效") from None
    require(isinstance(data, dict), "上传参数须为对象")
    if field in ("attachments", "new_attachments"):
        targets = data.get(field)
        key = "data"
    elif field == "blank_original":
        targets, key = [data.get(field)], "data"
    else:
        targets, key = [data], field
    require(isinstance(targets, list) and len(targets) == len(files), "附件数量与上传参数不一致")
    remaining = 24 * 1024 * 1024
    for index, (target, upload) in enumerate(zip(targets, files)):
        marker = target.get(key) if isinstance(target, dict) else None
        require(marker == {"__gpm_file__": index} and type(marker["__gpm_file__"]) is int,
                "附件与上传参数不匹配")
        if "filename" in target:
            require(target["filename"] == upload.filename, "附件名称与上传文件不一致")
        raw = upload.stream.read(remaining + 1)
        require(0 < len(raw) <= remaining, "附件不能为空，每次上传总量限 24 MB")
        remaining -= len(raw)
        # Only reconstruct the legacy representation inside this request, after gateway processing.
        target[key] = base64.b64encode(raw).decode("ascii")
    return data
