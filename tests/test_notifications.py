"""Simulate the relay locally. No test is permitted to contact a mail server."""
import smtplib
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import connect, generate_reminders, initialize, one, rows, task_new
from notification_worker import SendFailure, configured_sender, demo_contact_pairs, run_once, stamp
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

    def test_unconfigured_generates_only_current_due_reminders_and_deduplicates(self):
        self.contact()
        near = self.task("2026-12-01")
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
        self.assertEqual(refs, {("认证催办", f"{near}@2026-11-16"), ("认证催办", f"{past}@2026-11-16"),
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
            self.assertIn("P1", message.get_content())
            self.assertIn("签收", message.get_content())
            self.assertTrue(message["Message-ID"])
        blank, sent = self.notices()
        self.assertEqual(blank["status"], "已补联系人")
        self.assertEqual((sent["status"], sent["attempts"]), ("已投递", 1))
        self.assertIsNotNone(sent["sent_at"])

    def test_rejected_or_ambiguous_messages_are_not_resent(self):
        self.contact()
        self.task()
        self.task()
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
        closed = self.task("2026-11-20")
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

    def test_restarts_preserve_uncertain_outcome_and_skip_yesterdays_reminders(self):
        self.contact()
        self.task("2026-11-20")
        self.worker()
        with self.db:
            notice = one(self.db, "select * from notice where kind='任务下发'")
            self.db.execute("update notice set status='投递中' where id=?", (notice["id"],))
            self.db.execute("insert into notice_delivery(notice_id,attempts,claimed_at) values(?,1,?)",
                            (notice["id"], self.now.isoformat()))
        self.now += timedelta(days=1)
        sent = Mock()
        self.worker(sent)
        sent.assert_called_once()
        self.assertTrue(sent.call_args.args[0]["ref"].endswith("@2026-11-17"))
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
        self.task("2026-11-18")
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

    def test_no_same_day_reminder_and_unsigned_task_is_reminded_from_tomorrow(self):
        self.contact()
        key = self.task()
        with self.db:
            self.db.execute("update task set issued='2026-11-16',due='2026-12-01' where id=?", (key,))
        send = Mock()
        self.worker(send)
        self.worker(send)
        self.assertEqual([call.args[0]["kind"] for call in send.call_args_list], ["任务下发"])
        self.now += timedelta(days=1)
        self.worker(send)
        self.worker(send)
        self.assertEqual([call.args[0]["kind"] for call in send.call_args_list], ["任务下发","认证催办"])


if __name__ == "__main__":
    unittest.main()
