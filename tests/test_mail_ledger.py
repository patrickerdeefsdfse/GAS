"""Exercise staff mail history against an isolated DB and an in-memory relay."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import secrets
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import account
from core import Problem, connect, one, task_new
from mail_ledger import begin_delivery, finish_delivery, reconcile_deliveries
from notification_worker import SendFailure, run_once, stamp
from test_workflows import WorkbenchCase, sign_in_fixture


URL = "/api/admin/mail-ledger"
EMAIL = "supplier@example.invalid"


class MailLedgerTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 12, 29, 16, tzinfo=timezone.utc)
        with self.db:
            self.db.execute("insert into item values('P1','合成料号')")
            self.db.execute("insert into contact(supplier,email) values('S1',?)", (EMAIL,))
            self.db.execute("""insert into supplier_master(code,name,address,source,synced_at)
                         values('S1','合成厂商','','test',?)""", (stamp(self.now),))

    def task(self, part="P1"):
        with self.db:
            key = task_new(self.db, part, "S1", "首次认证", "", {})
            self.db.execute("update task set due='2027-02-01' where id=?", (key,))
        return key

    def test_digest_snapshot_matches_relay_and_survives_source_changes(self):
        with self.db:
            self.db.execute("insert into item values('P2','合成料号二')")
        ids = [self.task(), self.task("P2")]
        captured = []
        for _ in range(2):
            run_once(self.db, captured.append, lambda: self.now)
        self.assertEqual(len(captured), 1)
        with self.db:
            self.db.execute("update supplier_master set name='更名后' where code='S1'")
            self.db.execute("update notice set recipient='new@example.invalid'")
        listing = self.get(URL, {"q":"合成厂商", "kind":"任务下发", "start":"2026-12-30",
                                 "end":"2026-12-30", "status":"已投递"}).json
        self.assertEqual(listing["total"], 1)
        summary = listing["rows"][0]
        self.assertNotIn("body", summary)
        self.assertTrue(summary["has_body"])
        self.assertEqual(summary["notice_count"], 2)
        self.assertEqual(summary["recipient"], EMAIL)
        self.assertEqual(summary["sent_at"], stamp(self.now))
        detail = self.get(URL+"/"+summary["id"]).json
        self.assertEqual(detail["subject"], captured[0]["subject"])
        self.assertEqual(detail["body"], captured[0]["body"])
        self.assertEqual([n["ref"] for n in detail["notices"]], list(map(str, ids)))
        self.assertTrue(all(n["body"] for n in detail["notices"]))
        self.assertNotIn("html", detail)
        self.assertEqual(self.get(URL, {"end":"2026-12-29"}).json["total"], 0)
        self.assertEqual(self.get(URL, {"q":"%"}).json["total"], 0)
        self.assertEqual(self.get(URL, {"q":"SUPPLIER@EXAMPLE"}).json["total"], 1)

    def test_retries_have_distinct_records_and_uncertain_mail_is_not_replayed(self):
        self.task()
        captured = []
        def simulated_relay(message):
            captured.append(message)
            raise SendFailure("relay-test-internal", uncertain=len(captured)>1)
        for _ in range(3):
            run_once(self.db, simulated_relay, lambda: self.now)
            self.now += timedelta(minutes=31)
        self.assertEqual(len(captured), 2)
        for page, status in enumerate(("待核实","待重试"), 1):
            result = self.get(URL, {"page":page, "limit":1}).json
            self.assertEqual(result["total"], 2)
            row, = result["rows"]
            self.assertEqual(row["status"], status)
            self.assertIsNone(row["sent_at"])
            self.assertNotIn("relay-test-internal", self.get(URL+"/"+row["id"]).get_data(as_text=True))

    def test_long_digest_searches_omitted_flow_and_part_numbers(self):
        parts = [f"R2801306{i}" for i in range(6)]
        with self.db:
            self.db.executemany("insert into item values(?,'合成料号')", [(part,) for part in parts])
        task = [self.task(part) for part in parts][-1]
        with self.db:
            flow = one(self.db,"select flow_no from task_flow_number where task_id=?",task)["flow_no"]
        captured = []
        run_once(self.db,captured.append,lambda: self.now)
        message, = captured
        entry, = self.get(URL).json["rows"]
        for term in (parts[-1],flow):
            self.assertNotIn(term,message["body"])
            result = self.get(URL, {"q":term.lower()}).json
            self.assertEqual(result["rows"], [entry])
            self.assertEqual(result["total"], 1)
        self.assertEqual(self.get(URL, {"q":"PN-UNKNOWN"}).json["total"],0)

    def test_old_notice_has_no_reconstructed_text_and_no_account_mail_is_accessible(self):
        self.task()
        with self.db:
            self.db.execute("update notice set status='已投递'")
            nid = one(self.db, "select id from notice where kind='任务下发'")["id"]
            self.db.execute("""insert into notice_delivery(notice_id,attempts,sent_at,last_error)
                            values(?,1,?,'internal')""", (nid, stamp(self.now)))
            private_id = one(self.db, """insert into notice(kind,ref,recipient,status)
                           values('账号激活','private',?,'已投递') returning id""", EMAIL)["id"]
            self.assertIsNone(begin_delivery(self.db,"S1",[{"kind":"账号激活"}],{},stamp(self.now)))
        row, = self.get(URL).json["rows"]
        self.assertEqual(row["id"], f"n{nid}")
        self.assertEqual(row["supplier"], "S1")
        self.assertFalse(row["has_body"])
        detail = self.get(URL+"/"+row["id"]).json
        self.assertIsNone(detail["body"])
        self.assertIsNone(detail["notices"][0]["body"])
        self.assertNotIn("last_error", detail)
        self.get(URL+f"/n{private_id}", status=404)

    def test_attempt_guard_stale_handling_and_attachment_names_only(self):
        notes = [dict(id=30,kind="新公告",supplier="S1",recipient=EMAIL,ref="42@S1",body="公告"),
                 dict(id=31,kind="任务下发",supplier="S1",recipient=EMAIL,ref="57",body="下发")]
        message = dict(recipient=EMAIL,subject="通知",body="原文",html="不归档",
                       attachments=[{"filename":"明细.xlsx","data":b"private"}])
        def save():
            return begin_delivery(self.db,"S1",notes,message,stamp(self.now))
        with self.db:
            self.assertRaises(Problem, begin_delivery, self.db, "S2", notes, message, stamp(self.now))
            first = save()
            finish_delivery(self.db,first,stamp(self.now),"未投递")
            second = save()
            notes.reverse()
            self.assertRaises(Problem,save)
            reconcile_deliveries(self.db,stamp(self.now+timedelta(minutes=1)))
            finish_delivery(self.db,second,stamp(self.now),"已投递")
        detail = self.get(URL+f"/m{second}").json
        self.assertEqual(detail["attachments"], ["明细.xlsx"])
        self.assertEqual(detail["status"], "待核实")
        self.assertIsNone(detail["sent_at"])
        self.assertEqual(self.get(URL, {"kind":"新公告","q":"57"}).json["total"],2)

    def test_access_and_parameters(self):
        with self.db:
            account(self.db,"reader",secrets.token_urlsafe(18),"reader")
        self.clients["reader"] = self.app.test_client()
        sign_in_fixture(self.clients["reader"],self.database,"reader")
        for user in ("vendor","other","erp","reader"):
            self.get(URL, user=user, status=403)
            self.get(URL+"/m1", user=user, status=403)
        for query in ({"page":"0"},{"limit":"101"},{"kind":"口令找回"},{"status":"未知"},
                      {"start":"2026-02-30"},{"start":"2026-01-02","end":"2026-01-01"}):
            self.get(URL,query,status=400)
        self.get(URL+"/m0",status=400)


if __name__ == "__main__":
    unittest.main()
