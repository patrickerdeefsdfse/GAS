"""Employee statistics and BOM exports, with submitted and draft rows kept separate."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile
import time
from unittest.mock import patch

from openpyxl import load_workbook

from app import account, app_for
from core import connect, js
from erp_record_details import store_reference
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


class MineralStatisticsTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            app = app_for(self.database)
        with closing(connect(self.database)) as db, db:
            for code,name in (("MIN-A","华南试点"),("MIN-B","华北试点")):
                db.execute("""insert into supplier_master(code,name,source,address,synced_at)
                              values(?,?,'ERP','','')""",(code,name))
            for user,role in (("min-review","reviewer"),("MIN-A","supplier")):
                account(db,user,"SYNTHETIC-passphrase-67",role,"MIN-A" if role=="supplier" else "")
            db.execute("insert into mineral_blob(sha,data) values('test',?)",(b"synthetic",))
            reference=[dict(cid="CID"+str(i).zfill(6),status="Non-Conformant" if i==4 else "Conformant")
                       for i in range(1,8)]
            db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,evaluated)
                          values('ref',null,'','RMAP','Q4','test.xlsx','test','2026-12-01',1,?)""",(js(reference),))
            def task(ident,day,code="MIN-A",factory="Factory One",state="COMPLETE"):
                stamp=day+"T01:00:00+00:00"
                db.execute("""insert into mineral_task(id,supplier,title,year,requirements,due,state,created,creator,updated)
                              values(?,?,'调查',?,'','2027-01-01',?,?,'min-review',?)""",
                           (ident,code,int(day[:4]),state,stamp,stamp))
                db.execute("insert into mineral_factory(task,name) values(?,?)",(ident,factory))
                if state!="OPEN":
                    db.execute("""insert into mineral_event(id,task,at,actor,action,note)
                                  values(?,?,?,?,'供应商送审','')""",(ident,ident,stamp,code))
                return ident,factory,stamp

            def file(parent,n,kind="CMRT",submitted=1,active=1):
                ident,factory,stamp=parent
                legacy=kind=="EMRT"
                version="" if legacy else "Q4"
                entry=dict(cid=f"CID{n:06d}",name=f"Smelter {n}",metal="Cobalt" if legacy else "Gold",
                           country="CN",reported_status="",status="" if legacy else "Conformant",
                           verdict="not_applicable" if legacy else "compliant",list_version=version)
                db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,
                                                      evaluated,list_version,submitted)
                              values(?,?,?,?,'1','test.xlsx','test',?,?,?,?,?)""",
                           (f"report-{n}",ident,factory,kind,stamp,active,js([entry]),version,submitted))

            file(task("history","2025-12-01"),1)
            file(task("older","2026-01-02"),2)
            latest=task("latest","2026-05-01",state="REMEDIATION")
            file(latest,3)
            file(latest,4,"EMRT",active=0)
            file(latest,5,"EMRT",submitted=0)
            file(task("second","2026-03-01",factory="Factory Two"),6)
            file(task("other","2026-04-01","MIN-B",state="SUBMITTED"),7)
            file(task("draft","2026-09-01",state="OPEN"),8,submitted=0)
            for item in ("PART-1","PART-2"):
                db.execute("insert into item(code,description) values(?,'demo')",(item,))
                db.execute("insert into bom(project,bom,item) values('STATS','B-123',?)",(item,))
            db.execute("""insert into relation(item,supplier,mpn,brand,active,exempt)
                          values('PART-1','MIN-A','MODEL','Factory Two',1,'')""")
            store_reference(db,"manufacturers",("PART-1","M","A"),
                            dict(item="PART-1",manufacturer_name="Factory One",model_name="A",active=True))
        self.staff=app.test_client()
        self.vendor=app.test_client()
        sign_in_fixture(self.staff,self.database,"min-review")
        sign_in_fixture(self.vendor,self.database,"MIN-A")

    def get(self,path,code=200,*,vendor=False):
        response=(self.vendor if vendor else self.staff).get("/api/minerals/"+path)
        self.assertEqual(response.status_code,code,response.data[:350])
        return response

    def excel(self,path):
        with closing(load_workbook(BytesIO(self.get(path).data),read_only=True,data_only=True)) as wb:
            return [list(ws.values) for ws in wb]

    def test_latest_submitted_per_supplier_and_factory_and_year(self):
        data=self.get("statistics?kind=CMRT&year=&q=&page=1").get_json()
        self.assertEqual(data["counts"],{"CMRT":3,"EMRT":1,"corrections":0})
        self.assertEqual((data["version"],data["total"],data["page"]),("Q4",3,1))
        self.assertGreater(data["page_size"],0)
        self.assertEqual(set(data["years"]),{2025,2026})
        self.assertEqual({r["cid"] for r in data["items"]},{"CID000003","CID000006","CID000007"})
        old=self.get("statistics?kind=CMRT&year=2025").get_json()
        self.assertEqual([r["cid"] for r in old["items"]],["CID000001"])
        filtered=self.get("statistics?kind=CMRT&q=MIN-A").get_json()
        self.assertEqual({r["cid"] for r in filtered["items"]},{"CID000003","CID000006"})
        self.assertEqual(self.get("statistics?kind=CMRT&q=%25").json["total"],0)
        for kind in ("EMRT",):
            result=self.get("statistics?kind="+kind).get_json()
            self.assertEqual(result["total"],1)
            row=result["items"][0]
            self.assertEqual((row["supplier"],row["supplier_name"],row["factory"],row["year"]),
                             ("MIN-A","华南试点","Factory One",2026))
            self.assertEqual((row["kind"],row["cid"],row["metal"],row["name"]),
                             ("EMRT","CID000004","Cobalt","Smelter 4"))
            self.assertEqual((row["status"],row["verdict"],row["verdict_text"],row["list_version"]),
                             ("","not_applicable","不检查",""))
            self.assertNotIn("classification",row)
        self.get("statistics?kind=unknown",400)

    def test_independent_filters_exact_and_contains_match_export(self):
        params="year=2026&supplier=华南&factory=Factory+One&factory_mode=exact&name=melter&cid=cid000003&metal=gold&rmap=compliant"
        data=self.get("statistics?"+params).json
        self.assertEqual(data["counts"],dict(CMRT=1,EMRT=0,corrections=0))
        self.assertEqual(data["metals"],["Cobalt","Gold"])
        self.assertEqual(data["items"][0]["cid"],"CID000003")
        sheets=self.excel("statistics.xlsx?"+params)
        self.assertEqual(len(sheets[0]),4)
        self.assertEqual(len(sheets[1]),3)
        self.assertIn("CID000003",sheets[0][-1])
        self.assertEqual(self.get("statistics?"+params+"&supplier_mode=exact").json["total"],0)
        self.assertEqual(self.get("statistics?cid=003").json["total"],0)
        self.assertEqual(self.get("statistics?cid=003&cid_mode=contains").json["total"],1)
        self.assertEqual(self.get("statistics?supplier=MIN-a&supplier_mode=exact&factory=Two").json["total"],1)
        self.assertEqual(self.get("statistics?name=Smelter&name_mode=exact").json["total"],0)
        self.get("statistics?name_mode=bad",400)
        self.get("statistics.xlsx?rmap=bad",400)
        with closing(connect(self.database)) as db,db:
            db.execute("update mineral_file set evaluated='[]' where id='ref'")
        self.assertEqual(self.get("statistics?rmap=unlisted").json["total"],3)
        with closing(connect(self.database)) as db,db:
            db.execute("update mineral_file set active=0 where id='ref'")
        self.assertEqual(self.get("statistics?rmap=unavailable").json["total"],3)
        # Filtering by rmap on dual-sheet export must NOT wipe out EMRT rows (which have no RMAP status).
        dual=self.excel("statistics.xlsx?year=2026&rmap=unavailable")
        self.assertGreater(len(dual[0]),3)
        self.assertGreater(len(dual[1]),3)

    def test_reports_only_include_current_submissions_of_this_task(self):
        url="tasks/latest/reports.zip"
        self.get(url,403,vendor=True)
        self.get(url+"?ids=report-3,report-5",400)
        self.get(url+"?ids=report-7",400)
        self.get(url+"?ids=",400)
        self.get(url+"?ids=report-3&ids=report-4",400)
        self.get(url,400)  # Fixture digest intentionally does not match.
        with closing(connect(self.database)) as db,db:
            digest=sha256(b"synthetic").hexdigest()
            db.execute("insert into mineral_blob(sha,data) values(?,?)",(digest,b"synthetic"))
            db.execute("update mineral_file set sha=?,filename='../test.xlsx' where task='latest'",(digest,))
        for suffix,n in [("",2),("?ids=report-4",1)]:
            response=self.get(url+suffix)
            self.assertTrue(response.cache_control.no_store)
            with ZipFile(BytesIO(response.data)) as z:
                self.assertEqual(len(set(z.namelist())),n)
                for name in z.namelist():
                    self.assertEqual(name.split("/")[:-1],["华南试点-Factory One"])
                    self.assertEqual(z.read(name),b"synthetic")
            response.close()

    def test_three_reminders_export_employee_only(self):
        self.get("reminders.xlsx",403,vendor=True)
        self.get("reminders.xlsx?year=abc",400)
        self.assertIn("供应商",str(self.excel("reminders.xlsx?year=2026")[0][0]))

    def test_download_statistics_corrections_and_product(self):
        sheets=self.excel("statistics.xlsx?year=2026&q=MIN-A")
        self.assertEqual(len(sheets),2)
        for sheet,expected in zip(sheets,({"CID000003","CID000006"},{"CID000004"})):
            self.assertIn("CID",str(sheet[2]))
            self.assertNotIn("供应商分类",str(sheet[2]))
            self.assertNotIn("Supplier Classification",str(sheet[2]))
            self.assertEqual({c for row in sheet[3:] for c in row if str(c).startswith("CID")},expected)
        corrections=str(self.excel("corrections.xlsx?year=&q="))
        for expected in ("MIN-A","华南试点","CID000004","Smelter 4"):
            self.assertNotIn(expected,corrections)
        self.assertNotIn("CID000005",corrections)
        self.assertNotIn("合规判定",str(sheets[1]))
        self.assertEqual(self.get("boms?q=part-1").json["items"],[{"project":"STATS","bom":"B-123","item_count":2}])
        self.assertEqual(self.get("boms?q=B-12").json["items"],
                         [{"project":"STATS","bom":"B-123","item_count":2}])
        self.assertEqual(self.get("boms?q=%25").json["items"],[])
        product=str(self.excel("product.xlsx?project=STATS&bom=B-123"))
        for field in ("PART-1","CID000003","CID000004","PART-2","未获取","原厂缺失","2026-05-01"):
            self.assertIn(field,product)
        self.assertNotIn("供应商",product)
        for n in (1,2,5,6,7,8):
            self.assertNotIn(f"CID{n:06d}",product)

    def test_exact_parent_and_nested_report_export(self):
        from erp_legacy_bom import PROJECT
        with closing(connect(self.database)) as db,db:
            db.execute("insert into item(code,description) values('TOP','母件')")
            db.execute("insert into bom(project,bom,item) values(?,'TOP','PART-2')",(PROJECT,))
            db.execute("insert into bom(project,bom,item) values(?,'PART-2','PART-1')",(PROJECT,))
        result=self.get("boms?q=top").json["items"]
        self.assertEqual(result,[dict(project=PROJECT,bom="TOP",item_count=2)])
        detail,structure=self.excel("product.xlsx?project="+PROJECT+"&bom=TOP")
        self.assertEqual(len(structure)-1,result[0]["item_count"])
        self.assertEqual([r[10:12] for r in structure[1:]],[(1,"TOP"),(2,"PART-2")])
        self.assertIn("CID000003",str(detail))
        self.assertIn("CID000004",str(detail))
        self.assertIn("未获取",str(detail))

    def start(self, **params):
        return self.staff.post("/api/minerals/product-exports", headers=HEADERS, json=params)

    def test_product_start_by_bom_ownership_and_ambiguous_input(self):
        base = "/api/minerals/product-exports"
        response = self.start(bom="B-123")
        self.assertEqual(response.status_code,200,response.data)
        job = response.json
        self.assertEqual(job["state"], "ready")
        url = base + "/" + job["id"]
        self.assertEqual(self.staff.get(url).json,job)
        with self.staff.get(job["download_url"]) as res:
            self.assertEqual(res.status_code,200)
            with closing(load_workbook(BytesIO(res.data),read_only=True)) as wb:
                self.assertEqual(wb.sheetnames,["产品冶炼厂清单","BOM 展开"])
                headers, *data = list(wb.worksheets[0].values)
                self.assertEqual(headers, ("金属分类","CID","冶炼厂名称","RMAP 状态","涉及物料数","涉及原厂数","数据来源","备注"))
                self.assertEqual({r[1]:r[3] for r in data}, {"CID000003":"合规","CID000004":"未获取"})
        self.assertEqual(self.vendor.post(base,headers=HEADERS,json={"bom":"B-123"}).status_code,403)
        with closing(connect(self.database)) as db,db:
            account(db,"other-review","SYNTHETIC-passphrase-67","reviewer")
            db.execute("insert into bom(project,bom,item) values('OTHER','B-123','PART-2')")
        other = self.staff.application.test_client()
        sign_in_fixture(other,self.database,"other-review")
        for endpoint in (url,job["download_url"]):
            self.assertEqual(self.vendor.get(endpoint).status_code,403)
            self.assertEqual(other.get(endpoint).status_code,404)
            with patch("mineral_product_exports.LIFETIME", -1):
                self.assertEqual(self.staff.get(endpoint).status_code,404)
        self.assertEqual(self.start(bom="B-123").status_code,400)
        self.assertEqual(self.start(project="STATS",bom="B-123").status_code,200)
        self.assertEqual(self.start(bom="B-12").status_code,400)

    def test_exact_product_supplement_search_and_export_without_supply_inference(self):
        project, code = "产品 BOM", "R-SUPPLEMENT"
        def tree(db, **query):
            self.assertEqual(query, dict(project=project,bom=code,scope="formal",include_sources=False))
            parent = dict(project=project, bom=code, item=code, level=0, parent="")
            return [parent,
                    dict(parent, item="NO-MASTER", level=1, parent=code, fallback_description="补充的零件名称",
                         manufacturer_model="Factory One(规格)", quantity="0.40", unit="g"),
                    dict(parent, item="PART-1", level=1, parent=code, fallback_description="不应覆盖物料主档"),
                    dict(parent, item="NO-FACTORY", level=1, parent=code)]
        with patch("mineral_bom.extra_product", return_value=dict(code=code)) as offered:
            result = self.start(bom="B-123")
            self.assertEqual(result.status_code,200)
            self.assertEqual(self.start(project="Wrong",bom=code).status_code,400)
            offered.assert_not_called()
            with patch("mineral_bom.export_rows",side_effect=tree):
                self.assertEqual(self.get("boms?q="+code).json["items"],
                                 [dict(project=project,bom=code,item_count=3)])
                for params in (dict(bom=code),dict(project=project,bom=code)):
                    response = self.start(**params)
                    self.assertEqual(response.json["state"],"ready",response.json)
                    with self.staff.get(response.json["download_url"]) as res:
                        with closing(load_workbook(BytesIO(res.data),read_only=True)) as wb:
                            detail, lines = [list(sheet.values)[1:] for sheet in wb]
                            self.assertEqual({r[1]:r[4] for r in detail},{"CID000003":2,"CID000004":2})
                            self.assertEqual(lines[0][:4],("NO-MASTER","补充的零件名称","Factory One","已匹配"))
                            self.assertEqual(lines[1][1],"demo")
                            self.assertEqual(lines[2][3],"原厂缺失")
                            self.assertNotIn("旧库",str(lines))

    def test_async_cutoff_includes_large_smelter_sheet_and_failed_jobs(self):
        base = "/api/minerals/product-exports/"
        def poll(job):
            deadline=time.monotonic()+15
            while job["state"]=="pending" and time.monotonic()<deadline:
                time.sleep(.03)
                job=self.staff.get(base+job["id"]).json
            return job
        with patch("mineral_bom.LARGE",2):
            self.assertEqual(self.start(bom="B-123").status_code,200)
        with patch("mineral_bom.LARGE",1):
            response=self.start(bom="B-123")
            self.assertEqual(response.status_code,202)
            self.assertEqual(response.json["state"],"pending")
            self.assertEqual(poll(response.json)["state"],"ready")
            with patch("mineral_product_exports.product_workbook",side_effect=ValueError("private exception")):
                job=poll(self.start(bom="B-123").json)
                self.assertEqual(job["state"],"failed")
                self.assertNotIn("private",job["error"])
                self.assertEqual(self.staff.get(base+job["id"]+".xlsx").status_code,404)
        with closing(connect(self.database)) as db,db:
            entries=[dict(cid=f"CID{n:06d}",metal="Gold",name=f"厂{n}") for n in range(5001)]
            db.execute("update mineral_file set evaluated=? where id='report-3'",(js(entries),))
        response=self.start(bom="B-123")
        self.assertEqual(response.status_code,202)
        job=poll(response.json)
        self.assertEqual(job["state"],"ready",job)
        with self.staff.get(job["download_url"]) as res:
            with closing(load_workbook(BytesIO(res.data),read_only=True)) as wb:
                # The EMRT facility is already in the 5001 CMRT identifiers.
                self.assertEqual(sum(1 for _ in wb.worksheets[0].values),5002)

    def test_supplier_cannot_use_employee_queries_or_downloads(self):
        for path in ("statistics?kind=CMRT","statistics.xlsx","corrections.xlsx","boms?q=STATS",
                     "product.xlsx?project=STATS&bom=B-123"):
            with self.subTest(path=path):
                self.get(path,403,vendor=True)
