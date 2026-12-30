import io
import json
import zipfile
from contextlib import closing
from unittest.mock import patch

from openpyxl import load_workbook
from core import connect
from customer_layouts import install
from test_workflows import BOM, ITEM, MATERIAL, RELATION, SUPPLIER, WorkbenchCase, pdf_fixture


def worksheet(archive,path):
    book=load_workbook(io.BytesIO(archive.read(path)),read_only=True)
    try:
        return list(book.active.values)
    finally:
        book.close()


class WorkingDeliveryTests(WorkbenchCase):
    def test_delivery_and_substance_export_keep_original_project_key_out_of_spreadsheets(self):
        from erp_legacy_bom import PROJECT
        from test_workflows import CAS
        self.setup_material()
        self.publish()
        self.act("link",self.link(),"vendor")
        self.act("bom",dict(project=PROJECT,bom="TEST-ROOT",item=ITEM),"erp")
        self.act("template",dict(customer="公司",version="T1",surveys=[],mapping={"物料":"item","项目":"project"}))
        payload=dict(project=PROJECT,bom="TEST-ROOT",customers=["公司"],preview=False,mode="working")
        with self.post("/api/delivery",payload) as reply, zipfile.ZipFile(io.BytesIO(reply.data)) as z:
            sheet=worksheet(z,"customer-1/资料清单（工作稿）.xlsx")
            self.assertEqual(sheet[1][0],ITEM)
            self.assertNotIn("旧 ERP",str(sheet))
        with self.get("/api/cas",dict(q=CAS,export="1")) as reply:
            book=load_workbook(io.BytesIO(reply.data),read_only=True)
            try:
                cells=str(list(book.active.values))
                self.assertIn("TEST-ROOT",cells)
                self.assertNotIn("旧 ERP",cells)
            finally:
                book.close()

    def test_partial_multi_customer_archive_writes_real_values_and_unlinked_bom_rows(self):
        self.setup_material()
        self.upload("TEST","ONLY-ROHS",{"Pb":0,"Cd":"ND"})
        self.act("link",self.link(),"vendor")
        self.act("item",{"item":"NO-LINK","description":"仅 ERP 料号"},"erp")
        self.act("bom",{**BOM,"item":"NO-LINK"},"erp")
        self.act("relation",{**RELATION,"item":"NO-LINK","active":True},"erp")
        with closing(connect(self.database)) as db,db:
            install(db,"qa")
        self.act("template",{"customer":"合成客户","version":"工作稿测试","surveys":["REACH"],
                 "mapping":{"报告":"report","已有读数":"test_values","结论":"verdict","供应商":"supplier"}})
        payload={**BOM,"customers":["合成客户","华为","未配置模板"],"preview":False}
        self.post("/api/delivery",payload,status=409)
        payload["mode"]="working"
        self.post("/api/delivery",payload,"vendor",400)
        self.post("/api/delivery",payload,"erp",400)
        with self.post("/api/delivery",payload) as reply, zipfile.ZipFile(io.BytesIO(reply.data)) as z:
            self.assertIn("delivery-working.zip",reply.headers["Content-Disposition"])
            index=json.loads(z.read("工作稿索引.json"))
            self.assertEqual([r["customer"] for r in index],payload["customers"])
            self.assertFalse(any("DoC" in name or name.endswith(".docx") for name in z.namelist()))
            for cust in index:
                self.assertEqual((cust["mode"],cust["ready"]),("working",False))
                folder=cust["folder"]
                sheet=worksheet(z,folder+"资料清单（工作稿）.xlsx")
                self.assertIn("NO-LINK",[r[0] for r in sheet[1:]])
                self.assertIn(ITEM,[r[0] for r in sheet[1:]])
                gap_rows=worksheet(z,folder+"资料缺口（工作稿）.xlsx")
                self.assertTrue(any(r[1]==ITEM and "MSDS" in r[-1] for r in gap_rows))
                self.assertTrue(any(r[1]=="NO-LINK" and "拆分" in r[-1] for r in gap_rows))
                self.assertEqual(len(cust["reports"]),1)
                ref=cust["reports"][0]
                self.assertEqual(z.read(folder+ref["path"]),pdf_fixture("ONLY-ROHS"))
            first=worksheet(z,index[0]["folder"]+"资料清单（工作稿）.xlsx")
            material=next(dict(zip(first[0],r)) for r in first[1:] if r[0]==ITEM)
            self.assertEqual(material["报告"],"ONLY-ROHS")
            self.assertIn("Pb 0 ppm",material["已有读数"])
            self.assertIn("Cd ND",material["已有读数"])
            self.assertEqual(material["供应商"],SUPPLIER)
            self.assertIsNone(material["结论"])
            self.assertIn("工作稿",index[1]["customer_workbook"])
            with io.BytesIO(z.read(index[1]["folder"]+index[1]["customer_workbook"])) as stream:
                wb=load_workbook(stream,read_only=True)
                self.assertIn("工作稿",str(list(wb["交付核对"].values)))
                self.assertIn("仅 ERP 料号",str(list(wb.active.values)))
                wb.close()
            self.assertTrue(any("缺客户模板" in r[-1] for r in worksheet(z,index[2]["folder"]+"资料缺口（工作稿）.xlsx")[1:]))

    def test_ambiguous_source_only_exports_bom_identity_and_corrupt_original_is_reported(self):
        self.setup_material()
        self.publish()
        self.act("link",self.link(),"vendor")
        self.act("relation",{**RELATION,"supplier":"其他供方","active":True},"erp")
        self.standard()
        self.template("公司")
        payload={**BOM,"customers":["公司"],"preview":False,"mode":"working"}
        with self.post("/api/delivery",payload) as reply, zipfile.ZipFile(io.BytesIO(reply.data)) as z:
            manifest=json.loads(z.read("工作稿索引.json"))[0]
            self.assertEqual(manifest["reports"],[])
            sheet=worksheet(z,"customer-1/资料清单（工作稿）.xlsx")
            self.assertEqual(dict(zip(*sheet)),{"物料":ITEM,"说明":"=SYNTHETIC ITEM","重量":None,"检测报告":None})
            self.assertFalse(any(n.endswith(".pdf") for n in z.namelist()))
        self.act("bom_source",{**BOM,"item":ITEM,"supplier":SUPPLIER})
        with patch("delivery.evidence_bytes",side_effect=ValueError("原件校验失败")):
            with self.post("/api/delivery",payload) as reply, zipfile.ZipFile(io.BytesIO(reply.data)) as z:
                manifest=json.loads(z.read("工作稿索引.json"))[0]
                self.assertFalse(manifest["ready"])
                self.assertTrue(all(r["path"] is None for r in manifest["reports"]))
                self.assertFalse(any(n.endswith(".pdf") for n in z.namelist()))
                self.assertTrue(any("摘要" in r[-1] for r in worksheet(z,"customer-1/资料缺口（工作稿）.xlsx")[1:]))
