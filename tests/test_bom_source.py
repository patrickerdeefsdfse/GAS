"""BOM source selection must not mix alternative suppliers' material or evidence."""
import base64
import io
import json
import zipfile
from contextlib import closing
from datetime import date, timedelta

from openpyxl import load_workbook
from test_workflows import BOM, CAS, ITEM, MATERIAL, ORDER, RELATION, SUPPLIER, WorkbenchCase, pdf_fixture
from core import catalog_links, connect, initialize, one
from reports import ROHS_KEYS


OTHER_SUPPLIER = "合成供应商 B"
OTHER_MATERIAL = "B-MATERIAL"


class BomSourceTest(WorkbenchCase):
    def prepare_sources(self):
        self.setup_material()
        self.publish()
        self.act("link",self.link(),"vendor")
        self.standard()
        self.template("公司")
        self.act("relation",{**RELATION,"supplier":OTHER_SUPPLIER,"active":True},"erp")
        task = self.act("order",{**ORDER,"supplier":OTHER_SUPPLIER,"order_no":"B-ORDER","event_id":"B-ORDER-EVENT"},"erp")["task"]
        self.act("receive",{"task":task},"other")
        reports = []
        for kind in ("TEST","MSDS"):
            reports.append(dict(kind=kind,number="B-"+kind,filename=kind+".pdf",
                                data=base64.b64encode(pdf_fixture("B-"+kind)).decode(),
                                issued=date.today().isoformat(),expires=(date.today()+timedelta(days=30)).isoformat(),
                                values={key: 200 if key=="Pb" else "NA" for key in ROHS_KEYS} if kind=="TEST" else {}))
        self.act("material_packet",{**self.link(weight=2,unit="g"),"material":OTHER_MATERIAL,
                 "request_id":"source-b","submit":True,"supplier":OTHER_SUPPLIER,"name":"来源B材料",
                 "class":"metal","model":"B-M","maker":"B厂","components":[{"cas":CAS,"ppm":200},{"cas":"/","ppm":999800}],
                 "reports":reports},"other")
        self.act("approve",{"material":OTHER_MATERIAL})

    def select(self,supplier=SUPPLIER,**kwargs):
        return self.act("bom_source",{**BOM,"item":ITEM,"supplier":supplier},**kwargs)

    def delivery(self,preview=True,status=200,project=None):
        return self.post("/api/delivery",{**BOM,"project":project or BOM["project"],"customers":["公司"],
                                         "preview":preview},status=status)

    def test_missing_selection_blocks_multiple_sources_and_preserves_separate_weights(self):
        self.prepare_sources()
        result = self.delivery().get_json()
        self.assertFalse(result["ready"])
        self.assertTrue(any("多个供应商" in gap["issue"] for gap in result["gaps"]))
        self.delivery(preview=False,status=409)
        sources = self.get("/api/bom/sources",BOM).get_json()["items"]
        self.assertIsNone(sources[0]["supplier"])
        self.assertEqual({option["supplier"] for option in sources[0]["options"]},{SUPPLIER,OTHER_SUPPLIER})
        with closing(connect(self.database)) as db:
            self.assertIsNone(catalog_links(db,ITEM)["total_g"])
            chosen = catalog_links(db,ITEM,supplier=SUPPLIER)
            self.assertEqual(chosen["total_g"],.1)
            self.assertEqual(chosen["by_supplier"],{SUPPLIER:.1})
            self.assertEqual(chosen["links"][0]["percent"],100)

    def test_selection_exports_only_chosen_source_weight_and_original_evidence(self):
        self.prepare_sources()
        for supplier,material,grams,test_number in [(SUPPLIER,MATERIAL,.1,"TEST-1"),
                                                  (OTHER_SUPPLIER,OTHER_MATERIAL,2,"B-TEST")]:
            with self.subTest(supplier=supplier):
                self.select(supplier)
                self.assertTrue(self.delivery().get_json()["ready"])
                response = self.delivery(preview=False)
                try:
                    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                        manifest = json.loads(archive.read("交付索引.json"))
                        refs = manifest[0]["reports"]
                        self.assertEqual({ref["material"] for ref in refs},{material})
                        self.assertEqual(len(refs),2)
                        sheet = load_workbook(io.BytesIO(archive.read("customer-1/资料清单.xlsx"))).active
                        content = list(sheet.values)
                        exported = dict(zip(content[0],content[1]))
                        self.assertEqual(exported["重量"],grams)
                        self.assertEqual(exported["检测报告"],test_number)
                        self.assertEqual(sheet.max_row,2)
                        test_ref = next(ref for ref in refs if ref["number"]==test_number)
                        self.assertEqual(archive.read("customer-1/"+test_ref["path"]),pdf_fixture(test_number))
                finally:
                    response.close()

    def test_selection_is_scoped_to_project_bom_item_and_does_not_hide_model_ambiguity(self):
        self.prepare_sources()
        self.select(user="erp")
        other_project = "合成项目二"
        self.act("bom",{**BOM,"project":other_project,"item":ITEM},"erp")
        self.assertFalse(self.delivery(project=other_project).get_json()["ready"])
        self.assertIsNone(self.get("/api/bom/sources",{**BOM,"project":other_project}).get_json()["items"][0]["supplier"])
        for model in ("MODEL-A","MODEL-B","MODEL-C","MODEL-D","MODEL-E"):
            self.act("relation",{**RELATION,"brand":"QA-BRAND","mpn":model,"active":True},"erp")
        self.act("relation",{**RELATION,"supplier":OTHER_SUPPLIER,"mpn":"OTHER-MODEL","active":True},"erp")
        self.act("relation",{**RELATION,"mpn":"INACTIVE-MODEL","active":False},"erp")
        options = self.get("/api/bom/sources",BOM).get_json()["items"][0]["options"]
        issue = next(option["source_issue"] for option in options if option["supplier"]==SUPPLIER)
        self.assertIn("共 6 组",issue)
        self.assertIn("仅列前 4 组",issue)
        self.assertIn("QA-BRAND / 型号 MODEL-A",issue)
        self.assertIn("MODEL-C",issue)
        self.assertNotIn("MODEL-E",issue)
        self.assertNotIn("INACTIVE-MODEL",issue)
        self.assertNotIn("OTHER-MODEL",issue)
        self.assertIn("该型号对应的均质材料拆分和用量",issue)
        result = self.delivery().get_json()
        self.assertFalse(result["ready"])
        self.assertIn(issue,[gap["issue"] for gap in result["gaps"]])
        self.assertNotIn("OTHER-MODEL",json.dumps(result,ensure_ascii=False))

    def test_invalid_inactive_and_deleted_sources_are_rejected_and_block_delivery(self):
        self.prepare_sources()
        self.select("不存在的供应商",status=400)
        self.act("bom_source",{**BOM,"item":"NOT-IN-BOM","supplier":SUPPLIER},status=400)
        self.select()
        self.act("relation",{**RELATION,"active":False},"erp")
        self.select(status=400)
        source = self.get("/api/bom/sources",BOM).get_json()["items"][0]
        self.assertFalse(source["valid"])
        self.assertEqual(source["supplier"],SUPPLIER)
        for delete in (False,True):
            if delete:
                with closing(connect(self.database)) as db, db:
                    db.execute("delete from relation where item=? and supplier=?",(ITEM,SUPPLIER))
            result = self.delivery(preview=False,status=409).get_json()
            self.assertTrue(any("选定供应商已失效" in gap["issue"] for gap in result["gaps"]))

    def test_supplier_cannot_read_or_change_bom_source(self):
        self.make_order()
        self.get("/api/bom/sources",BOM,user="vendor",status=400)
        self.select(user="vendor",status=400)
        self.assertIsNone(self.get("/api/bom/sources",BOM).get_json()["items"][0]["supplier"])

    def test_removed_bom_item_cascades_source_and_repeat_initialize_preserves_valid_choice(self):
        self.make_order()
        with closing(connect(self.database)) as db, db:
            db.execute("drop table bom_source")
        initialize(self.database)
        self.select()
        initialize(self.database)
        initialize(self.database)
        with closing(connect(self.database)) as db, db:
            self.assertEqual(one(db,"select count(*) as n from bom_source")["n"],1)
            self.assertEqual(one(db,"select supplier from bom_source")["supplier"],SUPPLIER)
        extra = "TEST-P2"
        self.act("item",{"item":extra,"description":"替代物料"},"erp")
        self.act("relation",{**RELATION,"item":extra,"active":True},"erp")
        self.act("change",{**BOM,"type":"bom","before":[ITEM],"after":[extra],
                           "event_id":"SOURCE-BOM-REMOVE","reason":"测试移除料号"},"erp")
        self.act("bom",{**BOM,"item":ITEM},"erp")
        with closing(connect(self.database)) as db:
            self.assertIsNone(one(db,"select supplier from bom_source where item=?",ITEM))

    def test_bom_membership_updates_keep_selections_for_retained_items(self):
        self.make_order()
        removed, added, replacement = "REMOVE-ME", "ADD-ME", "ADD-LATER"
        for item in (removed,added,replacement):
            self.act("item",{"item":item,"description":item},"erp")
            self.act("relation",{**RELATION,"item":item,"active":True},"erp")
        self.act("bom",{**BOM,"item":removed},"erp")
        self.select()
        self.act("bom_source",{**BOM,"item":removed,"supplier":SUPPLIER})
        with closing(connect(self.database)) as db:
            saved=one(db,"select * from bom_source where item=?",ITEM)

        response=self.post("/api/erp/v1/batches/bom",{"batch_id":"VERSIONED-BOM-MEMBERS","records":[
            {**BOM,"items":[ITEM,added],"version":"02","source_version":2},
        ]},"erp").get_json()["DATA"]
        self.assertEqual(response["status"],"PROCESSED")
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select * from bom_source where item=?",ITEM),saved)
            self.assertIsNone(one(db,"select * from bom_source where item=?",removed))

        self.act("bom_source",{**BOM,"item":added,"supplier":SUPPLIER})
        self.act("change",{**BOM,"type":"bom","before":[ITEM,added],"after":[ITEM,replacement],
                           "event_id":"CHANGE-BOM-MEMBERS","reason":"测试仅调整变化的料号"},"erp")
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select * from bom_source where item=?",ITEM),saved)
            self.assertIsNone(one(db,"select * from bom_source where item=?",added))
            self.assertIsNotNone(one(db,"select * from bom where item=?",replacement))

    def test_single_source_without_selection_remains_deliverable(self):
        self.setup_material()
        self.publish()
        self.act("link",self.link(),"vendor")
        self.standard()
        self.template("公司")
        self.assertTrue(self.delivery().get_json()["ready"])
