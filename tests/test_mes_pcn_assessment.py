import secrets
from contextlib import closing
from unittest.mock import patch

from app import account,app_for
from core import connect,one
from mes_pcn_sync import sync
from test_mes_pcn_sync import notice,EVIDENCE
from test_workflows import DatabaseCase,HEADERS,sign_in_fixture


class MesAssessmentTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict("os.environ",{"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            self.app=app_for(self.database)
        self.client=self.app.test_client()
        secret=secrets.token_urlsafe(24)
        with closing(connect(self.database)) as db,db:
            for name,role,supplier in (("staff","reviewer",""),("vendor","supplier","A"),("reader","reader","")):
                account(db,name,secret,role,supplier)
            db.execute("insert into item values('ITEM','fixture')")
            for code,name in (("A","合成甲"),("B","合成乙"),("C","合成甲")):
                db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values(?,?,'','ERP','',1)",(code,name))
                if code!="C":
                    db.execute("insert into relation values('ITEM',?,'m','b',1,'')",(code,))
            db.execute("insert into bom values('PROJECT','B1','ITEM')")
            db.execute("insert into bom values('PROJECT','B2','ITEM')")
        sign_in_fixture(self.client,self.database,"staff")
        self.sources=[notice("MES1","ITEM",2,**{"变更申请的潜在影响":"环保、尺寸"}),
                      notice("MES1","MISSING",2)]
        self.pull()

    def pull(self):
        return sync(self.database,fetch=lambda _:self.sources)

    def test_review_only_exact_scope_and_idempotent_assessment(self):
        listing="/api/mes/pcn?linked=no&environmental=yes&erp=yes"
        records=self.client.get(listing).json["records"]
        self.assertEqual([(r["item"],r["project_count"],r["bom_count"]) for r in records],[("ITEM",1,2)])
        self.assertEqual(records[0]["supplier_matches"],[{"code":"A","supplies_item":True},{"code":"C","supplies_item":False}])
        body=dict(item="ITEM",source_mes_code="MES1",effective="2027-02-01",kind="原材料变更",reason="变更",customer_plan="待核对")
        for invalid in ({"supplier":"B"},{"supplier":"C"},{"item":"MISSING"},{"source_changed_at":"stale"}):
            self.assertEqual(self.client.post("/api/pcn/create",json={**body,**invalid},headers=HEADERS).status_code,400)
        body["supplier"]="A"
        first=self.client.post("/api/pcn/create",json=body,headers=HEADERS).json
        again=self.client.post("/api/pcn/create",json=body,headers=HEADERS).json
        self.assertTrue(first["saved"])
        self.assertEqual(again,{"existing":True,"saved":False,"id":first["id"]})
        self.assertEqual(self.client.get(listing).json["total"],0)
        self.assertEqual(self.client.get("/api/overview?slim=1").json["mes_pending_environmental"],0)
        r=self.client.get("/api/mes/pcn?linked=yes").json["records"][0]
        self.assertEqual((r["internal_id"],r["internal_state"]),(first["id"],"待评估"))
        sources=self.client.get("/api/pcn/"+first["id"]+"/impact").json["sources"]
        self.assertEqual([s["supplier"] for s in sources],["A"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) as n from task")["n"],0)
        for name in ("vendor","reader"):
            other=self.app.test_client()
            sign_in_fixture(other,self.database,name)
            self.assertNotEqual(other.post("/api/pcn/create",json=body,headers=HEADERS).status_code,200)
            self.assertEqual(other.post("/api/mes/pcn/sync",json={},headers=HEADERS).status_code,403)
            if name=="vendor":self.assertEqual(other.get("/api/pcn").json["records"],[])

    def test_attachment_order_and_sync_cooldown(self):
        self.sources[0][EVIDENCE]="A.pdf,dir:/100;B.pdf,dir:/200"
        self.assertEqual(self.pull()["changed_count"],1)
        self.sources[0][EVIDENCE]="B.pdf,dir:/200;A.pdf,dir:/100"
        self.assertEqual(self.pull()["changed_count"],0)
        self.sources[0][EVIDENCE]="B.pdf,dir:/201;A.pdf,dir:/100"
        self.assertEqual(self.pull()["changed_count"],1)
        with patch.dict("os.environ",{"ENV_MES_PCN_USER_CODE":"fixture"}),patch("mes_pcn_sync.subprocess.Popen") as launch:
            first=self.client.post("/api/mes/pcn/sync",json={},headers=HEADERS)
            self.assertFalse(first.json["requested"])
            launch.assert_not_called()
            with closing(connect(self.database)) as db,db:
                db.execute("delete from mes_pcn_sync_run")
            self.assertTrue(self.client.post("/api/mes/pcn/sync",json={},headers=HEADERS).json["requested"])
            self.assertFalse(self.client.post("/api/mes/pcn/sync",json={},headers=HEADERS).json["requested"])
            launch.assert_called_once()
            self.assertIn("--reserved",launch.call_args.args[0])
