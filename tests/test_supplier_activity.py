import json
import secrets
from datetime import datetime,timezone
from unittest.mock import patch

from app import account,app_for
from auth_sessions import new_session
from core import connect,one
from erp_catalog import page
from supplier_activity import catalog_page,detail
from test_workflows import DatabaseCase,sign_in_fixture


class SupplierActivityTests(DatabaseCase):
    now=1796889600

    def setUp(self):
        super().setUp()
        with patch.dict("os.environ",{"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            self.app=app_for(self.database)
        self.db=connect(self.database)
        self.addCleanup(self.db.close)
        self.codes=["MISSING","OFF","PENDING","ACTIVATED","RECENT","OLD","ZOMBIE","STALE-INVITE","UNKNOWN"]
        with self.db:
            for code in self.codes:
                self.db.execute("insert into supplier_master(code,name,address,source,synced_at) values(?,?,?,?,?)",
                                (code,code,"","ERP",""))
                if code!="MISSING":
                    self.db.execute("insert into account(name,role,supplier,salt,digest,enabled) values(?,'supplier',?,?,?,?)",
                                    (code,code,b"s",b"h",int(code!="OFF")))
            self.db.execute("insert into account(name,role,supplier,salt,digest) values('alias','supplier','RECENT',?,?)",(b"s",b"h"))
            for name,role in (("review","reviewer"),("reader","reader"),("erp","integration")):
                account(self.db,name,secrets.token_urlsafe(30),role)
            self.event("review","发送供应商密码设置链接",14,{"supplier":"PENDING"})
            self.event("review","发送供应商密码设置链接",15,{"supplier":"STALE-INVITE"})
            self.event("ACTIVATED","供应商邮箱激活",120)
            self.login("alias",90)
            self.event("alias","submit",30)
            self.login("OLD",90)
            self.login("ZOMBIE",91)
            self.event("ZOMBIE","供应商修改密码",0)
            self.event("review","提交认证审核",0,{"supplier":"ZOMBIE"})
            self.event("OFF","material",1)
            self.db.execute("insert into supplier_recovery_mailbox values('PENDING','fixture@example.invalid')")

    def timestamp(self,days):
        return datetime.fromtimestamp(self.now-days*86400,timezone.utc).isoformat(timespec="seconds")

    def event(self,actor,action,days,data=None):
        self.db.execute("insert into audit(created,actor,action,detail) values(?,?,?,?)",
                        (self.timestamp(days),actor,action,json.dumps(data or {"secret":"PRIVATE-SYNTHETIC"})))

    def login(self,name,days):
        self.db.execute("insert into supplier_login_device values(?,?,?,?,?)",
                        (secrets.token_hex(4),name,self.timestamp(days),"192.0.2.1","Windows Chrome/100 Token=PRIVATE-SYNTHETIC"))

    def query(self,status="all",offset=1,limit=20):
        return catalog_page(self.db,"",[],("code",),offset,limit,status,now=self.now)

    def test_seven_states_counts_invitation_age_and_aggregate_filters(self):
        data=self.query()
        self.assertEqual({r["code"]:r["activity_status"] for r in data["rows"]},
            dict(zip(self.codes,["missing","disabled","pending_activation","activated_no_login","active_30d",
                                 "inactive_30d","zombie","zombie","pending_activation"])))
        self.assertEqual(data["activity_summary"],dict(enabled=7,pending_activation=3,active_30d=1,inactive_30d=1,zombie=2))
        for key,n in data["activity_summary"].items():
            with self.subTest(key=key):
                self.assertEqual(self.query(key)["total"],n)
                self.assertEqual(len(self.query(key)["rows"]),n)
        self.assertEqual(self.query("active_30d",offset=2,limit=1)["rows"],[])
        self.assertEqual(self.query("all",offset=2,limit=4)["total"],9)
        quick=page(self.db,"suppliers",{"activity":"all","activity_summary":"0","page":"2","limit":"4"},manage=True)
        self.assertNotIn("activity_summary",quick)
        self.assertEqual((quick["total"],[r["code"] for r in quick["rows"]]),(9,[r["code"] for r in self.query("all",2,4)["rows"]]))
        with patch("supplier_activity.time.time",return_value=self.now):
            filtered=page(self.db,"suppliers",{"q":"ZOMBIE","activity":"zombie"},manage=True)
            self.assertEqual(filtered["total"],1)
            self.assertEqual(filtered["activity_summary"]["enabled"],1)
            self.assertTrue(detail(self.db,"PENDING")["can_resend_activation"])
            self.assertFalse(detail(self.db,"ACTIVATED")["can_resend_activation"])
            self.assertFalse(detail(self.db,"UNKNOWN")["can_resend_activation"])
        unknown=next(r for r in data["rows"] if r["code"]=="UNKNOWN")
        self.assertTrue(all(unknown[k] is None for k in ("last_login_at","last_action_at","last_action_label","last_invite_at")))
        self.assertNotIn("activity_status",page(self.db,"suppliers",{},manage=False)["rows"][0])

    def test_detail_only_successful_supplier_events_and_safe_device_summary(self):
        with self.db:
            for i in range(12):
                self.login("alias",i)
                self.event("alias","material",i)
        data=detail(self.db,"RECENT")
        self.assertEqual(len(data["logins"]),10)
        self.assertEqual(len(data["actions"]),10)
        self.assertEqual(data["logins"][0]["ip"],"192.0.2.1")
        self.assertIn("Chrome",data["logins"][0]["device"])
        self.assertNotIn("PRIVATE-SYNTHETIC",json.dumps(data))
        self.assertEqual(data["actions"][0]["label"],"填写均质材料")
        self.assertEqual(data["actions"][0]["summary"],"均质材料档案")

    def test_exact_status_options_and_latest_login_per_supplier_before_paging(self):
        for key,want in {"missing":["MISSING"],"disabled":["OFF"],"awaiting_activation":["PENDING","UNKNOWN"],
                         "activated_no_login":["ACTIVATED"]}.items():
            self.assertEqual([r["code"] for r in self.query(key)["rows"]],want)
        with patch("supplier_activity.time.time",return_value=self.now):
            rows=page(self.db,"suppliers",{"activity":"all","login":"never"},manage=True)
            # A previously used alias counts as a login, a recent business action alone does not.
            self.assertEqual(rows["total"],6)
            self.assertEqual(rows["activity_summary"]["enabled"],4)
            self.assertIn("OFF",[r["code"] for r in rows["rows"]])
            query={"activity":"enabled","login":"seen","limit":"2"}
            result=page(self.db,"suppliers",query,manage=True)
            self.assertEqual((result["total"],result["activity_summary"]["enabled"]),(3,3))
            self.assertEqual([r["code"] for r in result["rows"]],["OLD","RECENT"])
            second=page(self.db,"suppliers",dict(query,page="2",activity_summary="0"),manage=True)
            self.assertEqual((second["total"],[r["code"] for r in second["rows"]]),(3,["ZOMBIE"]))
            self.assertNotIn("activity_summary",second)

    def test_latest_login_day_uses_beijing_midnight_and_ignores_previous_logins(self):
        with self.db:
            for name,stamp in (("RECENT","2026-10-01T16:00:00+00:00"),("alias","2026-10-01T15:59:59+00:00"),
                               ("OLD","2026-10-02T15:59:59+00:00"),("ZOMBIE","2026-10-02T16:00:00+00:00")):
                self.db.execute("insert into supplier_login_device values(?,?,?,?,?)",
                                (secrets.token_hex(4),name,stamp,"192.0.2.1","Synthetic"))
        def codes(**filters):
            data=page(self.db,"suppliers",dict(activity="all",login="range",**filters),manage=True)
            return [r["code"] for r in data["rows"]]
        self.assertEqual(codes(login_from="2026-10-02",login_to="2026-10-02"),["OLD","RECENT"])
        self.assertEqual(codes(login_to="2026-10-01"),[])
        self.assertEqual(codes(login_from="2026-10-03"),["ZOMBIE"])
        client=self.app.test_client()
        sign_in_fixture(client,self.database,"review")
        for query in ("login=other","login=range","login=never&login_from=2026-10-02",
                      "login=range&login_from=2026-10-03&login_to=2026-10-01",
                      "login=range&login_to=2026-02-29","login=never&login=seen"):
            self.assertEqual(client.get("/api/catalog/suppliers?"+query).status_code,400,query)

    def test_page_and_scoped_summary_use_each_suppliers_own_invites(self):
        with self.db:
            self.event("review","发送供应商密码设置链接",1,{"supplier":"PENDING"})
            self.event("review","发送供应商密码设置链接",0,{"supplier":"not-in-catalog"})
            self.event("review","发送供应商密码设置链接",0,{"unrelated":"legacy entry"})
        where="where x.code in (?,?)"
        codes=["PENDING","STALE-INVITE"]
        quick=catalog_page(self.db,where,codes,("code",),2,1,"all",now=self.now,include_summary=False)
        self.assertEqual([(r["code"],r["last_invite_at"]) for r in quick["rows"]],[(codes[1],self.timestamp(15))])
        result=catalog_page(self.db,where,codes,("code",),1,10,"all",now=self.now)
        self.assertEqual(result["rows"][0]["last_invite_at"],self.timestamp(1))
        self.assertEqual((result["activity_summary"]["pending_activation"],result["activity_summary"]["zombie"]),(1,1))

    def test_safe_business_references_and_activation_recovery_followup(self):
        with self.db:
            self.db.execute("insert into supplier_recovery_mailbox values('ACTIVATED','fixture@example.invalid')")
            self.event("alias","提交认证审核",1,{"task_id":123,"note":"PRIVATE-SYNTHETIC"})
            self.event("alias","修正草稿报告信息",2,{"evidence":"1234 PRIVATE-SYNTHETIC"})
            self.event("alias","撤回认证审核",3,{"task_id":True})
        records=detail(self.db,"RECENT")["actions"]
        self.assertEqual([r["summary"] for r in records[:3]],["物料认证 #123","检测报告","物料认证"])
        self.assertNotIn("PRIVATE-SYNTHETIC",json.dumps(records))
        activated=detail(self.db,"ACTIVATED")
        self.assertTrue(activated["can_send_recovery"])
        self.assertFalse(activated["can_resend_activation"])
        self.assertFalse(detail(self.db,"PENDING")["can_send_recovery"])
        client=self.app.test_client()
        sign_in_fixture(client,self.database,"review")
        options={"ENV_SMTP_HOST":"fixture","ENV_SMTP_FROM":"sender@example.invalid"}
        with patch.dict("os.environ",options),patch("supplier_access.SmtpSender") as send:
            response=client.post("/api/admin/supplier-invite",json={"supplier":"ACTIVATED","purpose":"activate"},headers={"X-Workbench":"1"})
            self.assertEqual(response.status_code,400)
            send.assert_not_called()
            response=client.post("/api/admin/supplier-invite",json={"supplier":"ACTIVATED","purpose":"recover"},headers={"X-Workbench":"1"})
            self.assertEqual((response.status_code,response.json["purpose"]),(200,"recover"))
            send.return_value.assert_called_once()

    def test_access_and_disabling_one_supplier_revokes_its_sessions(self):
        for name in ("reader","erp","alias"):
            client=self.app.test_client()
            sign_in_fixture(client,self.database,name)
            for url in ("/api/catalog/suppliers?activity=active_30d","/api/catalog/suppliers?login=never",
                        "/api/admin/supplier-activity?supplier=RECENT"):
                self.assertEqual(client.get(url).status_code,403,(name,url))
        manager=self.app.test_client()
        sign_in_fixture(manager,self.database,"review")
        self.assertEqual(manager.get("/api/admin/supplier-activity?supplier=RECENT").status_code,200)
        for name in ("RECENT","alias","PENDING"):
            with self.db:
                new_session(self.db,name)
        res=manager.post("/api/admin/supplier_account",json={"supplier":"RECENT","enabled":False},headers={"X-Workbench":"1"})
        self.assertEqual(res.status_code,200,res.get_json())
        with self.db:
            self.assertEqual(one(self.db,"select count(*) n from auth_session where name in ('RECENT','alias')")["n"],0)
            self.assertEqual(one(self.db,"select count(*) n from auth_session where name='PENDING'")["n"],1)
            self.assertTrue(one(self.db,"select 1 from audit where actor='review' and action='管理供应商账号'"))
