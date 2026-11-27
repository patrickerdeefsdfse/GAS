from contextlib import closing

from core import Problem, connect, initialize, one
from erp_legacy_mapping import project_row
from erp_reference import reference_record
from test_workflows import DatabaseCase


class LegacyProjectionTests(DatabaseCase):
    user = {"name": "erp-legacy", "role": "integration"}

    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        self.db.execute("begin immediate")

    def test_supplier_zero_is_inactive_and_address_can_be_empty(self):
        row = {"CODE": "0010", "NAME": "QA Vendor", "STATUS": "0", "ADDRESS": "", "ID": "0007"}
        self.assertEqual(project_row(self.db, "syncsupplier", row, self.user)["status"], "APPLIED")
        saved = reference_record(self.db, "suppliers", {"code": "0010"})["record"]
        self.assertFalse(saved["active"])
        self.assertEqual(saved["address"], "")
        self.assertEqual(saved["details"]["erp_id"], "0007")
        with self.assertRaises(Problem):
            project_row(self.db, "syncsupplier", {**row, "STATUS": True}, self.user)

    def test_item_status_is_metadata_and_company_collision_is_not_overwritten(self):
        row = {"CODE": "QA-0100", "NAME": "QA Item", "STATUS": "2", "COMPANY": "QA One"}
        self.assertEqual(project_row(self.db, "syncpart", row, self.user)["status"], "APPLIED")
        self.assertEqual(project_row(self.db, "syncpart", {**row, "NAME": "New Name", "COMPANY":"QA Other"}, self.user)["status"], "PENDING")
        saved = reference_record(self.db, "items", {"item": "QA-0100"})["record"]
        self.assertEqual(saved["details"]["status_code"], "2")
        self.assertEqual(saved["description"], "QA Item")

    def test_manufacturer_update_preserves_omitted_remarks_and_accepts_explicit_clear(self):
        base = {"PART_CODE": "QA-0100", "MPN_CODE": "QA-MFR", "MPN_MODEL_ID": "001",
                "MPN_NAME": "QA Manufacturer", "MPN_ENABLE": "1"}
        identity = {"item": "QA-0100", "manufacturer_code": "QA-MFR", "model_code": "001"}

        def send(changes):
            project_row(self.db, "syncpartmpnrel", {**base, **changes}, self.user)
            return reference_record(self.db, "manufacturers", identity)["record"]["remarks"]

        original = {"remark1": "first", "remark2": "second"}
        self.assertEqual(send({"REMARK1": "first", "REMARK2": "second"}), original)
        self.assertEqual(send({"MPN_NAME": "Updated name"}), original)
        self.assertEqual(send({"REMARK2": "updated"}), {"remark1": "first", "remark2": "updated"})
        self.assertEqual(send({"REMARK1": ""}), {"remark1": "", "remark2": "updated"})

    def test_reference_identity_and_pending_types_do_not_invent_commercial_data(self):
        base = {"PART_CODE": "QA-0100", "MPN_CODE": "QA-MFR", "MPN_ID": "2",
                "MPN_NAME": "QA Manufacturer", "MPN_MODEL_NAME": "Same Label", "MPN_ENABLE": "1"}
        self.assertEqual(project_row(self.db, "syncpartmpnrel", base, self.user)["status"], "PENDING")
        for key in ("01", "02"):
            row = {**base, "MPN_MODEL_ID": key}
            self.assertEqual(project_row(self.db, "syncpartmpnrel", row, self.user)["status"], "APPLIED")
            identity = {"item": "QA-0100", "manufacturer_code": "QA-MFR", "model_code": key}
            saved = reference_record(self.db, "manufacturers", identity)["record"]
            self.assertEqual(saved["model_name"], "Same Label")
            self.assertNotIn("brand", saved)
        for kind in ("syncpartsupplierrel", "syncbom", "syncflow", "syncpartcategory", "syncuser"):
            self.assertEqual(project_row(self.db, kind, base, self.user)["status"], "PENDING")
        for table in ("account", "relation", "task", "order_line", "bom"):
            self.assertEqual(one(self.db, "select count(*) as n from "+table)["n"], 0)
