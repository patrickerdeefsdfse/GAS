"""Simulate the relay locally. No test is permitted to contact a mail server."""
import smtplib
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import connect, generate_reminders, initialize, one, rows, task_new
from notification_worker import SendFailure, claim_notices, configured_sender, demo_contact_pairs, run_once, stamp
from portal import admin_action
from test_workflows import DatabaseCase


class NotificationTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 11, 15, 17, tzinfo=timezone.utc)  # Nov 16 in Shanghai
        self.clock = lambda: self.now
        with self.db:
            self.db.execute("insert into item values('P1','合成料号')")

    def contact(self, email="supplier@example.invalid"):
        with self.db:
            self.db.execute("insert into contact(supplier,email) values('S1',?)", (email,))

    def task(self, due=None):
        with self.db:
            key = task_new(self.db, "P1", "S1", "首次认证", "", {})
            if due:
                self.db.execute("update task set issued='2026-11-01',received='2026-11-01',due=? where id=?", (due, key))
            else:
                # This fixture exercises dispatch separately from a near-deadline reminder.
                self.db.execute("update task set due='2027-01-01' where id=?", (key,))
        return key

    def report(self, number, issued, expires, rev=1):
        with self.db:
            self.db.execute("""insert into material(id,supplier,state,revision) values('M1','S1','PUBLISHED',1)
                            on conflict(id) do nothing""")
            return self.db.execute("""insert into evidence(material,revision,kind,number,issued,expires)
                                   values('M1',?,'ROHS',?,?,?)""", (rev, number, issued, expires)).lastrowid

    def worker(self, sender=None):
        return run_once(self.db, sender, self.clock)

    def notices(self):
        with self.db:
            return rows(self.db, """select n.*,d.attempts,d.retry_at,d.sent_at,d.last_error from notice n
                                 left join notice_delivery d on n.id=d.notice_id order by n.id""")

    def sender(self):
        return configured_sender({"ENV_SMTP_HOST": "example.invalid", "ENV_SMTP_FROM": "env@example.invalid"})

    def supplier_account(self, name, enabled):
        with self.db:
            self.db.execute("""insert into account(name,role,supplier,salt,digest,enabled)
                              values(?,'supplier','S1',?,?,?)""",(name,b'fixture',b'fixture',enabled))

    def test_disabled_supplier_account_blocks_queued_dispatch_and_deadline_reminders(self):
        self.contact()
        self.task()
        self.task("2026-11-16")
        self.supplier_account("S1",0)
        sent=[]
        self.worker(sent.append)
        self.worker(sent.append)
        self.assertFalse(sent)
        self.assertEqual({n["kind"] for n in self.notices()}, {"任务下发","认证催办"})
        self.assertTrue(all(n["status"]=="已失效" for n in self.notices()))
        self.assertFalse(one(self.db, "select 1 from mail_ledger"))

    def test_another_active_account_still_allows_the_digest(self):
        self.contact()
        self.task()
        self.supplier_account("S1",0)
        self.supplier_account("S1-secondary",1)
        sent=[]
        self.worker(sent.append)
        self.assertEqual(len(sent),1)

    def test_legacy_supplier_with_contacts_and_no_login_keeps_notifications(self):
        self.contact()
        self.task()
        sent=[]
        self.worker(sent.append)
        self.assertEqual([m["recipient"] for m in sent], ["supplier@example.invalid"])

    def after_claim(self, sql):
        def change(*args,**kwargs):
            group=claim_notices(*args,**kwargs)
            with self.db:
                self.db.execute(sql)
            return group
        return patch("notification_worker.claim_notices",side_effect=change)

    def test_disabling_account_after_claim_prevents_mixed_digest(self):
        self.contact()
        self.task()
        self.report("expired", "2026-01-01", "2026-11-10")
        self.supplier_account("S1",1)
        sent=[]
        with self.after_claim("update account set enabled=0 where name='S1'"):
            self.worker(sent.append)
        self.assertFalse(sent)
        self.assertTrue(all(n["status"]=="已失效" for n in self.notices()))

    def test_opt_out_after_claim_prevents_mixed_digest_and_retry(self):
        self.contact()
        self.task()
        self.report("expired", "2026-01-01", "2026-11-10")
        sent=[]
        with self.after_claim("""insert into contact_preference(contact_id,gender,remark,mail_enabled)
                                 select id,'','',0 from contact where supplier='S1'"""):
            self.worker(sent.append)
        self.worker(sent.append)
        self.assertFalse(sent)
        self.assertTrue(all(n["status"] in ("联系人已变更","已关闭邮件推送") for n in self.notices()))
        self.assertFalse(one(self.db,"select 1 from mail_ledger"))

    def test_replacement_after_claim_gets_one_dispatch_and_old_address_gets_none(self):
        self.contact()
        self.task()
        sent=[]
        with self.after_claim("update contact set email='replacement@example.invalid' where supplier='S1'"):
            self.worker(sent.append)
        self.assertFalse(sent)
        self.worker(sent.append)
        self.worker(sent.append)
        self.assertEqual([m["recipient"] for m in sent],["replacement@example.invalid"])

    def test_transferred_task_regroups_even_when_mailbox_is_shared(self):
        self.contact()
        self.task()
        with self.db:
            self.db.execute("insert into contact(supplier,email) values('S2','supplier@example.invalid')")
        sent=[]
        with self.after_claim("update task set supplier='S2' where supplier='S1'"):
            self.worker(sent.append)
        self.assertFalse(sent)
        self.assertEqual([(n["status"],n["attempts"]) for n in self.notices()],[("待投递",None)])
        self.worker(sent.append)
        self.worker(sent.append)
        self.assertEqual([(m["supplier"],m["recipient"]) for m in sent],[("S2","supplier@example.invalid")])
        self.assertEqual(self.notices()[0]["attempts"],1)

    def test_transferred_task_only_reaches_new_company(self):
        self.contact()
        self.task()
        with self.db:
            self.db.execute("insert into contact(supplier,email) values('S2','new-company@example.invalid')")
        sent=[]
        with self.after_claim("update task set supplier='S2' where supplier='S1'"):
            self.worker(sent.append)
        self.assertFalse(sent)
        for _ in range(3):
            self.worker(sent.append)
        self.assertEqual([(m["supplier"],m["recipient"]) for m in sent],[("S2","new-company@example.invalid")])
        self.assertFalse(one(self.db,"select 1 from notice where status='投递中'"))

    def test_registered_fixture_stays_in_site_when_contacts_added(self):
        with self.db:
            self.db.execute("insert into qa_fixture_source values('P1','S1')")
        key=self.task()
        self.assertEqual(self.notices()[0]["status"],"缺联系人")
        self.contact()
        self.worker(lambda _: self.fail("fixture notification must stay in site"))
        self.assertEqual([(n["recipient"],n["status"]) for n in self.notices()],[("","仅站内演练")])
        with self.db:
            survey=self.db.execute("insert into task(item,supplier,kind) values('P1','S1','环保调查')").lastrowid
            from core import notify
            notify(self.db,"任务下发",survey,"S1")
            self.db.execute("insert into item values('P2','其他')")
            other=task_new(self.db,"P2","S1","首次认证","",{})
        sent=[]
        self.worker(sent.append)
        self.assertEqual(len(sent), 1)
        for task in (other, survey):
            self.assertIn(f"#{task}。", sent[0]["body"])
        self.assertNotIn(f"#{key}。", sent[0]["body"])

    def test_fixture_report_reminder_only_for_exclusively_linked_material(self):
        from notification_worker import fixture_notice
        report=self.report("R","2026-03-01","2026-11-16")
        with self.db:
            self.db.execute("insert into qa_fixture_source values('P1','S1')")
            self.db.execute("insert into link(item,material,valid_revision) values('P1','M1',1)")
            self.assertTrue(fixture_notice(self.db,"报告更新",str(report)+"@2026-11-16","S1"))
            self.db.execute("insert into item values('P2','另一料号')")
            self.db.execute("insert into link(item,material,valid_revision) values('P2','M1',1)")
            self.assertFalse(fixture_notice(self.db,"报告更新",str(report)+"@2026-11-16","S1"))

    def test_both_certification_types_start_with_thirty_day_deadlines(self):
        with self.db:
            for kind in ("首次认证", "变更重认证"):
                key = task_new(self.db, "P1", "S1", kind, "", {})
                task = one(self.db, "select issued,due from task where id=?", key)
                elapsed = date.fromisoformat(task["due"]) - date.fromisoformat(task["issued"])
                self.assertEqual(elapsed, timedelta(days=30))

    def test_deadline_then_overdue_mondays_until_submission(self):
        self.contact()
        sunday = self.task("2026-11-15")
        monday = self.task("2026-11-16")
        held = self.task("2026-11-16")
        with self.db:
            self.db.execute("update task set kind='变更重认证' where id=?", (monday,))
            self.db.execute("update task set account_hold=1 where id=?", (held,))
            self.db.execute("update reminder_policy set lead_days=14, interval_days=14 where kind='task'")
            for d in range(14, 31):
                if d == 24:
                    self.db.execute("update task set state='REVIEW' where id=?", (sunday,))
                day = date(2026, 11, d)
                generate_reminders(self.db, day)
                generate_reminders(self.db, day)
        actual = [n["ref"] for n in self.notices() if n["kind"] == "认证催办"]
        self.assertCountEqual(actual, [f"{sunday}@2026-11-{d}" for d in (15, 16, 23)]
                              + [f"{monday}@2026-11-{d}" for d in (16, 23, 30)])

    def test_disabled_task_reminders_do_not_block_reports_or_send_queued_reminders(self):
        self.contact()
        self.task("2026-11-16")
        with self.db:
            generate_reminders(self.db, date(2026, 11, 16))
            self.db.execute("update reminder_policy set enabled=0 where kind='task'")
        self.task("2026-11-15")
        self.report("report", "2026-01-01", "2026-11-16")
        sent = []
        self.worker(sent.append)
        self.assertEqual([n["kind"] for n in sent], ["报告更新"])
        self.assertEqual([n["status"] for n in self.notices() if n["kind"] == "认证催办"], ["已失效"])

    def test_scheduled_reminders_page_without_repeating_an_earlier_page(self):
        self.contact()
        with self.db:
            self.db.executemany("""insert into task(item,supplier,kind,due,issued,reason)
                values('P1','S1','首次认证','2026-11-16','2026-11-01',?)""",[(str(n),) for n in range(502)])
        for _ in range(2):
            self.worker()
        self.assertEqual(one(self.db,"select count(*) n from notice where kind='认证催办'")["n"],502)

    def test_sunday_retry_does_not_suppress_first_overdue_monday_run(self):
        self.contact()
        key = self.task("2026-11-15")
        self.now = datetime(2026, 11, 15, 15, 59, tzinfo=timezone.utc)  # Sunday 23:59 Shanghai
        self.worker(Mock(side_effect=SendFailure("temporary weekend outage")))
        self.assertEqual([n["status"] for n in self.notices() if n["kind"] == "认证催办"], ["待重试"])
        self.now += timedelta(minutes=2)  # Monday 00:01, before the old retry is due
        sent = []
        self.worker(sent.append)
        self.assertEqual([n["ref"] for n in sent], [f"{key}@2026-11-16"])
        self.assertIn("已逾期", sent[0]["body"])
        self.now += timedelta(minutes=30)
        self.worker(sent.append)
        self.assertEqual(len(sent), 1)
        self.assertEqual([n["status"] for n in self.notices() if n["kind"] == "认证催办"], ["已失效", "已投递"])

    def test_unconfigured_generates_only_current_due_reminders_and_deduplicates(self):
        self.contact()
        due = self.task("2026-11-16")
        past = self.task("2026-11-15")
        self.task("2026-12-02")
        self.report("R-old", "2026-01-01", "2026-11-15")
        fresh = self.report("R-current", "2026-02-01", "2026-12-01")
        self.report("R-other-revision", "2026-03-01", "2026-11-16", 2)
        with self.db:
            generate_reminders(self.db, self.now.astimezone(timezone(timedelta(hours=8))).date())
        with patch("notification_worker.smtplib.SMTP") as smtp:
            for _ in range(2):
                self.worker(configured_sender({}))
            smtp.assert_not_called()
        actual = self.notices()
        self.assertEqual(len(actual), 6)
        refs = {(n["kind"], n["ref"]) for n in actual if n["kind"] != "任务下发"}
        self.assertEqual(refs, {("认证催办", f"{due}@2026-11-16"), ("认证催办", f"{past}@2026-11-16"),
                                ("报告更新", f"{fresh}@2026-11-16")})
        self.assertTrue(all(n["status"] == "待投递" and n["attempts"] is None for n in actual))

    def test_report_reminders_track_last_approved_version_and_derive_missing_expiry(self):
        self.contact()
        with self.db:
            self.db.execute("insert into material(id,supplier,state,revision) values('M1','S1','REVIEW',2)")
            self.db.execute("insert into material_revision(material,revision,snapshot,action) values('M1',1,'{}','审核发布')")
            approved = self.db.execute("""insert into evidence(material,revision,kind,number,issued,expires)
                                       values('M1',1,'TEST','ROHS-PUBLISHED','2025-11-29',null)""").lastrowid
            self.db.execute("""insert into evidence(material,revision,kind,number,issued,expires)
                             values('M1',2,'TEST','ROHS-PENDING','2026-11-12','2027-11-12')""")
            self.db.execute("insert into material(id,supplier,state,revision) values('M2','S1','DRAFT',1)")
            self.db.execute("""insert into evidence(material,revision,kind,number,issued,expires)
                             values('M2',1,'TEST','ROHS-FIRST-DRAFT','2025-11-21','2026-11-21')""")
        self.worker()
        self.assertEqual([n["ref"] for n in self.notices()], [f"{approved}@2026-11-16"])
        sent = Mock()
        self.worker(sent)
        sent.assert_called_once()
        self.assertIn("ROHS-PUBLISHED 失效日期：2026-11-28", sent.call_args.args[0]["body"])
        self.now += timedelta(days=1)
        self.worker()
        with self.db:
            self.db.execute("update material set state='PUBLISHED' where id='M1'")
        sent.reset_mock()
        self.worker(sent)
        sent.assert_not_called()
        self.assertEqual(self.notices()[-1]["status"], "已失效")

    def test_success_uses_current_contact_message_and_commits_receipt_once(self):
        self.task()
        self.worker()
        self.assertEqual(self.notices()[0]["status"], "缺联系人")
        self.contact()
        sender = self.sender()
        with patch("notification_worker.smtplib.SMTP") as factory:
            factory.return_value.__enter__.return_value.noop.return_value=(250,b"OK")
            self.assertEqual(self.worker(sender)["sent"], 1)
            self.assertEqual(self.worker(sender)["sent"], 0)
            relay = factory.return_value
            relay.starttls.assert_called_once()
            relay.send_message.assert_called_once()
            message = relay.send_message.call_args.args[0]
            self.assertEqual(str(message["To"]), "supplier@example.invalid")
            origin, = message["From"].addresses
            self.assertEqual(origin.display_name, "麦格米特绿色产品GPM管理平台")
            self.assertEqual(origin.addr_spec, "env@example.invalid")
            self.assertEqual(relay.send_message.call_args.kwargs["from_addr"], origin.addr_spec)
            self.assertTrue(str(message["Subject"]).startswith("【麦格米特绿色产品GPM管理平台】"))
            self.assertEqual(message.get_content_type(), "multipart/alternative")
            plain = message.get_body(preferencelist=("plain",)).get_content()
            html = message.get_body(preferencelist=("html",)).get_content()
            self.assertIn("P1", plain)
            self.assertEqual(plain.splitlines().count("https://gpm.megmeet.com:7442/"), 1)
            self.assertIn("签收", plain)
            self.assertIn("<table", html)
            self.assertIn('href="https://gpm.megmeet.com:7442/"', html)
            self.assertTrue(message["Message-ID"])
        blank, sent = self.notices()
        self.assertEqual(blank["status"], "已补联系人")
        self.assertEqual((sent["status"], sent["attempts"]), ("已投递", 1))
        self.assertIsNotNone(sent["sent_at"])

    def test_custom_subject_and_invalid_newline(self):
        sender = self.sender()
        notice = dict(kind="首次激活", recipient="user@example.invalid", ref="unit1",
                      body="邀请正文", subject="自定义邀请标题")
        with patch("notification_worker.smtplib.SMTP") as smtp:
            sender(notice)
            relay = smtp.return_value
            self.assertEqual(str(relay.send_message.call_args.args[0]["Subject"]), notice["subject"])
            with self.assertRaises(SendFailure):
                sender(dict(notice, subject="标题\r\n额外邮件头"))
            relay.send_message.assert_called_once()

    def test_reused_relay_is_probed_and_rotated_before_submission(self):
        sender=self.sender()
        notice=dict(kind="测试",ref="one",body="test",recipient="relay@example.invalid")
        first,second,third=Mock(),Mock(),Mock()
        first.noop.side_effect=smtplib.SMTPServerDisconnected("expired while idle")
        second.noop.return_value=(250,b"OK")
        with patch.object(sender,"_open_client",side_effect=[first,second,third]) as reconnect:
            with sender.batch_session():
                for i in range(sender.MESSAGES_PER_CONNECTION+2):
                    sender(dict(notice,ref=str(i)))
        self.assertEqual(reconnect.call_count,3)
        self.assertEqual([c.send_message.call_count for c in (first,second,third)],
                         [1,sender.MESSAGES_PER_CONNECTION,1])
        self.assertEqual(second.noop.call_count,sender.MESSAGES_PER_CONNECTION-1)
        for c in (first,second,third):
            c.quit.assert_called_once()

    def test_group_preparation_and_unknown_sender_errors_are_isolated(self):
        from notification_worker import prepare
        for address in ("a@example.invalid","b@example.invalid","c@example.invalid"):
            self.contact(address)
        self.task()
        def content(db,notice,*args):
            if notice["recipient"]=="a@example.invalid":
                raise ValueError("PRIVATE-DETAIL")
            return prepare(db,notice,*args)
        relay=Mock(side_effect=[RuntimeError("PRIVATE-DETAIL"),None])
        with patch("notification_worker.prepare",side_effect=content):
            self.assertEqual(self.worker(relay),{"sent":1,"failed":2})
        entries=self.notices()
        self.assertEqual([n["status"] for n in entries],["待重试","待核实","已投递"])
        self.assertNotIn("PRIVATE-DETAIL",str([n["last_error"] for n in entries]))
        self.now+=timedelta(minutes=16)
        retry=Mock()
        self.assertEqual(self.worker(retry)["sent"],1)
        self.assertEqual(retry.call_args.args[0]["recipient"],"a@example.invalid")

    def test_empty_contact_backlog_skips_unchanged_tasks_and_finds_last_page(self):
        from notification_worker import prepare
        with self.db:
            self.db.executemany("""insert into task(item,supplier,kind,due) values('P1',?,'首次认证','2027-12-01')""",
                                [('empty',)] * 401 + [('updated',),('closed',)])
            self.db.execute("""insert into notice(kind,ref,recipient,status)
                               select '任务下发',cast(id as text),'','缺联系人' from task""")
        with patch("notification_worker.prepare",wraps=prepare) as check:
            self.worker()
            self.assertEqual(check.call_count,0)
            with self.db:
                self.db.execute("insert into contact(supplier,email) values('updated','ready@example.invalid')")
                self.db.execute("update task set received='2026-11-16' where supplier='closed'")
            self.worker()
            self.assertEqual(check.call_count,2)
        with self.db:
            counts = {r["status"]:r["n"] for r in rows(self.db,"select status,count(*) n from notice group by status")}
        self.assertEqual(counts,{"缺联系人":401,"待投递":1,"已补联系人":1,"已失效":1})

    def test_one_digest_contains_only_unfinished_tasks_and_current_report(self):
        self.contact()
        tasks = [self.task("2026-11-16") for _ in range(5)]
        with self.db:
            self.db.execute("update task set state='CLOSED' where id=?", (tasks[0],))
            self.db.execute("update task set state='REVIEW' where id=?", (tasks[1],))
        fresh = self.task()
        self.report("QA-REPORT-EXAMPLE", "2026-01-01", "2026-11-18")
        sent = []
        result = run_once(self.db, sent.append, self.clock, batch=1)
        self.assertEqual(result["sent"], 1)
        body = sent[0]["body"]
        for task in tasks[:2]:
            self.assertNotIn(f"#{task}。", body)
        for task in tasks[2:]+[fresh]:
            self.assertEqual(body.count(f"#{task}。"), 1)
        self.assertIn("5. ", body)
        self.assertIn("QA-REPORT-EXAMPLE", body)
        self.assertEqual(run_once(self.db, sent.append, self.clock, batch=1)["sent"], 0)
        later = self.task()
        self.assertEqual(self.worker(sent.append)["sent"], 1)
        self.assertIn(f"#{later}。", sent[-1]["body"])
        self.assertNotIn(f"#{fresh}。", sent[-1]["body"])

    def test_shared_mailbox_keeps_suppliers_separate_and_rechecks_before_retry(self):
        self.contact()
        first, second = self.task(), self.task()
        with self.db:
            self.db.execute("insert into contact(supplier,email) values('S2','SUPPLIER@example.invalid')")
            other = task_new(self.db, "P1", "S2", "首次认证", "", {})
            self.db.execute("update task set due='2027-01-01' where id=?", (other,))
        attempts = []
        def relay(message):
            attempts.append(message)
            if len(attempts)==1:
                raise SendFailure("temporarily busy")
        self.worker(relay)
        self.assertEqual(len(attempts), 2)
        self.assertNotIn(f"#{other}。", attempts[0]["body"])
        self.assertNotIn(f"#{first}。", attempts[1]["body"])
        with self.db:
            self.db.execute("update task set state='CLOSED' where id=?", (first,))
        self.now += timedelta(minutes=16)
        self.assertEqual(self.worker(relay)["sent"], 1)
        self.assertIn(f"#{second}。", attempts[-1]["body"])
        self.assertNotIn(f"#{first}。", attempts[-1]["body"])

    def test_rejected_or_ambiguous_messages_are_not_resent(self):
        self.contact()
        self.contact("second@example.invalid")
        self.contact("third@example.invalid")
        self.task()
        sender = self.sender()
        with patch("notification_worker.smtplib.SMTP") as factory:
            factory.return_value.__enter__.return_value.noop.return_value=(250,b"OK")
            relay = factory.return_value
            relay.send_message.side_effect = [
                smtplib.SMTPDataError(451, b"mailbox busy"),
                smtplib.SMTPRecipientsRefused({"supplier@example.invalid": (550, b"no mailbox")}),
                smtplib.SMTPServerDisconnected("disconnected"), None,
            ]
            self.assertEqual(self.worker(sender)["failed"], 3)
            temporary, permanent, uncertain = self.notices()
            self.assertEqual((temporary["status"], permanent["status"], uncertain["status"]),
                             ("待重试", "投递失败", "待核实"))
            self.assertIn("451", temporary["last_error"])
            self.assertIn("550", permanent["last_error"])
            self.now += timedelta(minutes=14)
            self.assertEqual(self.worker(sender)["sent"], 0)
            self.now += timedelta(minutes=1)
            self.assertEqual(self.worker(sender)["sent"], 1)
            self.assertEqual(relay.send_message.call_count, 4)
            self.assertEqual(self.notices()[0]["attempts"], 2)
            self.assertEqual(relay.send_message.call_args_list[0].args[0]["Message-ID"],
                             relay.send_message.call_args_list[-1].args[0]["Message-ID"])

    def test_only_the_latest_return_notice_is_delivered_after_resubmission(self):
        self.contact()
        task_id = self.task()
        with self.db:
            self.db.execute("update task set received='2026-11-16' where id=?", (task_id,))
        reviewer = {"name": "review", "role": "reviewer"}

        def return_for_review(reason):
            with self.db, patch("portal.utc_now", return_value=stamp(self.now)):
                self.db.execute("update task set state='REVIEW' where id=?", (task_id,))
                admin_action(self.db, "task_return", {"task_id": task_id, "reason": reason}, reviewer, None)

        return_for_review("第一轮退回")
        self.worker(Mock(side_effect=SendFailure("temporary synthetic relay failure")))
        self.now += timedelta(minutes=15)
        return_for_review("第二轮退回")
        send = Mock()
        self.worker(send)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0]["ref"], f"{task_id}@{stamp(self.now)}")
        self.assertEqual([r["status"] for r in self.notices() if r["kind"]=="任务退回"], ["已失效", "已投递"])

    def test_rechecks_closed_task_old_report_and_superseded_recipient(self):
        self.contact("old@example.invalid")
        current = self.task()
        closed = self.task("2026-11-16")
        expired = self.report("expired", "2026-01-01", "2026-11-10")
        self.worker()
        with self.db:
            self.db.execute("update contact set email='new@example.invalid' where supplier='S1'")
            self.db.execute("update task set state='CLOSED' where id=?", (closed,))
        self.report("renewed", "2026-11-16", "2027-11-15")
        sent = Mock()
        self.worker(sent)
        self.worker(sent)
        sent.assert_called_once()
        notice = sent.call_args.args[0]
        self.assertEqual((notice["ref"], notice["recipient"]), (str(current), "new@example.invalid"))
        states = {(n["kind"], n["ref"], n["recipient"]): n["status"] for n in self.notices()}
        self.assertEqual(states["任务下发", str(current), "old@example.invalid"], "联系人已变更")
        self.assertEqual(states["认证催办", f"{closed}@2026-11-16", "old@example.invalid"], "已失效")
        self.assertEqual(states["报告更新", f"{expired}@2026-11-16", "old@example.invalid"], "已失效")

    def test_restarts_preserve_uncertain_outcome_and_skip_old_reminders(self):
        self.contact()
        self.task("2026-11-16")
        self.worker()
        with self.db:
            notice = one(self.db, "select * from notice where kind='任务下发'")
            self.db.execute("update notice set status='投递中' where id=?", (notice["id"],))
            self.db.execute("insert into notice_delivery(notice_id,attempts,claimed_at) values(?,1,?)",
                            (notice["id"], self.now.isoformat()))
        self.now += timedelta(days=7)
        sent = Mock()
        self.worker(sent)
        sent.assert_called_once()
        self.assertTrue(sent.call_args.args[0]["ref"].endswith("@2026-11-23"))
        self.assertEqual([n["status"] for n in self.notices()], ["待核实", "已失效", "已投递"])

    def test_contact_removed_and_restored_before_dispatch(self):
        self.task()
        self.contact()
        self.worker()
        with self.db:
            self.db.execute("delete from contact")
        sent = Mock()
        self.worker(sent)
        self.assertEqual([n["status"] for n in self.notices()], ["缺联系人", "联系人已变更"])
        self.contact()
        self.worker(sent)
        self.worker(sent)
        sent.assert_called_once()

    def test_another_worker_cannot_send_the_claimed_notice(self):
        self.contact()
        self.task()
        second_sender = Mock()
        second_db = connect(self.database)
        self.addCleanup(second_db.close)
        def first_sender(notice):
            run_once(second_db, second_sender, self.clock)
        self.assertEqual(self.worker(first_sender)["sent"], 1)
        second_sender.assert_not_called()
        self.assertEqual(self.notices()[0]["attempts"], 1)

    def test_close_error_does_not_turn_a_relay_accepted_message_into_unknown(self):
        self.contact()
        self.task()
        sender = self.sender()
        with patch("notification_worker.smtplib.SMTP") as factory:
            factory.return_value.__enter__.return_value.noop.return_value=(250,b"OK")
            relay = factory.return_value
            relay.close.side_effect = OSError("already closed")
            self.assertEqual(self.worker(sender)["sent"], 1)
            self.assertEqual(self.worker(sender)["sent"], 0)
            relay.send_message.assert_called_once()
        self.assertEqual(self.notices()[0]["status"], "已投递")

    def test_preflight_leaves_notices_queued_and_generates_due_reminders(self):
        self.contact()
        self.task("2026-11-16")
        sender=self.sender()
        with patch.object(sender,"check",side_effect=[TimeoutError(),smtplib.SMTPAuthenticationError(535,b"denied")]) as check:
            with patch("notification_worker.smtplib.SMTP") as transport:
                for _ in range(2):
                    self.assertTrue(self.worker(sender)["channel_unavailable"])
                transport.assert_not_called()
            self.assertEqual(check.call_count,2)
        actionable=[n for n in self.notices() if n["status"]=="待投递"]
        self.assertEqual([(n["kind"],n["attempts"]) for n in actionable],[("认证催办",None)])

    def test_connection_lost_after_preflight_restores_fresh_and_retry_claim(self):
        self.contact()
        self.task()
        sender=self.sender()
        with patch.object(sender,"check"), patch("notification_worker.smtplib.SMTP",side_effect=TimeoutError()):
            self.assertTrue(self.worker(sender)["channel_unavailable"])
        self.assertEqual(self.notices()[0]["status"],"待投递")
        self.assertIsNone(self.notices()[0]["attempts"])
        self.worker(Mock(side_effect=SendFailure("暂时拒收")))
        before=self.notices()[0]
        self.now+=timedelta(minutes=16)
        with patch.object(sender,"check"), patch("notification_worker.smtplib.SMTP",side_effect=TimeoutError()):
            self.assertTrue(self.worker(sender)["channel_unavailable"])
        self.assertEqual(self.notices()[0],before)
        self.assertEqual(self.worker(Mock())["sent"],1)

    def test_exact_demo_pair_keeps_only_placeholder_local(self):
        placeholder="demo@example.invalid"
        pairs=demo_contact_pairs(" S1|DEMO@example.invalid ")
        self.contact(placeholder)
        self.task()
        sender=self.sender()
        with patch.object(sender,"check") as check:
            self.assertEqual(run_once(self.db,sender,self.clock,demo_contacts=pairs)["sent"],0)
            check.assert_not_called()
        self.assertEqual(self.notices()[0]["status"],"仅站内演练")
        self.contact("operator@example.invalid")
        self.task()
        with self.db:
            self.db.execute("insert into contact(supplier,email) values('S2',?)",(placeholder,))
            tid=task_new(self.db,"P1","S2","首次认证","",{})
            self.db.execute("update task set due='2027-01-01' where id=?",(tid,))
        sent=[]
        run_once(self.db,sent.append,self.clock,demo_contacts=pairs)
        self.assertCountEqual([n["recipient"] for n in sent],["operator@example.invalid",placeholder])
        self.assertTrue(all(n["recipient"]!=placeholder or n["ref"]==str(tid) for n in sent))

    def test_unsigned_task_is_reminded_only_on_its_deadline(self):
        self.contact()
        key = self.task()
        with self.db:
            self.db.execute("update task set issued='2026-11-16',due='2026-12-16' where id=?", (key,))
        send = Mock()
        self.worker(send)
        self.worker(send)
        self.assertEqual([call.args[0]["kind"] for call in send.call_args_list], ["任务下发"])
        self.now += timedelta(days=29)
        self.worker(send)
        self.assertEqual(send.call_count, 1)
        self.now += timedelta(days=1)
        self.worker(send)
        self.worker(send)
        self.assertEqual([call.args[0]["kind"] for call in send.call_args_list], ["任务下发","认证催办"])
        self.assertIn("今日截止", send.call_args.args[0]["body"])

    def test_colleagues_sharing_same_mailbox_with_spaces_get_one_digest(self):
        with self.db:
            self.db.execute("insert into contact(supplier,name,email,phone) values('S1','甲','shared@example.invalid','13800138000')")
            self.db.execute("insert into contact(supplier,name,email,phone) values('S1','乙',' SHARED@example.invalid ','13800138001')")
        self.task()
        self.task()
        sent = []
        self.assertEqual(self.worker(sent.append)["sent"], 1)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["recipient"].strip().casefold(), "shared@example.invalid")


if __name__ == "__main__":
    unittest.main()
