"""No production connection, activation or notification. Exercise both workers using isolated fixtures."""
from io import BytesIO
import json
from unittest.mock import patch

from test_workflows import WorkbenchCase, HEADERS, ITEM, SUPPLIER
from test_certification_bulk import workbook, original, OTHER
from core import connect, one, business_mail_contacts
import bulk_worker as worker
import supplier_onboarding as roster

ON = "/api/bulk/onboarding"
CERT = "/api/bulk/certification"


class BulkJobs(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.outbox = []
        for mock in (patch.dict("os.environ", {"ENV_SMTP_HOST":"example.test", "ENV_SMTP_FROM":"gpm@example.test"}),
                     patch("supplier_access.SmtpSender", return_value=self.outbox.append)):
            mock.start()
            self.addCleanup(mock.stop)
        self.db = db = connect(self.database)
        self.addCleanup(db.close)
        ctx = self.app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        records = [dict(code=str(i), name=f"合成{i}", row=i-530000+1, person="", phone="",email=email)
                   for i,email in enumerate(("a@example.test；b@example.test","b@example.test","c@example.test"),530001)]
        db.executemany("""insert into supplier_master(code,name,address,source,synced_at,active)
                          values(?,?,'','ERP','',1)""",[(r["code"],r["name"]) for r in records])
        roster.store_initial(db,roster.prepare(db,records,"a"*64),"review")
        db.execute("insert into item values(?,'测试')",(ITEM,))
        for code, user in ((SUPPLIER,"vendor"),(OTHER,"other")):
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values(?,?,'','ERP','',1)",(code,code))
            db.execute("insert into contact(supplier,name,email) values(?,'甲',?)",(code,user+"@example.test"))
            db.execute("insert into relation values(?,?,'M1','自己的品牌',1,'')",(ITEM,code))
            db.execute("insert into supplier_login_device values(?,?,'','','') on conflict do nothing",(user,user))
        db.commit()

    def ready(self, codes=None):
        if codes is None:
            response = self.clients["review"].post(CERT+"/preview",headers=HEADERS,data=dict(
                reason="任务",file=(BytesIO(workbook(original(),original(OTHER),original(),yellow=(4,))),"批次.xlsx")))
            self.assertEqual(response.status_code,200,response.get_json(silent=True))
            job = response.json["job"]
            self.url = CERT+"/"+job["id"]
        else:
            job = self.post(ON+"/preview",dict(codes=codes)).json["job"]
            self.url = ON+"/"+job["id"]
        self.assertEqual(job["status"],"preparing")
        self.assertTrue(worker.step(self.db))
        data = self.get(self.url).json
        self.assertEqual(data["job"]["status"],"preview", data["job"])
        self.assertFalse(one(self.db,"select * from bulk_input where job=?",job["id"]))
        self.db.rollback()
        return data

    def action(self, action, **extra):
        job = self.get(self.url).json["job"]
        return self.post(self.url+"/"+action,dict(revision=job["revision"],confirm=True,**extra)).json["job"]

    def pending_certifications(self):
        db=self.db
        db.execute("update supplier_onboarding_reference set code=? where code='530001'",(SUPPLIER,))
        db.execute("delete from supplier_login_device where name='vendor'")
        db.commit()
        res=self.clients["review"].post(CERT+"/preview",headers=HEADERS,data=dict(
            reason="仅合成测试",on_activation="1",
            file=(BytesIO(workbook(original(),original(OTHER),original())),"批次.xlsx")))
        self.url=CERT+"/"+res.json["job"]["id"]
        self.assertTrue(worker.step(db))
        job=self.get(self.url).json["job"]
        self.assertEqual(job["summary"]["deferred"],1)
        self.assertEqual(job["counts"]["skipped"],1)
        self.action("confirm")
        self.assertTrue(worker.step(db))
        self.assertTrue(worker.step(db))
        self.assertFalse(worker.step(db))
        self.assertEqual(one(db,"select count(*) n from task")["n"],1)
        self.assertEqual(one(db,"select supplier from task")["supplier"],OTHER)
        self.assertEqual(self.get(self.url,dict(state="queued")).json["items"][0]["result"],"")
        db.execute("insert into supplier_login_device values('vendor','vendor','','','')")
        db.execute("update bulk_job set available=0")
        db.commit()

    def test_wait_while_unactivated_then_issue_exactly_once(self):
        self.pending_certifications()
        self.assertTrue(worker.step(self.db))
        self.assertFalse(worker.step(self.db))
        self.assertEqual(self.get(self.url).json["job"]["counts"]["success"],2)
        self.assertEqual(one(self.db,"select count(*) n from notice where kind='任务下发'")["n"],2)

    def test_waiting_row_rechecks_source_and_honors_cancel(self):
        self.pending_certifications()
        self.db.execute("update relation set active=0 where supplier=?",(SUPPLIER,))
        self.db.commit()
        self.assertTrue(worker.step(self.db))
        self.assertEqual(self.get(self.url).json["job"]["counts"]["skipped"],2)
        self.assertEqual(one(self.db,"select count(*) n from task")["n"],1)

    def test_cancel_waiting_batch(self):
        self.pending_certifications()
        self.action("cancel")
        self.assertFalse(worker.step(self.db))
        self.assertEqual(one(self.db,"select count(*) n from task")["n"],1)

    def test_large_overview_and_staff_routes(self):
        self.db.executemany("insert into task(item,supplier,kind,state,due) values(?,?,?,'REVIEW','2027-01-28')",
                            [(ITEM,SUPPLIER,"首次认证")]*301)
        self.db.commit()
        data=self.get("/api/overview",dict(slim=1)).json
        self.assertEqual(data["task_paging"]["pending"],301)
        self.assertEqual(len(data["tasks"]),3)
        page=self.get("/api/staff/tasks",dict(scope="inbox",offset=300)).json
        self.assertEqual((page["total"],len(page["tasks"])),(301,1))
        self.get("/api/staff/tasks",user="vendor",status=403)
        self.get("/api/staff/tasks",user="erp",status=403)
        self.assertNotIn("task_paging",self.get("/api/overview",dict(slim=1),user="vendor").json)

    def test_confirm_and_recover(self):
        data = self.ready(["530001"])
        self.assertEqual(data["job"]["summary"]["attention"],0)
        self.assertEqual(data["job"]["summary"]["shared"],1)
        self.assertEqual(self.get(self.url,dict(q="需核实",state="ready")).json["total"],0)
        self.assertFalse(worker.step(self.db))
        self.assertEqual(self.outbox,[])
        self.action("confirm")
        with patch.object(worker.onboarding_actions,"deliver",side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                worker.step(self.db)
        worker.recover(self.db)
        job = self.get(self.url).json["job"]
        self.assertEqual((job["status"],job["counts"]["uncertain"]),("done",1))
        self.post(self.url+"/retry",dict(revision=job["revision"],confirm=True,shared=True),status=400)
        self.assertFalse(worker.step(self.db))

    def test_invites_all_addresses_once_per_company_even_if_shared(self):
        data = self.ready(["530001","530002"])
        self.assertEqual(data["job"]["summary"]["addresses"],3)
        self.assertEqual(data["job"]["summary"]["attention"],0)
        self.assertEqual(data["items"][0]["activation_emails"],["a@example.test","b@example.test"])
        self.action("confirm")
        while worker.step(self.db):
            pass
        self.assertEqual(sorted(m["recipient"] for m in self.outbox),
                         ["a@example.test","b@example.test","b@example.test"])
        result=self.get(self.url).json
        self.assertEqual(result["job"]["counts"]["success"],2)
        self.assertIn("b@example.test",result["items"][0]["result"])
        self.assertIn("b@example.test",result["items"][1]["result"])
        self.assertNotIn("a@example.test",result["items"][1]["result"])

    def test_old_mail_preference_requires_additional_consent(self):
        db = self.db
        cid = db.execute("""insert into contact(supplier,name,job,email)
                            values('530003','旧联系人','供应商联系人','c@example.test')""").lastrowid
        db.execute("insert into contact_preference(contact_id,gender,remark,mail_enabled) values(?,'','',0)",(cid,))
        db.commit()
        data = self.ready(["530003"])
        self.assertEqual(data["job"]["summary"]["reactivate"],1)
        self.assertEqual(data["job"]["summary"]["attention"],1)
        self.post(self.url+"/confirm",dict(revision=2,confirm=True,shared=True),status=400)
        self.assertFalse(worker.step(db))
        self.action("confirm",shared=True,reactivate=True)
        self.assertTrue(worker.step(db))
        self.assertEqual(len(self.outbox),1)
        self.assertEqual(one(db,"select mail_enabled from contact_preference where contact_id=?",cid)["mail_enabled"],0)

    def test_mail_throttle_and_lost_access(self):
        self.ready(["530003"])
        self.action("confirm")
        with patch.object(worker.onboarding_actions,"prepare",return_value=dict(status="wait",retry_at=worker.now()+120,message="wait")):
            self.assertTrue(worker.step(self.db))
        self.assertFalse(worker.step(self.db))
        self.db.execute("update bulk_job set available=0")
        self.db.execute("update account set credential_version=credential_version+1 where name='review'")
        self.db.commit()
        worker.step(self.db)
        self.assertEqual(one(self.db,"select status from bulk_job")["status"],"cancelled")
        self.assertEqual(self.outbox,[])

    def test_mail_preview_confirmation_and_hidden_private_plan(self):
        data = self.ready(["530003"])
        self.assertNotIn("signature",json.dumps(data))
        self.get(self.url,user="vendor",status=403)
        self.get(self.url+"/export.csv",user="vendor",status=403)
        self.assertEqual(len(self.get(ON).json["jobs"]),1)
        self.action("confirm")
        self.post(self.url+"/confirm",dict(confirm=True,revision=2),status=400)
        self.assertEqual(self.action("pause")["status"],"paused")
        self.assertFalse(worker.step(self.db))
        self.assertEqual(self.outbox,[])
        self.action("resume")
        worker.step(self.db)
        self.assertEqual(len(self.outbox),1)
        self.assertEqual(self.get(self.url).json["job"]["counts"]["success"],1)
        self.assertFalse(worker.step(self.db))

    def test_certification_cancel_and_download(self):
        data = self.ready()
        self.assertEqual(data["job"]["counts"]["ready"],2)
        self.assertEqual(data["job"]["counts"]["skipped"],1)
        self.action("confirm")
        self.assertEqual(self.action("cancel")["counts"]["skipped"],3)
        self.assertFalse(worker.step(self.db))
        self.assertEqual(self.get(self.url,dict(state="skipped")).json["total"],3)
        self.assertEqual(self.get(self.url,dict(q="%")).json["total"],0)
        csv = self.get(self.url+"/export.csv",dict(q=OTHER)).data.decode("utf-8-sig")
        self.assertIn(OTHER,csv)
        self.assertNotIn(SUPPLIER,csv)
        self.assertNotIn("recipient",csv)

    def test_certification_partial_failure_and_safe_retry(self):
        self.ready()
        self.action("confirm")
        execute = worker.certification_bulk.execute

        def fault(db,entry,actor):
            number = execute(db,entry,actor)
            if entry["line"]==2:
                raise RuntimeError("wrong")
            return number
        with patch.object(worker.certification_bulk,"execute",fault):
            while worker.step(self.db):
                pass
        c = self.get(self.url).json["job"]["counts"]
        self.assertEqual((c["success"],c["skipped"],c["failed"]),(1,1,1))
        self.assertEqual(one(self.db,"select count(*) n from task")["n"],1)
        self.db.rollback()
        self.action("retry")
        while worker.step(self.db):
            pass
        self.assertEqual(self.get(self.url).json["job"]["counts"]["success"],2)
        self.assertEqual(one(self.db,"select count(*) n from task")["n"],2)

    def test_contact_fallback_active_only_and_explicit_optout(self):
        db = self.db
        db.execute("update supplier_onboarding_reference set code=? where code='530001'",(SUPPLIER,))
        db.execute("delete from contact where supplier=?",(SUPPLIER,))
        def addresses():
            return sorted(c["email"] for c in business_mail_contacts(db,SUPPLIER) if c["enabled"])
        self.assertEqual(addresses(),["a@example.test","b@example.test"])
        db.execute("delete from supplier_login_device where name='vendor'")
        self.assertEqual(addresses(),[])
        db.execute("insert into supplier_login_device values('vendor','vendor','','','')")
        db.execute("insert into supplier_onboarding_pending values(?,'signature','{}','review')",(SUPPLIER,))
        self.assertEqual(addresses(),[])
        db.execute("delete from supplier_onboarding_pending")
        cid = db.execute("insert into contact(supplier,name,email) values(?,'甲','other@example.test')",(SUPPLIER,)).lastrowid
        db.execute("insert into contact_preference(contact_id,gender,remark,mail_enabled) values(?,'','',0)",(cid,))
        self.assertEqual(addresses(),[])

    def test_deferred_supplier_with_pending_review_or_freeze_stays_queued_and_retry_keeps_gate(self):
        self.pending_certifications()
        # Frozen or pending-review supplier stays queued instead of being permanently mass-skipped.
        self.db.execute("insert into supplier_onboarding_pending values(?,'sig','{\"state\":\"review\"}','review')",(SUPPLIER,))
        self.db.commit()
        self.assertTrue(worker.step(self.db))
        self.assertEqual(self.get(self.url).json["job"]["counts"]["queued"],1)
        self.assertEqual(self.get(self.url).json["job"]["counts"]["skipped"],1)
        # Simulating a failed deferred row while job is running: retry must keep supplier gate in result.
        self.db.execute("update bulk_entry set state='failed',result='' where state='ready'")
        self.db.execute("update bulk_job set counts=?,available=0",
                        (json.dumps(dict(ready=0,skipped=1,queued=0,processing=0,success=1,failed=1,uncertain=0)),))
        self.db.commit()
        self.action("retry")
        row=one(self.db,"select state,result from bulk_entry where state='ready'")
        self.assertEqual((row["state"],row["result"]),("ready",SUPPLIER))
        self.db.execute("delete from supplier_onboarding_pending where supplier=?",(SUPPLIER,))
        self.db.execute("update bulk_job set available=0")
        self.db.commit()
        self.assertTrue(worker.step(self.db))
        self.assertEqual(self.get(self.url).json["job"]["counts"]["success"],2)
