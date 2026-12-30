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

    def test_real_status_fields_filter_before_paging_and_preserve_terminal_history(self):
        self.sources = [notice("P",item,8,**{
            "流程状态":"流程审批中" if index<2 else "已删除",
            "流程审批中时间":"2026-11-04 09:28:28" if index<2 else None,
            "申请日期":"2026-11-04 09:28:28","变更申请的潜在影响":"外观、环保"})
            for index,item in enumerate(["A","B","ITEM","C","D","E","F","G"])]
        self.assertEqual(self.pull()["record_count"],8)
        self.assertEqual(self.pull()["changed_count"],0)
        api="/api/mes/pcn"
        pending=self.client.get(api+"?environmental=yes&linked=no&open_only=yes").json
        self.assertEqual((pending["total"],pending["pcn_count"]),(0,0))
        self.assertEqual(self.client.get("/api/overview?slim=1").json["mes_pending_environmental"],0)
        self.assertEqual(pending["flow_status_counts"],[])
        pending=self.client.get(api+"?environmental=yes&linked=no").json
        self.assertEqual(pending["flow_status_counts"],[{"status":"已删除","count":6},{"status":"流程审批中","count":2}])
        old=[r for r in pending["records"] if r["out_of_scope"]]
        self.assertEqual(len(old),2)
        self.assertEqual(old[0]["approval_at"],"2026-11-04T09:28:28+08:00")
        self.assertTrue(all("历史单" in row["trigger_note"] and row["trigger_status"]=="EXCLUDED" for row in old))
        for key in ("flow_status","query"):
            self.assertEqual(self.client.get(api,query_string={key:"流程审批中"}).json["total"],2)
        deleted=self.client.get(api,query_string={"flow_status":"已删除","page":9}).json
        self.assertEqual((deleted["total"],deleted["page"]),(6,1))
        self.assertTrue(all(row["is_closed"] and not row["approval_at"] for row in deleted["records"]))
        self.assertEqual(self.client.get(api+"?open_only=bad").status_code,400)
        self.assertEqual(self.client.get(api,query_string={"flow_status":"x"*257}).status_code,400)
        self.assertEqual(self.client.get(api,query_string={"flow_status":"%"}).json["total"],0)
        self.assertEqual(self.client.get(api+"?flow_status=__missing__").json["total"],0)
        body=dict(item="ITEM",source_mes_code="P",supplier="A",effective="2027-02-01",kind="原材料变更",reason="变更",customer_plan="待核对")
        blocked=self.client.post("/api/pcn/create",json=body,headers=HEADERS)
        self.assertEqual(blocked.status_code,400)
        self.assertIn("已删除",blocked.json["error"])
        blocked=self.client.post("/api/pcn/create",json={**body,"item":"A"},headers=HEADERS)
        self.assertEqual(blocked.status_code,400)
        self.assertIn("不纳入",blocked.json["error"])
        self.assertEqual(self.client.get("/api/pcn").json["records"],[])

    def test_status_changes_with_no_vendor_code_need_matching_model_and_manual_review(self):
        api="/api/mes/pcn"
        self.assertEqual(self.client.get(api+"?flow_status=__missing__").json["total"],2)
        self.sources[0].update({"流程状态":"流程审批中","流程审批中时间":"2026-12-03 10:11:12"})
        self.pull()
        row=self.client.get(api,query_string={"flow_status":"流程审批中"}).json["records"][0]
        self.assertIsNone(row["internal_id"])
        self.assertFalse(any(r["supplies_item"] for r in row["supplier_matches"]))
        body=dict(item="ITEM",source_mes_code="MES1",supplier="A",effective="2027-02-01",kind="原材料变更",reason="变更",customer_plan="待核对")
        self.assertEqual(self.client.post("/api/pcn/create",json=body,headers=HEADERS).status_code,400)
        self.sources[0]["厂家型号"]="m"
        self.assertEqual(self.pull()["changed_count"],1)
        self.assertEqual(self.client.get("/api/pcn").json["records"],[])
        ident=self.client.post("/api/pcn/create",json=body,headers=HEADERS).json["id"]
        self.assertFalse(self.client.get(f"/api/pcn/{ident}/impact").json["mes_warning"])
        self.sources[0]["流程状态"]="已删除"
        self.assertEqual(self.pull()["changed_count"],1)
        self.assertTrue(self.client.get(f"/api/pcn/{ident}/impact").json["mes_warning"])
        self.assertEqual(self.client.get(api+"?linked=yes").json["records"][0]["internal_id"],ident)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) as n from task")["n"],0)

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
