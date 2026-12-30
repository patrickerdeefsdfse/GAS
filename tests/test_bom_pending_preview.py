from contextlib import closing
from unittest.mock import patch

import bom_pending_preview as preview
from bom_pending_preview import pending_bom
from core import connect, initialize, js, one
from erp_legacy import receive
from erp_legacy_bom import PROJECT
from test_workflows import DatabaseCase


ERP = {"name": "preview-test", "role": "integration"}


def snapshot(parent="P", child="C", job="100", **fields):
    return {"PARENT_PART": parent, "PARENT_PART_ID": "id-" + parent, "ID": job,
            "ITEMS": [{"PART": child, "PART_ID": "id-" + child, "NUM": "2.500"}], **fields}


class PendingBomTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))

    def send(self, message, *requests, kind="syncbom"):
        with self.db:
            receive(self.db, kind, js({"REQUESTS": requests}).encode(), message, ERP)

    def item(self, code):
        self.send("master-" + code, {"CODE": code, "ID": "id-" + code, "NAME": "描述 " + code}, kind="syncpart")

    def test_missing_parent_from_mixed_envelope_is_read_only(self):
        self.item("C0")
        parts = [{"PART": f"C{i}", "PART_ID": "id-C" + str(i), "NUM": ".0020", "UNIT": "kg",
                  "REMARK1": "internal detail"} for i in range(17)]
        self.send("13650", *(snapshot("other" + str(n)) for n in range(8)),
                  snapshot("R07051077", PARENT_PART_ID=1096189, ITEMS=parts))
        self.db.execute("begin")
        sql = "select * from erp_legacy_message where kind='syncbom'"
        before = one(self.db, sql)
        result = pending_bom(self.db, " R07051077 ")
        self.assertEqual(result["parent"], "R07051077")
        self.assertEqual(result["parent_id"], "1096189")
        self.assertEqual((result["message_id"], result["row"], result["job_id"]), ("13650", 9, "100"))
        self.assertEqual((result["archive_id"], result["received_at"]), (before["id"], before["received_at"]))
        self.assertIn("尚未同步", result["reason"])
        self.assertEqual(len(result["children"]), 17)
        self.assertEqual(result["children"][0], dict(item="C0", item_id="id-C0", quantity="0.002",
                                                    unit="kg", description="描述 C0", has_master=True))
        self.assertEqual(result["children"][-1]["description"], "")
        self.assertFalse(result["children"][-1]["has_master"])
        self.assertEqual(one(self.db, sql), before)
        self.assertIsNone(one(self.db, "select code from item where code='R07051077'"))
        for table in ("bom", "erp_bom_snapshot", "task", "notice"):
            self.assertEqual(one(self.db, f"select count(*) n from {table}")["n"], 0)
        for code in ("R07051", "C0", "C16", "", None):
            self.assertIsNone(pending_bom(self.db, code))

    def test_conflict_and_supersession_do_not_revive_old_bom(self):
        self.send("first", snapshot(job="9"))
        self.send("newest", snapshot(child="A", job="10"))
        self.send("late", snapshot(child="B", job="8"))
        self.assertEqual(pending_bom(self.db, "P")["children"][0]["item"], "A")
        self.send("copy", snapshot(child="A", job="010"))
        self.assertEqual(pending_bom(self.db, "P")["message_id"], "copy")
        self.send("conflict", snapshot(child="D", job="10"))
        self.assertIsNone(pending_bom(self.db, "P"))
        self.send("conflict", snapshot(parent="other"))
        self.assertEqual(pending_bom(self.db, "P")["message_id"], "copy")
        self.send("cannot-compare", snapshot(job="text"))
        self.assertIsNone(pending_bom(self.db, "P"))
        self.send("cannot-compare", snapshot(job="11", PARENT_PART_ID="different"))
        self.assertIsNone(pending_bom(self.db, "P"))

    def test_invalid_newer_snapshot_and_conflicting_units_hide_previous(self):
        self.send("valid", snapshot())
        self.send("empty", snapshot(job="101", ITEMS=[]))
        self.assertIsNone(pending_bom(self.db, "P"))
        line = dict(PART="A", UNIT="g", NUM=".001", LINE_ID="x")
        self.send("updated", snapshot(job="102", ITEMS=[line, line, dict(line, LINE_ID="y", NUM=2)]))
        self.assertEqual(pending_bom(self.db, "P")["children"][0]["quantity"], "2.001")
        self.send("mixed", snapshot(job="103", ITEMS=[line, dict(line, LINE_ID="z", UNIT="kg")]))
        self.assertIsNone(pending_bom(self.db, "P"))
        self.send("negative", snapshot(job="104", ITEMS=[dict(line, NUM=-1)]))
        self.assertIsNone(pending_bom(self.db, "P"))

    def test_warm_miss_does_not_decode_archives_and_live_status_is_rechecked(self):
        self.send("test-retry", snapshot("retry-parent"), snapshot("same-envelope"))
        self.assertIsNotNone(pending_bom(self.db, "retry-parent"))
        with patch.object(preview, "_load_parents", wraps=preview._load_parents) as load, \
                patch.object(preview, "_checked", side_effect=AssertionError("read unrelated payload")):
            self.assertIsNone(pending_bom(self.db, "no-match"))
            self.assertEqual(load.call_args.args[1], [])
        self.item("C")
        self.assertEqual(pending_bom(self.db, "retry-parent")["children"][0]["description"], "描述 C")
        self.item("retry-parent")
        self.assertIsNone(pending_bom(self.db, "retry-parent"))
        self.send("test-retry", snapshot("retry-parent"), snapshot("same-envelope"))
        self.assertIsNotNone(pending_bom(self.db, "same-envelope"))
        self.send("test-retry", snapshot("retry-parent"))
        self.assertIsNone(pending_bom(self.db, "same-envelope"))

    def test_existing_legacy_bom_and_invalid_receipt_are_not_previewed(self):
        self.send("pending", snapshot(), snapshot("P2"))
        self.assertIsNotNone(pending_bom(self.db, "P"))
        self.item("C")
        self.db.execute("insert into bom(project,bom,item) values(?,?,?)", (PROJECT, "P", "C"))
        self.assertIsNone(pending_bom(self.db, "P"))
        self.db.execute("update erp_legacy_message set digest='damaged' where kind='syncbom'")
        self.assertIsNone(pending_bom(self.db, "P2"))

    def test_child_id_requires_unique_mapping_and_parent_id_cannot_belong_to_another_item(self):
        self.send("id-only", snapshot(ITEMS=[{"PART_ID": "id-C", "NUM": "0"}]))
        self.assertIsNone(pending_bom(self.db, "P"))
        self.item("C")
        child, = pending_bom(self.db, "P")["children"]
        self.assertEqual((child["item"], child["unit"], child["quantity"]), ("C", "pcs", "0"))
        self.send("bad-parent-id", snapshot("other", child="A", PARENT_PART_ID="id-C"))
        self.assertIsNone(pending_bom(self.db, "other"))
