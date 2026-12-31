from contextlib import closing
from datetime import datetime, timezone
import secrets
from unittest.mock import patch

from app import account, app_for
from core import connect, one, rows
from erp import source_record
from erp_legacy_source import MANUFACTURER_LABEL, MODEL_LABEL
from mes_pcn_sync import read_records, sync
from mes_pcn_trigger import eligibility, workflow
from test_mes_pcn_sync import notice
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


def source(code="C",item="I",total=1,**fields):
    return notice(code,item,total,**{"流程状态":"流程审批中","供应商编码":"S",
         "进入流程审批中时间":"2026-11-30T16:00:00Z","结案状态":"未结案",**fields})


class TriggerTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict("os.environ",{"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            self.app=app_for(self.database)
        with closing(connect(self.database)) as db,db:
            for name,role,supplier in (("staff","reviewer",""),("vendor","supplier","S")):
                account(db,name,secrets.token_urlsafe(24),role,supplier)
            db.execute("insert into item values('I','Part')")
            db.execute("insert into item values('J','Part')")
            for supplier in ("S","X"):
                db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values(?,'合成甲','','ERP','',1)",(supplier,))
                db.execute("insert into relation values('I',?,'MODEL-1','BRAND',1,'')",(supplier,))
            db.execute("insert into relation values('I','S','MODEL-2','BRAND',1,'')")
        self.client=self.app.test_client()
        sign_in_fixture(self.client,self.database,"staff")

    def pull(self,*batch):
        return sync(self.database,fetch=lambda _:list(batch))

    def post(self,action,data,status=200):
        response=self.client.post("/api/pcn/"+action,json=data,headers=HEADERS)
        self.assertEqual(response.status_code,status,response.json)
        return response.json

    def add_model(self,mid="001",maker="M",name="M-1 · A",recorded_id=None):
        src=dict(item="J",supplier="S",brand=MANUFACTURER_LABEL+maker,mpn=name+" · "+MODEL_LABEL+mid)
        details=dict(manufacturer_code=maker,model_name=name,model_id=recorded_id or mid)
        with closing(connect(self.database)) as db,db:
            source_record(db,dict(src,active=True,details=details),{"role":"integration","name":"fixture"})
        return src

    def test_verified_model_label_keeps_full_native_scope_and_requires_human_issue(self):
        native=self.add_model()
        self.pull(source(item="J",厂家型号="M-1 · A"))
        record=self.client.get("/api/mes/pcn").json["records"][0]
        self.assertEqual(record["trigger_status"],"LINKED")
        self.assertEqual(record["supplier_matches"],[{"code":"S","supplies_item":True}])
        ident=record["internal_id"]
        scope=self.client.get(f"/api/pcn/{ident}/impact").json
        self.assertEqual(scope["sources"],[native])
        self.post("assess",dict(id=ident,expected_scope=scope,note="复核",kind="原材料变更",
                                customer_plan="待通知",effective="2027-01-05"))
        with closing(connect(self.database)) as db:
            self.assertFalse(rows(db,"select id from task"))
            self.assertFalse(rows(db,"select id from notice"))
        self.post("issue",dict(id=ident))
        with closing(connect(self.database)) as db:
            self.assertEqual(rows(db,"select item,supplier,brand,mpn from task"),[native])

    def test_model_without_vendor_code_is_manual_only_and_rechecks_exact_supplier(self):
        native=self.add_model()
        self.pull(source(item="J",供应商编码="",厂家型号="M-1 · A"))
        row=self.client.get("/api/mes/pcn").json["records"][0]
        self.assertFalse(row["supplier_code"])
        self.assertEqual(row["trigger_status"],"WAITING")
        self.assertEqual(row["supplier_matches"],[{"code":"S","supplies_item":True},
                                                  {"code":"X","supplies_item":False}])
        self.assertFalse(self.client.get("/api/pcn").json["records"])
        body=dict(item="J",source_mes_code="C",kind="设备变更",reason="说明",
                  effective="2027-01-05",customer_plan="待评估")
        self.post("create",body,400)
        self.post("create",dict(body,supplier="X"),400)
        ident=self.post("create",dict(body,supplier="S"))["id"]
        self.assertEqual(self.client.get(f"/api/pcn/{ident}/impact").json["sources"],[native])
        with closing(connect(self.database)) as db:
            self.assertFalse(rows(db,"select id from task"))
            self.assertFalse(rows(db,"select id from notice"))

    def test_ambiguous_real_models_and_frozen_sources_are_not_selectable(self):
        self.add_model()
        self.add_model("002","M2")
        batch=source(item="J",厂家型号="M-1 · A")
        self.pull(batch)
        row=self.client.get("/api/mes/pcn").json["records"][0]
        self.assertEqual(row["trigger_status"],"WAITING")
        self.assertIn("多个",row["trigger_note"])
        self.assertFalse(row["supplier_matches"][0]["supplies_item"])
        body=dict(item="J",source_mes_code="C",supplier="S",kind="设备变更",reason="复核",
                  effective="2027-01-05",customer_plan="待确认")
        self.post("create",body,400)
        with closing(connect(self.database)) as db,db:
            db.execute("update relation set active=0 where brand=?",(MANUFACTURER_LABEL+"M2",))
            db.execute("insert into gate(supplier,frozen) values('S',1)")
        self.pull(batch)
        self.post("create",body,400)
        self.assertFalse(self.client.get("/api/pcn").json["records"])

    def test_bad_reference_or_internal_id_cannot_be_used_as_model_evidence(self):
        self.add_model(recorded_id="mismatch")
        valid=self.add_model(mid="002",name="123456")
        rejected=["M-1 · A","12345","002",valid["mpn"],"","/"]
        batch=[source(code=f"BAD-{n}",item="J",厂家型号=model,total=len(rejected)+1)
               for n,model in enumerate(rejected)]
        self.pull(*batch,source(code="GOOD",item="J",厂家型号="123456",total=len(batch)+1))
        records=self.client.get("/api/mes/pcn").json["records"]
        self.assertEqual([r["code"] for r in records if r["internal_id"]],["GOOD"])
        self.assertEqual([r["code"] for r in records if r["supplier_matches"][0]["supplies_item"]],["GOOD"])

    def test_gate_is_based_on_actual_entry_in_beijing(self):
        now=datetime(2026,12,2,tzinfo=timezone.utc)
        def reason(**fields):
            return eligibility(dict(code="A",item="I",applied_at="2026-10-01T00:00:00+08:00",
                                    **workflow(source(**fields))),now)
        self.assertEqual(reason(),"")
        for fields in [{"进入流程审批中时间":"2026-11-30 23:59:59"},
                       {"流程状态":"断点信息回传"},{"供应商编码":"","供应商代码":""},{"厂商代码":"X"},
                       {"进入流程审批中时间":"2026-12-01"},{"进入流程审批中时间":"2026-12-04 01:00:00"},
                       {"进入流程审批中时间":None,"审批时间":"2026-12-01 12:00:00"},
                       {"进入流程审批中时间":"invalid"},{"结案状态":"已结案"}]:
            with self.subTest(fields=fields):
                self.assertTrue(reason(**fields))

    def test_search_matches_vendor_fields_not_private_attachment_references(self):
        self.pull(source(供应商编码="",厂商代码="SUP-007"))
        with closing(connect(self.database)) as db:
            exact=read_records(db,query="sup-007")
            self.assertEqual([r["supplier_code"] for r in exact["records"]],["SUP-007"])
            self.assertEqual(read_records(db,query="private/source/ref")["total"],0)

    def test_employee_and_supplier_origins_are_distinct(self):
        vendor=self.app.test_client()
        sign_in_fixture(vendor,self.database,"vendor")
        form=dict(kind="原材料变更",item="I",effective="2027-01-05",customer_plan="计划",reason="原因")
        for who,kind in ((self.client,"EMPLOYEE_PCN"),(vendor,"SUPPLIER_PCN")):
            ref=who.post("/api/pcn/create",json=form,headers=HEADERS).json["id"]
            self.post("assess",dict(id=ref,note="评估"))
            self.post("issue",dict(id=ref))
            rec=next(r for r in self.client.get("/api/pcn").json["records"] if r["id"]==ref)
            self.assertEqual(rec["source_kind"],kind)
            with closing(connect(self.database)) as db:
                self.assertEqual(one(db,"select issue_source from task where id=?",rec["tasks"][0])["issue_source"],kind)

    def test_auto_assessment_no_vendor_task_until_staff_approval_and_issue(self):
        first=self.pull(source())
        self.assertIn("1 条员工待评估",first["message"])
        self.assertEqual(self.pull(source())["changed_count"],0)
        record=self.client.get("/api/mes/pcn").json["records"][0]
        self.assertEqual(record["trigger_status"],"LINKED")
        self.assertEqual(record["approval_at"],"2026-12-01T00:00:00+08:00")
        self.assertEqual(record["supplier_matches"],[{"code":"S","supplies_item":True}])
        ident=record["internal_id"]
        internal=self.client.get("/api/pcn").json["records"]
        self.assertEqual([(r["state"],r["mes_auto"],r["source_kind"],r["supplier"]) for r in internal],
                         [("待评估",True,"MES_PCN","S")])
        vendor=self.app.test_client()
        sign_in_fixture(vendor,self.database,"vendor")
        self.assertEqual(vendor.get("/api/pcn").json["records"],[])
        self.assertEqual(vendor.get("/api/mes/pcn").status_code,403)
        self.post("issue",{"id":ident},400)
        scope=self.client.get(f"/api/pcn/{ident}/impact").json
        self.assertEqual(scope["sources"],[dict(item="I",supplier="S",mpn="MODEL-1",brand="BRAND")])
        assessment=dict(id=ident,expected_scope=scope,note="核对影响范围")
        self.post("assess",assessment,400)
        assessment.update(kind="原材料变更",customer_plan="核对后通知",effective="2027-01-05")
        self.post("assess",assessment)
        with closing(connect(self.database)) as db:
            for table in ("task","notice"):
                self.assertEqual(one(db,f"select count(*) as n from {table}")["n"],0)
        self.pull(source(变更申请的潜在影响="尺寸、环保"))
        self.post("issue",{"id":ident},400)
        self.post("assess",assessment,400)
        assessment["expected_scope"]=self.client.get(f"/api/pcn/{ident}/impact").json
        self.post("assess",assessment)
        self.post("issue",{"id":ident})
        self.post("issue",{"id":ident},400)
        self.pull(source())
        with closing(connect(self.database)) as db:
            tasks=rows(db,"select supplier,issue_source,kind,mpn from task")
            self.assertEqual(tasks,[dict(supplier="S",issue_source="MES_PCN",kind="变更重认证",mpn="MODEL-1")])
            self.assertEqual(one(db,"select count(*) as n from notice")["n"],1)
            self.assertEqual(one(db,"select count(*) as n from mes_pcn_link")["n"],1)

    def test_wait_for_unique_erp_source_then_retry_same_snapshot(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into relation values('I','S','MODEL-1','SECOND',1,'')")
        batch=[source(item="I",total=2),source(item="J",total=2)]
        self.pull(*batch)
        with closing(connect(self.database)) as db,db:
            waiting=read_records(db)["records"]
            self.assertEqual([r["trigger_status"] for r in waiting],["WAITING","WAITING"])
            self.assertIn("多个",waiting[0]["trigger_note"])
            self.assertIn("没有",waiting[1]["trigger_note"])
            db.execute("update relation set active=0 where brand='SECOND'")
            db.execute("insert into relation values('J','S','MODEL-1','BRAND',1,'')")
        self.assertEqual(self.pull(*batch)["changed_count"],0)
        with closing(connect(self.database)) as db:
            links=rows(db,"select code,item,pcn_id from mes_pcn_link")
            self.assertEqual({r["item"] for r in links},{"I","J"})
            self.assertEqual(len({r["pcn_id"] for r in links}),2)
            self.assertEqual(rows(db,"select id from task"),[])

    def test_missing_code_test_source_exempt_or_bad_model_never_auto_open(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into relation values('J','S','MODEL-1','BRAND',1,'豁免')")
        batch=[source(code="OLD",供应商编码="",total=5),source(code="QA-SAMPLE",total=5),
               source(code="OTHER",厂家型号="UNLISTED",total=5),source(code="EXEMPT",item="J",total=5),
               source(code="CONFLICT",供应商名称="名称不同",total=5)]
        self.pull(*batch)
        with closing(connect(self.database)) as db,db:
            self.assertEqual(len(read_records(db,linked="no")["records"]),4)
            self.assertEqual(rows(db,"select code from mes_pcn_link"),[{"code":"CONFLICT"}])
            self.assertEqual(rows(db,"select id from task"),[])
        body=dict(item="I",source_mes_code="OLD",kind="工艺变更",reason="核对",effective="2027-01-05",customer_plan="待评估")
        self.post("create",body,400)
        self.post("create",{**body,"source_mes_code":"OTHER","supplier":"X"},400)

    def test_approval_revoked_or_scope_changed_cannot_issue(self):
        self.pull(source())
        rec=self.client.get("/api/pcn").json["records"][0]
        ident=rec["id"]
        scope=lambda:self.client.get(f"/api/pcn/{ident}/impact").json
        self.post("assess",dict(id=ident,expected_scope=scope(),note="核对",kind="设备变更",
                                customer_plan="待确认",effective="2027-01-05"))
        for changed in [source(流程状态="已撤回"),source(流程状态="已删除"),source(供应商编码="X"),source(code="NEW")]:
            self.pull(changed)
            self.assertTrue(scope()["mes_warning"])
            self.post("issue",{"id":ident},400)
        with closing(connect(self.database)) as db:
            self.assertEqual(rows(db,"select id from notice"),[])
