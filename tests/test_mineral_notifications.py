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
import mineral_followup
from notification_worker import claim_notices, configured_sender, run_once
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

    def test_mineral_letter_is_not_folded_into_ordinary_task_digest(self):
        from core import task_new
        self.contact()
        self.task(title="原厂年度调查")
        with self.db:
            self.db.execute("insert into item values('P1','合成料号')")
            ident=task_new(self.db,"P1",self.code,"首次认证","",{})
            self.db.execute("update task set due='2027-01-01' where id=?",(ident,))
        self.work()
        self.assertEqual(len(self.sent),2)
        letter,ordinary=sorted(self.sent,key=lambda m:m["kind"]!=mineral_mail.ISSUED)
        self.assertIn("原厂年度调查",letter["body"])
        self.assertNotIn("P1",letter["body"])
        self.assertIn("P1",ordinary["body"])
        self.assertNotIn("原厂年度调查",ordinary["body"])

    def test_survey_specific_recipient_rechecked_before_digest(self):
        self.contact()
        key=self.task(due="2027-01-31")
        with self.db:
            self.db.execute("""insert into account(name,role,supplier,salt,digest)
                values(?,'supplier',?,?,?)""",(self.code,self.code,b'fixture',b'fixture'))
            self.db.execute("""insert into mineral_notice_target(task,supplier,supplier_name,email)
                values(?,?,'合成调查厂商','synthetic@example.invalid')""",(key,self.code))
        def change(*args, **kwargs):
            group=claim_notices(*args, **kwargs)
            with self.db:
                self.db.execute("update mineral_notice_target set email='mineral-only@example.invalid' where task=?",(key,))
            return group
        with patch("notification_worker.claim_notices",side_effect=change):
            self.work()
        self.assertFalse(self.sent)
        self.work()
        self.work()
        self.assertEqual([m["recipient"] for m in self.sent],["mineral-only@example.invalid"])

    def same_day_plans(self):
        self.contact()
        key=self.task(due="2027-01-31")
        with self.db:
            self.db.execute("update mineral_task set state='COMPLETE' where id=?",(key,))
            for fid in ("a","b"):
                self.db.execute("insert into mineral_blob(sha,data) values(?,?)",(fid,fid.encode()))
                self.db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,
                    active,submitted,submitted_plan,submitted_due,plan_scope,evaluated)
                    values(?,?,?,'CMRT','1',?,?,?,1,1,'plan','2026-12-08','unlisted',?)""",
                    (fid,key,"Fab-"+fid,fid+".xlsx",fid,self.now.isoformat(),json.dumps([{"verdict":"unlisted"}])))
            mineral_mail.generate_plans(self.db,self.now.date())
        return key

    def test_same_day_clearance_does_not_repeat_or_cancel_the_other_plan(self):
        key=self.same_day_plans()
        self.work()
        self.assertEqual(len(self.sent),1)
        self.assertIn("Fab-a",self.sent[0]["body"])
        self.assertIn("Fab-b",self.sent[0]["body"])
        with self.db:
            self.db.execute("update mineral_file set submitted=0,active=0 where id='a'")
            mineral_followup.approve(self.db,key,[{"reports":[
                {"id":"b","kind":"CMRT","plan_due":"2026-12-08","rows":[{"verdict":"unlisted"}]}
            ]}],self.now.date())
        self.work()
        self.assertEqual(len(self.sent),1)
        self.assertEqual(one(self.db,"select count(*) n from mineral_event where action='移除计划待办提醒'")["n"],1)
        self.now+=timedelta(days=7)
        self.work()
        self.assertEqual(len(self.sent),2)
        self.assertNotIn("Fab-a",self.sent[-1]["body"])
        self.assertIn("Fab-b",self.sent[-1]["body"])

    def test_queued_legacy_plan_reminder_follows_remaining_factories_only(self):
        key=self.same_day_plans()
        with self.db:
            self.db.execute("update notice set ref=ref||'@a' where kind=?",(mineral_mail.PLAN_DUE,))
            self.db.execute("update mineral_plan_followup set phase='CONFIRMED',reminder='' where file_id='a'")
            mineral_followup._reschedule(self.db)
        self.work()
        self.assertEqual(len(self.sent),1)
        self.assertNotIn("Fab-a",self.sent[0]["body"])
        self.assertIn("Fab-b",self.sent[0]["body"])
        self.assertEqual(one(self.db,"select count(*) n from notice where kind=?",mineral_mail.PLAN_DUE)["n"],1)
        self.assertEqual(one(self.db,"select count(*) n from mineral_event where action='移除计划待办提醒'")["n"],1)
        notice=one(self.db,"select * from notice where kind=?",mineral_mail.PLAN_DUE)
        with self.db:
            self.db.execute("update mineral_plan_followup set due='2026-12-15' where file_id='b'")
            self.db.execute("update mineral_file set submitted_due='2026-12-15' where id='b'")
        self.assertIsNone(mineral_mail.source(self.db,notice,self.now.date()))

    def test_notice_and_displayed_due_refer_to_the_same_active_plan(self):
        key=self.same_day_plans()
        task={"id":key,"state":"REMEDIATION"}
        with self.db:
            self.db.execute("update mineral_plan_followup set due='2026-12-01',reminder='' where file_id='a'")
            self.db.execute("update mineral_file set submitted_due='2026-12-01' where id='a'")
            mineral_followup._reschedule(self.db)
            mineral_mail.generate_plans(self.db,self.now.date())
            mineral_followup.annotate(self.db,[task])
            self.assertEqual(task["plan_due"],"2026-12-01")
            self.assertIn("今日到期",task["plan_reminder"])
            self.assertEqual(one(self.db,"select count(*) n from notice where kind=?",mineral_mail.PLAN_DUE)["n"],2)
            self.db.execute("update mineral_plan_followup set phase='CONFIRMED',reminder='' where file_id='a'")
            mineral_followup.annotate(self.db,[task])
            self.assertEqual(task["plan_due"],"2026-12-08")
            self.assertIn("7 天后",task["plan_reminder"])

    def test_issue_copy_tracks_current_templates_and_is_sent_only_once(self):
        resources=[dict(kind="CMRT",version="obsolete",active=0),dict(kind="CMRT",version="7.2",active=1),
                   dict(kind="CMRT",version="CMRT-6.6",active=1),dict(kind="EMRT",version="3.9",active=1)]
        template=mineral_mail.issue_defaults(resources,2027,"2027-02-05")
        self.assertIn("2027 年",template["title"])
        text=template["requirements"]
        for token in ("CMRT 7.2","EMRT 3.9","2027-02-05","2027 年",mineral_mail.PORTAL):
            self.assertIn(token,text)
        self.assertNotIn("obsolete",text)
        self.assertIn("CMRT 7.2 或 CMRT-6.6",text)
        self.assertNotIn("CMRT CMRT",text)
        task=self.task(due="2027-02-05",title=template["title"])
        with self.db:
            self.db.execute("update mineral_task set requirements=?,year=2027 where id=?",(text,task))
        notice=one(self.db,"select ref,kind from notice where kind=?",mineral_mail.ISSUED)
        _,body=mineral_mail.source(self.db,notice,self.now.date())
        self.assertEqual(body.count("一、提交要求"),1)
        self.assertIn(text,body)

    def test_plan_schedule_at_nine_and_stop_on_compliance(self):
        self.contact()
        from mineral_survey import _plan_scope
        key=self.task(due="2027-01-31")
        with self.db:
            self.db.execute("update mineral_task set state='COMPLETE' where id=?",(key,))
            self.db.execute("insert into mineral_blob(sha,data) values('plan',?)",(b'plan',))
            self.db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,submitted,
              submitted_plan,submitted_due,plan_scope,evaluated) values('file',?,'Fab','CMRT','1','plan.xlsx','plan',?,1,1,
              'plan','2026-12-08',?,?)""",(key,self.now.isoformat(),_plan_scope([{'verdict':'unlisted'}]),json.dumps([{"verdict":"unlisted"}])))
        self.now=self.now.replace(hour=0,minute=59)
        self.work()
        self.assertEqual(self.sent,[])
        self.now+=timedelta(minutes=1)
        self.work()
        self.work()
        self.assertEqual(len(self.sent),1)
        self.assertIn("2026-12-08",self.sent[0]["body"])
        self.assertIn("7 天后",self.sent[0]["body"])
        self.assertEqual(one(self.db,"select state from mineral_task where id=?",key)["state"],"REMEDIATION")
        for day,expected in ((1,1),(4,1),(7,2),(8,2),(14,2),(21,2),(22,3),(23,3),(36,3),(37,4)):
            self.now=datetime(2026,12,1,1,tzinfo=timezone.utc)+timedelta(days=day)
            self.work()
            self.work()
            self.assertEqual(len(self.sent),expected,day)
        self.assertIn("今日到期",self.sent[1]["body"])
        self.assertIn("已逾期",self.sent[-1]["body"])
        self.assertEqual(one(self.db,"select count(*) n from mineral_event where action='移除计划待办提醒'")["n"],4)
        with self.db:
            self.db.execute("update mineral_file set evaluated=? where id='file'",(json.dumps([{"verdict":"compliant"}]),))
            self.db.execute("update mineral_task set state='SUBMITTED' where id=?",(key,))
        self.now+=timedelta(days=15)
        self.work()
        self.assertEqual(len(self.sent),4)

    def test_scheduled_digest_only_for_actionable_tasks(self):
        self.contact()
        first=self.task(title="调查甲")
        second=self.task(title="调查乙")
        self.work()
        self.assertEqual(len(self.sent),1)
        for value in ("2 项通知","调查甲","调查乙","逐个原厂完成","一、提交要求","7442/","resources.zip"):
            self.assertIn(value,self.sent[0]["body"])
        self.assertEqual(self.sent[0]["body"].count("一、提交要求"),1)
        self.assertNotIn("催办",self.sent[0]["subject"])
        self.assertNotIn("7443/",self.sent[0]["body"])
        self.work()
        self.assertEqual(len(self.sent),1)
        with self.db:
            self.db.execute("update mineral_task set state='SUBMITTED' where id=?",(first,))
        self.now+=timedelta(days=2)
        self.work()
        self.assertEqual(len(self.sent),1)
        self.now+=timedelta(days=1)
        self.work()
        self.work()
        self.assertEqual(len(self.sent),2)
        self.assertIn("调查乙",self.sent[-1]["body"])
        self.assertNotIn("调查甲",self.sent[-1]["body"])
        self.assertEqual(self.sent[-1]["subject"],"催办（第1次）｜2026 年度冲突矿产（CMRT / EMRT）调查填报（合成调查厂商）")
        for text in ("2026-12-01","2026-12-11","DECLARATION","待办任务","绩效评价"):
            self.assertIn(text,self.sent[-1]["body"])
        self.now+=timedelta(days=14)
        self.work()
        self.assertEqual(len(self.sent),2)
        self.now+=timedelta(days=1)
        self.work()
        self.assertEqual(len(self.sent),3)
        self.assertIn("第2次",self.sent[-1]["subject"])
        with self.db:
            self.db.execute("update mineral_task set state='COMPLETE' where id=?",(second,))
        self.now+=timedelta(days=15)
        self.work()
        self.assertEqual(len(self.sent),3)

    def test_three_delivered_rounds_not_three_mailboxes_and_no_fourth(self):
        self.contact()
        key=self.task()
        with self.db:
            self.db.execute("insert into mineral_factory(task,name) values(?,'Factory <A>')",(key,))
            self.db.executemany("insert into contact(supplier,email) values(?,?)",
                                [(self.code,x+"@example.invalid") for x in ("qa2","qa3")])
        self.work()
        self.assertIn("Factory &lt;A&gt;",self.sent[0]["html"])
        self.assertNotIn("Factory <A>",self.sent[0]["html"])
        for n,day in enumerate((3,18,33,48),1):
            self.now=datetime(2026,12,1,5,tzinfo=timezone.utc)+timedelta(days=day)
            self.work()
            self.work()
            self.assertEqual(len(self.sent),3+3*min(n,3))
            self.assertIn(f"第{min(n,3)}次",self.sent[-1]["subject"])
            pending=mineral_mail.third_reminder_pending(self.db,self.now.date(),2026)
            self.assertEqual(len(pending),int(n>=3))
            if pending:
                self.assertEqual(pending[0]["id"],key)
                self.assertEqual(pending[0]["factory"],"Factory <A>")
                self.assertEqual(pending[0]["reply_by"],"2027-01-10")
                self.assertEqual(pending[0]["stage"],"首次填报")
                self.assertEqual(mineral_mail.third_reminder_pending(self.db,self.now.date(),2027),[])
        with self.db:
            self.db.execute("update mineral_task set state='SUBMITTED' where id=?",(key,))
        self.assertFalse(mineral_mail.third_reminder_pending(self.db,self.now.date()))

    def test_plan_three_chasers_exclude_headsup_and_stop_after_deadline_changes(self):
        key=self.same_day_plans()
        for day in (0,7,22,37,52):
            self.now=datetime(2026,12,1,5,tzinfo=timezone.utc)+timedelta(days=day)
            self.work()
        self.assertEqual(len(self.sent),4)
        self.assertEqual(sum(r["reminder"] for r in mineral_mail.notification_history(self.db,key)),3)
        pending=mineral_mail.third_reminder_pending(self.db,self.now.date())
        self.assertEqual([(r["stage"],r["factory"]) for r in pending],[("移除计划","Fab-a、Fab-b")])
        with self.db:
            self.db.execute("update notice set ref=ref||'@file-a' where kind=?",(mineral_mail.PLAN_DUE,))
        self.assertEqual(mineral_mail.third_reminder_pending(self.db,self.now.date()),pending)
        self.assertIn("提交冶炼厂移除计划",self.sent[0]["body"])
        self.assertNotIn("申请异议复核",self.sent[0]["body"])
        with self.db:
            self.db.execute("update mineral_plan_followup set due='2027-01-23'")
            self.db.execute("update mineral_file set submitted_due='2027-01-23'")
            self.db.execute("update mineral_task set correction_due='2027-01-23'")
        self.assertFalse(mineral_mail.third_reminder_pending(self.db,self.now.date()))
        self.now+=timedelta(days=1)
        self.work()
        self.assertEqual(len(self.sent),5)
        self.assertIn("第 1 次催办",self.sent[-1]["body"])

    def test_each_plan_deadline_independent_of_later_survey_deadline(self):
        key=self.same_day_plans()
        with self.db:
            self.db.execute("update mineral_plan_followup set due='2026-12-09' where file_id='b'")
            self.db.execute("update mineral_file set submitted_due='2026-12-09' where id='b'")
            self.db.execute("update mineral_task set correction_due='2027-01-31' where id=?",(key,))
        for day in (7,8,22,23,37,38):
            self.now=datetime(2026,12,1,5,tzinfo=timezone.utc)+timedelta(days=day)
            self.work()
            pending=mineral_mail.third_reminder_pending(self.db,self.now.date(),2026)
            expected=[("Fab-a","2026-12-08"),("Fab-b","2026-12-09")]
            self.assertEqual([(r["factory"],r["deadline"]) for r in pending],expected[:max(0,day-36)])

    def test_repeated_return_same_deadline_invalidates_previous_round_and_disputes_pause(self):
        self.contact()
        key=self.task()
        self.work()
        self.now+=timedelta(days=3)
        with self.db:
            mineral_mail.generate(self.db,self.now.date())
            previous=one(self.db,"select * from notice where kind=?",mineral_mail.DUE)
            self.db.execute("update mineral_task set state='REMEDIATION',correction_due='2026-12-04'")
        self.event(key,correction=True)
        self.assertIsNone(mineral_mail.source(self.db,previous,self.now.date()))
        self.work()
        self.assertEqual(one(self.db,"select count(*) n from notice where kind=? and status='已投递'",mineral_mail.DUE)["n"],1)
        with self.db:
            self.db.execute("update mineral_task set dispute_state='PENDING'")
        self.now+=timedelta(days=15)
        self.work()
        self.assertIsNone(one(self.db,"select * from notice where kind=?",mineral_mail.OVERDUE))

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
            for kind,submitted in (("CMRT",1),("EMRT",1),("CMRT",0)):
                filename=kind+".xlsx" if submitted else "private-draft.xlsx"
                self.db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,submitted,evaluated)
                                  values(?,?,'测试原厂',?,'1',?,'sample',?,?,?,?)""",
                                (uuid4().hex,task,kind,filename,self.now.isoformat(),
                                 0 if submitted and kind=="CMRT" else 1,submitted,json.dumps(data)))
        self.event(task,correction=True)
        self.work()
        message=self.sent[-1]
        self.assertIn("关于冲突矿产调查不合规冶炼厂移除的通知",message["subject"])
        self.assertIn("申请异议复核",message["body"])
        self.assertNotIn("任一方式",message["body"])
        self.assertIn("2026-12-08",message["body"])
        for text in ("<table","CID111111","测试冶炼厂","测试原厂","移除计划"):
            self.assertIn(text,message["html"])
        for text in ("CID222222","private-draft.xlsx","EMRT.xlsx"):
            self.assertNotIn(text,message["html"])
        self.assertEqual(len(message["attachments"]),1)
        book=load_workbook(io.BytesIO(message["attachments"][0]["data"]),read_only=True)
        with closing(book):
            cells=list(book.active.values)
        self.assertEqual(len(cells),2)
        self.assertIn("报告类型",cells[0])
        self.assertEqual({r[cells[0].index("报告类型")] for r in cells[1:]},{"CMRT"})
        for row in cells[1:]:
            self.assertEqual(row[:2],(self.code,"合成调查厂商"))
            self.assertIn("CID111111",row)
            self.assertNotIn("CID222222",row)
            self.assertNotIn("private-draft.xlsx",row)
        sender=configured_sender({"ENV_SMTP_HOST":"example.invalid","ENV_SMTP_FROM":"test@example.invalid"})
        with patch("notification_worker.smtplib.SMTP") as smtp:
            sender(message)
        wire=smtp.return_value.send_message.call_args.args[0]
        self.assertEqual(len(list(wire.iter_attachments())),1)
        self.assertTrue(next(wire.iter_attachments()).get_filename().endswith(".xlsx"))
