"""BOM exports depend on actual membership, independently of supply coverage."""
import sqlite3
from contextlib import closing

from bom_export_rows import export_rows
from core import Problem, connect, initialize
from erp import bom_record
from erp_legacy_bom import PROJECT
from test_workflows import DatabaseCase


class BomExportRowsTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        self.db.execute("begin immediate")
        self.db.executemany("insert into item(code,description) values(?,?)",
                            [(c, c) for c in ("P", "A", "B", "C", "D", "ALT", "QA-P", "QA-A")])

    def put(self, project, bom, parent, members, version=1):
        d = dict(project=project, bom=bom, source_version=version, version=str(version))
        if parent:
            d["details"] = {"parent_item": parent}
        d["components" if isinstance(members[0], dict) else "items"] = members
        bom_record(self.db, d, {"name": "bom-test"})

    def select(self, project, bom, item, supplier):
        self.db.execute("""insert into bom_source(project,bom,item,supplier,actor,selected_at)
                           values(?,?,?,?,'review','2026-01-01')""", (project, bom, item, supplier))

    def test_multilevel_repeated_lines_precision_alternatives_and_cycles(self):
        qty = "0.00000000000000000000000000000012345678901234567890123456789"
        self.put(PROJECT, "P", "P", [
            dict(item="A", quantity=qty, line_id="L1", unit="kg", replacement_list=["ALT"]),
            dict(item="B", quantity="0"), dict(item="A", quantity="2", line_id="L2")])
        self.put(PROJECT, "A", "A", ["C"])
        self.put(PROJECT, "B", "B", ["C"])
        self.put(PROJECT, "C", "C", ["P"])
        self.select(PROJECT, "A", "C", "S1")
        self.select(PROJECT, "B", "C", "S2")
        rows = export_rows(self.db, "P")
        self.assertEqual([(r["item"], r["level"]) for r in rows], [
            ("P", 0), ("A", 1), ("C", 2), ("P", 3), ("B", 1), ("C", 2), ("P", 3),
            ("A", 1), ("C", 2), ("P", 3)])
        self.assertEqual([r["line_id"] for r in rows if r["item"] == "A"], ["L1", "L2"])
        self.assertEqual([r["selected_supplier"] for r in rows if r["item"] == "C"], ["S1", "S2", "S1"])
        self.assertEqual((rows[1]["quantity"], rows[1]["unit"], rows[1]["replacement_list"]), (qty, "kg", ["ALT"]))
        self.assertEqual((rows[2]["quantity"], rows[2]["unit"], rows[4]["quantity"]), ("", "", "0"))
        self.assertEqual(sum("循环引用" in r["note"] for r in rows), 3)

    def test_named_products_explicit_selection_and_no_accidental_reverse_link(self):
        self.put("X", "A", "P", ["A"])
        self.put("X", "B1", "A", ["D"])
        self.put("X", "B2", "A", ["B"])
        self.put("Y", "A", "P", ["C"])
        self.put("Y", "B1", "A", ["ALT"])
        self.put(PROJECT, "A", "A", ["ALT"])
        self.select("X", "A", "A", "S1")
        self.select("Y", "A", "C", "S2")
        rows = export_rows(self.db, project="X", bom="A")
        self.assertEqual([(r["item"], r["bom"]) for r in rows], [("P", "A"), ("A", "A"), ("D", "B1"), ("B", "B2")])
        self.assertIn("多个关联 BOM", rows[1]["note"])
        self.assertEqual(rows[1]["selected_supplier"], "S1")
        self.assertEqual(export_rows(self.db, "P"), rows + export_rows(self.db, "P", project="Y", bom="A"))
        with self.assertRaises(Problem):
            export_rows(self.db, "A", project="X", bom="A")
        self.assertEqual([(r["item"], r["bom"]) for r in export_rows(self.db, "D")], [("D", "")])

    def test_no_parent_basic_bom_and_unavailable_product(self):
        self.put("X", "P", "", ["A"])
        rows = export_rows(self.db, project="X", bom="P")
        self.assertEqual([(r["level"], r["item"]) for r in rows], [(0, ""), (1, "A")])
        self.assertIn("未提供母件", rows[0]["note"])
        self.assertEqual(export_rows(self.db, "P")[0]["bom"], "")
        for args in (dict(project="X", bom="none"), dict(item="unknown"), dict(item="A", project="X"), {}):
            with self.assertRaises(Problem):
                export_rows(self.db, **args)

    def test_latest_snapshot_and_changed_membership(self):
        self.put(PROJECT, "P", "P", [dict(item="A", quantity="9")])
        self.put(PROJECT, "P", "P", [dict(item="B", quantity="2"), dict(item="C", quantity="3")], version=2)
        self.db.execute("update bom set item='D' where item='C'")
        self.assertEqual([(r["item"], r["quantity"]) for r in export_rows(self.db, "P")],
                         [("P", ""), ("B", "2"), ("D", "")])
        self.db.execute("update erp_bom_snapshot set source_version=3")
        self.assertEqual([r["quantity"] for r in export_rows(self.db, "P")], ["", "", ""])

    def test_scope_filters_branches_sources_and_replacements(self):
        self.put(PROJECT, "P", "P", [dict(item="A", quantity=1, replacement_list=["ALT", "QA-A"]),
                                     dict(item="QA-A", quantity=2)])
        self.select(PROJECT, "P", "A", "QA-S")
        self.put("QA-Y", "Z", "P", ["QA-A"])
        self.put(PROJECT, "QA-P", "QA-P", ["QA-A"])
        rows = export_rows(self.db, "P")
        self.assertEqual([r["item"] for r in rows], ["P", "A"])
        self.assertEqual(rows[1]["replacement_list"], ["ALT"])
        self.assertTrue(rows[1]["selection_out_of_scope"])
        self.assertNotIn("QA-", str(rows))
        self.assertEqual([r["item"] for r in export_rows(self.db, "QA-P", scope="demo")], ["QA-P", "QA-A"])
        both = export_rows(self.db, "P", scope="all")
        self.assertEqual(both[1]["selected_supplier"], "QA-S")
        self.assertEqual([r["item"] for r in both], ["P", "A", "QA-A", "P", "QA-A"])
        with self.assertRaises(Problem):
            export_rows(self.db, "QA-P")
        with self.assertRaises(Problem):
            export_rows(self.db, project="QA-Y", bom="Z")

    def test_wide_product_uses_batched_reads(self):
        children = ["R" + str(i) for i in range(1200)]
        self.db.executemany("insert into item(code,description) values(?,?)", [(c, c) for c in children])
        self.put(PROJECT, "P", "P", children)
        calls = []
        if isinstance(self.db, sqlite3.Connection):
            self.db.set_trace_callback(calls.append)
        self.assertEqual(len(export_rows(self.db, "P")), 1201)
        if calls:
            self.assertLess(len(calls), 30)
