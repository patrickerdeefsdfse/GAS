"""ERP v1 accepts direct calls independently of browser sessions and caller IP."""
import base64
import json
import os
import secrets
from pathlib import Path
from contextlib import closing
from werkzeug.security import generate_password_hash
from unittest.mock import patch

from app import app_for
from core import connect, one
from erp_demo import demo_batches
from test_workflows import DatabaseCase, HEADERS


BASE = "/api/erp/v1"
CALLER_IPS = ("192.0.2.11", "198.51.100.12", "2001:db8::15")
ITEMS = BASE + "/batches/items"
FORMAL_ITEM = {
    "batch_id": "ERP-DIRECT-ITEMS",
    "records": [{"item": "DIRECT-LIVE-PART", "description": "测试正式料号"}],
}


def authenticated_erp_client(database, extra=None):
    filename = Path(os.environ["ENV_SECRET_FILE"]).with_name("erp-client-test.json")
    password = secrets.token_urlsafe(20)
    filename.write_text(json.dumps({"username":"test-erp", "password_hash":generate_password_hash(password, method="pbkdf2:sha256:1000"),
                                    "signing_key":base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")}), encoding="utf-8")
    settings = {"ENV_AUTH_MODE":"iam_supplier","ENV_ERP_V1_AUTH":"direct","ENV_ERP_TOKEN_CONFIG_FILE":str(filename), **(extra or {})}
    with patch.dict(os.environ,settings):
        client = app_for(database).test_client(use_cookies=False)
    login = client.post("/Authentication/GetToken",json={"UserName":"test-erp","PassWord":password})
    assert login.status_code == 200
    client.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + login.json["DATA"]
    return client


class ErpDirectTest(DatabaseCase):
    def app_client(self):
        return authenticated_erp_client(self.database, {"ENV_HTTPS":"1", "ENV_TRUST_PROXY":"1"})

    def request(self, client, method, route, *, source=CALLER_IPS[0], headers=None, **kwargs):
        headers = dict(headers or {})
        if source is not None:
            headers["X-Forwarded-For"] = source
        return client.open(route, method=method, base_url="https://localhost",
                           environ_overrides={"REMOTE_ADDR": "127.0.0.1"}, headers=headers, **kwargs)

    def test_direct_demo_batches_receive_replay_and_query_without_a_session(self):
        client = self.app_client()
        batches = demo_batches()
        for kind, payload in batches.items():
            route = f"{BASE}/batches/{kind}"
            received = self.request(client, "POST", route, json=payload)
            self.assertEqual(received.status_code, 200, received.json)
            self.assertNotIn("Set-Cookie", received.headers)
            receipt = received.json["DATA"]
            self.assertEqual(receipt["status"], "PROCESSED")
            retrieved = self.request(client, "GET", route, query_string={"batch_id": payload["batch_id"]})
            self.assertEqual(retrieved.json, received.json)
            self.assertEqual(self.request(client, "POST", route, json=payload).json, received.json)

        order = batches["orders"]["records"][0]
        query = {key: order[key] for key in ("item", "supplier", "mpn", "brand")}
        status = self.request(client, "GET", BASE + "/certifications", query_string=query)
        self.assertEqual(status.status_code, 200, status.json)
        self.assertEqual(status.json["DATA"]["sources"][0]["workflow_state"], "AWAITING_RECEIPT")
        control = self.request(client, "POST", BASE + "/control/purchase", json={"supplier": order["supplier"]})
        self.assertTrue(control.json["DATA"]["allowed"])

        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select count(*) as n from erp_batch")["n"], len(batches))
            request_log = one(db, "select actor,role,peer from request_log where request_id=?",
                              received.headers["X-Request-ID"])
            self.assertEqual(request_log["role"], "integration")
            self.assertEqual(request_log["peer"], CALLER_IPS[0])
            self.assertEqual(request_log["actor"], "erp-token")
            self.assertIsNotNone(one(db, "select id from audit where actor=? and action=?",
                                     request_log["actor"], "ERP 批次处理"))

    def test_distinct_ipv4_and_ipv6_callers_can_write_and_read_without_source_grants(self):
        client = self.app_client()
        qa_items = demo_batches()["items"]
        other_formal_item = {"batch_id": "ERP-DIRECT-MORE-ITEMS",
                             "records": [{"item": "DIRECT-OTHER-PART", "description": "测试另一正式料号"}]}
        expected_peers = {}
        for source, payload in zip(CALLER_IPS, (qa_items, FORMAL_ITEM, other_formal_item)):
            with self.subTest(source=source):
                sent = self.request(client, "POST", ITEMS, source=source, json=payload)
                self.assertEqual(sent.status_code, 200, sent.json)
                self.assertEqual(sent.json["DATA"]["status"], "PROCESSED")
                self.assertNotIn("Set-Cookie", sent.headers)
                viewed = self.request(client, "GET", ITEMS, source=CALLER_IPS[-1],
                                      query_string={"batch_id": payload["batch_id"]})
                self.assertEqual(viewed.json, sent.json)
                self.assertNotIn("Set-Cookie", viewed.headers)
                expected_peers[sent.headers["X-Request-ID"]] = source

        no_forwarded_peer = self.request(client, "GET", ITEMS, source=None,
                                         query_string={"batch_id": FORMAL_ITEM["batch_id"]})
        self.assertEqual(no_forwarded_peer.status_code, 200, no_forwarded_peer.json)
        with closing(connect(self.database)) as db:
            for request_id, source in expected_peers.items():
                record = one(db, "select actor,peer from request_log where request_id=?", request_id)
                self.assertEqual(record, {"actor": "erp-token", "peer": source})

    def test_browser_mutations_and_non_erp_routes_are_still_protected(self):
        anonymous = self.app_client()
        self.assertEqual(self.request(anonymous, "GET", "/api/overview").status_code, 401)
        self.assertEqual(self.request(anonymous, "POST", "/api/control/purchase", json={}, headers=HEADERS).status_code, 401)
        self.assertEqual(self.request(anonymous, "POST", "/api/login", json={}).status_code, 403)
        for browser_header in ({"Origin": "https://gas.example.test"}, {"Sec-Fetch-Site": "same-origin"}):
            denied = self.request(anonymous, "POST", ITEMS, json=FORMAL_ITEM, headers=browser_header)
            self.assertEqual(denied.status_code, 403, denied.json)
            self.assertTrue(denied.headers.get("X-Request-ID"))
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select count(*) as n from erp_batch")["n"], 0)

    def test_direct_posts_require_json_objects_and_methods_stay_correct(self):
        client = self.app_client()
        for content_type, data in (("text/plain", "{}"), ("application/json", "{"), ("application/json", "[]")):
            with self.subTest(data=data):
                result = self.request(client, "POST", ITEMS, content_type=content_type, data=data)
                self.assertEqual(result.status_code, 400, result.json)
        self.assertEqual(self.request(client, "POST", BASE + "/certifications", json={}).status_code, 405)
        self.assertEqual(self.request(client, "GET", BASE + "/missing").status_code, 404)
