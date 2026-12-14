"""Synthetic mineral notification acceptance. No connection to an external relay."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import io
import json
from uuid import uuid4
from unittest.mock import patch

from openpyxl import load_workbook
from core import connect, initialize, notify, one, rows
import mineral_mail
from notification_worker import configured_sender, run_once
from test_workflows import DatabaseCase


class MineralNotificationTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=connect(self.database)
        self.addCleanup(self.db.close)
        self.now=datetime(2026,12,1,5,tzinfo=timezone.utc)
        self.sent=[]
        self.code="MINERAL-QA"
        with self.db:
            self.db.execute("insert into supplier_master(code,name,source,address,synced_at) values(?,?,'ERP','','')",
                            (self.code,"合成调查厂商"))

    def task(self, *, due="2026-12-04", title="合成调查"):
        task=uuid4().hex
        with self.db:
            self.db.execute("""insert into mineral_task(id,supplier,title,year,requirements,due,created,creator,updated)
                  values(?,?,?,2026,'逐个原厂完成',?,?,'tester',?)""",(task,self.code,title,due,self.now.isoformat(),self.now.isoformat()))
        self.event(task)
        return task

    def event(self, task, *, correction=False):
        event=uuid4().hex
        with self.db:
            action,kind=("生成整改要求",mineral_mail.CORRECTION) if correction else ("下发调查",mineral_mail.ISSUED)
            self.db.execute("insert into mineral_event(id,task,at,actor,action,note) values(?,?,?,'tester',?,'核实清单')",
                            (event,task,self.now.isoformat(),action))
            notify(self.db,kind,task+"@"+event,self.code)

    def contact(self):
        with self.db:
            self.db.execute("insert into contact(supplier,email) values(?,?)",(self.code,"synthetic@example.invalid"))

    def work(self):
        return run_once(self.db,self.sent.append,clock=lambda:self.now)

    def test_scheduled_digest_only_for_actionable_tasks(self):
        self.contact()
        first=self.task(title="调查甲")
        second=self.task(title="调查乙")
        self.work()
        self.assertEqual(len(self.sent),1)
        for value in ("2 项通知","调查甲","调查乙","逐个原厂完成","矿产调查到期提醒","7443/","resources.zip"):
            self.assertIn(value,self.sent[0]["body"])
        self.work()
        self.assertEqual(len(self.sent),1)
        with self.db:
            self.db.execute("update mineral_task set state='SUBMITTED' where id=?",(first,))
        self.now+=timedelta(days=8)   # five days overdue
        self.work()
        self.assertEqual(len(self.sent),1)
        self.now+=timedelta(days=2)   # first full seven days
        self.work()
        self.work()
        self.assertEqual(len(self.sent),2)
        self.assertIn("调查乙",self.sent[-1]["body"])
        self.assertNotIn("调查甲",self.sent[-1]["body"])
        self.assertIn(mineral_mail.OVERDUE,self.sent[-1]["body"])
        self.now+=timedelta(days=7)
        self.work()
        self.assertEqual(len(self.sent),3)
        with self.db:
            self.db.execute("update mineral_task set state='COMPLETE' where id=?",(second,))
        self.now+=timedelta(days=7)
        self.work()
        self.assertEqual(len(self.sent),3)

    def test_missing_recipient_reconciled_and_correction_file_attached(self):
        task=self.task(due="2027-01-01")
        self.work()
        self.assertFalse(self.sent)
        self.contact()
        self.work()
        self.assertEqual(len(self.sent),1)
        self.now+=timedelta(hours=1)
        with self.db:
            self.db.execute("update mineral_task set state='REMEDIATION',correction_due='2026-12-04' where id=?",(task,))
            self.db.execute("insert into mineral_blob(sha,data) values('sample',?)",(b"synthetic",))
            data=[{"cid":"CID111111","name":"测试冶炼厂","status":"Non-Conformant","verdict":"noncompliant","list_version":"2026.12"},
                  {"cid":"CID222222","name":"其他记录","verdict":"compliant"}]
            self.db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,evaluated)
                              values(?,?,'测试原厂','CMRT','1','test.xlsx','sample',?,1,?)""",
                            (uuid4().hex,task,self.now.isoformat(),json.dumps(data)))
        self.event(task,correction=True)
        self.work()
        message=self.sent[-1]
        self.assertEqual(len(message["attachments"]),1)
        book=load_workbook(io.BytesIO(message["attachments"][0]["data"]),read_only=True)
        with closing(book):
            cells=list(book.active.values)
        self.assertEqual(len(cells),2)
        self.assertIn("CID111111",cells[1])
        self.assertNotIn("CID222222",cells[1])
        sender=configured_sender({"ENV_SMTP_HOST":"example.invalid","ENV_SMTP_FROM":"test@example.invalid"})
        with patch("notification_worker.smtplib.SMTP") as smtp:
            sender(message)
        wire=smtp.return_value.send_message.call_args.args[0]
        self.assertEqual(len(list(wire.iter_attachments())),1)
        self.assertTrue(next(wire.iter_attachments()).get_filename().endswith(".xlsx"))
