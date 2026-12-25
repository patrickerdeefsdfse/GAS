"""Employee statistics and BOM exports, with submitted and draft rows kept separate."""
from contextlib import closing
from io import BytesIO
from unittest.mock import patch

from openpyxl import load_workbook

from app import account, app_for
from core import connect, js
from test_workflows import DatabaseCase, sign_in_fixture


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
                          values('PART-1','MIN-A','MODEL','Factory One',1,'')""")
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
            self.assertIn("classification",row)
        self.get("statistics?kind=unknown",400)

    def test_download_statistics_corrections_and_product(self):
        sheets=self.excel("statistics.xlsx?year=2026&q=MIN-A")
        self.assertEqual(len(sheets),2)
        for sheet,expected in zip(sheets,({"CID000003","CID000006"},{"CID000004"})):
            self.assertIn("CID",str(sheet[2]))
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
        for field in ("PART-1","CID000003","CID000004","PART-2","未获取"):
            self.assertIn(field,product)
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
        self.assertEqual([r[1:3] for r in structure[1:]],[(1,"TOP"),(2,"PART-2")])
        self.assertIn("CID000003",str(detail))
        self.assertIn("CID000004",str(detail))
        self.assertIn("未获取",str(detail))

    def test_supplier_cannot_use_employee_queries_or_downloads(self):
        for path in ("statistics?kind=CMRT","statistics.xlsx","corrections.xlsx","boms?q=STATS",
                     "product.xlsx?project=STATS&bom=B-123"):
            with self.subTest(path=path):
                self.get(path,403,vendor=True)
