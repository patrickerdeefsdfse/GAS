import io
import base64
import hashlib
import json
from pathlib import Path
import zipfile
from contextlib import closing
from unittest.mock import patch
from xml.etree import ElementTree

from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell

from core import connect
from customer_layouts import VERSION, install, layouts
from test_workflows import WorkbenchCase


class BlankCustomerTemplateTest(WorkbenchCase):
    def test_blank_presets_keep_reviewed_sheets_merged_headers_and_no_sample_rows(self):
        with closing(connect(self.database)) as db,db:
            install(db,"QA")
        for name,sections in layouts().items():
            with self.subTest(customer=name):
                if name=="华为":
                    continue  # This version has a native XLS blank, covered below.
                reply=self.get("/api/templates/blank",{"customer":name,"version":VERSION})
                self.assertEqual(reply.headers["X-Template-Source"],"reviewed-layout")
                self.assertIn("attachment",reply.headers["Content-Disposition"])
                self.assertIn("no-store",reply.headers["Cache-Control"])
                with closing(load_workbook(io.BytesIO(reply.data))) as book:
                    self.assertEqual(book.sheetnames,[s["title"] for s in sections])
                    for sheet,section in zip(book,sections):
                        values={c.coordinate:c.value for row in sheet for c in row if c.value is not None}
                        expected={k:v for k,v in section["headers"].items() if not isinstance(sheet[k],MergedCell)}
                        self.assertEqual(values,expected)
                        self.assertEqual({str(m) for m in sheet.merged_cells.ranges},set(section["merges"]))
                        self.assertFalse(any(c.data_type=="f" for row in sheet for c in row))
        query={"customer":"老板","version":VERSION,"format":"docx"}
        reply=self.get("/api/templates/blank",query)
        try:
            self.assertEqual(reply.headers["X-Template-Source"],"reviewed-form")
            with zipfile.ZipFile(io.BytesIO(reply.data)) as archive:
                doc=ElementTree.fromstring(archive.read("word/document.xml"))
                text="".join(doc.itertext())
                self.assertIn("待复核签署",text)
                self.assertIn("□符合/□不符合",text)
                self.assertNotRegex(text,r"示例报告|示例材料|☑|WAMA2000-LB")
                self.assertFalse(any(n.startswith(("word/embeddings/","word/media/")) for n in archive.namelist()))
        finally:
            reply.close()
        self.get("/api/templates/blank",{**query,"customer":"华为"},status=400)
        with patch("customer_templates.Path.is_file",return_value=False):
            self.get("/api/templates/blank",query,status=404)
        with patch("customer_templates.layouts",return_value={"华为":[]}):
            self.get("/api/templates/blank",{"customer":"华为","version":VERSION},status=409)

    def test_mapped_blank_is_version_specific_and_contains_only_published_column_names(self):
        with closing(connect(self.database)) as db,db:
            for version,mapping,active in (("A",{"旧版编号":"item","=1+1":"report"},0),
                                           ("B",{"当前编号":"item","当前报告号":"report"},1)):
                db.execute("insert into template values(?,?,?,?,?)",("华为",version,json.dumps(mapping),"[]",active))
        base={"customer":"华为","version":"A"}
        for version,headers in (("A",["旧版编号","=1+1"]),("B",["当前编号","当前报告号"])):
            reply=self.get("/api/templates/blank",{**base,"version":version})
            self.assertEqual(reply.headers["X-Template-Source"],"published-columns")
            with closing(load_workbook(io.BytesIO(reply.data))) as book:
                self.assertEqual(list(book.active.values),[tuple(headers)])
                self.assertEqual(book.active["B1"].data_type,"s")
        self.get("/api/templates/blank",base,"vendor",403)
        self.get("/api/templates/blank",base,"erp",403)
        self.get("/api/templates/blank",{**base,"version":"absent"},status=404)
        self.get("/api/templates/blank",{**base,"format":"xlsm"},status=400)
        self.get("/api/templates/blank",{"customer":"华为"},status=400)

    def test_native_blank_is_specific_to_the_installed_huawei_version(self):
        from template_original import HUAWEI_BLANK
        with closing(connect(self.database)) as db,db:
            install(db,"QA")
            db.execute("insert into template values(?,?,?,?,?)",("华为","其他版","{}","[]",0))
            db.execute("insert into customer_template_layout values(?,?,?)",("华为","其他版","华为"))
        fixture=Path(__file__).parent/"fixtures"/"synthetic-blank.xls"
        target=HUAWEI_BLANK if HUAWEI_BLANK.is_file() else fixture
        query={"customer":"华为","version":VERSION}
        with patch("customer_templates.HUAWEI_BLANK",target):
            reply=self.get("/api/templates/blank",query)
            try:
                self.assertEqual(reply.headers["X-Template-Source"],"original-layout")
                self.assertEqual(reply.mimetype,"application/vnd.ms-excel")
                self.assertEqual(reply.data,target.read_bytes())
                self.assertIn(".xls",reply.headers["Content-Disposition"])
            finally:
                reply.close()
        self.get("/api/templates/blank",{**query,"format":"xlsx"},status=400)
        self.assertEqual(self.get("/api/templates/blank",{**query,"version":"其他版"}).headers["X-Template-Source"],"reviewed-layout")
        with patch("customer_templates.HUAWEI_BLANK",fixture.with_name("missing.xls")):
            self.get("/api/templates/blank",query,status=404)
        metadata=self.get("/api/overview").get_json()["templates"]
        self.assertEqual(next(r for r in metadata if r["customer"]=="华为" and r["version"]==VERSION)["blank_source"],"original-layout")

    def test_publish_exact_original_by_version_and_rollback_invalid_original(self):
        from customer_templates import PRESETS
        from customer_layouts import blank_layout_workbook
        customer="原件测试客户"
        spec={"customer":customer,"preset":"客户专用","mapping":PRESETS["客户专用"]["mapping"],"surveys":[]}
        originals=[("v1","供客户使用的原件.XLSX",blank_layout_workbook("华为")),
                   ("v2","原始空白版本.xls",(Path(__file__).parent/"fixtures"/"synthetic-blank.xls").read_bytes())]
        for version,filename,raw in originals:
            payload={**spec,"version":version}
            self.post("/api/templates/trial",payload)
            file={"filename":filename,"data":base64.b64encode(raw).decode(),"confirmed_blank":True}
            self.act("template",{**payload,"blank_original":file})
        for version,filename,raw in originals:
            reply=self.get("/api/templates/blank",{"customer":customer,"version":version})
            self.assertEqual(reply.headers["X-Template-Source"],"uploaded-original")
            self.assertEqual(reply.data,raw)
            self.assertIn(filename.rsplit(".",1)[1].lower(),reply.headers["Content-Disposition"].lower())
        new={**spec,"version":"bad"}
        self.post("/api/templates/trial",new)
        base={"filename":"safe.xlsx","data":base64.b64encode(originals[0][2]).decode(),"confirmed_blank":True}
        for wrong in ({"confirmed_blank":False},{"filename":"wrong.xls"},{"filename":"a/unsafe.xlsx"},{"data":"!!!"},
                      {"data":base64.b64encode(b"PK\x03\x04broken").decode()}):
            self.act("template",{**new,"blank_original":{**base,**wrong}},status=400)
        self.act("template",{**new,"blank_original":base},"vendor",403)
        self.act("template",{**new,"blank_original":base},"erp",403)
        with closing(connect(self.database)) as db:
            active=db.execute("select version from template where customer=? and active=1",(customer,)).fetchone()
            self.assertEqual(active[0],"v2")
            self.assertEqual(db.execute("select count(*) from customer_template_original").fetchone()[0],2)
            details=str(db.execute("select detail from audit where action='template' order by id desc limit 1").fetchone()[0])
            self.assertIn(hashlib.sha256(originals[1][2]).hexdigest(),details)
            self.assertNotIn(base64.b64encode(originals[1][2]).decode(),details)
        meta={r["version"]:r for r in self.get("/api/overview").get_json()["templates"] if r["customer"]==customer}
        self.assertEqual(meta["v2"]["blank_source"],"uploaded-original")
        self.assertEqual(meta["v2"]["blank_filename"],originals[1][1])
        self.assertNotIn("content",meta["v2"])
