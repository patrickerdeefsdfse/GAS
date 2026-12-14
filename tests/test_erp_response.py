"""Verify the common envelope at the ERP HTTP boundary, including framework errors."""
import os
from unittest.mock import patch

from app import app_for
from test_workflows import DatabaseCase


class ErpResponseTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict(os.environ, {"ENV_ERP_V1_AUTH":"direct", "ENV_AUTH_MODE":"local",
                                      "ENV_ERP_TOKEN_CONFIG_FILE":""}):
            self.http = app_for(self.database).test_client(use_cookies=False)

    def envelope(self, response, status):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.mimetype, "application/json")
        body = response.get_json()
        self.assertEqual(set(body), {"STATUSCODE", "MESSAGE", "DATA"})
        self.assertEqual(body["STATUSCODE"], status)
        self.assertTrue(body["MESSAGE"])
        self.assertTrue(response.headers.get("X-Request-ID"))
        return body

    def test_versioned_and_legacy_routing_errors_keep_status_and_allow(self):
        for path in ("/Authentication/GetToken", "/SyncService/SyncPart", "/api/erp/v2/token"):
            with self.subTest(path=path):
                reply = self.http.get(path)
                self.assertIsNone(self.envelope(reply, 405)["DATA"])
                self.assertIn("POST", reply.headers["Allow"])
        for path in ("/SyncService/unknown", "/api/erp/v1/missing", "/api/erp/v2/missing"):
            self.assertIsNone(self.envelope(self.http.post(path, json={}), 404)["DATA"])
        reply = self.http.post("/SyncService/SyncPart", json={"REQUESTS":[]},
                               headers={"Origin":"https://example.test"})
        self.assertIsNone(self.envelope(reply,403)["DATA"])

    def test_native_data_preserved_on_success_and_business_refusal(self):
        batch = {"batch_id":"DEMO-ENVELOPE","records":[{"item":"I-DEMO","description":"Example"}]}
        pushed = self.envelope(self.http.post("/api/erp/v1/batches/items",json=batch), 200)
        self.assertEqual(pushed["MESSAGE"], "请求成功")
        self.assertEqual(pushed["DATA"]["status"], "PROCESSED")
        read = self.http.get("/api/erp/v1/batches/items?batch_id=DEMO-ENVELOPE",
                             headers={"X-ERP-Response-Format":"native"})
        self.assertEqual(read.get_json(), pushed["DATA"])
        denied = self.envelope(self.http.post("/api/erp/v1/control/purchase",
                                               json={"supplier":"UNKNOWN-ENVELOPE"}), 404)
        self.assertFalse(denied["DATA"]["allowed"])
        self.assertIn("供应商", denied["MESSAGE"])
        self.assertEqual(self.http.get("/health").get_json()["status"], "ok")
        self.assertNotIn("STATUSCODE", self.http.get("/api/overview").get_json())
