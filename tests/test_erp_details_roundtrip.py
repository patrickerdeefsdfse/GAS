"""ERP reference details stay aligned with versioned business records."""

from contextlib import closing
from unittest.mock import patch

from app import app_for
from core import connect, one
from test_workflows import DatabaseCase


BASE = "/api/erp/v1"
ITEM = "QA-ITEM-MAIN"
SUPPLIER = "QA-SUPPLIER"
PARENT = "QA-ITEM-PARENT"
ALTERNATIVE = "QA-ITEM-ALT"
LOCATION = {"project": "QA-PROJECT", "bom": "QA-BOM"}
SOURCE = {"item": ITEM, "supplier": SUPPLIER, "mpn": "M-001", "brand": "Test Brand"}


class ErpDetailsRoundTripTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_AUTH_MODE": "iam_supplier", "ENV_ERP_V1_AUTH": "direct"}):
            self.client = app_for(self.database).test_client(use_cookies=False)

    def send(self, kind, batch_id, *records):
        response = self.client.post(f"{BASE}/batches/{kind}", json={"batch_id": batch_id, "records": list(records)})
        self.assertEqual(response.status_code, 200, response.json)
        self.assertNotIn("Set-Cookie", response.headers)
        return response.json

    def find(self, kind, key, status=200):
        response = self.client.get(f"{BASE}/reference/{kind}", query_string=key)
        self.assertEqual(response.status_code, status, response.json)
        self.assertNotIn("Set-Cookie", response.headers)
        if status == 200:
            self.assertEqual(response.json["kind"], kind)
            self.assertTrue(response.json["updated_at"])
            return response.json["record"]

    def seed_bom_items(self):
        records = [{"item": item, "description": "ERP test item"} for item in (ITEM, PARENT, ALTERNATIVE)]
        self.assertEqual(self.send("items", "QA-ITEMS", *records)["status"], "PROCESSED")

    def test_invalid_text_row_does_not_block_other_rows_or_prevent_replay(self):
        records = [
            {"item":"QA-NUL","description":"NUL\x00 in text"},
            {"item":"QA-SURROGATE","description":"unpaired \ud800"},
            {"item":"QA-GOOD","description":"测试合格物料"},
        ]
        result=self.send("items","QA-MIXED-TEXT",*records)
        self.assertEqual(result["status"],"PARTIAL")
        self.assertEqual([row["status"] for row in result["rows"]],["ERROR","ERROR","APPLIED"])
        self.assertEqual(self.send("items","QA-MIXED-TEXT",*records),result)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select code,description from item"),{"code":"QA-GOOD","description":"测试合格物料"})

    def test_overflowing_number_is_a_row_error_and_valid_rows_are_replayable(self):
        payload = b'''{"batch_id":"QA-MIXED-NUMBER","records":[
            {"item":"QA-TOO-LARGE","description":"Overflow","details":{"quantity":1e99999}},
            {"item":"QA-NORMAL","description":"Valid item"}
        ]}'''
        route = f"{BASE}/batches/items"
        result = self.client.post(route, data=payload, content_type="application/json")
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual(result.json["status"], "PARTIAL")
        self.assertEqual([row["status"] for row in result.json["rows"]], ["ERROR", "APPLIED"])
        replay = self.client.post(route, data=payload, content_type="application/json")
        self.assertEqual(replay.json, result.json)
        self.find("items", {"item":"QA-TOO-LARGE"}, 404)
        self.assertEqual(self.find("items", {"item":"QA-NORMAL"})["description"], "Valid item")

    def test_item_details_merge_and_supply_records_require_an_exact_key(self):
        initial = {"item": ITEM, "description": "Initial name",
                   "details": {"english_name": "Test Part", "category_code": "0007", "revision": "01"}}
        self.send("items", "QA-ITEM-INITIAL", initial)
        self.send("items", "QA-ITEM-UPDATE", {"item": ITEM, "description": "Current name", "details": {"revision": "02"}})
        self.send("items", "QA-ITEM-WITHOUT-DETAILS", {"item": ITEM, "description": "Newest name"})
        self.assertEqual(self.find("items", {"item": ITEM}), {
            "item": ITEM, "description": "Newest name",
            "details": {"english_name": "Test Part", "category_code": "0007", "revision": "02"},
        })
        self.send("suppliers", "QA-SUP", {"code": SUPPLIER, "name": "QA Supplier", "active": True})
        second = {**SOURCE, "mpn": "M-002"}
        self.send("sources", "QA-SOURCES",
                  {**SOURCE, "active": True, "details": {"model_id": "0001", "is_default": True}},
                  {**second, "active": True, "details": {"model_id": "0002", "is_default": False}})
        self.assertEqual(self.find("sources", SOURCE)["details"], {"model_id": "0001", "is_default": True})
        self.assertEqual(self.find("sources", second)["details"], {"model_id": "0002", "is_default": False})
        self.find("sources", {**SOURCE, "brand": "Another Brand"}, 404)
        self.find("sources", {key: value for key, value in SOURCE.items() if key != "mpn"}, 400)

    def test_bom_exact_decimal_and_newer_plain_snapshot_remove_stale_line_details(self):
        self.seed_bom_items()
        basic = {**LOCATION, "version": "01", "source_version": 1, "items": [ITEM]}
        self.assertEqual(self.send("bom", "QA-BOM-LEGACY", basic)["rows"][0]["status"], "APPLIED")
        self.assertEqual(self.find("bom", LOCATION), basic)
        self.assertEqual(self.send("bom", "QA-BOM-LEGACY-REPLAY", basic)["rows"][0]["status"], "SKIPPED")
        enriched = {**LOCATION, "version": "02", "source_version": 2, "details": {"parent_item": PARENT},
                    "components": [{"item": ITEM, "line_id": "0001", "quantity": "1.2345678901234567890",
                                    "unit": "PCS", "is_touch": True, "replacement_list": [ALTERNATIVE]},
                                   {"item": ITEM, "line_id": "0002", "quantity": 2}]}
        self.assertEqual(self.send("bom", "QA-BOM-STRUCTURED", enriched)["rows"][0]["item_count"], 1)
        stored = self.find("bom", LOCATION)
        self.assertEqual(stored["items"], [ITEM])
        self.assertEqual(stored["details"], {"parent_item": PARENT})
        self.assertEqual(stored["components"], [{**enriched["components"][0], "quantity": "1.234567890123456789"},
                                               {**enriched["components"][1], "quantity": "2"}])
        for quantity, status, batch_id in (("2.00", "SKIPPED", "QA-BOM-QUANTITY-CANONICAL"),
                                           ("2.01", "ERROR", "QA-BOM-QUANTITY-CONFLICT")):
            changed = {**enriched, "components": [enriched["components"][0], {**enriched["components"][1], "quantity": quantity}]}
            self.assertEqual(self.send("bom", batch_id, changed)["rows"][0]["status"], status)
        self.assertEqual(self.find("bom", LOCATION), stored)
        plain = {**basic, "version": "03", "source_version": 3}
        self.assertEqual(self.send("bom", "QA-BOM-NEWER-PLAIN", plain)["rows"][0]["status"], "APPLIED")
        self.assertEqual(self.find("bom", LOCATION), plain)

    def test_invalid_bom_details_never_modify_the_prior_snapshot(self):
        self.seed_bom_items()
        initial = {**LOCATION, "version": "01", "source_version": 1, "items": [ITEM]}
        self.send("bom", "QA-BOM-BASELINE", initial)
        new = {**LOCATION, "version": "02", "source_version": 2}
        line = {"item": ALTERNATIVE, "quantity": "1.00000000001"}
        problems = [
            {**new, "components": [line], "details": {"parent_item": "QA-UNKNOWN-PARENT"}},
            {**new, "components": [{**line, "replacement_list": ["QA-UNKNOWN-ALT"]}]},
            {**new, "components": [{**line, "quantity": 1.00000000001}]},
            {**new, "components": [line, {**line, "quantity": 2}]},
            {**new, "components": [{**line, "replacement_list": [ITEM, ITEM]}]},
        ]
        result = self.send("bom", "QA-BOM-BAD", *problems)
        self.assertEqual(result["status"], "ERROR")
        self.assertEqual([row["status"] for row in result["rows"]], ["ERROR"] * len(problems))
        self.assertIn("QA-UNKNOWN-PARENT", result["rows"][0]["reason"])
        self.assertIn("QA-UNKNOWN-ALT", result["rows"][1]["reason"])
        self.assertEqual(self.find("bom", LOCATION), initial)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select item from bom where project=? and bom=?", LOCATION["project"], LOCATION["bom"]),
                             {"item": ITEM})

    def test_stale_supplier_version_and_order_replay_preserve_reference_details(self):
        supplier = {"code": SUPPLIER, "name": "Current QA Supplier", "active": True, "source_version": 5,
                    "details": {"erp_id": "005", "status_code": "A"}}
        self.send("suppliers", "QA-SUPPLIER-CURRENT", supplier)
        stale = {**supplier, "name": "Stale Supplier", "source_version": 4, "details": {"status_code": "I"}}
        self.assertEqual(self.send("suppliers", "QA-SUPPLIER-STALE", stale)["rows"][0]["status"], "SKIPPED")
        retained = self.find("suppliers", {"code": SUPPLIER})
        self.assertEqual(retained["name"], supplier["name"])
        self.assertEqual(retained["details"], supplier["details"])

        repeat = {**supplier, "details": {"erp_id": "005"}}
        conflict = {**supplier, "details": {"erp_id": "006"}}
        other = {"code": "QA-OTHER", "name": "Second supplier", "active": True}
        self.assertEqual(self.send("suppliers", "QA-SUPPLIER-REPLAY", repeat)["rows"][0]["status"], "SKIPPED")
        mixed = self.send("suppliers", "QA-SUPPLIER-MIXED", conflict, other)
        self.assertEqual(mixed["status"], "PARTIAL")
        self.assertEqual([r["status"] for r in mixed["rows"]], ["ERROR", "APPLIED"])
        self.assertEqual(self.send("suppliers", "QA-SUPPLIER-MIXED", conflict, other), mixed)
        self.assertEqual(self.find("suppliers", {"code": SUPPLIER})["details"], supplier["details"])
        advanced = {**conflict, "source_version": 6}
        self.assertEqual(self.send("suppliers", "QA-SUPPLIER-ADVANCED", advanced)["rows"][0]["status"], "APPLIED")
        self.assertEqual(self.find("suppliers", {"code": SUPPLIER})["details"], {"erp_id": "006", "status_code": "A"})

        self.send("items", "QA-ITEM", {"item": ITEM, "description": "QA Item"})
        self.send("sources", "QA-SOURCE", {**SOURCE, "active": True})
        order_key = {"order_no": "QA-PO", "line": "0001"}
        order = {**order_key, **SOURCE, "event_id": "QA-EVENT", "details": {"flow_id": "00029", "ce": "TEST"}}
        receipt = self.send("orders", "QA-ORDERS", order)
        self.assertEqual(receipt["rows"][0]["status"], "OPEN")
        self.assertEqual(self.send("orders", "QA-ORDERS", order), receipt)
        self.assertEqual(self.send("orders", "QA-ORDERS-SAME-EVENT", order)["rows"], receipt["rows"])
        conflict = {**order, "details": {**order["details"], "flow_id": "00030"}}
        self.assertEqual(self.send("orders", "QA-ORDERS-CONFLICT", conflict)["rows"][0]["status"], "ERROR")
        self.assertEqual(self.find("orders", order_key), order)
        query = self.client.get(f"{BASE}/certifications", query_string=SOURCE)
        self.assertEqual(query.status_code, 200, query.json)
        self.assertEqual(query.json["sources"][0]["task_id"], receipt["rows"][0]["task"])
        self.assertEqual(query.json["sources"][0]["workflow_state"], "AWAITING_RECEIPT")
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select count(*) as n from task")["n"], 1)
