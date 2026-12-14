"""Public ERP response contract. HTTP status and protocol headers stay on the response."""
from flask import current_app, request

from erp_legacy import wrapper


VERSIONED = ("/api/erp/v1", "/api/erp/v2")
LEGACY = ("/Authentication/GetToken", "/SyncService")
HTTP_MESSAGES = {
    400: "请求报文无效",
    401: "身份验证失败",
    403: "没有调用权限",
    404: "未找到该 ERP 接口或记录",
    405: "请求方法不正确，请核对接口要求",
    409: "请求与当前业务状态冲突",
    413: "请求内容过大",
    415: "请使用 application/json",
    429: "请求过于频繁，请稍后重试",
    500: "服务暂时无法处理请求，请联系管理员",
    502: "环保服务暂时无法连接",
    503: "环保服务暂时不可用",
    504: "环保服务响应超时",
}


def matches_path(path, roots):
    return any(path == root or path.startswith(root + "/") for root in roots)


def format_erp_response(response):
    path = request.path
    versioned = matches_path(path, VERSIONED)
    if not versioned and not matches_path(path, LEGACY):
        return response
    status = response.status_code
    if status < 200 or status in (204, 205) or 300 <= status < 400:
        return response
    if versioned:
        response.vary.add("X-ERP-Response-Format")
        if request.headers.get("X-ERP-Response-Format", "").lower() == "native":
            return response
    data = response.get_json(silent=True) if response.is_json else None
    if isinstance(data, dict) and set(data) == {"STATUSCODE", "MESSAGE", "DATA"}:
        return response
    message = "请求成功"
    if status >= 400:
        message = HTTP_MESSAGES.get(status, "请求处理失败")
        if isinstance(data, dict):
            if isinstance(data.get("error"), str) and data["error"]:
                message = data["error"]
            elif data.get("allowed") is False:
                message = "采购或承诺操作未获放行"
            data = {k: v for k, v in data.items() if k not in ("error", "request_id")} or None
    elif request.endpoint == "erp_v2.token" and isinstance(data, dict):
        data = data["access_token"]
    response.set_data(current_app.json.dumps(wrapper(data, status, message)))
    response.mimetype = "application/json"
    return response
