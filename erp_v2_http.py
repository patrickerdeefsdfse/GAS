"""Bearer-only HTTP interface for ERP v2. Each accepted write has a durable batch receipt."""
from flask import Blueprint, g, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from core import Problem, connect
from erp_legacy import MAX_REQUEST_BYTES, payload_from
from erp_token import TOKEN_V2_AUDIENCE, issue_response, reject_authorization


def register_erp_v2(app, database, config):
    from erp_v2 import ERPConflict, RESOURCES, query_certifications, receipt, submit

    bp = Blueprint("erp_v2", __name__, url_prefix="/api/erp/v2")

    @bp.before_request
    def authorize():
        if "Origin" in request.headers or "Sec-Fetch-Site" in request.headers:
            return jsonify(error="ERP 接口仅接受服务端调用"), 403
        if request.endpoint == "erp_v2.token":
            return
        if config is None:
            return jsonify(error="ERP v2 凭据尚未配置"), 503
        status = config.authorization_status(request.headers.get("Authorization", ""), audience=TOKEN_V2_AUDIENCE)
        if status != "accepted":
            return reject_authorization(status, legacy=False)
        g.user = {"name": "erp-v2", "role": "integration", "supplier": ""}
        if request.method == "POST":
            if request.mimetype != "application/json":
                return jsonify(error="请使用 application/json"), 415
            if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
                return jsonify(error="请求内容超过 12 MiB"), 413
            try:
                raw = request.stream.read(MAX_REQUEST_BYTES + 1)
                if len(raw) > MAX_REQUEST_BYTES:
                    raise RequestEntityTooLarge()
                _, g.erp_data, _ = payload_from(raw)
            except RequestEntityTooLarge:
                return jsonify(error="请求内容超过 12 MiB"), 413
            except Problem:
                return jsonify(error="请发送有效的 UTF-8 JSON 对象，字段名不可重复"), 400

    def connection(*, write=False):
        g.db = connect(database)
        g.db.execute("begin immediate" if write else "begin")
        return g.db

    @bp.post("/token")
    def token():
        return issue_response(database, config, bool(config), v2=True)

    def push(resource):
        try:
            return jsonify(submit(connection(write=True), resource, g.erp_data, g.user))
        except ERPConflict as error:
            return jsonify(error=str(error)), 409

    for resource in RESOURCES:
        bp.add_url_rule("/" + resource, endpoint="push_" + resource, view_func=push,
                        defaults={"resource": resource}, methods=["POST"])

    @bp.get("/receipts")
    def get_receipt():
        if set(request.args) != {"resource", "batch_id"} or any(len(values) != 1 for _, values in request.args.lists()):
            return jsonify(error="请各提供一个 resource 和 batch_id"), 400
        value = receipt(connection(), request.args["resource"], request.args["batch_id"])
        if value is None:
            return jsonify(error="未找到该接口的批次回执"), 404
        return jsonify(value)

    @bp.post("/certifications/query")
    def certifications():
        return jsonify(query_certifications(connection(), g.erp_data))

    app.register_blueprint(bp)
