"""The employee item download must keep each spreadsheet row tied to its source PDFs."""
import hashlib
import json
import os
import posixpath
import zipfile
from contextlib import closing
from datetime import datetime
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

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

    def product_rows(self, book, title="BOM清单"):
        self.assertEqual(book.active.title,title)
        header,*lines=book.active.values
        self.assertEqual(header[:26],(
            "序号","供应商","供应商状态","物料编号","中文名称","英文名称","规格描述","环保要求","零件重量（mg）",
            "数量","单位","品牌 / 制造商","厂家型号","供应商编码","供货来源","层级","母件料号","修订版","备注",
            "豁免条款","RoHS测试报告编码","RoHS测试报告日期","REACH测试报告编码","REACH测试报告日期",
            "无卤测试报告编码","无卤测试报告日期"))
        return lines

    def direct(self, **query):
        result = self.get("/api/item", {"export":"dossier","download":"files",**query}).get_json()
        files = {}
        self.assertTrue(result["files"][0]["name"].endswith(".xlsx"))
        for entry in result["files"]:
            name = entry["name"]
            self.assertNotIn(name,files)
            self.assertEqual(posixpath.basename(name),name)
            self.assertTrue(name.endswith((".xlsx",".pdf")))
            with self.get(entry["url"]) as response:
                self.assertIn("attachment",response.headers["Content-Disposition"])
                self.assertIn("no-store",response.headers["Cache-Control"])
                self.assertNotEqual(response.mimetype,"application/zip")
                files[name] = response.data
                self.assertEqual(entry["size"],len(response.data))
        return result, files

    def test_direct_empty_product_download_is_one_readable_workbook(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into item values('R07030867','测试电源')")
        result, files = self.direct(item="R07030867",scope="formal")
        self.assertEqual(list(files),["R07030867-物料明细.xlsx"])
        self.assertGreater(result["warnings"],0)
        book=self.book(files)
        product,=self.product_rows(book,"料号清单")
        self.assertEqual(product[:5],(None,None,None,"R07030867","测试电源"))
        self.assertEqual(product[8:10],(None,None))
        self.assertEqual(book["物料明细"]["A3"].value,"R07030867")
        url=result["files"][0]["url"]
        self.get(url,user="vendor",status=403)
        from employee_downloads import _root
        with closing(connect(self.database)) as db:
            folder=_root(db)/url.split("/")[3]
        self.assertTrue(folder.is_dir())
        with patch("employee_downloads.time") as clock:
            clock.time.return_value=result["expires"]+1
            self.get(url,status=404)
        self.assertFalse(folder.exists())

    def test_direct_download_keeps_model_names_and_business_codes_without_internal_source_labels(self):
        from erp_legacy_source import MANUFACTURER_LABEL, MODEL_LABEL
        from erp_record_details import store_reference
        item = "R-EXPORT"
        with closing(connect(self.database)) as db, db:
            db.execute("insert into item values(?,'电阻')",(item,))
            for maker, model, code, ident in (("国巨","AC0805FR-0725K5L","10226650","10226650"),
                                              ("中络","","162133","162133"),
                                              ("实测品牌","123456","BUSINESS-123","162134")):
                key=(item,SUPPLIER,(model+" · " if model else "")+MODEL_LABEL+ident,MANUFACTURER_LABEL+maker)
                db.execute("insert into relation values(?,?,?,?,1,'')",key)
                store_reference(db,"manufacturers",(item,maker,code),dict(
                    item=item,manufacturer_name=maker,manufacturer_code=maker,brand=key[3],model_name=model,
                    model_code=code,model_id=ident,active=True))
                store_reference(db,"sources",key,dict(details=dict(manufacturer_code=maker,model_code=code,model_id=ident)))
        _,files=self.direct(item=item)
        book=self.book(files)
        product=self.product_rows(book,"料号清单")
        self.assertCountEqual([r[11:13] for r in product],[("国巨","AC0805FR-0725K5L"),("中络",None),("实测品牌","123456")])
        makers=list(book["制造商明细"].values)[1:]
        self.assertCountEqual([r[4:7] for r in makers],[("国巨","AC0805FR-0725K5L","—"),("中络","—","—"),
                                                       ("实测品牌","123456","BUSINESS-123")])
        cells=str([row for sheet in book for row in sheet.values])
        for internal in ("旧 ERP","10226650","162133","162134"):
            self.assertNotIn(internal,cells)

    def test_direct_flat_originals_keep_index_and_supplier_separation(self):
        other="合成供应商 B"
        self.act("relation",{**RELATION,"supplier":other,"active":True},"erp")
        with closing(connect(self.database)) as db,db:
            for mid in ("A","B","C"):
                self.material(db,mid,other if mid=="C" else SUPPLIER)
                self.report(db,mid,"TEST","T-"+mid,filename="同名测试.pdf")
                self.report(db,mid,"MSDS","COMMON")
        _,files=self.direct(item=ITEM)
        self.assertEqual(len(files),7)
        self.assertEqual(sum(k.endswith(".xlsx") for k in files),2)
        weights=[]
        for name,data in files.items():
            if name.endswith(".xlsx"):
                book=self.book({name:data})
                row,=self.product_rows(book,"料号清单")
                self.assertEqual((row[3],row[13]),(ITEM,book["基础信息"]["B4"].value))
                self.assertEqual(book["物料明细"]["A3"].value,ITEM)
                weights.append((row[13],row[8]))
        self.assertCountEqual(weights,[(SUPPLIER,10000),(other,5000)])
        _,single=self.direct(item=ITEM,supplier=SUPPLIER)
        self.assertEqual(len(single),4)
        book=self.book(single)
        self.assertEqual(book.active.title,"物料明细")
        for row in list(book["报告索引"].values)[1:]:
            self.assertEqual(single[row[6]],pdf_fixture("T-"+row[1]))
            self.assertEqual(single[row[7]],pdf_fixture("COMMON"))
        self.assertNotIn(pdf_fixture("T-C"),single.values())

    def test_direct_budget_reserves_concurrent_generations_without_leaking_partial_files(self):
        from core import Problem
        from employee_downloads import MAX_BATCH_BYTES, _root, file_set
        alice = {"name":"Alice","role":"reviewer"}
        bob = {"name":"Bob","role":"reviewer"}
        with closing(connect(self.database)) as db:
            with patch("employee_downloads.MAX_ACTIVE_PER_EMPLOYEE",1), file_set(db, alice) as active:
                with self.assertRaisesRegex(Problem,"批次"):
                    with file_set(db, alice):
                        self.fail("active batch did not reserve an employee slot")
                with patch("employee_downloads.MAX_TEMP_BYTES",MAX_BATCH_BYTES):
                    with self.assertRaisesRegex(Problem,"暂存空间"):
                        with file_set(db, bob):
                            self.fail("unfinished generation did not reserve storage")
                with patch("employee_downloads.MAX_BATCH_BYTES",10):
                    with self.assertRaisesRegex(Problem,"清单过大"):
                        active.writestr("report.xlsx",b"12345678901")
            self.assertFalse(list(p for p in _root(db).iterdir() if p.is_dir()))

    def test_direct_references_originals_without_copy_and_refuses_changed_file(self):
        from employee_downloads import _root
        with closing(connect(self.database)) as db,db:
            self.material(db)
            data=self.report(db,"DOC-A","TEST","ON-DISK")
            sha=store_file(db,data)
            db.execute("update evidence set data=? where sha=?",(b"",sha))
            root=_root(db)
        result,files=self.direct(item=ITEM)
        self.assertIn(data,files.values())
        batch=result["lease"]["batch"]
        folder=root/batch
        pdf=next(row for row in result["files"] if row["name"].endswith(".pdf"))
        self.assertNotIn("sha",pdf)
        self.assertNotIn(sha,pdf["url"])
        self.assertFalse((folder/pdf["url"].split("/")[4]).exists())
        path=Path(os.environ["ENV_ATTACHMENT_DIR"])/sha[:2]/(sha+".pdf")
        # Verify a same-size corruption is detected even after the list is created.
        path.write_bytes(b"!" + data[1:])
        self.get(pdf["url"],status=404)
        with patch("employee_downloads.time") as clock, patch("employee_downloads.Path.replace", side_effect=FileNotFoundError):
            clock.time.return_value=result["expires"]-5
            self.post(f"/api/employee-downloads/{batch}/renew",{},status=404)
        self.assertFalse(list(folder.glob("*.tmp")))
        self.assertTrue(path.exists())

    def test_direct_renewal_is_owned_bounded_and_cannot_revive_expired_files(self):
        from employee_downloads import LIFETIME, SECONDS_PER_FILE
        from test_workflows import account, sign_in_fixture
        with closing(connect(self.database)) as db, db:
            self.material(db)
            self.report(db,"DOC-A","TEST","TEST")
            account(db,"colleague","SYNTHETIC-passphrase-67","reviewer","")
        self.clients["colleague"]=self.app.test_client()
        sign_in_fixture(self.clients["colleague"],self.database,"colleague")
        result,files=self.direct(item=ITEM)
        batch=result["lease"]["batch"]
        url=result["files"][-1]["url"]
        renew=f"/api/employee-downloads/{batch}/renew"
        self.assertIn(batch,url)
        self.assertLessEqual(result["lease"]["seconds"],LIFETIME)
        self.post(renew,{},user="vendor",status=403)
        self.post(renew,{},user="colleague",status=404)
        self.get(url,user="colleague",status=404)
        with patch("employee_downloads.time") as clock:
            clock.time.return_value=result["expires"]-20
            extended=self.post(renew,{}).json
            self.assertEqual(extended["expires"],result["expires"]+len(files)*SECONDS_PER_FILE)
            self.assertIsNone(extended["lease"]["batch"])
            clock.time.return_value=result["expires"]+1
            with self.get(url) as response:
                self.assertEqual(response.data,files[result["files"][-1]["name"]])
            self.assertEqual(self.post(renew,{}).json["expires"],extended["expires"])
            clock.time.return_value=extended["expires"]
            self.post(renew,{},status=404)
            self.get(url,status=404)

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
        self.assertEqual(sheet.title,"物料明细")
        self.assertEqual((sheet.max_column,sheet.max_row),(34,4))
        self.assertEqual({str(r) for r in sheet.merged_cells.ranges},
                         {"H1:Q1",*(f"{get_column_letter(i)}1:{get_column_letter(i)}2"
                                    for i in [*range(1,8),*range(18,35)])})
        self.assertEqual([sheet.cell(1,i).value for i in [*range(1,8),*range(18,23)]],
                         ["物料编码","物料名称","物料重量（g）","均质材料名称","均质材料型号","材料类别","均质材料重量（g）",
                          "RoHS测试报告编码","RoHS测试报告日期","物质名称","CAS No.","物质含量%"])
        self.assertIn("Test Result",sheet["H1"].value)
        self.assertEqual([c.value for c in sheet[2][7:17]],list(self.results))
        components = {}
        for data in list(sheet.rows)[2:]:
            self.assertEqual([c.value for c in data[:7]],[ITEM,"=SYNTHETIC ITEM",5,"DOC-A","MODEL-A","金属",5])
            self.assertEqual(data[1].data_type,"s")
            self.assertEqual((data[2].data_type,data[6].data_type),("n","n"))
            self.assertEqual([c.value for c in data[7:17]],list(self.results.values()))
            self.assertEqual((data[17].value,data[17].data_type),("0000123","s"))
            self.assertEqual(data[18].value,datetime(2026,1,2))
            self.assertIn("%",data[21].number_format)
            components[data[20].value] = (data[19].value,data[21].value)
        self.assertEqual(components,{"7440-50-8":("铜",0.10125),"7440-31-5":("锡",0.89875)})

    def test_many_materials_duplicate_positions_and_shared_originals(self):
        with closing(connect(self.database)) as db,db:
            self.material(db,"A")
            self.material(db,"B")
            db.execute("update link set weight=0.005,unit='kg' where material='B'")
            db.execute("""insert into link(item,material,path,quantity,weight,unit,valid_revision)
                values(?,'A','[{"name":"端子","qty":2}]',3,250,'mg',1)""",(ITEM,))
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
        self.assertCountEqual([(line[2],line[3],line[6],line[17]) for line in lines],
                              [(11.5,"A",6.5,"TEST-A"),(11.5,"B",5,"TEST-B")])
        indexed = list(book["报告索引"].values)[1:]
        self.assertEqual(len(indexed),2)
        for row in indexed:
            line,material = int(row[0]),row[1]
            self.assertEqual(book.active.cell(line,4).value,material)
            outer,inner = row[6].split(" / ")
            with zipfile.ZipFile(BytesIO(files[outer])) as originals:
                self.assertEqual(originals.read(inner),pdf_fixture("TEST-"+material))
            self.assertEqual(files[row[7]],shared)

    def test_incomplete_breakdown_leaves_unknown_weights_blank(self):
        with closing(connect(self.database)) as db,db:
            self.material(db,"A")
            self.material(db,"B")
            db.execute("""insert into link(item,material,path,quantity,weight,unit,valid_revision)
                          values(?,'A','[{"name":"端子","qty":1}]',1,NULL,'g',1)""",(ITEM,))
        book = self.book(self.download())
        self.assertCountEqual([(r[3],r[2],r[6]) for r in list(book.active.values)[2:]],
                              [("A",None,None),("B",None,5)])
        self.assertTrue(any("重量" in row[0] for row in book["资料提示"].values))
        _,files=self.direct(item=ITEM)
        product,=self.product_rows(self.book(files),"料号清单")
        self.assertIsNone(product[8])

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
        _,direct=self.direct(item=ITEM)
        self.assertCountEqual([v for n,v in direct.items() if n.endswith(".pdf")],[primary,supplement,msds])

    def test_unknown_item_errors_but_no_sources_and_drafts_get_blank_template(self):
        self.get("/api/item",{"item":"missing","export":"dossier"},status=404)
        with closing(connect(self.database)) as db,db:
            db.execute("insert into item(code,description) values('EMPTY','未关联物料')")
        with self.get("/api/item",{"item":"EMPTY","export":"dossier"}) as response:
            self.assertGreater(int(response.headers["X-Item-Export-Warnings"]),0)
            with zipfile.ZipFile(BytesIO(response.data)) as archive:
                book=self.book({key:archive.read(key) for key in archive.namelist()})
            self.assertEqual(book.active["A3"].value,"EMPTY")
            self.assertEqual(book.active["B3"].value,"未关联物料")
            self.assertEqual(book.active.max_column,34)
            self.assertTrue(all(c.value is None for c in book.active[3][2:]))
            self.assertIn("供货关系",book["资料提示"]["A2"].value)
        empty=self.book(self.download())
        self.assertEqual(empty["基础信息"]["B4"].value,SUPPLIER)
        self.assertIn("模板",empty["资料提示"]["A2"].value)
        with closing(connect(self.database)) as db,db:
            self.material(db)
            db.execute("update material set state='DRAFT' where id='DOC-A'")
            db.execute("update link set valid_revision=0 where material='DOC-A'")
        missing=self.book(self.download())
        self.assertIn("已发布",missing["资料提示"]["A2"].value)
        self.assertIsNone(missing.active["D3"].value)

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
            db.execute("update link set weight=12 where material='B'")
        query = {"item":ITEM,"export":"dossier"}
        with self.get("/api/item",query) as response,zipfile.ZipFile(BytesIO(response.data)) as archive:
            folders={posixpath.dirname(name) for name in archive.namelist()}
            self.assertEqual(len(folders),2)
            for folder in folders:
                content={n:archive.read(n) for n in archive.namelist() if posixpath.dirname(n)==folder}
                book=self.book(content)
                supplier=book["基础信息"]["B4"].value
                self.assertIn(supplier,folder)
                code,weight={SUPPLIER:("A",5),other:("B",12)}[supplier]
                self.assertEqual((book.active["D3"].value,book.active["C3"].value),(code,weight))
                self.assertCountEqual([v for n,v in content.items() if n.endswith(".pdf")],
                                      [pdf_fixture("ROHS-"+code),pdf_fixture("MSDS-"+code)])
        self.get("/api/item",{**query,"supplier":"unrelated"},status=409)
        self.get("/api/item",{**query,"supplier":[SUPPLIER,other]},status=400)
        files = self.download(SUPPLIER)
        self.assertCountEqual([v for n,v in files.items() if n.endswith(".pdf")],
                              [pdf_fixture("ROHS-A"),pdf_fixture("MSDS-A")])
        self.assertEqual([(r[2],r[3],r[6]) for r in list(self.book(files).active.values)[2:]],[(5,"A",5)])
        other_file = self.book(self.download(other))
        self.assertEqual([(r[2],r[3],r[6]) for r in list(other_file.active.values)[2:]],[(12,"B",12)])
        for who in ("vendor","other","erp"):
            result = self.clients[who].get("/api/item",query_string={**query,"supplier":SUPPLIER})
            self.assertIn(result.status_code,(400,403))
            self.assertTrue(result.is_json)
        self.assertEqual(self.app.test_client().get("/api/item",query_string=query).status_code,401)

    def test_product_routes_export_each_bom_line_and_evidence_without_guessing_source(self):
        from erp import bom_record
        from erp_legacy_bom import PROJECT
        with closing(connect(self.database)) as db,db:
            self.material(db)
            for kind in ("TEST","MSDS","REACH","HALOGEN"):
                self.report(db,"DOC-A",kind,"000-"+kind)
            db.execute("""insert into evidence_exemption select id,'Pb','6c','合金' from evidence
                          where material='DOC-A' and kind='TEST'""")
            db.execute("""insert into supplier_master(code,name,address,source,synced_at)
                          values(?,'合成电子','','ERP','2026-01-01')""",(SUPPLIER,))
            db.execute("insert into item values('PRODUCT','整机')")
            db.execute("insert into item values('SUB','缺供货的子件')")
            bom_record(db,dict(project=PROJECT,bom="PRODUCT",source_version=1,version="1",components=[
                dict(item=ITEM,quantity="2.5",unit="g"),dict(item="SUB",quantity="1")]),{"name":"fixture"})
        for query in ({"item":"PRODUCT"},{"project":PROJECT,"bom":"PRODUCT"}):
            _,files=self.direct(**query)
            direct=self.book(files)
            lines=self.product_rows(direct)
            self.assertEqual([(r[0],r[3],r[9],r[15],r[16]) for r in lines],[
                (None,"PRODUCT",None,0,None),(1,ITEM,2.5,1,"PRODUCT"),(2,"SUB",1,1,"PRODUCT")])
            product,item_row,unlinked=lines
            self.assertNotIn("旧 ERP",str(lines))
            self.assertIsNone(product[8])
            self.assertEqual(item_row[1:3],("合成电子","启用"))
            self.assertEqual((item_row[4],direct.active["E3"].data_type),("=SYNTHETIC ITEM","s"))
            self.assertEqual(item_row[8:14],(5000,2.5,"g",RELATION["brand"],RELATION["mpn"],SUPPLIER))
            self.assertEqual((direct.active["I3"].data_type,direct.active["J3"].data_type),("n","n"))
            self.assertEqual((unlinked[1],unlinked[8],unlinked[13]),(None,None,None))
            self.assertIn("6c",item_row[19])
            self.assertEqual(item_row[20:26:2],("000-TEST","000-REACH","000-HALOGEN"))
            self.assertEqual(item_row[21:26:2],(datetime(2026,1,2),)*3)
            self.assertCountEqual([v for n,v in files.items() if n.endswith(".pdf")],
                                  [pdf_fixture("000-"+k) for k in ("TEST","MSDS","REACH","HALOGEN")])
            with self.get("/api/item",{**query,"export":"dossier"}) as response, zipfile.ZipFile(BytesIO(response.data)) as archive:
                book=self.book({k:archive.read(k) for k in archive.namelist()})
                self.assertEqual(len([k for k in archive.namelist() if k.endswith(".pdf")]),4)
                self.assertEqual(self.product_rows(book),lines)
                sheet=book["物料明细"]
                self.assertEqual(list(sheet.values),list(direct["物料明细"].values))
                detail=next(r for r in list(sheet.values)[2:] if r[0]==ITEM)
                self.assertEqual(detail[17],"000-TEST")
                self.assertEqual(detail[22],2.5)
                self.assertIn("6c",detail[24])
                self.assertEqual(detail[25:29],("000-REACH",datetime(2026,1,2),"000-HALOGEN",datetime(2026,1,2)))
                self.assertEqual(detail[30],SUPPLIER)
                self.assertEqual(detail[31:33],(item_row[0],item_row[16]))
                self.assertIsNone(next(r[17] for r in list(sheet.values)[2:] if r[0]=="SUB"))
        self.get("/api/item",{"export":"dossier","project":PROJECT,"bom":"PRODUCT","supplier":SUPPLIER},status=400)
        self.get("/api/item",{"export":"dossier","project":PROJECT,"bom":"PRODUCT","scope":"demo"},status=400)

    def test_nested_supplier_candidates_share_one_quantity_and_keep_their_own_reports(self):
        from erp import bom_record, item_record
        from erp_legacy_bom import PROJECT
        other="合成供应商 B"
        user={"name":"fixture","role":"integration"}
        self.act("relation",{**RELATION,"mpn":"MPN-A2","active":True},"erp")
        self.act("relation",{**RELATION,"supplier":other,"brand":"品牌乙","mpn":"MPN-B","active":True},"erp")
        with closing(connect(self.database)) as db,db:
            item_record(db,dict(item=ITEM,description="贴片电阻/1KΩ/1206",
                details=dict(english_name="Chip resistor",remark1="RoHS2.0",revision="R2")),user)
            for code,supplier in (("A",SUPPLIER),("B",other)):
                self.material(db,code,supplier)
                self.report(db,code,"TEST","TEST-"+code)
            db.execute("update link set weight=12,unit='mg' where material='B'")
            db.execute("insert into item values('ROOT','产品'),('SUB','单板')")
            for parent,child,qty in (("ROOT","SUB","3"),("SUB",ITEM,"4")):
                bom_record(db,dict(project=PROJECT,bom=parent,source_version=1,version="1",
                    components=[dict(item=child,quantity=qty)]),user)
        _,files=self.direct(item="ROOT")
        book=self.book(files)
        root,sub,*candidates=self.product_rows(book)
        self.assertEqual((root[3],sub[3],sub[9]),("ROOT","SUB",3))
        self.assertEqual([r[9] for r in candidates],[4,None,None])
        self.assertCountEqual([(r[13],r[11],r[12],r[8],r[20]) for r in candidates],
                              [(SUPPLIER,RELATION["brand"],RELATION["mpn"],5000,"TEST-A"),
                               (SUPPLIER,RELATION["brand"],"MPN-A2",5000,"TEST-A"),
                               (other,"品牌乙","MPN-B",12,"TEST-B")])
        for row in candidates:
            self.assertEqual((row[0],row[3],row[15],row[16],row[17]),(2,ITEM,2,"SUB","R2"))
            self.assertEqual(row[4:8],("贴片电阻/1KΩ/1206","Chip resistor","1KΩ/1206","RoHS2.0"))
            self.assertEqual(row[26:28],("BOM（按母件）","SUB"))
        detail=[r for r in list(book["物料明细"].values)[2:] if r[0]==ITEM]
        self.assertCountEqual([(r[30],r[31],r[17]) for r in detail],[(SUPPLIER,2,"TEST-A"),(other,2,"TEST-B")])

    def test_deferred_software_survives_nested_export_without_a_fake_material(self):
        from erp import bom_record
        from erp_legacy_bom import PROJECT
        with closing(connect(self.database)) as db,db:
            db.execute("insert into item values('ROOT','产品'),('SUB','单板')")
            for parent,child in (("ROOT","SUB"),("SUB","R31SW")):
                bom_record(db,dict(project=PROJECT,bom=parent,source_version=1,version="1",
                    components=[dict(item=child,quantity="2")]),{"name":"fixture"},
                    pending_master={"R31SW"} if parent=="SUB" else set())
        _,files=self.direct(item="ROOT")
        _,_,last=self.product_rows(self.book(files))
        self.assertEqual((last[0],last[3],last[9],last[15],last[16]),(2,"R31SW",2,2,"SUB"))
        self.assertIsNone(last[8])
        self.assertIn("主档待补",last[18])
        self.assertFalse(any(last[19:26]))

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
        self.assertEqual((row[2],row[3],row[4],row[6],row[17]),(5,"DOC-A","MODEL-A",5,"OLD-TEST"))
