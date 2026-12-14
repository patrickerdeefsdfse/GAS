"""Check the visible ERP trial data through the real v1 routes in isolation."""

import os
import secrets
from contextlib import closing
from datetime import date, timedelta
from unittest.mock import patch

from app import account, app_for
from core import connect, rows
from erp_demo import DEFAULT_NAMESPACE, KINDS, PREVIEW_SUPPLIER, demo_batches
from test_workflows import DatabaseCase, HEADERS


class ErpDemoTest(DatabaseCase):
    def test_demo_bom_order_receipts_and_supplier_tasks(self):
        with patch.dict(os.environ, {"ENV_AUTH_MODE": "iam_supplier", "ENV_HTTPS": "0"}):
            app = app_for(self.database)
        app.config["TESTING"] = True
        password = secrets.token_urlsafe(18)
        with closing(connect(self.database)) as db, db:
            account(db, "erp-demo-fixture", password, "integration")
            account(db, PREVIEW_SUPPLIER, password, "supplier", PREVIEW_SUPPLIER)

        erp = app.test_client()
        logged_in = erp.post("/api/login", json={"name": "erp-demo-fixture", "password": password}, headers=HEADERS)
        self.assertEqual(logged_in.status_code, 200)
        batches = demo_batches()
        self.assertEqual(tuple(batches), KINDS)
        for kind, request in batches.items():
            route = f"/api/erp/v1/batches/{kind}"
            sent = erp.post(route, json=request, headers=HEADERS)
            self.assertEqual(sent.status_code, 200, sent.get_json())
            receipt = sent.get_json()["DATA"]
            self.assertEqual(receipt["status"], "PROCESSED", receipt)
            recalled = erp.get(route, query_string={"batch_id": request["batch_id"]})
            self.assertEqual(recalled.get_json()["DATA"], receipt)
            self.assertEqual(erp.post(route, json=request, headers=HEADERS).get_json()["DATA"], receipt)

        self.assertEqual([row["status"] for row in receipt["rows"]], ["OPEN", "OPEN", "SKIPPED", "SKIPPED", "OPEN"])
        self.assertEqual(receipt["rows"][0]["task"], receipt["rows"][-1]["task"])
        with closing(connect(self.database)) as db:
            tasks = rows(db,"select supplier,item from task order by item")
            bom_items = rows(db,"select item from bom order by item")
        self.assertEqual([row["supplier"] for row in tasks], [PREVIEW_SUPPLIER] * 2)
        self.assertEqual([row["item"] for row in bom_items], [row["item"] for row in batches["items"]["records"]])

        order = batches["orders"]["records"][0]
        query = {key: order[key] for key in ("item", "supplier", "mpn", "brand")}
        status = erp.get("/api/erp/v1/certifications", query_string=query).get_json()["DATA"]["sources"][0]
        self.assertEqual(status["workflow_state"], "AWAITING_RECEIPT")
        self.assertEqual(date.fromisoformat(status["due_on"]) - date.fromisoformat(status["issued_on"]), timedelta(days=15))

        vendor = app.test_client()
        supplier_login = vendor.post("/api/login", json={"name": PREVIEW_SUPPLIER, "password": password, "entry": "supplier"},
                                     headers=HEADERS)
        self.assertEqual(supplier_login.status_code, 200)
        visible = vendor.get("/api/overview").get_json()
        self.assertEqual(len(visible["tasks"]), 2)
        self.assertTrue(all(row["supplier"] == PREVIEW_SUPPLIER for row in visible["tasks"]))

    def test_namespaced_examples_are_safe_to_reuse(self):
        self.assertNotEqual(demo_batches()["orders"]["batch_id"], demo_batches("QA-SECOND-TRY")["orders"]["batch_id"])
        self.assertTrue(demo_batches()["orders"]["batch_id"].startswith(DEFAULT_NAMESPACE))
        with self.assertRaises(ValueError):
            demo_batches("ERP-FORMAL")
