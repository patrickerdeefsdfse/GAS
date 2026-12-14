"""Manufacturer and process data stays available before an exact source is known."""
from contextlib import closing
from unittest.mock import patch

from app import app_for
from core import connect, one
from test_workflows import DatabaseCase


BASE = "/api/erp/v1"
IDENTITY = {"item": "QA-REF-ITEM", "supplier": "QA-REF-SUPPLIER"}
MODEL = {"manufacturer_code": "QA-REF-MFR", "model_code": "0007"}
MANUFACTURER = {"item": IDENTITY["item"], **MODEL, "manufacturer_name": "Synthetic manufacturer",
                "active": True, "part_id": "0000008", "model_id": "00007", "brand": "QA-REF-BRAND",
                "remarks": {"remark1": "QA reference"}, "source_version": 1}


class ErpReferenceTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_ERP_V1_AUTH": "direct"}):
            self.direct = app_for(self.database).test_client(use_cookies=False)

    def push(self, kind, batch, record):
        response = self.direct.post(f"{BASE}/batches/{kind}", json={"batch_id": batch, "records": [record]})
        self.assertEqual(response.status_code, 200, response.json)
        return response.json["DATA"]["rows"][0]["status"]

    def reference(self, kind, query):
        response = self.direct.get(f"{BASE}/reference/{kind}", query_string=query)
        self.assertEqual(response.status_code, 200, response.json)
        self.assertNotIn("Set-Cookie", response.headers)
        return response.json["DATA"]

    def test_process_does_not_invent_a_source_and_resolves_model_after_catalog_arrives(self):
        missing_model = {**IDENTITY, "is_default": True}
        self.assertEqual(self.push("processes", "QA-REF-NO-MODEL", missing_model), "APPLIED")
        self.assertEqual(self.reference("processes", IDENTITY)["manufacturer_match"]["state"], "NEEDS_MODEL")

        selected_model = {**IDENTITY, **MODEL, "organization": "QA-REF-PLANT"}
        self.assertEqual(self.push("processes", "QA-REF-MISSING-MFR", selected_model), "APPLIED")
        self.assertEqual(self.reference("processes", selected_model)["manufacturer_match"]["state"], "CATALOG_MISSING")
        self.assertEqual(self.push("manufacturers", "QA-REF-MFR-V1", MANUFACTURER), "APPLIED")
        match = self.reference("processes", selected_model)["manufacturer_match"]
        self.assertEqual(match["state"], "MATCHED")
        self.assertEqual(match["record"]["brand"], "QA-REF-BRAND")
        self.assertEqual(match["record"]["part_id"], "0000008")
        self.assertEqual(self.reference("processes", IDENTITY)["manufacturer_match"]["state"], "NEEDS_MODEL")

        with closing(connect(self.database)) as db:
            self.assertIsNone(one(db, "select item from relation where item=?", IDENTITY["item"]))
            self.assertIsNone(one(db, "select id from task where item=?", IDENTITY["item"]))

    def test_reference_versions_preserve_data_and_reject_conflicting_updates(self):
        self.assertEqual(self.push("manufacturers", "QA-REF-V1", MANUFACTURER), "APPLIED")
        self.assertEqual(self.push("manufacturers", "QA-REF-V1-REPLAY", MANUFACTURER), "SKIPPED")
        self.assertEqual(self.push("manufacturers", "QA-REF-V1-CONFLICT", {**MANUFACTURER, "active": False}), "ERROR")
        v2 = {key: MANUFACTURER[key] for key in ("item", "manufacturer_name", *MODEL)}
        self.assertEqual(self.push("manufacturers", "QA-REF-V2", {**v2, "active": False, "source_version": 2}), "APPLIED")
        self.assertEqual(self.push("manufacturers", "QA-REF-V1-DELAYED", MANUFACTURER), "SKIPPED")
        reference = self.reference("manufacturers", {"item": MANUFACTURER["item"], **MODEL})["record"]
        self.assertFalse(reference["active"])
        self.assertEqual(reference["source_version"], 2)
        self.assertEqual(reference["part_id"], "0000008")
        self.assertEqual(reference["remarks"], MANUFACTURER["remarks"])

    def test_long_composite_codes_use_the_same_storage_key_for_write_and_read(self):
        process = {"item": "I" * 750, "supplier": "S" * 750, "manufacturer_code": "M" * 750, "model_code": "0007"}
        self.assertEqual(self.push("processes", "QA-REF-LONG-KEY", process), "APPLIED")
        result = self.reference("processes", process)
        self.assertEqual(result["record"]["item"], process["item"])
        self.assertEqual(result["record"]["model_code"], "0007")
