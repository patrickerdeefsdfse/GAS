"""Employees use IAM; each supplier signs in with its own vendor code."""
import os
import secrets
from contextlib import closing
from unittest.mock import patch

from test_workflows import DatabaseCase, HEADERS, sign_in_fixture
from app import account, app_for
from core import connect, one
from manage import configure_supplier_portal


class AuthPolicyTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict(os.environ, {"ENV_AUTH_MODE":"iam_supplier", "ENV_PASSWORDLESS_WEB":"1"}):
            self.app = app_for(self.database)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.password = secrets.token_urlsafe(18)
        with closing(connect(self.database)) as db, db:
            account(db,"employee",self.password,"reviewer")
            account(db,"named-vendor",self.password,"supplier","V-A")
            account(db,"V-A",self.password,"supplier","V-A")
            account(db,"V-B",self.password,"supplier","V-B")
            account(db,"machine-reader",self.password,"reader")
            account(db,"machine-erp",self.password,"integration")
            configure_supplier_portal(db,"admin","123456")
            for code in ("V-A","V-B"):
                db.execute("""insert into supplier_master(code,name,address,source,synced_at)
                              values(?,?,?,?,?)""", (code,"合成供应商 "+code,"合成地址","test","2026-01-01"))
                db.execute("""insert into material(id,name,class,model,maker,supplier,state)
                              values(?,?,'metal','SYNTHETIC','SYNTHETIC',?,'DRAFT')""",
                           ("M-"+code,"合成材料 "+code,code))

    def login(self, name="admin", password="123456", entry="supplier", client=None):
        client = client or self.client
        payload = {"name":name,"password":password}
        if entry is not None:
            payload["entry"] = entry
        return client.post("/api/login",json=payload,headers=HEADERS)

    def test_public_options_do_not_grant_anonymous_access(self):
        options = self.client.get("/api/auth/options")
        self.assertEqual(options.status_code,200)
        self.assertEqual(options.json["mode"],"iam_supplier")
        self.assertEqual(self.client.get("/api/overview").status_code,401)
        self.assertEqual(self.client.post("/api/action/item",headers=HEADERS,
                                         json={"item":"ANONYMOUS","description":"blocked"}).status_code,401)

    def test_iam_employee_has_same_cas_permissions_as_existing_reviewer(self):
        with closing(connect(self.database)) as db, db:
            account(db,"iam:cas-employee",self.password,"reader")
            account(db,"iam:cas-reviewer",self.password,"reviewer")
        employee = self.app.test_client()
        reviewer = self.app.test_client()
        sign_in_fixture(employee,self.database,"iam:cas-employee")
        sign_in_fixture(reviewer,self.database,"iam:cas-reviewer")
        route = "/api/action/chemical"
        payload = {"cas":"7732-18-5","name":"合成水条目","aliases":["合成水别名"],"source_ref":"合成来源"}
        self.assertTrue(employee.get("/api/overview").json["can_add_chemical"])
        self.assertTrue(reviewer.get("/api/overview").json["can_add_chemical"])
        self.assertEqual(employee.post(route,json=payload,headers=HEADERS).status_code,200)
        self.assertEqual(reviewer.post(route,json={**payload,"name":"覆盖尝试"},headers=HEADERS).status_code,409)
        result = employee.get("/api/chemicals?q=7732-18-5").json["chemicals"][0]
        self.assertEqual((result["name"],result["source"],result["source_ref"]),
                         ("合成水条目","员工新增","合成来源"))
        self.assertEqual(employee.post("/api/admin/chemical_import",json={},headers=HEADERS).status_code,400)
        for name, entry in (("V-A","supplier"),("machine-reader",None),("machine-erp",None)):
            with self.subTest(name=name):
                client = self.app.test_client()
                self.assertEqual(self.login(name,self.password,entry=entry,client=client).status_code,200)
                self.assertFalse(client.get("/api/overview").json.get("can_add_chemical",False))
                self.assertEqual(client.post(route,json=payload,headers=HEADERS).status_code,403)
        with closing(connect(self.database)) as db:
            audit = one(db,"select actor from audit where action='新增CAS物质字典'")
            self.assertEqual(audit["actor"],"iam:cas-employee")

    def test_iam_cas_browse_pages_entire_dictionary_without_duplicates(self):
        with closing(connect(self.database)) as db, db:
            account(db,"iam:cas-browser",self.password,"reader")
            entries = []
            for prefix in range(14000,14104):
                digits = str(prefix)+"00"
                check = sum(i*int(char) for i,char in enumerate(reversed(digits),1)) % 10
                entries.append((f"{prefix}-00-{check}",f"合成词典 {prefix}"))
            db.executemany("insert into chemical values(?,?)", entries)
        employee = self.app.test_client()
        sign_in_fixture(employee,self.database,"iam:cas-browser")
        base = "/api/chemicals?browse=1"
        first = employee.get(base).json
        self.assertEqual(first["total"],104)
        self.assertEqual(len(first["chemicals"]),100)
        second = employee.get(base+"&after="+first["next_cursor"]).json
        all_cas = [row["cas"] for row in first["chemicals"]+second["chemicals"]]
        self.assertEqual(all_cas,[row[0] for row in entries])
        self.assertIsNone(second["next_cursor"])
        compact = employee.get(base+"&limit=10").json
        compact_next = employee.get(base+"&limit=10&after="+compact["next_cursor"]).json
        self.assertEqual([r["cas"] for r in compact["chemicals"]+compact_next["chemicals"]],
                         [row[0] for row in entries[:20]])
        self.assertEqual(employee.get(base+"&limit=9000").status_code,400)
        self.assertEqual(employee.get(base+"&after=bad").status_code,400)
        other = employee.get("/api/chemicals", query_string={"q":"/"}).json["chemicals"][0]
        self.assertEqual((other["cas"], other["name_zh"], other["name_en"]),("/", "其它", "other"))
        self.assertEqual(self.login("V-A",self.password,entry="supplier").status_code,200)
        self.assertEqual(self.client.get(base).status_code,403)

    def test_internal_password_and_machine_accounts_cannot_enter_supplier_login(self):
        for name in ("employee","machine-reader","machine-erp"):
            with self.subTest(name=name):
                response = self.login(name,self.password)
                self.assertEqual(response.status_code,401)
        self.assertEqual(self.login("employee",self.password,entry=None).status_code,401)
        for name,role in (("machine-reader","reader"),("machine-erp","integration")):
            with self.subTest(service=name):
                client = self.app.test_client()
                self.assertEqual(self.login(name,self.password,entry=None,client=client).status_code,200)
                overview=client.get("/api/overview").json
                self.assertEqual(overview["user"]["role"],role)
                self.assertEqual(set(overview),{"user","today"})
                self.assertEqual(client.get("/api/admin/workspace").status_code,403)
                self.assertEqual(client.get("/api/evidence/1").status_code,403)
                self.assertEqual(client.get("/api/cas?q=unknown&export=1").status_code,403)
                if role=="integration":
                    self.assertEqual(client.post("/api/control/purchase",json={"supplier":"unknown"},
                                                 headers=HEADERS).status_code,403)
                    self.assertEqual(client.post("/api/action/order",json={},headers=HEADERS).status_code,403)
                    self.assertEqual(client.post("/api/erp/v1/control/purchase",json={"supplier":"unknown"},
                                                 headers=HEADERS).status_code,404)

    def test_logout_and_absolute_expiry_end_server_session(self):
        self.assertEqual(self.login("V-A",self.password).status_code,200)
        with self.client.session_transaction() as session:
            prior = {key:session[key] for key in ("name","credential_version","auth_method","sid")}
        with closing(connect(self.database)) as db, db:
            stored = one(db,"select digest from auth_session where name=?","V-A")
            self.assertNotEqual(stored["digest"],prior["sid"])
        self.assertEqual(self.client.post("/api/logout",json={},headers=HEADERS).status_code,200)
        with self.client.session_transaction() as session:
            session.update(prior)
        self.assertEqual(self.client.get("/api/overview").status_code,401)
        self.assertEqual(self.login("V-A",self.password).status_code,200)
        with closing(connect(self.database)) as db, db:
            db.execute("update auth_session set expires_at=0 where name='V-A'")
        self.assertEqual(self.client.get("/api/overview").status_code,401)

    def test_shared_and_unbound_supplier_logins_are_denied(self):
        self.assertEqual(self.login().status_code,401)
        self.assertEqual(self.login("named-vendor",self.password).status_code,401)
        with self.client.session_transaction() as signed:
            signed.update(name="admin",credential_version=1,auth_method="supplier",supplier_context="V-A")
        self.assertEqual(self.client.get("/api/overview").status_code,401)

    def test_supplier_code_is_bound_and_inactive_master_revokes_live_access(self):
        self.assertEqual(self.login("V-A",self.password).status_code,200)
        overview=self.client.get("/api/overview").json
        self.assertEqual(overview["user"]["supplier"],"V-A")
        self.assertEqual([material["id"] for material in overview["materials"]],["M-V-A"])
        self.assertEqual([supplier["code"] for supplier in overview["suppliers"]],["V-A"])
        self.assertEqual(self.client.get("/api/material",query_string={"material":"M-V-B"}).status_code,400)
        self.assertEqual(self.client.post("/api/supplier/context",json={"supplier":"V-B"},headers=HEADERS).status_code,403)
        with closing(connect(self.database)) as db, db:
            db.execute("update supplier_master set active=0 where code='V-A'")
        self.assertEqual(self.client.get("/api/overview").status_code,401)
        self.assertEqual(self.login("V-B",self.password).status_code,200)

    def test_local_mode_keeps_named_authentication_for_existing_callers(self):
        with patch.dict(os.environ,{"ENV_AUTH_MODE":"local"}):
            app = app_for(self.database)
        client = app.test_client()
        self.assertEqual(client.get("/api/overview").status_code,401)
        self.assertEqual(self.login("employee",self.password,entry=None,client=client).status_code,200)
        self.assertEqual(client.get("/api/overview").json["user"]["role"],"reviewer")

    def test_sla_rejects_fractional_days_under_internal_iam_session(self):
        with closing(connect(self.database)) as db, db:
            account(db,"iam:sla-admin",self.password,"reviewer")
            db.execute("insert into employee_administrator(account_name) values(?)",("iam:sla-admin",))
        sign_in_fixture(self.client,self.database,"iam:sla-admin")
        response = self.client.post("/api/action/sla",headers=HEADERS,
                                    json={"kind":"首次认证","days":3.9})
        self.assertEqual(response.status_code,400)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select days from sla where kind=?","首次认证")["days"],30)

    def test_iam_reader_identity_also_requires_iam(self):
        with closing(connect(self.database)) as db, db:
            account(db,"iam:employee-reader",self.password,"reader")
        self.assertEqual(self.login("iam:employee-reader",self.password,entry=None).status_code,401)
        sign_in_fixture(self.client,self.database,"iam:employee-reader","service")
        self.assertEqual(self.client.get("/api/overview").status_code,401)
        sign_in_fixture(self.client,self.database,"iam:employee-reader")
        self.assertEqual(self.client.get("/api/overview").status_code,200)

    def test_iam_business_reviewer_needs_explicit_account_administration(self):
        with closing(connect(self.database)) as db, db:
            account(db,"iam:designated",self.password,"reader")
            account(db,"iam:review-target",self.password,"reader")
        sign_in_fixture(self.client,self.database,"iam:designated")
        action=self.client.post
        with patch.dict(os.environ,{"ENV_IAM_ADMIN_NAMES":"another-operator"}):
            options=self.client.get("/api/admin/workspace").json
            self.assertTrue(options["can_manage"])
            self.assertFalse(options["can_manage_users"])
            self.assertFalse(options["can_manage_accounts"])
            self.assertEqual(options["users"],[])
            self.assertEqual(options["supplier_accounts"],[])
            for section in ("settings","notices"):
                self.assertFalse(self.client.get("/api/admin/workspace?section="+section).json["can_manage"])
            self.assertEqual(self.client.get("/api/admin/iam-directory").status_code,403)
            self.assertEqual(self.client.get("/api/overview?slim=1").json["user"]["role"],"reviewer")
            for action_name in ("sla","survey_type","freeze","exception","remind","template"):
                denied=action("/api/action/"+action_name,json={},headers=HEADERS)
                self.assertEqual(denied.status_code,403,action_name)
            for operation in ("announcement","announcement_retention"):
                denied=action("/api/admin/"+operation,json={},headers=HEADERS)
                self.assertEqual(denied.status_code,403,operation)
            self.assertEqual(self.client.get("/api/admin/announcement-archive").status_code,403)
            self.assertEqual(self.client.get("/api/admin/mail-ledger").status_code,403)
            response=action("/api/admin/user_role",json={"name":"iam:review-target","role":"reviewer","enabled":True},headers=HEADERS)
            self.assertEqual(response.status_code,403)
            with closing(connect(self.database)) as db:
                self.assertEqual(one(db,"select role from account where name='iam:review-target'")["role"],"reader")
        with patch.dict(os.environ,{"ENV_IAM_ADMIN_NAMES":"designated"}):
            options=self.client.get("/api/admin/workspace?section=settings").json
            self.assertTrue(options["can_manage_users"])
            self.assertTrue(options["can_manage_accounts"])
            self.assertTrue(options["can_manage"])
            self.assertEqual(self.client.get("/api/admin/iam-directory").status_code,200)
            response=action("/api/admin/user_role",json={"name":"iam:review-target","role":"reader","enabled":True},headers=HEADERS)
            self.assertEqual(response.status_code,400)
            response=action("/api/admin/user_role",json={"name":"iam:review-target","role":"reviewer","enabled":True},headers=HEADERS)
            self.assertEqual(response.status_code,200,response.json)
