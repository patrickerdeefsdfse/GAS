"""Separate browser entry points without changing the original IAM cookie or ERP routes."""
import os

from flask import current_app, has_request_context, jsonify, request
from flask.sessions import SecureCookieSessionInterface

from erp_response import LEGACY, matches_path


def _supplier_entry():
    # Gunicorn is loopback-only. ProxyFix preserves the upstream socket peer
    # separately from the external user's address in X-Forwarded-For.
    if not has_request_context() or request.headers.get("X-GPM-Entry-Port") != "7442":
        return False
    peer = request.environ.get("werkzeug.proxy_fix.orig", {}).get("REMOTE_ADDR", request.remote_addr)
    return (peer in ("127.0.0.1", "::1")
            and request.host.lower() in ("gpm.megmeet.com", "gpm.megmeet.com:7442"))


def portal_mode():
    if _supplier_entry():
        return "supplier"
    return "employee" if current_app.config["GPM_SPLIT_PORTS"] else None


class _SupplierSession(SecureCookieSessionInterface):
    # Same host means the browser sends both cookies to both ports. A separate
    # salt also prevents a renamed cookie from validating on the other entry.
    salt = "gpm-supplier-session-v1"

    def get_cookie_name(self, app):
        return "gpm_supplier_session"


class _EntrySessions(SecureCookieSessionInterface):
    supplier = _SupplierSession()

    def get_cookie_name(self, app):
        return self.supplier.get_cookie_name(app) if _supplier_entry() else super().get_cookie_name(app)

    def get_signing_serializer(self, app):
        if _supplier_entry():
            return self.supplier.get_signing_serializer(app)
        return super().get_signing_serializer(app)


def register_portals(app):
    split = os.environ.get("ENV_GPM_SPLIT_PORTS", "0")
    if split not in ("0", "1"):
        raise RuntimeError("ENV_GPM_SPLIT_PORTS 须为 0 或 1")
    app.config["GPM_SPLIT_PORTS"] = split == "1"
    app.session_interface = _EntrySessions()


def check_entry():
    """Run before IAM, service token and ERP handlers, including legacy URLs."""
    port = request.headers.get("X-GPM-Entry-Port", "")
    if (port == "7442" or request.host.endswith(":7442")) and not _supplier_entry():
        return jsonify(error="供应商入口配置不一致，请联系管理员"), 421
    mode = portal_mode()
    if mode == "supplier" and (request.blueprint in ("iam", "erp_v2")
            or matches_path(request.path, LEGACY + ("/api/iam", "/api/erp", "/api/erp-console", "/api/mcp", "/mcp"))):
        return jsonify(error="供应商入口不提供此服务"), 403
    if mode == "employee" and matches_path(request.path, ("/api/supplier-access",)):
        return jsonify(error="请从供应商入口激活账号或重置密码"), 403


def role_allowed(role):
    mode = portal_mode()
    if mode == "supplier":
        return role == "supplier"
    if mode == "employee":
        # Existing integration and read-only service accounts retain their API access.
        return role in ("reviewer", "reader", "integration")
    return True
