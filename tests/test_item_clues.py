from contextlib import closing
from io import BytesIO
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

from openpyxl import load_workbook
from werkzeug.datastructures import MultiDict

from app import account, app_for
from core import Problem, connect, initialize, js, one
from erp import bom_record
from erp_legacy import receive
from erp_legacy_bom import PROJECT
from item_clues import item_clues, reference_sheet
from test_workflows import DatabaseCase, sign_in_fixture


ERP = {"name": "clue-test", "role": "integration"}
MODEL = "MCI100WT-4.2-HL-N"
PENDING = "R07051077"


class ItemClueTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        self.archive = Path(self.enterContext(TemporaryDirectory())) / "bom.sqlite"
        self.enterContext(patch("product_bom.ARCHIVE", self.archive))

    def item(self, code, description="物料"):
        self.db.execute("insert into item(code,description) values(?,?)", (code, description))

    def clue(self, code, scope="formal"):
        return item_clues(self.db, {"item": code, "scope": scope})

    def pending(self, parent=PENDING, child="C", job="101"):
        record = {"PARENT_PART": parent, "PARENT_PART_ID": 1096189, "ID": job,
                  "ITEMS": [{"PART": child, "NUM": ".0001250", "UNIT": "kg"}]}
        receive(self.db, "syncbom", js({"REQUESTS": [record]}).encode(), "13650", ERP)

    def product(self, code, status="2"):
        with closing(sqlite3.connect(self.archive)) as src, src:
            src.executescript("""
                create table parts(code,part_id,erp_id,name,status,company_id,is_main,unit);
                create table headers(bom_id,part_id,code,company_id,bom_type,is_procurement,disabled);
                create table lines(bom_id,line_id,child_part_id,qty,substitute_part_guids);
                insert into lines values('b','11','c','1.25','');
                insert into parts values('C','c','123','产品子件',1,'a',1,'kg');
            """)
            src.execute("insert into parts values(?,'p','1096189','产品',?,'a',1,'pcs')", (code, int(status)))
            src.execute("insert into headers values('b','p',?,'a','1',0,null)", (code,))

    def test_complete_model_segment_only_direct_parents_and_visible_relations(self):
        self.item("R07030867", "彩屏电源/" + MODEL)
        self.item("C")
        for code, text in [("BOARD", "制成板/" + MODEL + "/V1"), ("LONG", "制成板/" + MODEL + "X"),
                           ("WRONG", "制成板/其它/" + MODEL), ("QA-DEMO", "制成板/" + MODEL)]:
            self.item(code, text)
            self.db.execute("insert into bom values(?,?,'C')", (PROJECT, code))
        self.item("CHILD", "子件/" + MODEL)
        self.db.execute("insert into bom values(?,'BOARD','CHILD')", (PROJECT,))
        self.db.execute("insert into bom values(?,'BOARD','R07030867')", (PROJECT,))
        self.db.executemany("insert into relation values('BOARD',?,'a','m',1,'')", [("S",), ("QA-VENDOR",)])
        with patch("item_clues.pending_bom", side_effect=AssertionError("known master")):
            data = self.clue("R07030867")
            self.assertFalse(data["has_parent_bom"])
            self.assertEqual(data["model"], MODEL)
            self.assertEqual(data["candidates"], [dict(code="BOARD", description="制成板/" + MODEL + "/V1",
                                                       bom_count=3, relation_count=1)])
            all_rows = self.clue("R07030867", "all")["candidates"]
            self.assertEqual([(r["code"],r["relation_count"]) for r in all_rows], [("BOARD",2),("QA-DEMO",0)])
            self.assertFalse(self.clue("QA-DEMO")["has_master"])
            self.assertTrue(self.clue("BOARD")["has_parent_bom"])
            self.assertEqual(self.clue("BOARD")["candidates"], [])

    def test_generic_ratings_and_partial_models_are_not_suggestions(self):
        for index, text in enumerate(("电源/AC220V50HZ", "电阻/0603", "电容/100UF-50V", "电阻/1.2KΩ",
                                      "二极管/LED-2835", "材料/12x34mm", "包装/黑色", MODEL)):
            code = f"P{index}"
            self.item(code, text)
            self.assertFalse(self.clue(code)["model"], text)

    def test_current_named_parent_and_published_material_are_distinct(self):
        self.item("P")
        self.item("C")
        bom_record(self.db, dict(project="EXAMPLE", bom="OTHER", version="1", source_version=1,
                                 details=dict(parent_item="P"), items=["C"]), ERP)
        self.assertTrue(self.clue("P")["has_parent_bom"])
        self.assertFalse(self.clue("C")["has_parent_bom"])
        self.assertFalse(self.clue("P")["has_environment"])
        self.db.execute("insert into material(id,supplier,state,revision) values('m','QA-s','PUBLISHED',1)")
        self.db.execute("insert into link(item,material,path,valid_revision) values('P','m','[]',1)")
        self.assertTrue(self.clue("P","all")["has_environment"])
        self.assertFalse(self.clue("P")["has_environment"])
        self.db.execute("update material set supplier='V',state='DRAFT',revision=2")
        self.assertFalse(self.clue("P")["has_environment"])
        self.db.execute("insert into material_revision(material,revision,snapshot,action) values('m',1,?,'publish')",
                        (js({"material":{"state":"PUBLISHED","supplier":"V"}}),))
        self.assertTrue(self.clue("P")["has_environment"])
        self.db.execute("update material set state='DELETED'")
        self.assertFalse(self.clue("P")["has_environment"])

    def test_receipt_is_current_read_only_and_exported_as_text(self):
        self.item("C", "=Formula")
        self.pending()
        info = self.clue("r07051077")
        self.assertFalse(info["has_master"])
        receipt, = info["pending_boms"]
        self.assertEqual((receipt["source"], receipt["message_id"], receipt["parent_id"]), ("ERP","13650","1096189"))
        self.assertTrue(receipt["components"][0]["has_master"])
        params = dict(parse_qsl(urlsplit(receipt["sheet_url"]).query))
        with closing(load_workbook(BytesIO(reference_sheet(self.db, params)), read_only=True)) as book:
            sheet = book.worksheets[0]
            self.assertEqual(sheet["E2"].data_type, "s")
            self.assertEqual(sheet["E2"].value, "=Formula")
            self.assertEqual(sheet["F2"].value, "0.000125")
        self.assertFalse(one(self.db, "select 1 from bom"))
        self.assertFalse(one(self.db, "select 1 from item where code=?", PENDING))
        for changed in (dict(params, scope="all"), dict(params, item="OTHER"), dict(params, ref="0"*64)):
            with self.assertRaises(Problem):
                reference_sheet(self.db, changed)
        self.pending(child="D", job="102")
        with self.assertRaises(Problem):
            reference_sheet(self.db, params)
        self.assertEqual(self.clue(PENDING)["pending_boms"][0]["components"][0]["item"], "D")

    def test_current_supplement_supersedes_pending_and_signals_disabled_master(self):
        self.pending()
        receipt, = self.clue(PENDING)["pending_boms"]
        self.product(PENDING)
        with patch("item_clues.pending_bom", side_effect=AssertionError("already resolved")):
            data = self.clue(PENDING)
            self.assertFalse(data["has_master"])
            self.assertTrue(data["has_parent_bom"])
            self.assertEqual(data["pending_boms"], [])
            self.assertNotIn("物料主档待补充", str(data["notices"]))
            self.assertIn("已停用", str(data["notices"]))
            self.assertNotIn("旧库", str(data))
            with self.assertRaises(Problem):
                reference_sheet(self.db, dict(parse_qsl(urlsplit(receipt["sheet_url"]).query)))
            self.item(PENDING)
            self.assertNotIn("主档待补充",str(self.clue(PENDING)["notices"]))

    def test_rejects_duplicate_oversized_or_out_of_scope_input(self):
        for query in ({}, {"item":""}, {"item":"x"*121}, {"item":"P\n"}, {"item":"P","scope":"unknown"},
                      {"item":"P","archive_id":"1"}, MultiDict([("item","P"),("item","OTHER")])):
            with self.assertRaises(Problem):
                item_clues(self.db, query)
        self.pending(child="QA-X")
        self.assertFalse(self.clue(PENDING)["pending_boms"])
        self.assertTrue(self.clue(PENDING,"all")["pending_boms"])
        self.assertFalse(self.clue(PENDING,"demo")["pending_boms"])

    def test_only_staff_can_read_and_download_a_current_receipt(self):
        self.pending()
        self.db.commit()
        with patch.dict("os.environ", {"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            app = app_for(self.database)
        with self.db as db:
            account(db, "reader", "test-employee-571", "reader")
            account(db, "vendor", "test-supplier-571", "supplier", "S")
        reader, vendor = app.test_client(), app.test_client()
        sign_in_fixture(reader, self.database, "reader")
        sign_in_fixture(vendor, self.database, "vendor")
        path = "/api/catalog/item-clues?item=" + PENDING
        receipt, = reader.get(path).json["pending_boms"]
        with reader.get(receipt["sheet_url"]) as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertEqual(vendor.get(path).status_code, 403)
        self.assertEqual(vendor.get(receipt["sheet_url"]).status_code, 403)
        self.item(PENDING)
        self.db.commit()
        self.assertEqual(reader.get(receipt["sheet_url"]).status_code, 400)
