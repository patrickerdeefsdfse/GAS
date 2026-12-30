"""Explicit administrator grants are independent from IAM business access."""
from contextlib import closing
import os
import secrets
from unittest.mock import patch

from app import account, app_for
from core import connect, one
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


class AdministratorTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        env=patch.dict(os.environ,{"ENV_AUTH_MODE":"iam_supplier","ENV_HTTPS":"0","ENV_IAM_ADMIN_NAMES":""})
        env.start()
        self.addCleanup(env.stop)
        self.app=app_for(self.database)
        with closing(connect(self.database)) as db, db:
            for name in ("first","new","peer"):
                account(db,"iam:"+name,secrets.token_hex(12),"reviewer")
            db.execute("insert into employee_administrator(account_name) values('iam:first')")
        self.first=self.session("first")
        self.new=self.session("new")

    def session(self, name):
        client=self.app.test_client()
        sign_in_fixture(client,self.database,"iam:"+name)
        return client

    def grant(self,client,account_name,value,expected):
        return client.post("/api/admin/user_role",headers=HEADERS,
            json=dict(name="iam:"+account_name,role="reviewer",enabled=True,is_admin=value,expected_admin=expected))

    def test_explicit_grant_and_revoke_end_only_the_affected_session(self):
        overview="/api/overview?slim=1"
        self.assertFalse(self.new.get(overview).json["user"]["can_manage_accounts"])
        self.assertEqual(self.grant(self.new,"peer",True,False).status_code,403)
        self.assertEqual(self.grant(self.first,"first",False,True).status_code,400)
        self.assertEqual(self.grant(self.first,"new",True,False).status_code,200)
        self.assertEqual(self.new.get(overview).status_code,401)
        self.new=self.session("new")
        self.assertTrue(self.new.get(overview).json["user"]["can_manage_accounts"])
        self.assertEqual(self.grant(self.first,"new",False,False).status_code,400)
        self.assertTrue(self.new.get("/api/admin/workspace?section=settings").json["can_manage_users"])
        self.assertEqual(self.grant(self.first,"new",False,True).status_code,200)
        self.assertEqual(self.new.get(overview).status_code,401)
        self.assertFalse(self.session("new").get(overview).json["user"]["can_manage_accounts"])
        self.assertTrue(self.first.get(overview).json["user"]["can_manage_accounts"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from employee_administrator")["n"],1)

    def test_shared_business_access_never_implies_settings_write(self):
        for path in ("/api/action/sla","/api/action/template","/api/action/freeze","/api/admin/announcement",
                     "/api/admin/supplier_account","/api/admin/supplier-invite","/api/admin/company_contact",
                     "/api/admin/reminder_policy","/api/admin/mail-check","/api/admin/user_display"):
            with self.subTest(path=path):
                self.assertEqual(self.new.post(path,json={},headers=HEADERS).status_code,403)
        self.assertFalse(self.new.get("/api/admin/workspace?section=settings").json["can_manage"])
        window=self.new.get("/api/admin/workspace?section=suppliers").json
        self.assertTrue(window["can_manage"])
        self.assertFalse(window["can_manage_accounts"])
        self.assertFalse(window["supplier_accounts"])
        self.assertNotEqual(self.new.post("/api/admin/manual_issue",headers=HEADERS,json={}).status_code,403)
