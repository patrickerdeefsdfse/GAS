"""Legacy ERP token exchange, integration-only authorization and private monitoring."""

import base64
import hashlib
import hmac
import json
import os
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app import app_for
from core import connect, one, rows
from erp_token import NAME_IDENTIFIER, TOKEN_AUDIENCE, TOKEN_LIFETIME, TOKEN_PATH
from test_workflows import DatabaseCase


SYNTHETIC_USER = "SYNTHETIC-ERP-TOKEN"
SYNTHETIC_PASSWORD = "SYNTHETIC-ONLY-TOKEN-PASSWORD"
SYNTHETIC_KEY = b"synthetic-only-test-signing-key!!"
LOGIN = {"UserName": SYNTHETIC_USER, "PassWord": SYNTHETIC_PASSWORD}
SYNC_PATH = "/SyncService/SyncSupplier"
RESULT_PATH = "/SyncService/GetSyncResult"
SYNC_REQUEST = {"MESSAGE_HEADER": {"MESSAGE_ID": "QA-SYNTHETIC-TOKEN"}, "REQUESTS": [
    {"CODE": "QA-SYNTHETIC-TOKEN-SUPPLIER", "NAME": "测试", "STATUS": "1"}]}
STATUS_REQUEST = {"API_NAME": "SyncSupplier", "MESSAGE_ID": "QA-SYNTHETIC-TOKEN"}


def decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encode(value):
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def sign(header, claims):
    encoded = ".".join(encode(json.dumps(value).encode("utf-8")) for value in (header, claims))
    signature = hmac.digest(SYNTHETIC_KEY, encoded.encode("ascii"), hashlib.sha256)
    return encoded + "." + encode(signature)


class LegacyErpTokenTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.token_file = Path(os.environ["ENV_SECRET_FILE"]).with_name("erp-token-fixture.json")
        self.token_file.write_text(json.dumps({
            "username": SYNTHETIC_USER,
            "password_hash": generate_password_hash(SYNTHETIC_PASSWORD, method="pbkdf2:sha256:1000"),
            "signing_key": base64.urlsafe_b64encode(SYNTHETIC_KEY).decode("ascii"),
        }), encoding="utf-8")
        self.machine = self.client(str(self.token_file))

    def client(self, filename="", mode="direct"):
        with patch.dict(os.environ, {"ENV_ERP_V1_AUTH": mode, "ENV_ERP_TOKEN_CONFIG_FILE": filename,
                                    "ENV_AUTH_MODE": "iam_supplier", "ENV_HTTPS": "1"}):
            return app_for(self.database).test_client(use_cookies=False)

    def post_token(self, body=LOGIN):
        return self.machine.post(TOKEN_PATH, json=body)

    def bearer(self, headers=None):
        token = self.post_token()
        self.assertEqual(token.status_code, 200, token.json and token.json.get("STATUSCODE"))
        return token, {**(headers or {}), "Authorization": "Bearer " + token.json["DATA"]}

    def test_token_contract_and_sync_receipt_with_private_monitoring(self):
        response, credentials = self.bearer()
        self.assertEqual((response.json["STATUSCODE"], response.json["MESSAGE"]), (200, "请求成功"))
        self.assertEqual(set(response.json), {"STATUSCODE", "MESSAGE", "DATA"})
        token = response.json["DATA"]
        header, payload, signature = token.split(".")
        self.assertEqual(json.loads(decode(header)), {"alg": "HS256", "typ": "JWT"})
        self.assertTrue(hmac.compare_digest(hmac.digest(SYNTHETIC_KEY, (header + "." + payload).encode(), hashlib.sha256),
                                            decode(signature)))
        claims = json.loads(decode(payload))
        self.assertEqual(claims["aud"], TOKEN_AUDIENCE)
        self.assertTrue(claims["sub"] == SYNTHETIC_USER and claims[NAME_IDENTIFIER] == SYNTHETIC_USER)
        self.assertEqual((claims["nbf"], claims["exp"] - claims["iat"]), (claims["iat"], TOKEN_LIFETIME))
        sync = self.machine.post(SYNC_PATH, json=SYNC_REQUEST, headers=credentials)
        self.assertEqual(sync.json, {"STATUSCODE": 200, "MESSAGE": "成功", "DATA": ""})
        self.assertEqual(self.machine.post(SYNC_PATH, json=SYNC_REQUEST, headers=credentials).json, sync.json)
        receipt = self.machine.post(RESULT_PATH, json=STATUS_REQUEST, headers=credentials)
        self.assertEqual(receipt.json["DATA"]["TOTAL_STATUS"], 1)
        self.assertEqual(self.machine.post(RESULT_PATH, json=STATUS_REQUEST).json, receipt.json)
        refused = self.machine.post(RESULT_PATH, json=STATUS_REQUEST, headers={"Authorization": "Bearer x"})
        self.assertEqual(refused.status_code, 401)
        with closing(connect(self.database)) as database:
            for item in (response, sync, receipt, refused):
                self.assertNotIn("Set-Cookie", item.headers)
                self.assertEqual(item.headers["Cache-Control"], "no-store")
                log = one(database, "select actor,role,status,path from request_log where request_id=?",
                          item.headers["X-Request-ID"])
                expected = ("未登录", "anonymous") if item is refused else ("erp-legacy-token", "integration")
                self.assertEqual((log["actor"], log["role"], log["status"]), (*expected, item.status_code))
            self.assertIsNotNone(one(database, "select id from audit where action=? and actor=?",
                                     "ERP 旧协议接收", "erp-legacy-token"))
            self.assertEqual(one(database, "select count(*) as n from erp_legacy_message")["n"], 1)
            logs = str(rows(database, "select * from request_log")) + str(rows(database, "select * from audit"))
            self.assertFalse(any(secret in logs for secret in (SYNTHETIC_USER, SYNTHETIC_PASSWORD, token)))

    def test_wrong_or_missing_credentials_and_invalid_request_body(self):
        for body in ({}, {"UserName": SYNTHETIC_USER}, {"PassWord": SYNTHETIC_PASSWORD},
                     {"UserName": SYNTHETIC_USER, "Password": SYNTHETIC_PASSWORD},
                     {**LOGIN, "UserName": "SYNTHETIC-WRONG-NAME"},
                     {**LOGIN, "PassWord": "SYNTHETIC-WRONG-PASSWORD"}):
            response = self.post_token(body)
            self.assertEqual((response.status_code, response.json),
                             (401, {"STATUSCODE": 401, "MESSAGE": "ERP 账号或密码错误", "DATA": None}))
        for invalid in (b"[]", b"{", b'{"PassWord":"a","PassWord":"b"}'):
            self.assertEqual(self.machine.post(TOKEN_PATH, data=invalid, content_type="application/json").status_code, 400)
        self.assertEqual(self.machine.post(TOKEN_PATH, data=b"{}", content_type="text/plain").status_code, 400)
        self.assertEqual(self.machine.post(TOKEN_PATH, data=b" " * 8193, content_type="application/json").status_code, 413)
        self.assertEqual(self.machine.get(TOKEN_PATH).status_code, 405)

    def test_tampered_expired_or_mismatched_tokens_cannot_change_business_data(self):
        issued, credentials = self.bearer()
        token = issued.json["DATA"]
        source_header, source_claims, signature = token.split(".")
        claims = json.loads(decode(source_claims))
        jwt_header = {"alg": "HS256", "typ": "JWT"}
        tampered = source_header + "." + encode(json.dumps({**claims, "sub":"modified"}).encode()) + "." + signature
        bad_tokens = ["Basic 123", "Bearer", "", "Bearer \u4e0d\u9002\u7528", "Bearer " + tampered,
                      "Bearer " + sign(jwt_header, {**claims, "aud": "other-service"}),
                      "Bearer " + sign({"alg": "none", "typ": "JWT"}, claims)]
        for bad in bad_tokens:
            rejected = self.machine.post(SYNC_PATH, json=SYNC_REQUEST, headers={"Authorization": bad})
            self.assertEqual((rejected.status_code, rejected.json["STATUSCODE"], rejected.json["DATA"]), (401, 401, None))
            self.assertNotIn("expired", rejected.headers)
        with patch("erp_token.time.time", return_value=claims["exp"]):
            expired = self.machine.post(SYNC_PATH, json=SYNC_REQUEST, headers=credentials)
        self.assertEqual((expired.status_code, expired.headers.get("expired")), (401, "true"))
        with closing(connect(self.database)) as database:
            self.assertEqual(one(database, "select count(*) as n from erp_legacy_message")["n"], 0)
            self.assertEqual(one(database, "select count(*) as n from supplier_master")["n"], 0)

    def test_token_scope_and_existing_direct_routes(self):
        _, credentials = self.bearer()
        for address in ("/api/overview", "/api/erp-console/legacy", "/api/material?material=QA-TOKEN-VERIFY"):
            self.assertEqual(self.machine.get(address, headers=credentials).status_code, 401)
        for address in (TOKEN_PATH, SYNC_PATH):
            browser = self.machine.post(address, json=LOGIN, headers={"Origin": "https://browser.example.test"})
            self.assertEqual(browser.status_code, 403)
        self.assertEqual(self.machine.post(SYNC_PATH, json=SYNC_REQUEST).status_code, 200)
        self.assertEqual(self.machine.post(RESULT_PATH, json=STATUS_REQUEST).json["DATA"]["TOTAL_STATUS"], 1)
        self.assertEqual(self.machine.get("/api/erp/v1/certifications?item=QA-TOKEN&supplier=QA-NONE").status_code, 200)

    def test_native_batch_retries_and_receipts_span_both_authorization_modes(self):
        _, bearer = self.bearer()
        route = "/api/erp/v1/batches/items"
        for label, sender, reader, actor in (("DIRECT", {}, bearer, "erp-direct"), ("TOKEN", bearer, {}, "erp-token")):
            batch = {"batch_id": "QA-AUTH-" + label, "records": [{"item": "QA-" + label, "description": "fixture"}]}
            posted = self.machine.post(route, json=batch, headers=sender)
            self.assertEqual((posted.status_code, posted.json["status"]), (200, "PROCESSED"))
            query = self.machine.get(route, query_string={"batch_id": batch["batch_id"]}, headers=reader)
            retry = self.machine.post(route, json=batch, headers=reader)
            self.assertEqual((query.status_code, retry.status_code), (200, 200))
            self.assertEqual(query.json, posted.json)
            self.assertEqual(retry.json, posted.json)
            with closing(connect(self.database)) as db:
                log = one(db, "select actor from request_log where request_id=?", posted.headers["X-Request-ID"])
                self.assertEqual(log["actor"], actor)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select count(*) as n from erp_batch")["n"], 2)
            self.assertEqual(one(db, "select count(*) as n from audit where action='ERP 批次处理'")["n"], 2)

    def test_native_explicit_invalid_or_expired_authorization_rejects_before_processing(self):
        issued, bearer = self.bearer()
        expires = json.loads(decode(issued.json["DATA"].split(".")[1]))["exp"]
        route = "/api/erp/v1/batches/items"
        batch = {"batch_id": "QA-REJECT", "records": [{"item": "QA-REJECT", "description": "fixture"}]}
        for value in ("", "Basic bad", "Bearer invalid"):
            denied = self.machine.post(route, json=batch, headers={"Authorization": value})
            self.assertEqual((denied.status_code, denied.json), (401, {"error": "令牌无效或已过期"}))
            self.assertEqual(denied.headers.get("WWW-Authenticate"), "Bearer")
            self.assertNotIn("expired", denied.headers)
        with patch("erp_token.time.time", return_value=expires):
            expired = self.machine.get(route, query_string={"batch_id": batch["batch_id"]}, headers=bearer)
        self.assertEqual((expired.status_code, expired.headers.get("expired")), (401, "true"))
        self.assertEqual(self.machine.get(route, query_string={"batch_id": batch["batch_id"]}).status_code, 404)

    def test_disabled_or_unreadable_configuration_preserves_direct_integration(self):
        off = self.client()
        self.assertEqual(off.post(TOKEN_PATH, json=LOGIN).status_code, 404)
        self.assertEqual(off.post(SYNC_PATH, json=SYNC_REQUEST).status_code, 200)
        unavailable = self.client(str(self.token_file.with_name("missing-fixture.json")))
        self.assertEqual(unavailable.post(TOKEN_PATH, json=LOGIN).status_code, 503)
        self.assertEqual(unavailable.post(RESULT_PATH, json=STATUS_REQUEST).status_code, 200)
        self.assertEqual(unavailable.post(RESULT_PATH, json=STATUS_REQUEST, headers={"Authorization": "Bearer x"}).status_code, 401)
        native = "/api/erp/v1/certifications?item=QA-TOKEN&supplier=QA-NONE"
        self.assertEqual(unavailable.get(native).status_code, 200)
        self.assertEqual(unavailable.get(native, headers={"Authorization": "Bearer x"}).status_code, 401)
        session_mode = self.client(str(self.token_file), mode="session")
        self.assertEqual(session_mode.post(TOKEN_PATH, json=LOGIN).status_code, 404)

    def test_limit_uses_peer_and_applies_only_to_invalid_token_exchange(self):
        wrong = {**LOGIN, "PassWord": "SYNTHETIC-FAILED-ATTEMPT"}
        for _ in range(12):
            self.assertEqual(self.post_token(wrong).status_code, 401)
        limited = self.post_token()
        self.assertEqual((limited.status_code, limited.headers.get("Retry-After")), (429, "60"))
        self.assertEqual(self.machine.post(SYNC_PATH, json=SYNC_REQUEST).status_code, 200)
        self.assertEqual(self.machine.post(TOKEN_PATH, json=LOGIN,
                                          environ_overrides={"REMOTE_ADDR": "198.51.100.5"}).status_code, 200)
