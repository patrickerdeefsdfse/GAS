"""Exercise the exact, single-archive repair on SQLite and isolated PostgreSQL."""
from contextlib import closing
import json
from unittest.mock import patch

from core import Problem, connect, initialize, js, one
from erp import item_record
from erp_legacy import receive
from erp_legacy_bom import PROJECT, reference
from repair_bom_precision import OLD_ERROR, repair
from test_workflows import DatabaseCase

USER = {"name": "precision-test", "role": "integration"}
LONG = ".007575757575757575757575757575757575757576"


class BomPrecisionRepairTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        with self.db:
            self.db.execute("begin immediate")
            for item in ("X", "A"):
                item_record(self.db, {"item": item, "description": "测试", "details": {"erp_id": item + "1"}}, USER)
            row = {"ID": "100", "PARENT_PART": "X", "PARENT_PART_ID": "X1",
                   "ITEMS": [{"PART": "A", "NUM": LONG}]}
            self.body = {"REQUESTS": [{"PARENT_PART": "MISSING"}, row, 3]}
            with patch("erp_legacy_bom.normalize_bom_components", side_effect=Problem(OLD_ERROR)):
                receive(self.db, "syncbom", js(self.body).encode(), "first", USER)
            self.original = one(self.db, "select * from erp_legacy_message")
        self.archive = self.original["id"]

    def run_one(self, apply=False, **extra):
        args = dict(archive=self.archive, line=2, parent="X", actor="tester", apply=apply)
        return repair(self.db, **{**args, **extra})

    def test_only_selected_precision_error_is_repaired_and_audited_once(self):
        self.assertEqual(self.run_one()["status"], "APPLIED")
        with self.db:
            self.assertFalse(one(self.db, "select 1 from bom"))
            self.assertEqual(one(self.db, "select * from erp_legacy_message"), self.original)
        self.assertEqual(self.run_one(True)["status"], "APPLIED")
        self.assertEqual(self.run_one(True)["status"], "UNCHANGED")
        with self.db:
            data = reference(self.db, "bom", (PROJECT, "X"))
            self.assertEqual(data["components"][0]["quantity"], "0" + LONG)
            self.assertEqual(reference(self.db, "legacy-bom-identities", (PROJECT, "X"))["sequence"],
                             self.archive * (1 << 32) + 2)
            current = one(self.db, "select * from erp_legacy_message")
            before = json.loads(self.original["result"])
            after = json.loads(current["result"])
            self.assertEqual(current, {**self.original, "result": current["result"]})
            self.assertEqual((after["applied"], after["pending"], after["failed"]), (1, 1, 1))
            self.assertEqual(before["rows"][::2], after["rows"][::2])
            logs = list(self.db.execute("select detail from audit where actor='tester'"))
            self.assertEqual(len(logs), 1)
            self.assertEqual(json.loads(logs[0][0])["before"], before["rows"][1])
            for table in ("notice", "task"):
                self.assertFalse(one(self.db, "select 1 from " + table))

    def test_invalid_targets_and_corrupt_archive_are_rejected(self):
        for args in ({"archive": -1}, {"parent": "Y"}, {"line": 0}, {"line": 3}):
            with self.assertRaises(Problem):
                self.run_one(True, **args)
        with self.db:
            self.db.execute("update erp_legacy_message set digest='bad'")
        with self.assertRaises(Problem):
            self.run_one(True)

    def test_cannot_replace_existing_or_competing_pending_snapshot(self):
        with self.db:
            self.db.execute("begin immediate")
            later = {"PARENT_PART_ID": "X1", "ID": "101", "ITEMS": [{"PART": "LATER", "NUM": 1}]}
            receive(self.db, "syncbom", js({"REQUESTS": [later]}).encode(), "new", USER)
        with self.assertRaisesRegex(Problem, "其他报文"):
            self.run_one(True)
        with self.db:
            self.db.execute("begin immediate")
            later["ITEMS"][0]["PART"] = "A"
            receive(self.db, "syncbom", js({"REQUESTS": [later]}).encode(), "newer", USER)
        with self.assertRaisesRegex(Problem, "已有母件"):
            self.run_one(True)
        with self.db:
            self.assertEqual(reference(self.db, "bom", (PROJECT, "X"))["components"][0]["quantity"], "1")

    def test_missing_child_is_only_reclassified_pending(self):
        with self.db:
            self.db.execute("delete from item where code='A'")
        self.assertEqual(self.run_one(True)["status"], "PENDING")
        with self.db:
            after = json.loads(one(self.db, "select result from erp_legacy_message")["result"])
            self.assertEqual((after["applied"], after["pending"], after["failed"]), (0, 2, 1))
            self.assertFalse(one(self.db, "select 1 from bom"))

    def test_bad_audit_rolls_back_bom_and_receipt(self):
        with patch("repair_bom_precision.audit", side_effect=RuntimeError("dry fault")):
            with self.assertRaises(RuntimeError):
                self.run_one(True)
        with self.db:
            self.assertFalse(one(self.db, "select 1 from bom"))
            self.assertEqual(one(self.db, "select * from erp_legacy_message"), self.original)
