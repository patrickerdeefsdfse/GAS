"""Local supplier digest tests. All outbound messages are captured in memory."""
from datetime import date, datetime, timezone
from unittest.mock import patch

from core import connect, initialize, one
from notification_worker import claim_notices, digest_message, run_once
from test_workflows import DatabaseCase


class SupplierDigestTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        self.now = datetime(2026, 11, 15, 17, tzinfo=timezone.utc)  # Nov 16 in Shanghai
        self.email = "env@example.invalid"
        with self.db:
            self.db.execute("""insert into supplier_master(code,name,source,address,synced_at)
                            values('S1','环保 <测试> & 公司','ERP','','')""")
            self.db.execute("insert into contact(supplier,email) values('S1',?)", (self.email,))
            self.db.execute("insert into item values('P1','物料甲')")

    def notice(self, n, kind="任务下发", body="请签收"):
        return dict(id=n, supplier="S1", recipient=self.email, kind=kind, ref=str(n), body=body)

    def work(self, sender):
        return run_once(self.db, sender, lambda: self.now, batch=1)

    def test_midnight_shanghai_reminder_snapshot_and_current_task_guidance(self):
        self.now=datetime(2026,12,28,16,0,4,tzinfo=timezone.utc)
        with self.db:
            self.db.executemany("""insert into task(id,item,supplier,kind,due,issued)
                values(?,'P1','S1','首次认证','2026-12-28','2026-12-10')""",[(1,),(2,),(3,)])
        sent=[]
        self.assertEqual(self.work(sent.append),{"sent":1,"failed":0})
        message,=sent
        for part in (message["body"],message["html"]):
            for text in ("统计时间（北京时间）2026-12-29 00:00:04","当前未处理 3 项，其中逾期 3 项",
                         "当前待办为准","已提交、已撤销或已关闭","认证流程 → 流程查询","已撤销并移除的任务无需办理",
                         "认证流程 → 待办任务","https://gpm.megmeet.com:7442/"):
                self.assertIn(text,part)
        with self.db:
            self.db.execute("update task set state='CLOSED'")
            self.assertEqual(one(self.db,"select body from mail_ledger")["body"],message["body"])
        self.assertEqual(self.work(sent.append),{"sent":0,"failed":0})

    def test_digest_rechecks_tasks_changed_after_claim_before_mail_ledger(self):
        with self.db:
            self.db.executemany("""insert into task(id,item,supplier,kind,due,issued)
                values(?,'P1','S1','首次认证','2026-11-15','2026-11-10')""",[(1,),(2,),(3,),(4,),(5,)])
        def change_after_claim(*args,**kwargs):
            group=claim_notices(*args,**kwargs)
            with self.db:
                self.db.execute("update task set state='CLOSED' where id=1")
                self.db.execute("update task set state='REVIEW' where id=2")
                self.db.execute("update task set account_hold=1 where id=3")
                self.db.execute("delete from task where id=4")
            return group
        sent=[]
        with patch("notification_worker.claim_notices",side_effect=change_after_claim):
            self.assertEqual(self.work(sent.append),{"sent":1,"failed":0})
        message,=sent
        self.assertIn("物料环保认证 | 1 | 1 | 1",message["body"])
        self.assertIn("任务 #5。",message["body"])
        for i in range(1,5):
            self.assertNotIn(f"任务 #{i}。",message["body"])
        with self.db:
            self.assertEqual(one(self.db,"select count(*) n from notice where status='已失效'")["n"],4)
            self.assertEqual(one(self.db,"select notice_count from mail_ledger")["notice_count"],1)
            self.assertEqual(one(self.db,"select ref from mail_ledger_notice")["ref"],"5@2026-11-16")

    def test_no_email_if_all_tasks_signed_or_notices_withdrawn_after_claim(self):
        with self.db:
            self.db.executemany("""insert into task(id,item,supplier,kind,due)
                        values(?,'P1','S1','首次认证','2027-02-01')""",[(1,),(2,)])
            self.db.executemany("""insert into notice(kind,ref,recipient,status)
                        values('任务下发',?,?,'待投递')""",[("1",self.email),("2",self.email)])
        def change_after_claim(*args,**kwargs):
            group=claim_notices(*args,**kwargs)
            with self.db:
                self.db.execute("update task set received='2026-11-16' where id=1")
                self.db.execute("update notice set status='已失效' where ref='2'")
            return group
        sent=[]
        with patch("notification_worker.claim_notices",side_effect=change_after_claim):
            self.assertEqual(self.work(sent.append),{"sent":0,"failed":0})
        self.assertFalse(sent)
        with self.db:
            self.assertEqual(one(self.db,"select count(*) n from notice where status='已失效'")["n"],2)
            self.assertEqual(one(self.db,"select count(*) n from mail_ledger")["n"],0)

    def test_thousand_tasks_one_bounded_delivery_with_complete_index(self):
        with self.db:
            self.db.executemany("""insert into task(id,item,supplier,kind,due)
                        values(?,'P1','S1','首次认证','2027-02-01')""", [(i,) for i in range(1,1001)])
            self.db.executemany("""insert into notice(kind,ref,recipient,status)
                        values('任务下发',?,?,'待投递')""",
                        [(str(i), self.email if i%2 else self.email.upper()) for i in range(1,1001)])
        sent = []
        self.assertEqual(self.work(sent.append), {"sent":1,"failed":0})
        self.assertEqual(self.work(sent.append), {"sent":0,"failed":0})
        message, = sent
        self.assertIn("物料环保认证 | 1000 | 0 | 1000 | 待办任务", message["body"])
        self.assertEqual(message["body"].count("认证流程 → 待办任务"), 1)
        self.assertLess(len(message["body"].splitlines()), 25)
        self.assertEqual(message["html"].count("<tr "), 3)
        self.assertNotIn("任务 #", message["html"])
        self.assertNotIn("7443/", message["body"])
        self.assertIn("尊敬的环保 &lt;测试&gt; &amp; 公司", message["html"])
        with self.db:
            self.assertEqual(one(self.db, "select count(*) n from notice where status='已投递'")["n"], 1000)
            self.assertEqual(one(self.db, "select count(*) n from mail_ledger_notice")["n"], 1000)
            record = one(self.db, "select * from mail_ledger")
            self.assertEqual((record["status"], record["body"], record["subject"]),
                             ("已投递",message["body"],message["subject"]))

    def test_pending_overdue_and_batch_have_distinct_meanings(self):
        with self.db:
            self.db.executemany("""insert into task(item,supplier,kind,due,state,account_hold)
                values('P1',?,?,?,?,?)""", [
                    ("S1","首次认证","2026-11-15","OPEN",0),
                    ("S1","变更重认证","2026-11-16","OPEN",0),
                    ("S1","环保调查","","OPEN",0),
                    ("S1","首次认证","2026-11-15","OPEN",1),
                    ("S1","首次认证","2026-11-15","REVIEW",0),
                    ("S2","首次认证","2026-11-15","OPEN",0)])
            self.db.execute("insert into material(id,supplier,state) values('D','S1','DRAFT')")
            self.db.execute("insert into material(id,supplier,state) values('R','S1','REVIEW')")
            message = digest_message("S1", [self.notice(1), self.notice(1,"认证催办"),
                self.notice(3, "新公告", "新公告《<通知>》已发布")], db=self.db, today=date(2026,11,16))
        self.assertIn("当前未处理 4 项，其中逾期 1 项", message["body"])
        self.assertIn("物料环保认证 | 2 | 1 | 1", message["body"])
        self.assertIn("均质材料认证 | 1 | 0 | 0", message["body"])
        self.assertIn("环保调查 | 1 | 0 | 0", message["body"])
        self.assertIn("新公告 | — | — | 1", message["body"])
        self.assertIn("合计 | 4 | 1 | 2", message["body"])
        self.assertIn("新公告《&lt;通知&gt;》",message["html"])

    def test_temporary_mineral_mailbox_and_owner_isolation(self):
        with self.db:
            self.db.execute("insert into task(item,supplier,kind) values('P1','S1','首次认证')")
            self.db.executemany("""insert into mineral_task(id,supplier,title,year,requirements,due,created,creator,updated)
              values(?,'S1','调查',2026,'','2026-11-14','','tester','')""", [("1",),("2",)])
            target = dict(self.notice(1,"矿产调查下发"), recipient="single@example.invalid")
            message = digest_message("S1", [target], db=self.db, today=self.now.date())
        self.assertIn("本次通知范围内当前未处理 1 项",message["body"])
        self.assertIn("冲突矿产调查 | 1 | 1 | 1",message["body"])
        self.assertNotIn("物料环保认证",message["body"])
        for other in [self.notice(2),dict(target,supplier="S2")]:
            with self.assertRaises(ValueError):
                digest_message("S1",[target,other])

    def test_library_counts_materials_once_and_uses_published_expiry(self):
        with self.db:
            self.db.executemany("insert into material(id,supplier,state,revision) values(?,?,?,?)",[
                ("expired","S1","PUBLISHED",1), ("review","S1","REVIEW",2), ("soon","S1","PUBLISHED",1),
                ("draft","S1","DRAFT",1), ("other","S2","PUBLISHED",1), ("deleted","S1","DELETED",1),
                ("missing","S1","PUBLISHED",1), ("valid","S1","PUBLISHED",1)])
            self.db.execute("""insert into material_revision(material,revision,snapshot,action)
                         values('review',1,'{}','审核发布')""")
            self.db.executemany("""insert into evidence(material,revision,kind,number,issued,expires)
                values(?,?,?,?,'2026-09-10',?)""",
                [(mid,revision,kind,mid+"-"+kind,expires)
                 for mid,revision,expires in [("expired",1,"2026-11-15"), ("review",1,"2026-11-15"),
                    ("review",2,"2027-02-01"), ("soon",1,"2026-11-16"), ("draft",1,"2026-11-15"),
                    ("valid",1,"2027-02-01")] for kind in ("TEST","MSDS")])
        sent = []
        self.assertEqual(self.work(sent.append), {"sent":1,"failed":0})
        body = sent[0]["body"]
        self.assertIn("均质库报告待更新 | 4 | 2 | 3 | 均质库", body)
        self.assertIn("材料填报 → 均质库 → 待更新", body)
        self.assertIn("expired-TEST", body)
        self.assertIn("expired-MSDS", body)

    def test_large_batch_keeps_rejection_announcement_and_correction(self):
        notices = [self.notice(i) for i in range(1,1001)]
        notices += [self.notice(1001,"任务退回","审核已退回，需补充材料"),
                    self.notice(1002,"新公告","公告《平台切换》"),
                    self.notice(1003,"矿产调查整改","请核对清单")]
        notices[-1]["attachments"] = [{"filename":"整改清单.xlsx"}]
        message = digest_message("S1",notices)
        self.assertEqual(message["attachments"],notices[-1]["attachments"])
        for text in ("需补充材料","平台切换","请核对清单"):
            self.assertIn(text,message["body"])
            self.assertIn(text,message["html"])

    def test_snapshot_failure_cannot_submit(self):
        with self.db:
            self.db.execute("insert into task(id,item,supplier,kind) values(1,'P1','S1','首次认证')")
            self.db.execute("insert into notice(kind,ref,recipient,status) values('任务下发','1',?,'待投递')",
                            (self.email,))
        sent = []
        with patch("mail_ledger.begin_delivery", side_effect=RuntimeError("snapshot unavailable")):
            self.assertEqual(self.work(sent.append), {"sent":0,"failed":1})
        self.assertFalse(sent)
        with self.db:
            self.assertEqual(one(self.db,"select status from notice")["status"],"待重试")
