import io
import json
import zipfile
import hashlib
from xml.etree import ElementTree as ET
from contextlib import closing

from openpyxl import load_workbook
from core import connect
from private_samples import private_sample_manifest
from customer_layouts import MAPPING, install, layouts, layout_workbook, trial_material
from test_workflows import BOM, WorkbenchCase


class CustomerLayoutTest(WorkbenchCase):
    def test_supplemental_rows_reference_unique_originals_and_customer_units(self):
        self.setup_material()
        halogen=self.upload("HALOGEN","H-REPORT",{"Cl":0,"Br":"ND"})
        self.upload("REACH","SVHC-REPORT",{"SVHC-004":18})
        self.standard()
        rohs=self.publish()
        for part in ("left","right"):
            self.act("link",self.link(path=[{"name":part,"qty":1}]),"vendor")
        with closing(connect(self.database)) as db,db:
            db.execute("insert into report_metadata(evidence_id,issuer,conclusion) values(?,?,?)",
                       (halogen,"无卤检测机构","已检测"))
            db.execute("insert into report_metadata(evidence_id,issuer,conclusion) values(?,?,?)",
                       (rohs,"RoHS检测机构","已检测"))
            for report,sample in ((halogen,"卤素样品"),(rohs,"RoHS样品")):
                db.execute("insert into evidence_sample(evidence_id,sample) values(?,?)",(report,sample))
            install(db,"template-qa")
        self.template("普通客户")
        for customer in ("思科","赛立鸿","华为","比亚迪","洲明","普通客户"):
            self.standard(customer)
            reply=self.post("/api/delivery",{**BOM,"customers":[customer],"preview":False})
            with zipfile.ZipFile(io.BytesIO(reply.data)) as archive:
                manifest=json.loads(archive.read("交付索引.json"))[0]
                base=manifest["folder"]
                def book(field):
                    return load_workbook(io.BytesIO(archive.read(base+manifest[field])))
                table=list(book("supplemental_results").active.values)
                self.assertEqual({row[4]:row[8] for row in table[1:]},{"Cl":0,"Br":"ND","SVHC-004":18})
                self.assertEqual(len(table),4)
                for row in table[1:]:
                    self.assertEqual(row[9],"ppm")
                    self.assertEqual(hashlib.sha256(archive.read(base+row[12])).hexdigest(),row[13])
                if customer=="思科":
                    sheet=book("customer_workbook")["Lab Data"]
                    columns=("C","D","E","G","I","S","U","V","W")
                    for start in (6,8):
                        self.assertEqual([sheet[f"{c}{start}"].value for c in columns],
                            ["RoHS检测机构","TEST-1.pdf","TEST-1","RoHS样品",300,"ppm",None,None,None])
                        self.assertEqual([sheet[f"{c}{start+1}"].value for c in columns],
                            ["无卤检测机构","H-REPORT.pdf","H-REPORT","卤素样品",None,None,0,"ND","ppm"])
                if customer=="赛立鸿":
                    sheet=book("customer_workbook").active
                    self.assertEqual([sheet[cell].value for cell in ("U7","W7","X7","Y7")],["无卤检测机构","H-REPORT",0,"ND"])
                if customer in ("华为","比亚迪","洲明"):
                    title,ref,lead,chlorine,weight={
                        "华为":("测试记录","AE","F","Q",None),
                        "比亚迪":("sheet1","Y","K","U","E"),
                        "洲明":("均质材料宣告书(MCD)","J","N","X","E"),
                    }[customer]
                    sheet=book("customer_workbook")[title]
                    halogen_rows=[i for i in range(1,sheet.max_row+1) if sheet[f"{ref}{i}"].value=="H-REPORT"]
                    self.assertEqual(len(halogen_rows),2)
                    for i in halogen_rows:
                        self.assertEqual(sheet[f"{chlorine}{i}"].value,0)
                        self.assertIsNone(sheet[f"{lead}{i}"].value)
                        if weight:
                            self.assertIsNone(sheet[f"{weight}{i}"].value)
                    rohs_rows=[i for i in range(1,sheet.max_row+1) if sheet[f"{ref}{i}"].value=="TEST-1"]
                    self.assertTrue(rohs_rows)
                    for i in rohs_rows:
                        self.assertIsNone(sheet[f"{chlorine}{i}"].value)

    def test_combined_original_and_missing_supplemental_metadata(self):
        self.setup_material()
        # Both report types reference the same PDF, report number and material.
        halogen=self.upload("HALOGEN","TEST-1",{"F":7})
        self.standard()
        rohs=self.publish()
        self.act("link",self.link(),"vendor")
        with closing(connect(self.database)) as db,db:
            install(db,"template-qa")
        self.standard("思科")
        def export():
            result=self.post("/api/delivery",{**BOM,"customers":["思科"],"preview":False})
            with zipfile.ZipFile(io.BytesIO(result.data)) as archive:
                entry=json.loads(archive.read("交付索引.json"))[0]
                return load_workbook(io.BytesIO(archive.read(entry["folder"]+entry["customer_workbook"])))["Lab Data"]
        sheet=export()
        self.assertEqual(sheet.max_row,7)
        with closing(connect(self.database)) as db,db:
            for eid in (rohs,halogen):
                db.execute("insert into evidence_sample(evidence_id,sample) values(?,?)",(eid,"样品A"))
        sheet=export()
        self.assertEqual(sheet.max_row,6)
        self.assertEqual([sheet[cell].value for cell in ("E6","I6","S6","W6","X6")],
                         ["TEST-1",300,"ppm","ppm",7])
        # Even the same PDF can have multiple samples. Missing provenance on the
        # halogen registration must never inherit the RoHS sample or laboratory.
        with closing(connect(self.database)) as db,db:
            db.execute("delete from evidence_sample where evidence_id=?",(halogen,))
            db.execute("insert into report_metadata(evidence_id,issuer,conclusion) values(?,?,?)",
                       (rohs,"RoHS检测机构","已检测"))
        sheet=export()
        self.assertEqual(sheet.max_row,7)
        self.assertEqual([sheet[cell].value for cell in ("C6","G6","X6","C7","E7","G7","X7")],
                         ["RoHS检测机构","样品A",None,None,"TEST-1",None,7])
        with closing(connect(self.database)) as db,db:
            db.execute("update evidence set values_json='{}' where id=?",(halogen,))
        sheet=export()
        self.assertEqual(sheet.max_row,6)
        self.assertIsNone(sheet["W6"].value)

    def test_trial_all_customers_are_clean_and_cannot_be_misbound(self):
        private_markers = private_sample_manifest().get("template_markers", {})
        options=self.get("/api/templates/presets").get_json()["layouts"]
        self.assertEqual(len(options),10)
        self.assertEqual(len({s["source_sha"] for ss in layouts().values() for s in ss}),11)
        for customer in options:
            with self.subTest(customer=customer):
                form=dict(preset=customer,customer=customer,version="演练版",mapping=MAPPING,surveys=[])
                self.act("template",form,status=400)
                self.post("/api/templates/trial",form)
                result=self.get("/api/templates/trial-file",{"customer":customer,"version":"演练版"})
                book=load_workbook(io.BytesIO(result.data))
                self.assertEqual(book.sheetnames,options[customer]["sheets"]+["交付核对"])
                text=" ".join(str(c.value) for ws in book for row in ws for c in row if c.value is not None)
                self.assertIn("示例",text)
                self.assertNotRegex(text, r"(?i)\b(?:SHAEC|SZXEC|CANEC)\d+|\b1[3-9]\d{9}\b|[\w.+-]+@[\w.-]+\.[a-z]{2,}")
                for marker in private_markers.get("workbook", []):
                    self.assertNotIn(marker,text)
                self.assertFalse(any(c.data_type=="f" for sheet in book for row in sheet for c in row))
                self.act("template",form)
                if customer=="老板":
                    document=self.get("/api/templates/trial-file",{"customer":customer,"version":"演练版","format":"docx"})
                    with zipfile.ZipFile(io.BytesIO(document.data)) as word:
                        content="".join(ET.fromstring(word.read("word/document.xml")).itertext())
                        for text in ("示例报告","示例材料","待复核签署","□符合/□不符合"):
                            self.assertIn(text,content)
                        self.assertNotRegex(content, r"(?i)\b(?:SHAEC|SZXEC|CANEC)\d+|@[\w.-]+\.[a-z]{2,}|☑")
                        for marker in private_markers.get("document", []):
                            self.assertNotIn(marker, content)
                self.post("/api/templates/trial",{**form,"customer":"他方"},status=400)

    def test_current_source_drives_fujitsu_cells_and_a17_blocks_unsigned_reviews(self):
        self.setup_material()
        self.standard()
        self.publish(lead=73)
        self.act("link",self.link(path=[{"name":"一级部件","qty":4}],weight=25,unit="mg",quantity=2),"vendor")
        self.template("海尔")
        with closing(connect(self.database)) as db, db:
            db.execute("begin immediate")
            self.assertEqual(len(install(db,"template-qa")),9)
            self.assertEqual(install(db,"template-qa"),[])
        args={**BOM,"customers":["富士通"],"preview":False}
        self.post("/api/delivery",args,status=409)
        self.standard("富士通")
        response=self.post("/api/delivery",args)
        with zipfile.ZipFile(io.BytesIO(response.data)) as z:
            manifest=json.loads(z.read("交付索引.json"))[0]
            book=load_workbook(io.BytesIO(z.read(manifest["folder"]+manifest["customer_workbook"])))
            sheet=book["零部件清单及RoHS测试结果"]
            self.assertEqual(sheet["J6"].value,73)
            self.assertEqual(sheet["H6"].value,"TEST-1")
            self.assertIsNone(sheet["C6"].value)
            self.assertEqual(sheet["D6"].data_type,"s")
            self.assertTrue(sheet["D6"].value.startswith("="))
            self.assertFalse(any("海尔" in name for name in z.namelist()))
        self.standard("比亚迪")
        response=self.post("/api/delivery",{**args,"customers":["比亚迪"]})
        with zipfile.ZipFile(io.BytesIO(response.data)) as z:
            manifest=json.loads(z.read("交付索引.json"))[0]
            sheet=load_workbook(io.BytesIO(z.read(manifest["folder"]+manifest["customer_workbook"]))).active
            self.assertEqual(sheet["E4"].value,200)
            self.assertAlmostEqual(sheet["I4"].value+sheet["I5"].value,200)
        from a17_policy import company_standard
        self.act("standard",company_standard())
        self.post("/api/delivery",args,status=409)

    def test_weight_and_percent_columns_and_area_units(self):
        material=trial_material()
        material["area_reading"]="0.07 µg/cm²"
        material["parts"]=[dict(name_en="Copper",name_zh="铜",name="铜",cas="7440-50-8",ppm=900000),
                           dict(name_en="Other",name_zh="其他",name="其他",cas="/",ppm=100000)]
        book=load_workbook(io.BytesIO(layout_workbook("比亚迪",[material])))
        sheet=book.active
        self.assertEqual(sheet["G4"].value,"Copper")
        self.assertEqual(sheet["I4"].value,9)
        self.assertEqual(sheet["J4"].value,.9)
        self.assertIn("%",sheet["J4"].number_format)
        self.assertIsNone(sheet["E5"].value)
        self.assertIsNone(sheet["H5"].value)
        self.assertIsNone(sheet["N4"].value)
        self.assertIn("0.07 µg/cm²",str(list(book["交付核对"].values)))
