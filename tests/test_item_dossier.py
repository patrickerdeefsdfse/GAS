"""The employee item download must keep each spreadsheet row tied to its source PDFs."""
import hashlib
import json
import posixpath
import zipfile
from contextlib import closing
from datetime import datetime
from io import BytesIO

from openpyxl import load_workbook

from core import connect
from files import store_file
from test_workflows import ITEM, RELATION, SUPPLIER, WorkbenchCase, pdf_fixture


class ItemDossierTests(WorkbenchCase):
    results = {"Pb": 0, "Cd": "ND", "Hg": "NA", "Cr6+": "ND µg/cm²", "PBB": 4,
               "PBDE": 5, "DEHP": 6, "BBP": 7, "DBP": 8, "DIBP": 9}

    def setUp(self):
        super().setUp()
        self.make_order()

    def material(self, db, code="DOC-A", supplier=SUPPLIER, model="MODEL-A"):
        db.execute("""insert into material(id,name,class,model,maker,supplier,state,revision)
            values(?,?,'金属',?,'测试厂',?,'PUBLISHED',1)""", (code,code,model,supplier))
        db.execute("""insert into link(item,material,path,quantity,weight,unit,valid_revision)
            values(?,?,'[]',1,5,'g',1)""", (ITEM,code))

    def report(self, db, material, kind, number, *, raw=None, revision=1, filename=None):
        data = pdf_fixture(number) if raw is None else raw
        sha = hashlib.sha256(data).hexdigest()
        db.execute("""insert into evidence(material,revision,kind,number,issued,expires,filename,sha,data,values_json)
            values(?,?,?,?,'2026-01-02','2027-01-01',?,?,?,?)""",
            (material,revision,kind,number,filename or number+".pdf",sha,data,
             json.dumps(self.results if kind=="TEST" else {})))
        return data

    def download(self, supplier=None):
        query = {"item":ITEM,"export":"dossier"}
        if supplier:
            query["supplier"] = supplier
        response = self.get("/api/item",query)
        try:
            self.assertEqual(response.mimetype,"application/zip")
            self.assertIn("attachment",response.headers["Content-Disposition"])
            with zipfile.ZipFile(BytesIO(response.data)) as archive:
                files = {name:archive.read(name) for name in archive.namelist()}
                self.assertEqual(len(files),len(archive.namelist()))
                self.assertTrue(all(posixpath.basename(name)==name and "\\" not in name for name in files))
            return files
        finally:
            response.close()

    def book(self, files):
        name, = [name for name in files if name.endswith(".xlsx")]
        book = load_workbook(BytesIO(files[name]))
        self.addCleanup(book.close)
        return book

    def test_screenshot_columns_and_two_exact_originals(self):
        with closing(connect(self.database)) as db,db:
            self.material(db)
            for cas,name,ppm in [("7440-50-8","铜",101250),("7440-31-5","锡",898750)]:
                db.execute("insert into chemical(cas,name) values(?,?)",(cas,name))
                db.execute("insert into composition(material,revision,cas,ppm) values('DOC-A',1,?,?)",(cas,ppm))
            rohs = self.report(db,"DOC-A","TEST","0000123")
            msds = self.report(db,"DOC-A","MSDS","MSDS-A")
        files = self.download()
        self.assertEqual(len(files),3)
        self.assertCountEqual([v for k,v in files.items() if k.endswith(".pdf")],[rohs,msds])
        sheet = self.book(files).active
        self.assertEqual((sheet.max_column,sheet.max_row),(20,4))
        self.assertEqual({str(r) for r in sheet.merged_cells.ranges},
                         {"F1:O1",*(f"{c}1:{c}2" for c in "ABCDEPQRST")})
        self.assertEqual([sheet.cell(1,i).value for i in [*range(1,6),*range(16,21)]],
                         ["物料编码","物料名称","均质材料名称","均质材料型号","材料类别",
                          "报告编号","报告日期","物质名称","CAS No.","物质含量%"])
        self.assertIn("Test Result",sheet["F1"].value)
        self.assertEqual([c.value for c in sheet[2][5:15]],list(self.results))
        components = {}
        for data in list(sheet.rows)[2:]:
            self.assertEqual([c.value for c in data[:5]],[ITEM,"=SYNTHETIC ITEM","DOC-A","MODEL-A","金属"])
            self.assertEqual(data[1].data_type,"s")
            self.assertEqual([c.value for c in data[5:15]],list(self.results.values()))
            self.assertEqual((data[15].value,data[15].data_type),("0000123","s"))
            self.assertEqual(data[16].value,datetime(2026,1,2))
            self.assertIn("%",data[19].number_format)
            components[data[18].value] = (data[17].value,data[19].value)
        self.assertEqual(components,{"7440-50-8":("铜",0.10125),"7440-31-5":("锡",0.89875)})

    def test_many_materials_duplicate_positions_and_shared_originals(self):
        with closing(connect(self.database)) as db,db:
            self.material(db,"A")
            self.material(db,"B")
            db.execute("""insert into link(item,material,path,quantity,weight,unit,valid_revision)
                values(?,'A','[{"name":"端子","qty":1}]',1,1,'g',1)""",(ITEM,))
            a = self.report(db,"A","TEST","TEST-A",filename="result.pdf")
            b = self.report(db,"B","TEST","TEST-B",filename="result.pdf")
            shared = self.report(db,"A","MSDS","COMMON")
            self.report(db,"B","MSDS","COMMON",raw=shared)
        files = self.download()
        self.assertEqual(len(files),3)
        nested, = [v for k,v in files.items() if k.endswith(".zip")]
        with zipfile.ZipFile(BytesIO(nested)) as reports:
            self.assertEqual(len(set(reports.namelist())),2)
            self.assertCountEqual([reports.read(n) for n in reports.namelist()],[a,b])
        self.assertEqual([v for n,v in files.items() if n.endswith(".pdf")],[shared])
        book = self.book(files)
        lines = list(book.active.values)[2:]
        self.assertCountEqual([(line[2],line[15]) for line in lines],[("A","TEST-A"),("B","TEST-B")])
        indexed = list(book["报告索引"].values)[1:]
        self.assertEqual(len(indexed),2)
        for row in indexed:
            line,material = int(row[0]),row[1]
            self.assertEqual(book.active.cell(line,3).value,material)
            outer,inner = row[6].split(" / ")
            with zipfile.ZipFile(BytesIO(files[outer])) as originals:
                self.assertEqual(originals.read(inner),pdf_fixture("TEST-"+material))
            self.assertEqual(files[row[7]],shared)

    def test_supplements_only_include_current_nonremoved_slot_files(self):
        with closing(connect(self.database)) as db,db:
            self.material(db)
            primary = self.report(db,"DOC-A","TEST","TEST-A")
            msds = self.report(db,"DOC-A","MSDS","MSDS-A")
            supplement = pdf_fixture("TRANSLATION")
            for slot,version,raw in [("extra-1",1,pdf_fixture("REPLACED")),("extra-1",2,supplement),
                                     ("extra-2",1,pdf_fixture("REMOVED")),("extra-2",2,None)]:
                db.execute("insert into material_file_version values('DOC-A',1,'TEST',?,?,?,?,?,?)",
                           (slot,version,store_file(db,raw) if raw else "","scan.pdf","tester","2026-01-02"))
        files = self.download()
        nested, = [v for k,v in files.items() if k.endswith(".zip")]
        with zipfile.ZipFile(BytesIO(nested)) as docs:
            self.assertCountEqual([docs.read(n) for n in docs.namelist()],[primary,supplement])
        self.assertEqual([v for n,v in files.items() if n.endswith(".pdf")],[msds])

    def test_unknown_item_and_only_unpublished_material_have_no_download(self):
        self.get("/api/item",{"item":"missing","export":"dossier"},status=404)
        with closing(connect(self.database)) as db,db:
            self.material(db)
            db.execute("update material set state='DRAFT' where id='DOC-A'")
            db.execute("update link set valid_revision=0 where material='DOC-A'")
        missing = self.get("/api/item",{"item":ITEM,"export":"dossier"},status=409)
        self.assertIn("已发布",missing.get_json()["error"])

    def test_damaged_and_absent_reports_are_identified_without_substituting_a_pdf(self):
        with closing(connect(self.database)) as db,db:
            self.material(db,"A")
            self.material(db,"B")
            rohs = self.report(db,"A","TEST","ROHS-A")
            self.report(db,"A","MSDS","DAMAGED")
            db.execute("update evidence set data=? where number='DAMAGED'",(b"damaged",))
        files = self.download()
        self.assertEqual(len(files),2)
        self.assertEqual([v for n,v in files.items() if n.endswith(".pdf")],[rohs])
        book = self.book(files)
        notes = " ".join(str(cell) for row in book["资料提示"].values for cell in row if cell is not None)
        self.assertIn("MSDS",notes)
        self.assertIn("B",notes)
        self.assertIn("RoHS",notes)

    def test_employee_selects_one_supplier_when_item_has_multiple_sources(self):
        other = "合成供应商 B"
        self.act("relation",{**RELATION,"supplier":other,"active":True},"erp")
        with closing(connect(self.database)) as db,db:
            for code,supplier in [("A",SUPPLIER),("B",other)]:
                self.material(db,code,supplier)
                self.report(db,code,"TEST","ROHS-"+code)
                self.report(db,code,"MSDS","MSDS-"+code)
        query = {"item":ITEM,"export":"dossier"}
        ambiguous = self.get("/api/item",query,status=409).get_json()
        self.assertEqual({s["code"] for s in ambiguous["suppliers"]},{SUPPLIER,other})
        files = self.download(SUPPLIER)
        self.assertCountEqual([v for n,v in files.items() if n.endswith(".pdf")],
                              [pdf_fixture("ROHS-A"),pdf_fixture("MSDS-A")])
        self.assertEqual([r[2] for r in list(self.book(files).active.values)[2:]],["A"])
        for who in ("vendor","other","erp"):
            result = self.clients[who].get("/api/item",query_string={**query,"supplier":SUPPLIER})
            self.assertIn(result.status_code,(400,403))
            self.assertTrue(result.is_json)
        self.assertEqual(self.app.test_client().get("/api/item",query_string=query).status_code,401)

    def test_draft_revision_cannot_supply_a_new_report_or_new_material_identity(self):
        with closing(connect(self.database)) as db,db:
            self.material(db)
            self.report(db,"DOC-A","TEST","OLD-TEST")
            self.report(db,"DOC-A","MSDS","OLD-MSDS")
        self.act("revise",{"material":"DOC-A","revision":1,"reason":"合成测试变更"},"vendor")
        with closing(connect(self.database)) as db,db:
            db.execute("update material set name='NEW-DRAFT', model='DRAFT-MODEL' where id='DOC-A'")
            self.report(db,"DOC-A","TEST","DRAFT-TEST",revision=2)
        files = self.download()
        self.assertCountEqual([v for n,v in files.items() if n.endswith(".pdf")],
                              [pdf_fixture("OLD-TEST"),pdf_fixture("OLD-MSDS")])
        row = list(self.book(files).active.values)[2]
        self.assertEqual((row[2],row[3],row[15]),("DOC-A","MODEL-A","OLD-TEST"))
