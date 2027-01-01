import json
import re
import secrets
import smtplib
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from app import account, app_for
from core import audit, business_mail_contacts, connect, one, registered_mail_contacts_for
from notification_worker import SendFailure, SmtpSender
from onboarding_actions import deliver, finish, plan, prepare
from supplier_onboarding import prepare as validate, store_initial
from test_workflows import DatabaseCase, HEADERS


def registered(db, code):
    return registered_mail_contacts_for(db, [code]).get(code, [])


class OnboardingActionsTest(DatabaseCase):
    actor = "tester"

    def setUp(self):
        super().setUp()
        self.outbox = []
        for mock in (patch.dict("os.environ", {"ENV_AUTH_MODE":"local", "ENV_HTTPS":"0",
                     "ENV_SMTP_HOST":"example.test", "ENV_SMTP_FROM":"test@example.test"}),
                     patch("supplier_access.SmtpSender", return_value=self.outbox.append)):
            mock.start()
            self.addCleanup(mock.stop)
        self.app = app_for(self.database)
        self.app.config["TESTING"] = True
        ctx = self.app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        emails = ["SHARED@example.test；bad-address；first@example.test；First@example.test；next@example.test",
                  "shared@example.test", "unverified@example.test", "other@example.test",
                  "active@example.test；second@example.test", "closed@example.test", "alias@example.test"]
        records = [dict(code=str(i), name=f"示例公司{i}", row=i-530000+1, email=email, person="", phone="",
                        flags=["source_pending"] if i==530003 else []) for i,email in enumerate(emails,530001)]
        with self.db as db:
            db.executemany("""insert into supplier_master(code,name,address,source,synced_at,active)
                              values(?,?,'','ERP','',1)""", [(r["code"], r["name"]) for r in records])
            store_initial(db, validate(db, records, "a"*64), self.actor)
            db.execute("insert into gate(supplier,frozen) values ('530004',1)")
            db.execute("update supplier_master set active=0 where code='530006'")
            account(db,"530005",secrets.token_urlsafe(24),"supplier","530005")
            account(db,"alias",secrets.token_urlsafe(24),"supplier","530007")

    def test_preview_checks_all_companies_without_changing_data(self):
        entries = plan(self.db)
        self.assertEqual([v["action"] for v in entries], 3*["activate"]+4*["skip"])
        self.assertEqual(entries[0]["activation_email"], "first@example.test")
        self.assertEqual(entries[0]["business_emails"], ["first@example.test", "next@example.test", "SHARED@example.test"])
        self.assertEqual(entries[0]["shared_emails"], ["SHARED@example.test"])
        self.assertEqual(entries[1]["shared_emails"], ["shared@example.test"])
        self.assertEqual(entries[1]["activation_email"], "shared@example.test")
        self.assertTrue(entries[2]["source_pending"])
        self.assertEqual(plan(self.db, ["530001"], multiple=False)[0],entries[0])
        self.assertEqual(entries[0]["activation_emails"],entries[0]["business_emails"])
        self.assertEqual(plan(self.db, ["530001","530001"])[0], entries[0])
        self.assertEqual(plan(self.db, ["530000"])[0]["action"], "skip")
        mixed = plan(self.db, ["530001","530000","530099"])
        self.assertEqual(len({r["line"] for r in mixed}),3)
        self.assertEqual(plan(self.db, []), entries)
        for r, message in zip(entries[1:], ("共用", "来源", "冻结", "待激活", "停用", "不一致")):
            self.assertIn(message, r["reason"])
        self.assertEqual(one(self.db,"select count(*) as n from account")["n"], 2)
        for table in ("supplier_access_challenge","supplier_onboarding_pending","contact","notice"):
            self.assertIsNone(one(self.db,"select 1 from "+table))
        self.assertFalse(self.outbox)

    def test_single_invite_separate_messages_and_only_one_activation(self):
        with self.db as db:
            row = plan(db, ["530001"])[0]
            item = prepare(db, row, self.actor)
            self.assertEqual(item["status"], "sent_pending")
            self.assertFalse(self.outbox)
            self.assertEqual(registered(db,"530001"), [])
            self.assertEqual(plan(db, ["530001"])[0]["action"], "skip")
        result = self.send(item)
        self.assertEqual(result["status"], "done")
        self.assertIn("30 天", result["message"])
        self.assertFalse(result["transport"])
        self.assertEqual([m["recipient"] for m in self.outbox],row["activation_emails"])
        self.assertEqual(len({m["body"] for m in self.outbox}),1)
        for notice in self.outbox:
            self.assertIn("其他邮件中的链接和验证码随即失效",notice["body"])
            self.assertIn("30 天内有效", notice["body"])
            self.assertIn("10 分钟内有效", notice["body"])
            self.assertIn("环保负责人、业务负责人和环保部门负责人", notice["body"])
            for address in row["activation_emails"]:
                if address != notice["recipient"]:
                    self.assertNotIn(address,str(notice))
        with self.db as db:
            self.assertEqual(one(db,"select count(*) n from supplier_access_challenge")["n"],1)
            self.assertEqual(prepare(db, item["revised_row"], self.actor)["status"], "skipped")
            self.assertEqual(registered(db,"530001"), [])
            self.assertEqual(business_mail_contacts(db,"530001"), [])
            body = self.outbox[0]["body"]
            private = json.dumps(item["revised_row"]) + str(one(db, "select * from supplier_onboarding_pending"))
            for secret in (self.link()["link_token"], re.search(r"验证码为 (\d{6})", body)[1]):
                self.assertNotIn(secret,private)
        invite = one(self.db,"select created_at,expires_at from supplier_access_challenge")
        self.assertEqual(invite["expires_at"]-invite["created_at"],30*86400)
        with patch("supplier_access.time.time",return_value=invite["expires_at"]-1):
            # A public request triggers cleanup but cannot purge a still-valid link.
            check = self.app.test_client().post("/api/supplier-access/request-code",
                json={"name":"unused","purpose":"activate"},headers=HEADERS)
            self.assertEqual(check.status_code,200)
            self.activate()
            self.outbox.reverse()
            self.activate(expected=400)
        with self.db as db:
            self.assertCountEqual(registered(db,"530001"),
                                  [{"email":email,"enabled":1} for email in row["business_emails"]])
            self.assertIsNone(one(db,"select * from supplier_onboarding_pending"))
            self.assertIsNone(one(db,"select * from notice"))
            self.assertEqual(plan(db, ["530001"])[0]["action"], "skip")

    def link(self, index=-1):
        link = next(line for line in self.outbox[index]["body"].splitlines() if "/#" in line)
        return {k:v[0] for k,v in parse_qs(urlsplit(link).fragment).items()}

    def activate(self, expected=200):
        link = self.link()
        data = dict(name=link["account"], challenge=link["challenge"], link_token=link["link_token"],
                    password=secrets.token_urlsafe(20))
        response = self.app.test_client().post("/api/supplier-access/verify",json=data,headers=HEADERS)
        self.assertEqual(response.status_code, expected, response.json)

    def send(self, item):
        delivery = item["delivery"]
        outcome = deliver(delivery)
        with self.db as db:
            return finish(db, delivery, outcome, self.actor)

    def test_explicit_renewal_keeps_existing_account_and_checks_live_requests(self):
        from supplier_access import manage_recovery_mailbox, reserve_challenge, protect
        def renewal():
            return plan(self.db, ["530005"], renew_inactive=True)[0]
        with self.db as db:
            self.assertEqual(renewal()["action"], "skip")
            manage_recovery_mailbox(db, "530005", "active@example.test")
            original = one(db, "select * from account where name='530005'")
            self.assertEqual(plan(db, ["530005"])[0]["action"], "skip")
            row=renewal()
            self.assertEqual(row["action"], "activate")
            reserve_challenge(db,"530005","activate",True,int(time.time()),protect("account:530005"),"employee")
            self.assertEqual(renewal()["action"], "skip")
            self.assertEqual(prepare(db,row,self.actor)["status"], "skipped")
            db.execute("update supplier_access_challenge set expires_at=1,created_at=0")
            item=prepare(db,row,self.actor)
            self.assertEqual(item["status"], "sent_pending")
            self.assertEqual(one(db,"select * from account where name='530005'"), original)
            self.assertEqual(renewal()["action"], "skip")
        self.assertEqual(self.send(item)["status"], "done")
        self.assertEqual(len(self.outbox),2)
        self.activate()
        self.assertEqual(len(registered(self.db,"530005")),2)
        self.assertEqual(renewal()["action"], "skip")

    def test_all_addresses_even_when_old_client_requests_first_only(self):
        with self.db as db:
            item=prepare(db, plan(db, ["530001"], multiple=False)[0], self.actor)
        self.assertEqual(self.send(item)["status"], "done")
        self.activate()
        self.assertEqual(len(registered(self.db,"530001")),3)
        self.assertEqual(plan(self.db, ["530001"])[0]["action"],"skip")

    def test_smtp_connection_reused_with_private_envelopes(self):
        with self.db as db:
            row=plan(db, ["530001"])[0]
            item=prepare(db,row,self.actor)
        with patch("supplier_access.SmtpSender",SmtpSender), patch("notification_worker.smtplib.SMTP") as smtp:
            client=smtp.return_value
            client.noop.return_value=(250,b"OK")
            result=self.send(item)
            self.assertEqual(result["status"],"done")
            self.assertFalse(result["transport"])
            smtp.assert_called_once()
            client.quit.assert_called_once()
            calls=client.send_message.call_args_list
            self.assertEqual([c.kwargs["to_addrs"] for c in calls],[[e] for e in row["activation_emails"]])
            self.assertEqual([str(c.args[0]["To"]) for c in calls],row["activation_emails"])
            self.assertEqual(len({str(c.args[0]["Message-ID"]) for c in calls}),len(calls))

    def test_smtp_rate_limit_pauses_after_partial_success_without_invalidating_link(self):
        with self.db as db:
            item=prepare(db, plan(db, ["530001"])[0], self.actor)
        with patch("supplier_access.SmtpSender",SmtpSender), patch("notification_worker.smtplib.SMTP") as smtp:
            client=smtp.return_value
            client.noop.return_value=(250,b"OK")
            client.send_message.side_effect=[None, smtplib.SMTPDataError(451,b"try later")]
            result=self.send(item)
            self.assertEqual(client.send_message.call_count,2)
        self.assertTrue(result["transport"])
        self.assertEqual(result["status"],"done")
        self.assertIn("未发出 2 个",result["message"])
        self.assertEqual(prepare(self.db,item["revised_row"],self.actor)["status"],"skipped")
        self.outbox.append(item["delivery"].notice)
        self.activate()

    def test_smtp_transient_recipient_refusal_pauses_permanent_does_not(self):
        with self.db as db:
            item=prepare(db, plan(db, ["530001"])[0], self.actor)
        with patch("supplier_access.SmtpSender",SmtpSender), patch("notification_worker.smtplib.SMTP") as smtp:
            client=smtp.return_value
            client.send_message.side_effect=[
                smtplib.SMTPRecipientsRefused({"first@example.test":(550,b"bad recipient")}),
                smtplib.SMTPRecipientsRefused({"next@example.test":(452,b"rate limited")})]
            result=self.send(item)
            self.assertEqual(client.send_message.call_count,2)
        self.assertEqual(result["status"],"failed")
        self.assertTrue(result["transport"])
        self.assertIsNone(one(self.db,"select * from supplier_access_challenge"))

    def test_existing_accounts_keep_password_and_mail_preferences(self):
        with self.db as db:
            audit(db,"530005","供应商邮箱激活",{})
            db.execute("insert into contact(supplier,name,email) values ('530005','甲','ACTIVE@example.test')")
            db.execute("insert into contact_preference(contact_id,gender,remark,mail_enabled) select id,'','',0 from contact")
            self.assertEqual(plan(db,["530005"])[0]["action"], "skip")
            db.execute("insert into contact(supplier,name,email) values ('530005','乙','other2@example.test')")
            before = one(db,"select * from account where name='530005'")
            row = plan(db,["530005"])[0]
            self.assertEqual((row["action"],row["business_emails"]), ("contacts",["second@example.test"]))
            self.assertEqual(prepare(db, row, self.actor)["status"], "done")
            self.assertEqual(prepare(db, row, self.actor)["status"], "skipped")
            self.assertEqual(before, one(db,"select * from account where name='530005'"))
            self.assertIn({"email":"ACTIVE@example.test","enabled":0}, registered(db,"530005"))
            self.assertIsNone(one(db,"select * from supplier_access_challenge"))
            self.assertFalse(self.outbox)

    def test_shared_inbox_links_are_single_account_only(self):
        with self.db as db:
            db.execute("insert into contact(supplier,email) values('530005','unverified@example.test')")
            row=plan(db,["530003"])[0]
            self.assertTrue(row["source_pending"])
            self.assertEqual(row["shared_emails"], ["unverified@example.test"])
            item=prepare(db, row, self.actor)
        self.assertEqual(self.send(item)["status"], "done")
        link=self.link()
        data = dict(name="530005", challenge=link["challenge"], link_token=link["link_token"],
                    password=secrets.token_urlsafe(20))
        response = self.app.test_client().post("/api/supplier-access/verify",json=data,headers=HEADERS)
        self.assertEqual(response.status_code, 400)
        self.activate()
        self.assertEqual(registered(self.db,"530003"),[{"email":"unverified@example.test","enabled":1}])
        self.assertEqual(plan(self.db,["530005"])[0]["action"],"skip")

    def test_same_recipient_at_two_companies_gets_separate_challenges(self):
        with self.db as db:
            entries = plan(db,["530001","530002"])
        for row in entries:
            with self.db as db:
                item=prepare(db, row, self.actor)
            self.assertEqual(self.send(item)["status"],"done")
        self.assertEqual([self.link(i)["account"] for i in (2,3)],["530001","530002"])
        self.assertEqual([m["recipient"].lower() for m in self.outbox[2:]],["shared@example.test"]*2)
        self.assertNotEqual(self.link(2)["challenge"], self.link(3)["challenge"])
        self.assertNotEqual(self.link(2)["link_token"], self.link(3)["link_token"])
        self.activate()
        self.outbox.pop()
        self.activate()
        self.assertEqual(len(registered(self.db,"530001")),3)
        self.assertEqual(len(registered(self.db,"530002")),1)

    def test_partial_delivery_activates_by_secondary_and_never_resends_first(self):
        with self.db as db:
            item=prepare(db, plan(db,["530001"])[0], self.actor)
        def partial(notice):
            if notice["recipient"]=="first@example.test":
                raise SendFailure("private SMTP content")
            if notice["recipient"]=="SHARED@example.test":
                raise SendFailure("unknown",uncertain=True)
            self.outbox.append(notice)
        with patch("supplier_access.SmtpSender",return_value=partial):
            result=self.send(item)
        self.assertEqual(result["status"],"done")
        self.assertIn("first@example.test（未发出）",result["result"])
        self.assertIn("next@example.test（已发送）",result["result"])
        self.assertIn("SHARED@example.test（结果待核实）",result["result"])
        self.assertNotIn("private SMTP",str(result))
        with self.db as db:
            audit_row=one(db,"select detail from audit where action='批量激活邀请投递结果'")
            self.assertEqual(json.loads(audit_row["detail"]),dict(supplier="530001",sent=1,failed=1,uncertain=1))
            self.assertEqual(prepare(db,item["revised_row"],self.actor)["status"],"skipped")
        self.assertEqual(len(self.outbox),1)
        self.assertNotIn("first@example.test",str(self.outbox[0]))
        self.activate()
        self.assertEqual(len(registered(self.db,"530001")),3)

    def test_undelivered_mix_of_unknown_and_failed_never_retries(self):
        with self.db as db:
            item=prepare(db, plan(db,["530001"])[0], self.actor)
        with patch("supplier_access.SmtpSender") as sender:
            sender.return_value.side_effect=[SendFailure("refused"),OSError(),SendFailure("rejected")]
            result=self.send(item)
            self.assertEqual(sender.return_value.call_count,2)
        self.assertTrue(result["transport"])
        self.assertEqual(result["status"],"uncertain")
        self.assertIn("未发出 2 个",result["message"])
        self.assertIn("结果待核实 1 个",result["message"])
        self.assertEqual(prepare(self.db,item["revised_row"],self.actor)["status"],"skipped")

    def test_recheck_before_creation_and_after_invitation(self):
        with self.db as db:
            row = plan(db, ["530001"])[0]
            db.execute("insert into gate(supplier,frozen) values('530001',1)")
            self.assertEqual(prepare(db, row, self.actor)["status"], "skipped")
            self.assertIsNone(one(db,"select * from account where name='530001'"))
            db.execute("delete from gate where supplier='530001'")
            item = prepare(db, row, self.actor)
        self.assertEqual(self.send(item)["status"], "done")
        with self.db as db:
            db.execute("update supplier_onboarding_reference set emails='first@example.test；next@example.test' where code='530001'")
            db.execute("insert into contact(supplier,email) values('530005','next@EXAMPLE.test')")
        self.activate()
        self.assertEqual(registered(self.db,"530001"), [])
        self.assertEqual(business_mail_contacts(self.db,"530001"), [])
        with self.db as db:
            pending = one(db,"select addresses from supplier_onboarding_pending where supplier='530001'")
            self.assertEqual(json.loads(pending["addresses"])["state"],"review")
            live = plan(db,["530001"])[0]
            self.assertEqual(live["action"],"contacts")
            self.assertIn("next@example.test", live["shared_emails"])
            self.assertEqual(prepare(db, live, self.actor)["status"],"done")
            self.assertIsNone(one(db,"select 1 from supplier_onboarding_pending"))
            self.assertEqual(len(self.outbox),3)

    def test_another_company_adding_same_addresses_does_not_invalidate_approval(self):
        with self.db as db:
            row = plan(db, ["530001"])[0]
            db.execute("insert into contact(supplier,email) values('530005','first@EXAMPLE.test')")
            item = prepare(db,row,self.actor)
            self.assertEqual(item["status"],"sent_pending")
            self.assertEqual(item["revised_row"]["activation_email"],row["activation_email"])
        self.assertEqual(self.send(item)["status"],"done")
        with self.db as db:
            db.execute("insert into contact(supplier,email) values('530005','next@EXAMPLE.test')")
        self.activate()
        self.assertEqual(len(registered(self.db,"530001")),3)
        self.assertIsNone(one(self.db,"select * from supplier_onboarding_pending"))

    def test_saved_mailbox_has_priority_and_cannot_be_overwritten(self):
        with self.db as db:
            db.execute("insert into supplier_recovery_mailbox values('530001','NEXT@example.test')")
            row = plan(db,["530001"],multiple=False)[0]
            self.assertEqual(row["activation_email"],"NEXT@example.test")
            item=prepare(db, row, self.actor)
        self.assertEqual(self.send(item)["status"],"done")
        self.activate()
        with self.db as db:
            self.assertIn({"email":"NEXT@example.test","enabled":1},business_mail_contacts(db,"530001"))
            self.assertEqual(plan(db,["530001"])[0]["action"],"skip")
            db.execute("insert into supplier_recovery_mailbox values('530002','other-user@example.test')")
            self.assertEqual(plan(db,["530002"])[0]["action"],"skip")
            db.execute("update account set enabled=0 where name='530001'")
            self.assertEqual(plan(db,["530001"])[0]["action"],"skip")
        self.assertEqual(len(self.outbox),3)

    def test_respect_disabled_mailbox_on_recheck_and_activation(self):
        with self.db as db:
            row = plan(db,["530001"])[0]
            item=prepare(db, row, self.actor)
        self.assertEqual(self.send(item)["status"],"done")
        with self.db as db:
            db.execute("insert into contact(supplier,email) values('530001','next@example.test')")
            db.execute("insert into contact_preference(contact_id,gender,remark,mail_enabled) select id,'','',0 from contact")
        self.activate()
        with self.db as db:
            self.assertEqual(business_mail_contacts(db,"530001"),[{"email":"next@example.test","enabled":0}])
            self.assertEqual(prepare(db, item["revised_row"], self.actor)["status"],"skipped")
            self.assertEqual(plan(db,["530001"])[0]["action"],"skip")
        self.assertEqual(len(self.outbox),3)

    def placeholder(self, code, email, remark=""):
        cid = self.db.execute("""insert into contact(supplier,name,job,email,phone)
            values(?,'原联系人','供应商联系人',?,'12345678')""",(code,email)).lastrowid
        self.db.execute("""insert into contact_preference(contact_id,gender,remark,mail_enabled)
                           values(?,'',?,0)""",(cid,remark))
        return cid

    def test_confirmed_default_off_record_only_enabled_at_first_activation(self):
        with self.db as db:
            first = self.placeholder("530001","FIRST@example.test")
            other = self.placeholder("530001","next@example.test")
            audit(db,"530001","调整联系人邮件推送",{"id":other,"supplier":"530001","mail_enabled":False})
            row = plan(db, ["530001"])[0]
            self.assertEqual(row["reactivate_emails"],["first@example.test"])
            self.assertEqual(row["business_emails"],["first@example.test","SHARED@example.test"])
            self.assertIn("历史默认关闭",row["reason"])
            self.assertEqual(prepare(db,dict(row,reactivate_emails=[]),self.actor)["status"],"skipped")
            item = prepare(db, row, self.actor)
        self.assertEqual(self.send(item)["status"],"done")
        self.assertEqual(one(self.db,"select sum(mail_enabled) n from contact_preference")["n"],0)
        self.db.commit()
        self.activate()
        with self.db as db:
            self.assertEqual(one(db,"select mail_enabled from contact_preference where contact_id=?",first)["mail_enabled"],1)
            self.assertEqual(one(db,"select mail_enabled from contact_preference where contact_id=?",other)["mail_enabled"],0)
            self.assertEqual(one(db,"select count(*) n from contact where supplier='530001'")["n"],3)
            self.assertEqual(one(db,"select name,phone from contact where id=?",first),
                             {"name":"原联系人","phone":"12345678"})
            self.assertEqual(plan(db,["530001"])[0]["action"],"skip")

    def test_no_override_of_manually_disabled_or_existing_account(self):
        with self.db as db:
            self.placeholder("530005","active@example.test")
            audit(db,"530005","供应商邮箱激活",{})
            self.assertEqual(plan(db,["530005"])[0]["action"],"skip")
            self.placeholder("530002","shared@example.test","不接收邮件")
            self.assertEqual(plan(db,["530002"])[0]["action"],"skip")
            self.placeholder("530001","first@example.test")
            audit(db,"管理员","contact",{"supplier":"530001","email":"FIRST@example.test","mail_enabled":False})
            row = plan(db,["530001"])[0]
            self.assertEqual(row["activation_email"],"next@example.test")
            self.assertNotIn("first@example.test",row["business_emails"])
            self.assertEqual(row["reactivate_emails"],[])

    def test_placeholder_rechecked_before_inviting_and_before_enabling(self):
        with self.db as db:
            cid = self.placeholder("530002","shared@example.test")
            row = plan(db,["530002"])[0]
            db.execute("update contact set phone='99999999' where id=?",(cid,))
            self.assertEqual(prepare(db,row,self.actor)["status"],"skipped")
            updated=plan(db,["530002"])[0]
            item = prepare(db,updated,self.actor)
        self.assertEqual(self.send(item)["status"],"done")
        with self.db as db:
            audit(db,"530002","调整联系人邮件推送",{"id":cid,"mail_enabled":False})
        self.activate()
        with self.db as db:
            self.assertEqual(one(db,"select mail_enabled from contact_preference where contact_id=?",cid)["mail_enabled"],0)
            self.assertEqual(plan(db,["530002"])[0]["action"],"skip")
            self.assertEqual(json.loads(one(db,"select addresses from supplier_onboarding_pending")["addresses"])["state"],
                             "review")

    def test_only_definite_failure_is_retryable_without_new_password(self):
        with self.db as db:
            row = plan(db, ["530001"])[0]
            item = prepare(db, row, self.actor)
        with patch("supplier_access.SmtpSender") as smtp:
            smtp.return_value.side_effect = SendFailure("temporary", transport=True)
            result=self.send(item)
            self.assertEqual(result["status"], "failed")
            self.assertTrue(result["transport"])
            self.assertEqual(smtp.return_value.call_count,1)
        with self.db as db:
            before = one(db,"select * from account where name='530001'")
            self.assertIsNone(one(db, "select * from supplier_access_challenge"))
            self.assertEqual(prepare(db, row, self.actor)["status"], "skipped")
            self.assertEqual(prepare(db, item["revised_row"], "other")["status"], "skipped")
            second = prepare(db, item["revised_row"], self.actor)
            self.assertEqual(second["status"], "sent_pending")
            self.assertEqual(before, one(db,"select * from account where name='530001'"))
        self.assertEqual(self.send(second)["status"], "done")
        self.activate()
        self.assertEqual(len(registered(self.db,"530001")),3)

    def test_uncertain_cannot_be_replayed(self):
        with self.db as db:
            item = prepare(db, plan(db, ["530001"])[0], self.actor)
        with patch("supplier_access.SmtpSender") as smtp:
            smtp.return_value.side_effect = SendFailure("unknown",uncertain=True)
            self.assertEqual(self.send(item)["status"], "uncertain")
        with self.db as db:
            self.assertEqual(prepare(db, item["revised_row"], self.actor)["status"], "skipped")
            self.assertEqual(one(db,"select delivered from supplier_access_challenge")["delivered"], 0)

    def test_no_grant_if_address_changes_while_sending(self):
        with self.db as db:
            item = prepare(db, plan(db, ["530001"])[0], self.actor)
        outcome = deliver(item["delivery"])
        with self.db as db:
            db.execute("update supplier_recovery_mailbox set email='changed@example.test' where supplier='530001'")
            result = finish(db, item["delivery"], outcome, self.actor)
            self.assertEqual(result["status"], "uncertain")
            self.assertEqual(one(db,"select delivered from supplier_access_challenge")["delivered"], 0)
            self.assertEqual(prepare(db, item["revised_row"], self.actor)["status"], "skipped")

    def test_invalid_or_substituted_addresses_cannot_be_used(self):
        with self.db as db:
            row = plan(db, ["530001"])[0]
            row["business_emails"].append("unauthorized@example.test")
            self.assertEqual(prepare(db, row, self.actor)["status"], "skipped")
            db.execute("update supplier_onboarding_reference set emails='bad；bad@；@host.test' where code='530001'")
            self.assertEqual(plan(db,["530001"])[0]["action"], "skip")
            self.assertIsNone(one(db,"select * from account where name='530001'"))

    def test_staff_rate_limit_and_missing_config_do_not_create_account(self):
        with self.db as db:
            row = plan(db, ["530001"])[0]
            with patch("supplier_access.verification_mail_configured", return_value=False):
                failure=prepare(db, row, self.actor)
                self.assertEqual(failure["status"],"failed")
                self.assertTrue(failure["transport"])
            db.execute("update gate set frozen=0 where supplier='530004'")
            prepare(db, plan(db, ["530004"])[0], self.actor)
            with patch("supplier_access.STAFF_INVITES_PER_HOUR",1):
                result = prepare(db, row, self.actor)
            self.assertEqual(result["status"],"wait")
            self.assertGreater(result["retry_at"], time.time())
            self.assertIsNone(one(db,"select * from account where name='530001'"))
