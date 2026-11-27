import os
import re
import secrets
from contextlib import closing
from unittest.mock import patch

from app import account,app_for
from core import connect,one
from test_workflows import DatabaseCase,HEADERS,sign_in_fixture


class SupplierAccessLearningTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.app=app_for(self.database)
        self.client=self.app.test_client()
        self.secret=secrets.token_urlsafe(20)
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('QA-MAIL','Test','','test','2026-01-01',1)")
            account(db,"QA-MAIL",self.secret,"supplier","QA-MAIL")
            db.execute("insert into supplier_recovery_mailbox(supplier,email) values('QA-MAIL','test@example.invalid')")
            account(db,"QA-EMPLOYEE",self.secret,"reviewer")

    def post(self,path,fields,status=200,client=None):
        response=(client or self.client).post(path,json=fields,headers=HEADERS)
        self.assertEqual(response.status_code,status,response.json)
        return response.json

    def login(self,client=None,password=None):
        return self.post("/api/login",{"name":"QA-MAIL","password":password or self.secret},client=client)

    def test_mail_verification_single_use_and_session_revocation(self):
        old=self.app.test_client()
        self.login(old)
        mail=[]
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch(
                "supplier_access.SmtpSender",return_value=lambda notice:mail.append(notice)):
            result=self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":"recover"})
        self.assertEqual(mail[0]["recipient"],"test@example.invalid")
        code=re.search(r"验证码为 ([0-9]{6})",mail[0]["body"])[1]
        new=secrets.token_urlsafe(20)
        fields={"name":"QA-MAIL","password":new,"challenge":result["challenge"],"code":code}
        with closing(connect(self.database)) as db:
            self.assertNotEqual(one(db,"select code_hash from supplier_access_challenge")["code_hash"],code)
        self.post("/api/supplier-access/verify",{**fields,"code":"999999" if code!="999999" else "000000"},400)
        self.post("/api/supplier-access/verify",fields)
        self.post("/api/supplier-access/verify",fields,400)
        self.assertEqual(old.get("/api/overview").status_code,401)
        self.post("/api/login",{"name":"QA-MAIL","password":self.secret},401)
        self.login(password=new)
        self.assertEqual(len(self.client.get("/api/supplier/login-devices").json["records"]),2)
        self.post("/api/supplier/change-password",{"current":"wrong","password":self.secret},400)
        self.post("/api/supplier/change-password",{"current":new,"password":self.secret})
        self.assertEqual(self.client.get("/api/overview").status_code,401)

    def test_undelivered_code_and_disabled_account_fail_closed(self):
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch("supplier_access.SmtpSender",side_effect=OSError):
            result=self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":"activate"})
        with closing(connect(self.database)) as db,db:
            self.assertEqual(one(db,"select delivered from supplier_access_challenge where id=?",result["challenge"])["delivered"],0)
            db.execute("delete from supplier_access_challenge")
            db.execute("update account set enabled=0 where name='QA-MAIL'")
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch("supplier_access.SmtpSender") as sender:
            self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":"activate"})
            sender.assert_not_called()

    def test_missing_mail_configuration_never_consumes_verification_quota(self):
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"","ENV_SMTP_FROM":""}):
            self.assertFalse(self.client.get("/api/auth/options").json["supplier_verification_mail_configured"])
            for _ in range(2):
                result=self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":"recover"},503)
                self.assertIn("暂未配置",result["error"])
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"mail.example.invalid","ENV_SMTP_FROM":"sender@example.invalid"}):
            self.assertTrue(self.client.get("/api/auth/options").json["supplier_verification_mail_configured"])
            with patch.dict(os.environ,{"ENV_SMTP_PORT":"invalid-port"}):
                self.assertFalse(self.client.get("/api/auth/options").json["supplier_verification_mail_configured"])
                self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":"activate"},503)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from supplier_access_challenge")["n"],0)

    def test_first_activation_is_single_use_even_before_a_login(self):
        mail=[]
        payload={"name":"QA-MAIL","purpose":"activate"}
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch(
                "supplier_access.SmtpSender",return_value=mail.append):
            challenge=self.post("/api/supplier-access/request-code",payload)["challenge"]
            fields={"name":"QA-MAIL","password":secrets.token_urlsafe(20),"challenge":challenge,
                    "code":re.search(r"验证码为 ([0-9]{6})",mail[0]["body"])[1]}
            self.post("/api/supplier-access/verify",fields)
            with closing(connect(self.database)) as db,db:
                db.execute("update supplier_access_challenge set created_at=created_at-61")
            self.post("/api/supplier-access/request-code",payload)
            self.assertEqual(len(mail),1)
            with closing(connect(self.database)) as db,db:
                db.execute("update supplier_access_challenge set created_at=created_at-61")
            self.post("/api/supplier-access/request-code",{**payload,"purpose":"recover"})
            self.assertEqual(len(mail),2)

    def test_first_password_login_cancels_outstanding_activation(self):
        mail=[]
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch(
                "supplier_access.SmtpSender",return_value=mail.append):
            challenge=self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":"activate"})["challenge"]
        self.login(self.app.test_client())
        self.post("/api/supplier-access/verify",{"name":"QA-MAIL","password":secrets.token_urlsafe(20),
                  "challenge":challenge,"code":re.search(r"验证码为 ([0-9]{6})",mail[0]["body"])[1]},400)
        self.login()

    def test_role_course_guidance_and_staff_file(self):
        self.login()
        self.assertFalse(self.client.get("/api/supplier/guide").json["seen"])
        self.post("/api/supplier/guide/seen",{})
        self.assertTrue(self.client.get("/api/supplier/guide").json["seen"])
        self.assertEqual(self.client.get("/api/learning").json["course"]["id"],"supplier-v1")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},400)
        self.post("/api/learning/attend",{})
        self.assertFalse(self.post("/api/learning/quiz",{"answers":[0,0,0]})["passed"])
        self.assertTrue(self.post("/api/learning/quiz",{"answers":[0,1,2]})["passed"])
        self.assertEqual(self.client.get("/api/learning/supplier?supplier=QA-MAIL").status_code,403)
        staff=self.app.test_client()
        self.post("/api/login",{"name":"QA-EMPLOYEE","password":self.secret},client=staff)
        self.assertEqual(staff.get("/api/learning").json["course"]["id"],"staff-v1")
        entries=staff.get("/api/learning/supplier?supplier=QA-MAIL").json
        self.assertTrue(entries["records"][0]["passed_at"])
        self.assertEqual(len(entries["attempts"]),2)

    def test_other_contact_changes_invalidate_confirmation_only_on_change(self):
        self.login()
        for role in ("环保负责人","业务负责人","公司负责人"):
            self.post("/api/supplier/role-contact",{"role":role,"name":"QA联系人","email":"role@example.invalid","phone":"555-1234"})
        self.post("/api/supplier/contact-confirmation",{})
        who={"supplier":"QA-MAIL","name":"QA联系人","job":"环保","email":"contact@example.invalid","phone":"555-1234"}
        self.post("/api/action/contact",who)
        overview=lambda:self.client.get("/api/overview").json
        self.assertTrue(overview()["contact_confirmation"]["due"])
        self.post("/api/supplier/contact-confirmation",{})
        entry={**who,"id":overview()["contacts"][0]["id"]}
        self.post("/api/action/contact",entry)
        self.assertFalse(overview()["contact_confirmation"]["due"])
        self.post("/api/action/contact",{**entry,"phone":"666-1234"})
        self.assertTrue(overview()["contact_confirmation"]["due"])
        self.post("/api/supplier/contact-confirmation",{})
        self.post("/api/action/remove_contact",entry)
        self.assertTrue(overview()["contact_confirmation"]["due"])

    def test_quarterly_contact_confirmation_uses_the_same_shanghai_day_as_the_display(self):
        from datetime import date
        from portal import contact_confirmation
        self.login()
        for role in ("环保负责人","业务负责人","公司负责人"):
            self.post("/api/supplier/role-contact",{"role":role,"name":"QA","email":"qa@example.invalid","phone":"555-1234"})
        with patch("portal.utc_now",return_value="2026-05-31T16:15:00+00:00"):
            check=self.post("/api/supplier/contact-confirmation",{})
        self.assertEqual(check["next_due_on"],"2026-09-01")
        with closing(connect(self.database)) as db,db:
            self.assertEqual(one(db,"select confirmed_on from supplier_contact_check")["confirmed_on"],"2026-06-01")
            db.execute("update supplier_contact_check set confirmed_on='2026-05-31'")
            self.assertFalse(contact_confirmation(db,"QA-MAIL",date(2026,8,31))["due"])
            self.assertTrue(contact_confirmation(db,"QA-MAIL",date(2026,9,1))["due"])

    def test_confirmation_rejects_incomplete_preexisting_role(self):
        self.login()
        for role in ("环保负责人","业务负责人","公司负责人"):
            self.post("/api/supplier/role-contact",{"role":role,"name":"QA","email":"qa@example.invalid","phone":"555-1234"})
        with closing(connect(self.database)) as db,db:
            db.execute("update supplier_role_contact set email='legacy-incomplete' where supplier=? and role=?",
                       ("QA-MAIL","业务负责人"))
        self.assertEqual(self.client.get("/api/overview").json["contact_confirmation"]["missing_roles"],["业务负责人"])
        self.post("/api/supplier/contact-confirmation",{},400)

    def test_iam_names_take_priority_over_admin_backfill(self):
        from iam_auth import bind_employee
        with patch.dict(os.environ,{"ENV_AUTH_MODE":"iam_supplier","ENV_IAM_ADMIN_NAMES":"sys-admin","ENV_HTTPS":"0"}):
            app=app_for(self.database)
            with closing(connect(self.database)) as db,db:
                for name,role in (("sys-admin","reader"),("user","reader"),("reviewer","reviewer")):
                    account(db,"iam:"+name,self.secret,role)
                db.execute("insert into audit(actor,action,detail) values('iam:user','approve','{}')")
            admin=app.test_client()
            reviewer=app.test_client()
            supplier=app.test_client()
            sign_in_fixture(admin,self.database,"iam:sys-admin")
            sign_in_fixture(reviewer,self.database,"iam:reviewer")
            self.login(supplier)
            fields={"name":"iam:user","display_name":"补录姓名","expected_name":None}
            self.post("/api/admin/user_display",fields,403,reviewer)
            self.post("/api/admin/user_display",fields,403,supplier)
            self.post("/api/admin/user_display",fields,client=admin)
            self.post("/api/admin/user_display",{**fields,"display_name":"过时窗口"},400,admin)
            self.assertEqual(admin.get("/api/audit-register?actor=补录姓名").json["records"][0]["actor"],"补录姓名（user）")
            with app.test_request_context():
                bind_employee(self.database,"user","user")
            who=lambda:next(r for r in admin.get("/api/admin/workspace").json["users"] if r["name"]=="iam:user")
            self.assertEqual((who()["display_name"],who()["name_source"]),("补录姓名","manual"))
            with app.test_request_context():
                bind_employee(self.database,"user","统一身份姓名")
            self.assertEqual((who()["display_name"],who()["name_source"]),("统一身份姓名","iam"))
            self.post("/api/admin/user_display",{**fields,"expected_name":"统一身份姓名"},400,admin)
            self.assertEqual(reviewer.get("/api/audit-register?actor=统一身份姓名").json["records"][0]["actor"],"统一身份姓名（user）")
