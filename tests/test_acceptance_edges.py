import base64
import io
import json
import os
import zipfile
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from test_workflows import WorkbenchCase, BOM, CAS, ITEM, MATERIAL, ORDER, RELATION, SUPPLIER, future_clock, pdf_fixture
from core import connect
from delivery import spreadsheet
from reports import ROHS_KEYS


class AcceptanceEdges(WorkbenchCase):
    def approved(self):
        task = self.setup_material()
        self.publish()
        self.act("link",self.link(),"vendor")
        self.standard()
        return task

    def test_b_supplier_cannot_borrow_a_evidence_or_export_incomplete_bom(self):
        a = self.approved()
        other = {**RELATION,"supplier":"合成供应商 B"}
        self.act("relation",{**other,"active":True},"erp")
        b = self.act("order",{**ORDER,**other,"order_no":"P-B","event_id":"E-B"},"erp")["task"]
        self.act("receive",{"task":b},"other")
        self.act("close",{"task":b},status=400)
        self.assertEqual(self.act("close",{"task":a})["verdict"],"PASS")
        self.assertEqual(self.judge()["verdict"],"PENDING")
        self.template("公司")
        self.post("/api/delivery",{**BOM,"customers":["公司"],"preview":False},status=409)
        self.act("relation",{**other,"active":False},"erp")
        self.assertTrue(any(other["supplier"] in gap for gap in self.judge()["gaps"]))

    def test_ambiguous_models_at_same_supplier_hold_for_review(self):
        task=self.approved()
        self.act("relation",{**RELATION,"mpn":"OTHER MODEL","active":True},"erp")
        self.act("close",{"task":task},status=400)
        self.assertEqual(self.judge()["verdict"],"PENDING")

    def test_multiple_approved_sources_do_not_inflate_item_weight(self):
        task_a=self.approved()
        other={**RELATION,"supplier":"合成供应商 B"}
        self.act("relation",{**other,"active":True},"erp")
        task_b=self.act("order",{**ORDER,**other,"order_no":"ORD-B","event_id":"E-B"},"erp")["task"]
        self.act("receive",{"task":task_b},"other")
        reports=[]
        for kind in ("TEST","MSDS"):
            payload=base64.b64encode(pdf_fixture("B-"+kind)).decode()
            reports.append(dict(kind=kind,number="B-"+kind,filename=kind+".pdf",data=payload,
                                issued=date.today().isoformat(),expires=(date.today()+timedelta(days=30)).isoformat(),
                                values={key: 200 if key=="Pb" else "NA" for key in ROHS_KEYS} if kind=="TEST" else {}))
        bmat="B-MATERIAL"
        self.act("material_packet",{**self.link(weight=2,unit="g"),"material":bmat,"request_id":"form-b","submit":True,
                 "supplier":other["supplier"],"name":"来源B材料","class":"metal","model":"B-M","maker":"B厂",
                 "components":[{"cas":CAS,"ppm":200},{"cas":"/","ppm":999800}],"reports":reports},"other")
        self.act("approve",{"material":bmat})
        for task in (task_a,task_b):
            self.assertEqual(self.act("close",{"task":task})["verdict"],"PASS")
        tree=self.get("/api/item",{"item":ITEM}).get_json()
        self.assertEqual(tree["by_supplier"],{SUPPLIER:.1,other["supplier"]:2})
        self.assertIsNone(tree["total_g"])
        self.assertTrue(all(link["percent"] is None for link in tree["links"]))
        self.template("公司")
        summary=self.post("/api/delivery",{**BOM,"customers":["公司"],"preview":False},status=409).get_json()
        self.assertIn(tree["weight_gap"],[g["issue"] for g in summary["gaps"]])

    def test_canonical_class_and_preview_needs_applicable_company(self):
        self.setup_material()
        self.act("material",{"material":MATERIAL,"name":"合成","class":"Metal","model":"X","maker":"厂",
                             "supplier":SUPPLIER},"vendor")
        self.publish()
        self.act("link",self.link(),"vendor")
        base = {"scope":"*","substances":["Pb"],"op":"<=","path":"test","ppm":700}
        self.act("standard",{"customer":"公司","version":"T1","anchor":"TEST",
                 "rules":[base,{**base,"scope":"金属","ppm":200}]})
        self.assertEqual(self.judge()["verdict"],"FAIL")
        self.act("standard",{"customer":"公司","version":"T2","anchor":"TEST",
                 "rules":[{**base,"scope":"Plastic"}]})
        self.standard("CUSTOMER")
        preview=self.act("preview",{"customer":"CUSTOMER","material":MATERIAL,"path":"test","values":{"Pb":300}},"vendor")
        self.assertEqual(preview["verdict"],"PENDING")
        self.assertEqual(self.judge("CUSTOMER")["verdict"],"PENDING")

    def test_missing_file_or_hash_stops_approval_and_closure(self):
        task=self.setup_material()
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1},"vendor")
        self.act("composition",{"material":MATERIAL,"cas":"/","ppm":999999},"vendor")
        self.upload("MSDS","MSDS-1")
        self.upload("TEST","TEST-1",{"Pb":1})
        self.act("submit",{"material":MATERIAL},"vendor")
        original=next(Path(os.environ["ENV_ATTACHMENT_DIR"]).rglob("*.pdf"))
        good=original.read_bytes()
        original.write_bytes(good+b"tampered")
        self.act("approve",{"material":MATERIAL},status=400)
        original.write_bytes(good)
        self.act("approve",{"material":MATERIAL})
        self.act("link",self.link(),"vendor")
        self.standard()
        original.unlink()
        self.assertEqual(self.judge()["verdict"],"PENDING")
        self.act("close",{"task":task},status=400)

    def test_change_component_quantity_uses_same_link_and_new_weight_requires_review(self):
        self.setup_material()
        self.publish()
        path=[{"name":"外壳","qty":1}]
        original=self.act("link",self.link(path,1,"g"),"vendor")
        adjusted=self.act("link",self.link([{"name":"外壳","qty":3}],1,"g"),"vendor")
        self.assertEqual(original["link_id"],adjusted["link_id"])
        tree=self.get("/api/item",{"item":ITEM}).get_json()
        self.assertEqual((len(tree["links"]),tree["total_g"]),(1,3))
        self.standard()
        self.assertEqual(self.judge()["verdict"],"PENDING")
        self.act("confirm_link",{"link_id":original["link_id"]},"vendor",400)
        detail = self.get("/api/material",{"material":MATERIAL}).get_json()
        self.act("link",self.link([{"name":"外壳","qty":4}],1,"g"),"vendor")
        self.act("confirm_link",{"link_id":original["link_id"],"review_token":detail["review_token"]},status=400)
        fresh = self.get("/api/material",{"material":MATERIAL}).get_json()
        self.act("confirm_link",{"link_id":original["link_id"],"review_token":fresh["review_token"]})
        self.assertEqual(self.judge()["verdict"],"PASS")
        self.act("link",{**self.link([{"name":"新路径","qty":1}],8,"g"),"link_id":original["link_id"]},"vendor")
        self.assertEqual(len(self.get("/api/item",{"item":ITEM}).get_json()["links"]),1)
        self.act("item",{"item":"TEST-OTHER","description":"TEST"},"erp")
        self.act("link",{**self.link(),"item":"TEST-OTHER","link_id":original["link_id"]},status=400)

    def test_previous_cas_visible_during_revision_and_does_not_survive_approval(self):
        self.approved()
        self.act("revise",{"material":MATERIAL},"vendor")
        historical=self.get("/api/cas",{"q":CAS}).get_json()[0]
        self.assertTrue(historical["history"])
        self.assertEqual((historical["revision"],historical["current_revision"],historical["state"]),(1,2,"DRAFT"))
        cadmium="7440-43-9"
        self.act("chemical",{"cas":cadmium,"name":"测试镉"})
        self.act("composition",{"material":MATERIAL,"cas":cadmium,"ppm":1},"vendor")
        self.act("composition",{"material":MATERIAL,"cas":"/","ppm":999999},"vendor")
        self.upload("MSDS","MSDS-2")
        self.upload("TEST","TEST-2",{"Pb":0})
        self.act("submit",{"material":MATERIAL},"vendor")
        self.act("approve",{"material":MATERIAL})
        self.assertEqual(self.get("/api/cas",{"q":CAS}).get_json(),[])
        self.assertFalse(self.get("/api/cas",{"q":cadmium}).get_json()[0]["history"])

    def test_source_revision_rejects_conflict_and_ignores_older_payload(self):
        fields={"code":"TEST","name":"新名","address":"测试","source_version":2}
        self.assertTrue(self.act("supplier_sync",fields,"erp")["applied"])
        self.assertFalse(self.act("supplier_sync",fields,"erp")["applied"])
        self.assertFalse(self.act("supplier_sync",{**fields,"source_version":1,"name":"旧名"},"erp")["applied"])
        self.act("supplier_sync",{**fields,"address":"冲突"},"erp",400)
        clean={k:v for k,v in fields.items() if k!="source_version"}
        result=self.act("supplier_sync",{**clean,"address":"无序消息"},"erp")
        self.assertEqual((result["address"],result["source_version"]),("测试",2))

    def test_sla_starts_before_receipt_and_missing_legacy_deadline_is_visible(self):
        task=self.make_order()
        today=date.today()
        row=self.get("/api/overview").get_json()["tasks"][0]
        self.assertEqual((row["issued"],row["due"],row["received"]),
                         (today.isoformat(),(today+timedelta(days=15)).isoformat(),None))
        with patch("core.date",future_clock(16)):
            for op in ["purchase","promise"]:
                self.post("/api/control/"+op,{"supplier":SUPPLIER},"erp",409)
            self.assertEqual(self.act("receive",{"task":task},"vendor")["due"],row["due"])
        with closing(connect(self.database)) as db, db:
            db.execute("update task set issued=null,due=null where id=?",(task,))
        held=self.post("/api/control/purchase",{"supplier":SUPPLIER},"erp",409).get_json()
        self.assertEqual(held["unknown_due"][0]["id"],task)

    def test_overfull_packet_rolls_back_all_constituents(self):
        self.setup_material()
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":12},"vendor")
        cd="7440-43-9"
        self.act("chemical",{"cas":cd,"name":"合成镉"})
        packet={"material":MATERIAL,"name":"合成","class":"metal","model":"新","maker":"合成厂","supplier":SUPPLIER,
                "components":[{"cas":CAS,"ppm":500001},{"cas":cd,"ppm":500000}],"request_id":"overfull"}
        self.act("material_packet",packet,"vendor",400)
        composition=self.get("/api/material",{"material":MATERIAL},"vendor").get_json()["composition"]
        self.assertEqual([(r["cas"],r["ppm"]) for r in composition],[(CAS,12)])

    def test_customer_columns_include_values_with_units(self):
        self.approved()
        template={"customer":"公司","version":"V1","surveys":[]}
        self.act("template",{**template,"mapping":{" ":"cas"}},status=400)
        self.act("template",{**template,"mapping":{"CAS":"cas","成分":"composition","检测":"test_values"}})
        result=self.post("/api/delivery",{**BOM,"customers":["公司"],"preview":False})
        with zipfile.ZipFile(io.BytesIO(result.data)) as z:
            folder=json.loads(z.read("交付索引.json"))[0]["folder"]
            book=load_workbook(io.BytesIO(z.read(folder+"资料清单.xlsx")))
            headers,values=list(book.active.values)
            row=dict(zip(headers,values))
            self.assertEqual(row["CAS"],CAS)
            self.assertIn("300 ppm",row["成分"])
            self.assertIn("其它 999700 ppm",row["成分"])
            self.assertIn("Pb 300 ppm",row["检测"])

    def test_weight_and_customer_coverage_cannot_silently_pass(self):
        task = self.approved()
        with closing(connect(self.database)) as db, db:
            db.execute("update link set unit=? where material=?",("unknown",MATERIAL))
        judge = self.judge()
        self.assertEqual(judge["verdict"],"PENDING")
        self.assertTrue(any("用量重量" in gap for gap in judge["gaps"]))
        self.act("close",{"task":task},status=400)
        with closing(connect(self.database)) as db, db:
            db.execute("update link set unit=? where material=?",("mg",MATERIAL))
        self.act("standard",{"customer":"客户","version":"PLASTIC-ONLY","anchor":"合成测试",
                 "rules":[{"scope":"plastic","path":"test","substances":["Pb"],"op":"<=","ppm":500}]})
        self.assertEqual(self.judge()["verdict"],"PASS")
        scoped = self.judge("客户")
        self.assertEqual(scoped["verdict"],"PENDING")
        self.assertTrue(any("缺少适用的客户标准" in gap for gap in scoped["gaps"]))

    def test_customer_package_preserves_qualifiers_unregulated_by_applicable_rules(self):
        self.setup_material()
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1},"vendor")
        self.act("composition",{"material":MATERIAL,"cas":"/","ppm":999999},"vendor")
        self.upload("MSDS","MSDS-1")
        self.upload("TEST","=LITERAL",{"Pb":150,"Hg":"ND","Cd":"NA"})
        self.act("submit",{"material":MATERIAL},"vendor")
        self.act("approve",{"material":MATERIAL})
        self.act("link",self.link(),"vendor")
        self.standard()
        self.act("template",{"customer":"公司","version":"V1","mapping":{"检测":"test_values","=标题":"report"},"surveys":[]})
        response = self.post("/api/delivery",{**BOM,"customers":["公司"],"preview":False})
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            book = load_workbook(io.BytesIO(archive.read("customer-1/资料清单.xlsx")))
            header,data = list(book.active.rows)
            for row in (header,data):
                self.assertTrue(all(cell.data_type=="s" for cell in row))
            exports = dict(zip((cell.value for cell in header),(cell.value for cell in data)))
            self.assertEqual(exports["=标题"],"=LITERAL")
            self.assertEqual(exports["检测"],"Cd NA; Hg ND; Pb 150 ppm")
        self.standard(substances=["Hg"],version="APPLICABLE-HG")
        self.assertEqual("PENDING",self.judge()["verdict"])
        self.post("/api/delivery",{**BOM,"customers":["公司"],"preview":False},status=409)

    def test_xlsx_invalid_xml_character_is_replaced_and_cell_stays_literal(self):
        document = spreadsheet(["=不执行"],[["=SUM(1,2)\x01"]])
        sheet = load_workbook(io.BytesIO(document)).active
        self.assertEqual(sheet["A1"].data_type,"s")
        self.assertEqual(sheet["A2"].data_type,"s")
        self.assertEqual(sheet["A2"].value,"=SUM(1,2)�")
