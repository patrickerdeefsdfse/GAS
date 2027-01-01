import os
import re
import secrets
import time
from urllib.parse import parse_qs,urlsplit
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from app import account,app_for
from core import connect,one
from notification_worker import SendFailure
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

    def test_invitation_link_and_numeric_code_have_independent_lifetimes(self):
        staff=self.app.test_client()
        sign_in_fixture(staff,self.database,"QA-EMPLOYEE")
        live=int(time.time())
        captured=[]
        with closing(connect(self.database)) as db,db:
            db.execute("update supplier_master set name=? where code='QA-MAIL'",("Synthetic\r\nLine",))
            contacts = [("彭迪凯","定制件、配套件、线路板、包装辅材"),("刘敏","半导体、线缆连接器、低压电器"),
                        ("张勤","被动件、绝缘材料、化工辅料"),("皮丹","磁性件、结构件、机加件、导热材料")]
            for i,(name,_) in enumerate(contacts):
                db.execute("insert into company_contact_directory(name,email,phone) values(?,?,?)",
                           (name,f"a{i}@example.invalid","555-0100"))
        options={"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid","ENV_IAM_PUBLIC_ORIGIN":"https://unused.invalid"}
        with patch.dict(os.environ,options),patch("supplier_access.SmtpSender",return_value=captured.append):
            sent=self.post("/api/admin/supplier-invite",{"supplier":"QA-MAIL"},client=staff)
            self.assertEqual((sent["expires_in"],sent["purpose"]),(30*86400,"activate"))
            n=captured.pop()
            self.assertNotRegex(n["subject"],r"[\r\n]")
            self.assertIn("Synthetic Line / QA-MAIL",n["subject"])
            self.assertTrue(n["subject"].startswith("【麦格米特绿色产品GPM管理平台】"))
            for text in ("自2027年1月1日起","原环保系统停止使用","正式切换","首次激活","待办任务",
                         "sender@example.invalid","报告到期提醒","白名单","原系统密码","30 天",
                         "环保负责人、业务负责人和环保部门负责人",
                         "至少 12 位","请认准 megmeet.com","深圳麦格米特电气股份有限公司 · 环保合规团队"):
                self.assertIn(text,n["body"])
            self.assertNotIn("unused.invalid",n["body"])
            for i,(name,categories) in enumerate(contacts):
                self.assertIn(f"{name}　a{i}@example.invalid　555-0100　负责{categories}",n["body"].splitlines())
            self.assertNotIn(":7443",n["body"])
            self.assertNotIn("首批供应商",n["body"])
            url=urlsplit(next(l for l in n["body"].splitlines() if "/#" in l))
            self.assertEqual((url.netloc,url.path),("gpm.megmeet.com:7442","/"))
            self.assertIn("https://gpm.megmeet.com:7442/", n["body"].splitlines())
            fields={k:v[0] for k,v in parse_qs(url.fragment).items()}
            self.assertNotIn("code",fields)
            self.assertNotIn("10 分钟内有效",n["body"])
            self.assertIsNone(re.search(r"验证码为 ([0-9]{6})",n["body"]))
            verify={"challenge":fields["challenge"],"name":"QA-MAIL","password":secrets.token_urlsafe(20)}
            with patch("supplier_access.time.time",return_value=live+3610):
                otp_req=self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":"activate"})
                otp_code=re.search(r"验证码为 ([0-9]{6})",captured.pop()["body"])[1]
                # A 10-minute OTP request must NOT invalidate the still-valid 30-day invitation link.
                self.post("/api/supplier-access/verify",{**verify,"link_token":fields["link_token"]})
                self.post("/api/supplier-access/verify",{"name":"QA-MAIL","challenge":otp_req["challenge"],
                          "code":otp_code,"password":secrets.token_urlsafe(20)},400)
                self.post("/api/supplier-access/verify",{**verify,"link_token":fields["link_token"]},400)
            with patch("supplier_access.time.time",return_value=live+3700):
                sent=self.post("/api/admin/supplier-invite",{"supplier":"QA-MAIL"},client=staff)
                self.assertEqual((sent["expires_in"],sent["purpose"]),(600,"recover"))
            n=captured.pop()
            self.assertIn("密码重置链接",n["subject"])
            self.assertNotIn("正式切换",n["body"])
            self.assertIn("https://gpm.megmeet.com:7443/#",n["body"])
            newer=parse_qs(urlsplit(next(l for l in n["body"].splitlines() if "/#" in l)).fragment)
            with patch("supplier_access.time.time",return_value=live+4301):
                self.post("/api/supplier-access/verify",{**verify,"challenge":newer["challenge"][0],"link_token":newer["link_token"][0]},400)
            with closing(connect(self.database)) as db:
                persisted=str(list(db.execute("select detail from audit")))+str(list(db.execute("select link_hash,code_hash from supplier_access_challenge")))
            for value in (otp_code,fields["link_token"],newer["link_token"][0]):
                self.assertNotIn(value,persisted)

    def test_migrated_code_and_first_invite_expiry(self):
        staff=self.app.test_client()
        sign_in_fixture(staff,self.database,"QA-EMPLOYEE")
        captured=[]
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch(
                "supplier_access.SmtpSender",return_value=captured.append):
            self.post("/api/admin/supplier-invite",{"supplier":"QA-MAIL"},client=staff)
            url=next(l for l in captured.pop()["body"].splitlines() if "/#" in l)
            frag=parse_qs(urlsplit(url).fragment)
            verify={"name":"QA-MAIL","challenge":frag["challenge"][0],"link_token":frag["link_token"][0],
                    "password":secrets.token_urlsafe(20)}
            with closing(connect(self.database)) as db:
                invite=one(db,"select created_at,expires_at from supplier_access_challenge where id=?",verify["challenge"])
            self.assertEqual(invite["expires_at"]-invite["created_at"],30*86400)
            with patch("supplier_access.time.time",return_value=invite["expires_at"]):
                self.post("/api/supplier-access/verify",verify,400)
                # Legacy entries had neither an expiry column value nor a link proof.
                challenge=self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":"activate"})["challenge"]
                code=re.search(r"验证码为 ([0-9]{6})",captured.pop()["body"])[1]
                with closing(connect(self.database)) as db,db:
                    self.assertIsNone(one(db,"select id from supplier_access_challenge where id=?",verify["challenge"]))
                    self.assertEqual(one(db,"select expires_at-created_at as ttl from supplier_access_challenge where id=?",
                                         challenge)["ttl"],600)
                    db.execute("update supplier_access_challenge set expires_at=null,link_hash=null where id=?",(challenge,))
                self.post("/api/supplier-access/verify",{"name":"QA-MAIL","challenge":challenge,"code":code,
                          "password":secrets.token_urlsafe(20)})

    def test_mail_verification_single_use_and_session_revocation(self):
        old=self.app.test_client()
        self.login(old)
        mail=[]
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch(
                "supplier_access.SmtpSender",return_value=lambda notice:mail.append(notice)):
            result=self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":"recover"})
        self.assertEqual(mail[0]["recipient"],"test@example.invalid")
        self.assertIn("https://gpm.megmeet.com:7443/",mail[0]["body"].splitlines())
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

    def test_verify_rechecks_proof_after_hash_without_blocking_writers(self):
        import hashlib
        real_hash=hashlib.pbkdf2_hmac
        account_sql="select salt,digest,credential_version from account where name='QA-MAIL'"
        with closing(connect(self.database)) as db:
            original=one(db,account_sql)
        for purpose in ("activate","recover"):
            mail=[]
            with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch(
                    "supplier_access.SmtpSender",return_value=mail.append):
                key=self.post("/api/supplier-access/request-code",{"name":"QA-MAIL","purpose":purpose})["challenge"]
            fields={"name":"QA-MAIL","password":secrets.token_urlsafe(20),"challenge":key,
                    "code":re.search(r"验证码为 ([0-9]{6})",mail[0]["body"])[1]}
            def concurrent_update(*args):
                with closing(connect(self.database)) as other,other:
                    if hasattr(other,"set_trace_callback"):
                        other.execute("PRAGMA busy_timeout=500")
                    else:
                        other.execute("set local lock_timeout='500ms'")
                    other.execute("begin immediate")
                    if purpose=="activate":
                        other.execute("update supplier_recovery_mailbox set email='new@example.invalid' where supplier='QA-MAIL'")
                    else:
                        other.execute("update supplier_access_challenge set delivered=0 where id=?",(key,))
                return real_hash(*args)
            with patch("hashlib.pbkdf2_hmac",side_effect=concurrent_update) as hashing,patch(
                    "onboarding_actions.apply_pending") as apply_pending:
                self.post("/api/supplier-access/verify",fields,400)
                hashing.assert_called_once()
                apply_pending.assert_not_called()
            with closing(connect(self.database)) as db,db:
                self.assertEqual(one(db,account_sql),original)
                self.assertIsNone(one(db,"select name from supplier_password_policy where name='QA-MAIL'"))
                db.execute("delete from supplier_access_challenge")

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

    def test_staff_quota_is_independent_of_public_ip_and_shares_account_cooldown(self):
        staff=self.app.test_client()
        sign_in_fixture(staff,self.database,"QA-EMPLOYEE")
        options={"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}
        def public(code,status=200):
            return self.post("/api/supplier-access/request-code",{"name":code,"purpose":"activate"},status)
        with patch.dict(os.environ,options),patch("supplier_access.SmtpSender") as relay:
            self.post("/api/admin/supplier-invite",{"supplier":"QA-MAIL"},client=staff)
            public("QA-MAIL",429)
            for i in range(16):
                public(f"unknown-{i}")
            public("another-unknown",429)
            with closing(connect(self.database)) as db,db:
                db.execute("update supplier_access_challenge set created_at=created_at-61")
            self.post("/api/admin/supplier-invite",{"supplier":"QA-MAIL"},client=staff)
            with closing(connect(self.database)) as db,db:
                db.execute("update supplier_access_challenge set created_at=created_at-61")
            with patch("supplier_access.STAFF_INVITES_PER_HOUR",2):
                self.post("/api/admin/supplier-invite",{"supplier":"QA-MAIL"},429,client=staff)
            self.assertEqual(relay.return_value.call_count,2)

    def test_admin_reservation_blocks_concurrent_invites_and_only_refunds_definite_failures(self):
        from unittest.mock import Mock
        staff=self.app.test_client()
        another=self.app.test_client()
        sign_in_fixture(staff,self.database,"QA-EMPLOYEE")
        sign_in_fixture(another,self.database,"QA-EMPLOYEE")
        invite=lambda client,status:self.post("/api/admin/supplier-invite",{"supplier":"QA-MAIL"},status,client)
        def busy(_):
            with ThreadPoolExecutor(max_workers=1) as executor:
                executor.submit(invite,another,429).result(timeout=10)
            raise SendFailure("temporarily unavailable",transport=True)
        relay=Mock(side_effect=[SendFailure("relay down",transport=True),SendFailure("unknown",uncertain=True)])
        options={"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}
        with patch.dict(os.environ,options):
            with patch("supplier_access.SmtpSender",return_value=busy):
                invite(staff,503)
            with patch("supplier_access.SmtpSender",return_value=relay):
                invite(staff,503)
                self.assertIn("暂未确认",invite(staff,503)["error"])
                invite(staff,429)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from supplier_access_challenge")["n"],1)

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

    def test_unactivated_multi_mailbox_otp_space_trim_and_rotation_no_lockout(self):
        from supplier_onboarding import prepare as validate, store_initial
        with closing(connect(self.database)) as db, db:
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('539901','Multi Co','','ERP','2026-01-01',1)")
            account(db,"539901",self.secret,"supplier","539901")
            db.execute("insert into supplier_recovery_mailbox(supplier,email) values('539901','first@example.invalid')")
            store_initial(db, validate(db, [dict(code="539901", name="Multi Co", row=2,
                          email="first@example.invalid；colleague@example.invalid", person="", phone="", flags=[])],
                          "b"*64), "QA-EMPLOYEE")
        mail=[]
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch(
                "supplier_access.SmtpSender",return_value=mail.append):
            # Full-width space + lowercase vendor code should normalize and deliver OTP to all approved mailboxes.
            req=self.post("/api/supplier-access/request-code",{"name":"　539901 ","purpose":"activate"})
            self.assertEqual([m["recipient"] for m in mail],["first@example.invalid","colleague@example.invalid"])
            code=re.search(r"验证码为 ([0-9]{6})",mail[1]["body"])[1]
            new_pw=secrets.token_urlsafe(20)
            self.post("/api/supplier-access/verify",{"name":" 539901　","challenge":req["challenge"],
                      "code":code,"password":new_pw})
            # Case-insensitive normalization for alphanumeric supplier code.
            req2=self.post("/api/supplier-access/request-code",{"name":"　qa-mail ","purpose":"activate"})
            code2=re.search(r"验证码为 ([0-9]{6})",mail[-1]["body"])[1]
            self.post("/api/supplier-access/verify",{"name":" qa-mail　","challenge":req2["challenge"],
                      "code":code2,"password":new_pw})
        # Login with spaces/lowercase succeeds; expired 90-day rotation with bad new password must NOT burn 5-attempt lockout.
        with closing(connect(self.database)) as db, db:
            db.execute("update supplier_password_policy set changed_at=? where name='QA-MAIL'",(int(time.time())-91*86400,))
        for _ in range(6):
            self.post("/api/login",{"name":" qa-mail ","password":new_pw,"new_password":"short"},400)
        final_pw=secrets.token_urlsafe(20)
        self.post("/api/login",{"name":"　qa-mail ","password":new_pw,"new_password":final_pw})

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
