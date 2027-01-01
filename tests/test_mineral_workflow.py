"""Supplier investigation acceptance tests using synthetic ERP masters and isolated files."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import io
import json
from datetime import date
from threading import Barrier
from unittest.mock import patch
from zipfile import ZipFile
from openpyxl import load_workbook

from app import account, app_for
from core import connect, one
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


class MineralWorkflowTests(DatabaseCase):
    base = "/api/minerals"

    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_AUTH_MODE": "local", "ENV_HTTPS": "0"}):
            self.app = app_for(self.database)
        with closing(connect(self.database)) as db, db:
            for code in ("T-MIN-A", "T-MIN-B"):
                db.execute("insert into supplier_master(code,name,source,address,synced_at) values(?,?,'ERP','','')",
                           (code, code))
            for user, role in (("min-review","reviewer"),("min-read","reader"),("T-MIN-A","supplier"),("T-MIN-B","supplier")):
                account(db, user, "SYNTHETIC-passphrase-67",role,user if role=="supplier" else "")
        self.clients = {}
        for name in ("min-review","min-read","T-MIN-A","T-MIN-B"):
            c = self.clients[name] = self.app.test_client()
            sign_in_fixture(c,self.database,name)
        # Workbook structure and scanner behavior have their own parser tests.
        for fn, cb in {
            "read_mineral_upload": lambda file,**kw: (file.filename,file.read()),
            "parse_reference":lambda data:[{"cid":"CID000001","status":data.decode()}],
            "parse_report":lambda data,kind:[{"cid":"CID000001","status":"","metal":"Gold","name":"Lab","country":"CN"}],
        }.items():
            mock=patch("mineral_survey."+fn,side_effect=cb)
            mock.start()
            self.addCleanup(mock.stop)

    def post(self,path,data,*,actor="min-review",form=False,code=200):
        kwargs={"data":data,"content_type":"multipart/form-data"} if form else {"json":data}
        response=self.clients[actor].post(self.base+path,headers=HEADERS,**kwargs)
        self.assertEqual(code,response.status_code,response.data[:450])
        return response.get_json()

    def get(self,path,actor="min-review",code=200):
        res=self.clients[actor].get(self.base+path)
        self.assertEqual(code,res.status_code,res.data[:250])
        return res

    def report(self,path,kind,data=b"content",name="sheet.xlsx",factory="M"):
        return self.post(path+"/upload",{"kind":kind,"factory":factory,"file":(io.BytesIO(data),name)},
                         actor="T-MIN-A",form=True)

    def pair(self,path,factory):
        return [self.report(path,kind,kind.encode(),kind+".xlsx",factory)["id"] for kind in ("CMRT","EMRT")]

    def reference(self,version,status):
        return self.post("/resources",{"kind":"RMAP","version":version,"file":(io.BytesIO(status.encode()),"list.xlsx")},form=True)

    def issue(self):
        request={"title":"测试年度调查","year":2027,"suppliers":[{"code":"T-MIN-A","factories":["M"]}]}
        self.post("/tasks",request,actor="min-read",code=403)
        ident=self.post("/tasks",request)["ids"][0]
        # Historical multi-manufacturer investigations remain editable as issued.
        with closing(connect(self.database)) as db, db:
            db.execute("delete from mineral_issue_member where task=?",(ident,))
            db.execute("insert into mineral_factory(task,name) values(?,?)",(ident,"N"))
        return "/tasks/"+ident

    def legacy_review(self,path):
        # Seed a pre-upgrade manual review after exercising the new automatic submission.
        self.assertEqual(self.get(path).json["state"],"COMPLETE")
        with closing(connect(self.database)) as db,db:
            db.execute("update mineral_task set state='SUBMITTED' where id=?",(path.split("/")[-1],))

    def test_staff_sees_blocked_open_invitation_without_disclosing_it_to_suppliers(self):
        path=self.issue()
        warning="下发邮件缺联系人"
        self.assertEqual(self.get(path).json["issuance_warning"],warning)
        self.assertEqual(self.get("/tasks").json["items"][0]["issuance_warning"],warning)
        self.assertNotIn("issuance_warning",self.get(path,actor="T-MIN-A").json)
        self.assertNotIn("issuance_warning",self.get("/tasks",actor="T-MIN-A").json["items"][0])
        with closing(connect(self.database)) as db, db:
            db.execute("update account set enabled=0 where supplier='T-MIN-A'")
        self.assertEqual(self.get(path).json["issuance_warning"],"无启用账号 · "+warning)
        with closing(connect(self.database)) as db, db:
            db.execute("update account set enabled=1 where supplier='T-MIN-A'")
            db.execute("update notice set status='已补联系人' where kind='矿产调查下发'")
        self.assertNotIn("issuance_warning",self.get(path).json)
        self.assertNotIn("issuance_warning",self.get("/tasks").json["items"][0])

    def test_manufacturer_rows_and_atomic_bulk_submission(self):
        def issue(code,names):
            return self.post("/tasks",{"title":"年度调查","suppliers":[{"code":code,"factories":names}]})
        self.post("/tasks",{"title":"年度调查","suppliers":[{"code":"T-MIN-A"}]},code=400)
        batch=issue("T-MIN-A",["Factory A","Factory B","factory a"])
        self.assertEqual(batch["count"],2)
        a,b=batch["ids"]
        self.assertTrue(batch["batch_id"])
        self.assertEqual({r["batch_id"] for r in self.get("/tasks").get_json()["items"]},{batch["batch_id"]})
        self.assertEqual(self.get("/tasks?q=factory%20a").get_json()["items"][0]["factories"],["Factory A"])
        self.assertEqual(self.get("/suppliers?by=factory&q=factory%20b").get_json()["items"],[])
        self.assertEqual(self.get("/suppliers?by=factory&q=%25").get_json()["items"],[])
        self.get("/suppliers?by=factory&q=Factory",actor="T-MIN-A",code=403)
        foreign=issue("T-MIN-B",["Other"])["ids"][0]
        self.reference("Q1","Conformant")
        def submit(ids,code=200):
            return self.post("/tasks/batch-submit",{"ids":ids},actor="T-MIN-A",code=code)
        self.pair("/tasks/"+a,"Factory A")
        mine=self.get("/tasks",actor="T-MIN-A").get_json()["items"]
        self.assertEqual({r["id"]:r["can_submit"] for r in mine},{a:True,b:False})
        submit([a,b],400)
        submit([a,foreign],404)
        submit([a,a],400)
        self.assertEqual(self.get("/tasks/"+a).get_json()["state"],"OPEN")
        c=issue("T-MIN-A",["Factory C"])["ids"][0]
        self.pair("/tasks/"+c,"Factory C")
        self.assertEqual(self.get("/tasks/"+a+"/submission-history").json["total"],0)
        self.assertEqual(submit([a,c])["count"],2)
        submit([a,c],400)
        for ident in (a,c):
            archive=self.get("/tasks/"+ident+"/submission-history").json
            self.assertEqual(archive["total"],2)
            self.assertEqual([r["auto_passed"] for r in archive["rows"]],[1,1])
        self.assertEqual([r["id"] for r in self.get("/tasks?state=PENDING",actor="T-MIN-A").json["items"]],[b])
        self.assertEqual(len(self.get("/tasks/"+a).json["factories"][0]["reports"]),2)
        self.assertEqual(self.get("/tasks/"+b).get_json()["state"],"OPEN")

    def unlisted_report(self,path,kind="CMRT",data=b"unknown",mixed=False):
        rows=[{"cid":"CID000002","name":"Outside","status":"","metal":"Gold","country":"CN"}]
        if mixed:
            rows.append(dict(rows[0],cid="CID000001",name="Listed"))
        with patch("mineral_survey.parse_report",return_value=rows):
            return self.report(path,kind,data)["id"]

    def save_plan(self,path,file_id,plan,actor="T-MIN-A",code=200,*,due="2099-01-01"):
        scope=next((r.get("unlisted_scope") for f in self.get(path,actor="T-MIN-A").json["factories"]
                    for r in f["reports"] if r["id"]==file_id),None)
        result=self.post(path+"/removal-plan",{"file_id":file_id,"plan":plan,"unlisted_scope":scope,"plan_due":due},actor=actor,code=code)
        if code==200:
            self.assertTrue(result["ok"])

    def test_snapshot_rounds_preserve_plan_original_and_evaluation_without_drafts(self):
        self.reference("Q1","Conformant")
        supplier="T-MIN-A"
        task=self.post("/tasks",{"title":"留存","suppliers":[{"code":supplier,"factories":["M"]}]})["ids"][0]
        path="/tasks/"+task
        archive=path+"/submission-history"
        original=self.unlisted_report(path)
        self.report(path,"EMRT")
        plan="供应链团队将在三月底前更换该冶炼厂，完成替代原料验证并回传新版报告。"
        revised="经原厂确认，已提前至二月底停止使用该冶炼厂，届时重新提交合规文件。"
        decide=lambda:self.post(path+"/decision",{"action":"submit"},actor=supplier)
        correct=lambda:self.post(path+"/decision",{"action":"return","note":"请核对计划"})
        self.save_plan(path,original,plan)
        self.assertEqual(self.get(archive).json["total"],0)
        self.assertFalse(decide()["approved"])
        first=next(r for r in self.get(archive).json["rows"] if r["file_id"]==original)
        detail=archive+"/"+first["event_id"]+"/"+original
        self.assertNotIn("evaluated",first)
        self.assertNotIn("submitted_plan",first)
        self.assertEqual(first["auto_passed"],0)
        self.assertEqual(self.get(detail).json["submitted_due"],"2099-01-01")
        for actor in (supplier,"T-MIN-B","min-read"):
            for url in (archive,detail,detail+"/original"):
                self.get(url,actor,403)
        self.get(archive+"?page=-1",code=400)
        self.get(detail.replace(task,"unknown"),code=404)
        correct()
        self.save_plan(path,original,revised)
        self.assertFalse(decide()["approved"])
        self.assertEqual(self.get(archive).json["total"],4)
        current=next(r for r in self.get(archive).json["rows"] if r["file_id"]==original and r["event_id"]!=first["event_id"])
        self.assertEqual(self.get(archive+"/"+current["event_id"]+"/"+original).json["submitted_plan"],revised)
        self.assertEqual(self.get(detail).json["submitted_plan"],plan)
        correct()
        draft=self.report(path,"CMRT",b"revision")["id"]
        self.post(path+"/remove-report",{"file_id":draft},actor=supplier)
        self.post(path+"/remove-report",{"file_id":original},actor=supplier,code=400)
        self.report(path,"CMRT",b"replaced")
        self.assertTrue(decide()["approved"])
        self.assertEqual(self.get(archive).json["total"],6)
        self.reference("Q2","Non-Conformant")
        self.assertEqual(self.get(detail).json["rows"][0]["verdict"],"unlisted")
        self.assertEqual(self.get(detail).json["list_version"],"Q1")
        self.assertEqual(self.get(detail+"/original").data,b"unknown")
        self.assertEqual(self.get(archive+"?page=2").json["rows"],[])
        self.assertEqual(sum(r["auto_passed"] for r in self.get(archive).json["rows"]),2)

    def test_unlisted_plan_per_report_is_private_and_gates_atomic_batch(self):
        supplier="T-MIN-A"
        self.reference("Q1","Conformant")
        ids=self.post("/tasks",{"title":"原厂调查","suppliers":[{"code":supplier,"factories":["M","N"]}]})["ids"]
        path,other=("/tasks/"+i for i in ids)
        self.pair(other,"N")
        cmrt=self.unlisted_report(path)
        emrt=self.unlisted_report(path,"EMRT")
        plan="采购部将于六月底前停止采购该厂金料，完成替代供应商验证后更新报告。"
        second="采购部门将在七月底前更换钴供应来源，核实原厂名录后重新填报。"
        for invalid in ("   ","稍后处理","!"*30,"1"*30,"好"*30,plan*200):
            self.save_plan(path,cmrt,invalid,code=400)
        self.save_plan(path,cmrt,plan,actor="T-MIN-B",code=404)
        self.save_plan(path,cmrt,plan,actor="min-review",code=403)
        self.save_plan(other,cmrt,plan,code=400)
        detail=self.get(path,actor=supplier).json
        reports={r["id"]:r for r in detail["factories"][0]["reports"]}
        self.assertTrue(reports[cmrt]["needs_plan"])
        self.assertNotIn("rows",reports[cmrt])
        self.assertEqual(reports[cmrt]["unlisted_cids"],["CID000002"])
        self.assertNotIn("unlisted_cids",reports[emrt])
        self.assertFalse(reports[emrt]["needs_plan"])
        self.assertEqual(reports[emrt]["removal_plan"],"")
        self.assertTrue(detail["needs_plan"])
        self.assertFalse(detail["can_submit"])
        self.assertNotIn(plan,str(self.get(path).json))
        listed={r["id"]:r for r in self.get("/tasks",actor=supplier).json["items"]}
        self.assertTrue(listed[ids[0]]["needs_plan"])
        self.assertFalse(listed[ids[0]]["can_submit"])
        self.assertTrue(listed[ids[1]]["can_submit"])
        err=self.post(path+"/decision",{"action":"submit","note":second},actor=supplier,code=400)
        self.assertIn("移除计划",err["error"])
        self.post("/tasks/batch-submit",{"ids":ids,"note":second},actor=supplier,code=400)
        self.assertEqual(self.get(other).json["state"],"OPEN")
        self.save_plan(path,emrt,second,code=400)
        for invalid in ("","2026-02-30","2001-01-01","2098-01-03T00:00"):
            self.post(path+"/removal-plan",{"file_id":cmrt,"plan":plan,"plan_due":invalid,
                       "unlisted_scope":reports[cmrt]["unlisted_scope"]},actor=supplier,code=400)
        self.save_plan(path,cmrt,plan)
        self.assertNotIn(plan,str(self.get(path).json))
        self.assertTrue(self.get(path,actor=supplier).json["can_submit"])
        self.assertEqual(self.post("/tasks/batch-submit",{"ids":ids},actor=supplier)["count"],2)
        submitted=self.get(path).json["factories"][0]["reports"]
        self.assertEqual({r["id"]:r["removal_plan"] for r in submitted},{cmrt:plan,emrt:""})
        self.assertEqual(self.get(path).json["state"],"SUBMITTED")
        self.assertEqual(self.get(other).json["state"],"COMPLETE")
        self.assertEqual(self.get("/tasks?state=REVIEW").json["total"],1)
        self.assertEqual(self.get(path,actor=supplier).json["notices"],[])
        self.assertTrue(self.get(path).json["notices"])
        self.assertTrue(self.get(path,actor=supplier).json["can_resume_plan"])
        self.save_plan(path,cmrt,second,code=400)

    def test_plan_followup_and_resolved_report(self):
        import mineral_mail
        self.reference("Q1","Conformant")
        supplier="T-MIN-A"
        path="/tasks/"+self.post("/tasks",{"title":"整改","suppliers":[{"code":supplier,"factories":["M"]}]})["ids"][0]
        self.report(path,"EMRT")
        fid=self.unlisted_report(path)
        self.save_plan(path,fid,"已通知采购团队更换冶炼厂并在完成后提交新版报告。")
        self.post(path+"/decision",{"action":"submit"},actor=supplier)
        self.assertEqual(self.post(path+"/decision",{"action":"approve"})["state"],"REMEDIATION")
        self.assertFalse(self.get(path,actor=supplier).json["can_submit"])
        self.post(path+"/decision",{"action":"submit","note":"无变化"},actor=supplier,code=400)
        self.post(path+"/resume-plan",{},actor="T-MIN-B",code=404)
        self.post(path+"/resume-plan",{},actor=supplier)
        with closing(connect(self.database)) as db,db:
            db.execute("update mineral_file set plan_due='2020-01-01' where id=?",(fid,))
        self.assertTrue(self.get(path,actor=supplier).json["needs_plan"])
        self.assertFalse(self.get("/tasks",actor=supplier).json["items"][0]["can_submit"])
        self.report(path,"CMRT",b"new")
        self.assertFalse(self.post(path+"/decision",{"action":"submit"},actor=supplier)["approved"])
        self.assertEqual(self.get(path).json["state"],"SUBMITTED")
        self.assertEqual(self.post(path+"/decision",{"action":"approve"})["state"],"REMEDIATION")
        self.assertFalse(self.get(path,actor=supplier).json.get("can_resume_plan"))
        self.assertTrue(self.get(path,actor=supplier).json["plan_confirmed"])
        self.assertEqual(self.get("/tasks?state=PENDING",actor=supplier).json["total"],0)
        self.post(path+"/remove-report",{"file_id":fid,"mode":"detach"},actor=supplier,code=400)
        with closing(connect(self.database)) as db,db:
            mineral_mail.generate_plans(db,date(2098,12,31))
            self.assertEqual(one(db,"select state from mineral_task")["state"],"REMEDIATION")
            mineral_mail.generate_plans(db,date(2099,1,1))
        self.assertEqual(self.get(path).json["state"],"COMPLETE")

    def _append_plan(self,path,filename,due,cid="CID000002",factory="M"):
        with patch("mineral_survey.parse_report",return_value=[
                {"cid":cid,"name":"Outside","status":"","metal":"Gold","country":"CN"}]):
            file_id=self.post(path+"/upload",{"factory":factory,"kind":"CMRT","mode":"append",
                "file":(io.BytesIO(filename.encode()),filename)},actor="T-MIN-A",form=True)["id"]
        self.save_plan(path,file_id,"采购团队将在到期前更换该冶炼厂并完成验证。",due=due)
        return file_id

    def _approve_plan(self,path,*,returned=False):
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A")
        if returned:
            self.post(path+"/decision",{"action":"return","note":"请再次确认改期"})
            self.post(path+"/decision",{"action":"submit","note":"已核实"},actor="T-MIN-A")
        self.assertEqual(self.post(path+"/decision",{"action":"approve"})["state"],"REMEDIATION")

    def test_detached_report_earlier_plan_controls_clearance_over_repeated_revisions(self):
        import mineral_mail
        self.reference("Q1","Conformant")
        ident=self.post("/tasks",{"title":"整改改期","suppliers":[{"code":"T-MIN-A","factories":["M"]}]})["ids"][0]
        path="/tasks/"+ident
        self.report(path,"EMRT")
        previous=self._append_plan(path,"first.xlsx","2099-01-01")
        self._approve_plan(path)
        for filename,due in (("second.xlsx","2098-01-01"),("third.xlsx","2097-01-01")):
            self.post(path+"/remove-report",{"mode":"detach","file_id":previous},actor="T-MIN-A")
            previous=self._append_plan(path,filename,due)
            self._approve_plan(path,returned=filename=="third.xlsx")
            self.assertEqual(self.get(path).json["plan_due"],due)
        self.post(path+"/remove-report",{"mode":"detach","file_id":previous},actor="T-MIN-A")
        self.report(path,"CMRT",b"clean")
        self._approve_plan(path)
        self.assertEqual(self.get(path).json["plan_due"],"2097-01-01")
        with closing(connect(self.database)) as db,db:
            mineral_mail.generate_plans(db,date(2096,12,31))
            self.assertEqual(one(db,"select state from mineral_task")["state"],"REMEDIATION")
            mineral_mail.generate_plans(db,date(2097,1,1))
        self.assertEqual(self.get(path).json["state"],"COMPLETE")

    def test_detached_reports_without_unique_match_keep_original_commitments(self):
        self.reference("Q1","Conformant")
        path=self.issue()
        self.report(path,"EMRT")
        self.pair(path,"N")
        first=self._append_plan(path,"first.xlsx","2099-01-01")
        second=self._append_plan(path,"second.xlsx","2098-01-01")
        third=self._append_plan(path,"third.xlsx","2097-01-01",cid="CID000003")
        fourth=self._append_plan(path,"fourth.xlsx","2097-01-01",cid="CID000004")
        self._approve_plan(path)
        for old in (first,second,third,fourth):
            self.post(path+"/remove-report",{"mode":"detach","file_id":old},actor="T-MIN-A")
        # Two-to-one, same scope at a different manufacturer, and one-to-two.
        self._append_plan(path,"new.xlsx","2096-01-01")
        self._append_plan(path,"other.xlsx","2095-01-01",cid="CID000003",factory="N")
        self._append_plan(path,"fourth-a.xlsx","2095-01-01",cid="CID000004")
        self._append_plan(path,"fourth-b.xlsx","2095-01-01",cid="CID000004")
        self._approve_plan(path)
        with closing(connect(self.database)) as db:
            self.assertEqual({r["file_id"] for r in db.execute(
                "select file_id from mineral_plan_followup where phase='CONFIRMED'")},{first,second,third,fourth})

    def test_detached_reapproval_does_not_cancel_previously_cleared_plan(self):
        self.reference("Q1","Conformant")
        path=self.issue()
        self.pair(path,"N")
        self.report(path,"EMRT")
        first=self._append_plan(path,"first.xlsx","2099-01-01")
        second=self._append_plan(path,"second.xlsx","2098-01-01",cid="CID000003")
        self._approve_plan(path)
        self.post(path+"/remove-report",{"mode":"detach","file_id":first},actor="T-MIN-A")
        self.post(path+"/upload",{"factory":"M","kind":"CMRT","mode":"append",
                  "file":(io.BytesIO(b"clean"),"clean.xlsx")},actor="T-MIN-A",form=True)
        self._approve_plan(path)
        # A new report with the same smelter scope cannot replace a plan already cleared.
        self._append_plan(path,"new.xlsx","2096-01-01")
        self.save_plan(path,second,"采购团队将在改期前更换该冶炼厂并完成验证。",due="2097-01-01")
        self._approve_plan(path,returned=True)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select phase from mineral_plan_followup where file_id=?",first)["phase"],"CONFIRMED")

    def test_expired_unlisted_plan_is_actionable_without_altering_approval_on_read(self):
        self.reference("Q1","Conformant")
        supplier="T-MIN-A"
        path="/tasks/"+self.post("/tasks",{"title":"整改","suppliers":[{"code":supplier,"factories":["M"]}]})["ids"][0]
        emrt=self.report(path,"EMRT")["id"]
        cmrt=self.unlisted_report(path)
        self.save_plan(path,cmrt,"已通知采购团队更换冶炼厂并在完成后提交新版报告。")
        self.post(path+"/decision",{"action":"submit"},actor=supplier)
        self.post(path+"/decision",{"action":"approve"})
        def count(who=supplier):
            return self.clients[who].get("/api/overview?slim=1").json["mineral_pending_count"]
        with patch("mineral_survey._today",return_value=date(2099,1,1)):
            self.assertEqual(count(),1)
            self.assertEqual(self.get("/tasks?state=COMPLETE",actor=supplier).json["total"],0)
        with patch("mineral_survey._today",return_value=date(2099,1,2)):
            self.assertEqual(count(),1)
            self.assertEqual(count("T-MIN-B"),0)
            for user in (supplier, "min-review"):
                self.assertEqual(self.get("/tasks?state=COMPLETE",actor=user).json["total"],0)
                row,=self.get("/tasks?state=REMEDIATION",actor=user).json["items"]
                self.assertEqual(row["state"],"REMEDIATION")
                self.assertTrue(row["plan_overdue"])
                self.assertFalse(row["can_submit"])
                if user==supplier:
                    self.assertTrue(row["needs_plan"])
            self.assertEqual(self.get("/tasks?state=PENDING",actor=supplier).json["total"],1)
            detail=self.get(path,actor=supplier).json
            self.assertEqual(detail["state"],"REMEDIATION")
            self.assertTrue(detail["plan_tracking"])
            self.assertFalse(detail.get("resume_required"))
            with closing(connect(self.database)) as db:
                self.assertEqual(one(db,"select state from mineral_task where id=?",detail["id"])["state"],"REMEDIATION")
            self.post(path+"/resume-plan",{"file_id":emrt},actor=supplier,code=400)
            self.post(path+"/resume-plan",{"file_id":cmrt},actor=supplier)
            self.assertTrue(self.get(path,actor=supplier).json["needs_plan"])
            self.post(path+"/decision",{"action":"submit"},actor=supplier,code=400)
            self.report(path,"CMRT",b"revised report")
            row,=self.get("/tasks?state=PENDING",actor=supplier).json["items"]
            self.assertEqual(row["plan_due"],"2099-01-01")
            self.assertTrue(row["can_submit"])
            self.post(path+"/decision",{"action":"submit"},actor=supplier)
            self.assertEqual(count(),0)
            self.assertEqual(self.post(path+"/decision",{"action":"approve"})["state"],"COMPLETE")

    def test_unlisted_correction_keeps_published_plan_until_resubmitted(self):
        supplier="T-MIN-A"
        self.reference("Q1","Conformant")
        path=self.issue()
        self.pair(path,"N")
        self.report(path,"EMRT")
        first=self.unlisted_report(path)
        plan="供应链团队将在三月底前更换该冶炼厂，完成替代原料验证并回传新版报告。"
        revised="经原厂确认，已提前至二月底停止使用该冶炼厂，届时重新提交合规文件。"
        submit={"action":"submit"}
        correction={"action":"return","note":"请核对原厂移除时间"}
        self.save_plan(path,first,plan)
        self.post(path+"/decision",submit,actor=supplier)
        self.post(path+"/decision",correction)
        self.save_plan(path,first,plan)
        self.assertTrue(self.get(path,actor=supplier).json["needs_correction_note"])
        self.save_plan(path,first,revised)
        self.assertIn(plan,str(self.get(path).json))
        self.assertNotIn(revised,str(self.get(path).json))
        self.assertTrue(self.get(path,actor=supplier).json["can_submit"])
        self.post(path+"/decision",submit,actor=supplier)
        self.assertIn(revised,str(self.get(path).json))
        self.post(path+"/decision",correction)
        current=self.unlisted_report(path,data=b"new revision")
        self.assertTrue(self.get(path,actor=supplier).json["needs_plan"])
        self.save_plan(path,first,plan,code=400)
        self.post(path+"/decision",dict(submit,note=revised),actor=supplier,code=400)
        self.report(path,"CMRT",b"verified source")
        self.save_plan(path,current,plan,code=400)
        self.assertFalse(self.get(path,actor=supplier).json["needs_plan"])
        self.post(path+"/decision",submit,actor=supplier)
        self.assertEqual(self.get(path).json["state"],"COMPLETE")

    def test_return_specific_report_requires_that_report_to_change(self):
        supplier="T-MIN-A"
        self.reference("Q1","Conformant")
        path=self.issue()
        self.pair(path,"N")
        self.report(path,"EMRT")
        original=self.unlisted_report(path)
        self.save_plan(path,original,"供应链团队将在三月底前更换该冶炼厂，完成替代原料验证并回传新版报告。")
        self.post(path+"/decision",{"action":"submit"},actor=supplier)
        correction={"action":"return","note":"请修正对应 CMRT 名称","file_id":"unknown"}
        self.post(path+"/decision",correction,code=400)
        self.post(path+"/decision",dict(correction,file_id=original))
        detail=self.get(path,actor=supplier).json
        self.assertEqual(detail["return_reason"],"")
        reasons={r["id"]:r["return_reason"] for f in detail["factories"] for r in f["reports"] if r.get("return_reason")}
        self.assertEqual(reasons,{original:correction["note"]})
        self.report(path,"EMRT",b"unrelated")
        self.assertFalse(self.get(path,actor=supplier).json["can_submit"])
        self.post(path+"/decision",{"action":"submit","note":"仅改 EMRT"},actor=supplier,code=400)
        self.post(path+"/remove-report",{"mode":"detach","file_id":original},actor=supplier)
        self.assertEqual(self.get(path,actor=supplier).json["report_return_reason"],correction["note"])
        self.report(path,"CMRT",b"fixed")
        self.assertTrue(self.get(path,actor=supplier).json["can_submit"])
        self.post(path+"/decision",{"action":"submit"},actor=supplier)
        self.assertFalse(self.get(path,actor=supplier).json["report_return_reason"])

    def test_plan_reschedule_and_partial_clearance_no_contact(self):
        import mineral_mail
        supplier="T-MIN-A"
        plan="采购团队将在到期前更换该冶炼厂并完成验证。"
        self.reference("Q1","Conformant")
        ident=self.post("/tasks",{"title":"分批整改","suppliers":[{"code":supplier,"factories":["M"]}]})["ids"][0]
        path="/tasks/"+ident
        self.report(path,"EMRT")
        first=self.unlisted_report(path)
        with patch("mineral_survey.parse_report",return_value=[
                {"cid":"CID000003","name":"Lab2","status":"","metal":"Gold","country":"CN"}]):
            other=self.post(path+"/upload",{"factory":"M","kind":"CMRT","mode":"append",
                "file":(io.BytesIO(b"unknown two"),"other.xlsx")},actor=supplier,form=True)["id"]
        def save(file_id,day):
            scope=next(r["unlisted_scope"] for r in self.get(path,actor=supplier).json["factories"][0]["reports"]
                       if r["id"]==file_id)
            self.post(path+"/removal-plan",{"file_id":file_id,"plan":plan,"plan_due":day,
                     "unlisted_scope":scope},actor=supplier)
        def approve():
            self.post(path+"/decision",{"action":"submit"},actor=supplier)
            return self.post(path+"/decision",{"action":"approve"})["state"]
        save(first,"2099-01-08")
        save(other,"2099-01-08")
        self.assertEqual(approve(),"REMEDIATION")
        with closing(connect(self.database)) as db,db:
            mineral_mail.generate_plans(db,date(2099,1,1))
            mineral_mail.generate_plans(db,date(2099,1,1))
            notice=one(db,"select * from notice where kind=?",mineral_mail.PLAN_DUE)
            self.assertEqual(notice["status"],"缺联系人")
            self.assertTrue(mineral_mail.source(db,notice,date(2099,1,1)))
            self.assertEqual(one(db,"select count(*) n from notice where kind=?",mineral_mail.PLAN_DUE)["n"],1)
        detail=self.get(path,actor=supplier).json
        self.assertIn("2099-01-08",detail["plan_reminder"])
        self.assertEqual(self.get("/tasks?state=PENDING",actor=supplier).json["total"],1)
        self.report(path,"CMRT",b"first clean")
        save(other,"2099-01-15")
        self.assertEqual(approve(),"REMEDIATION")
        detail=self.get(path,actor=supplier).json
        self.assertEqual(detail["plan_due"],"2099-01-15")
        self.assertFalse(detail["plan_reminder"])
        with closing(connect(self.database)) as db,db:
            self.assertIsNone(mineral_mail.source(db,notice,date(2099,1,1)))
            mineral_mail.generate_plans(db,date(2099,1,8))
            self.assertEqual(one(db,"select count(*) n from notice where kind=?",mineral_mail.PLAN_DUE)["n"],2)
        self.report(path,"CMRT",b"second clean","other.xlsx")
        self.assertEqual(approve(),"REMEDIATION")
        with closing(connect(self.database)) as db,db:
            mineral_mail.generate_plans(db,date(2099,1,14))
            self.assertEqual(one(db,"select state from mineral_task")["state"],"REMEDIATION")
            mineral_mail.generate_plans(db,date(2099,1,15))
            self.assertEqual(one(db,"select state from mineral_task")["state"],"COMPLETE")
            self.assertEqual(one(db,"select count(*) n from notice where kind=?",mineral_mail.PLAN_DUE)["n"],2)

    def test_current_list_clearance_requires_review_and_waits_for_due(self):
        import mineral_mail
        supplier="T-MIN-A"
        self.reference("Q1","Conformant")
        path="/tasks/"+self.post("/tasks",{"title":"清单重算","suppliers":[{"code":supplier,"factories":["M"]}]})["ids"][0]
        self.report(path,"EMRT")
        fid=self.unlisted_report(path)
        self.save_plan(path,fid,"已通知采购团队更换冶炼厂并在完成后提交新版报告。")
        self.post(path+"/decision",{"action":"submit"},actor=supplier)
        self.assertEqual(self.post(path+"/decision",{"action":"approve"})["state"],"REMEDIATION")
        with patch("mineral_survey.parse_reference",return_value=[
                {"cid":cid,"status":"Conformant"} for cid in ("CID000001","CID000002")]):
            self.reference("Q2","verified")
        self.assertTrue(self.get(path,actor=supplier).json["can_submit"])
        self.assertFalse(self.post(path+"/decision",{"action":"submit"},actor=supplier)["approved"])
        self.assertEqual(self.post(path+"/decision",{"action":"approve"})["state"],"REMEDIATION")
        with closing(connect(self.database)) as db,db:
            mineral_mail.generate_plans(db,date(2099,1,1))
            mineral_mail.generate_plans(db,date(2099,1,2))
        self.assertEqual(self.get(path,actor=supplier).json["state"],"COMPLETE")

    def test_changed_unlisted_smelters_invalidate_only_the_relevant_plan(self):
        supplier="T-MIN-A"
        self.reference("Q1","Conformant")
        path="/tasks/"+self.post("/tasks",{"title":"季度复核","suppliers":[{"code":supplier,"factories":["M"]}]})["ids"][0]
        cmrt=self.unlisted_report(path,mixed=True)
        previous=self.get(path,actor=supplier).json["factories"][0]["reports"][0]["unlisted_scope"]
        err=self.post(path+"/upload",{"kind":"CMRT","factory":"M","mode":"append",
                    "file":(io.BytesIO(b"changed"),"sheet.xlsx")},actor=supplier,form=True,code=400)
        self.assertIn("同名",err["error"])
        emrt=self.report(path,"EMRT")["id"]
        plan="采购部将于下月底停止采购清单外金料，切换到已核验的合规供应商。"
        self.save_plan(path,emrt,plan,code=400)
        self.save_plan(path,cmrt,plan)
        self.assertTrue(self.get(path,actor=supplier).json["can_submit"])
        # The number of unlisted rows in CMRT is unchanged, but the specific CID has changed.
        with patch("mineral_survey.parse_reference",return_value=[{"cid":"CID000002","status":"Conformant"}]):
            self.reference("Q2","updated")
        err=self.post(path+"/removal-plan",{"file_id":cmrt,"plan":plan,"unlisted_scope":previous},actor=supplier,code=400)
        self.assertIn("清单已变化",err["error"])
        reports={r["id"]:r for r in self.get(path,actor=supplier).json["factories"][0]["reports"]}
        self.assertTrue(reports[cmrt]["needs_plan"])
        self.assertEqual(reports[cmrt]["removal_plan"],"")
        self.assertFalse(reports[emrt]["needs_plan"])
        self.post(path+"/decision",{"action":"submit"},actor=supplier,code=400)
        with patch("mineral_survey.parse_reference",return_value=[
                {"cid":cid,"status":"Conformant"} for cid in ("CID000001","CID000002")]):
            self.reference("Q3","verified")
        self.post(path+"/decision",{"action":"submit"},actor=supplier)
        self.assertNotIn(plan,str(self.get(path).json))

    def test_unlisted_plan_does_not_clear_noncompliant_result(self):
        supplier="T-MIN-A"
        self.reference("Q1","Non-Conformant")
        path="/tasks/"+self.post("/tasks",{"title":"合规核对","suppliers":[{"code":supplier,"factories":["M"]}]})["ids"][0]
        report=self.unlisted_report(path,mixed=True)
        self.report(path,"EMRT")
        self.save_plan(path,report,"原厂将于四月底前停止采购清单外来源，完成供应链核查后重新报送。")
        detail=self.get(path,actor=supplier).json
        self.assertFalse(detail["needs_plan"])
        self.assertGreater(detail["bad_count"],0)
        self.assertFalse(detail["can_submit"])
        self.post(path+"/decision",{"action":"submit"},actor=supplier,code=400)

    def test_only_confirmed_survey_email_for_active_account(self):
        from notification_worker import prepare
        with closing(connect(self.database)) as db, db:
            db.execute("insert into supplier_recovery_mailbox(supplier,email) values('T-MIN-A','legal@example.test')")
            db.execute("insert into contact(supplier,email) values('T-MIN-B','other@example.test')")
        hit=self.get("/suppliers?q=T-MIN-A").json["items"][0]
        self.assertEqual(hit["emails"],[])
        self.assertIn("legal@example.test",hit["mail_suggestions"])
        entry={"code":"T-MIN-A","factories":["M"]}
        payload={"title":"单次邮箱","suppliers":[entry]}
        for email,confirmed in [("legal@example.test",False),("bad",True),("other@example.test",True)]:
            entry["contact"]={"name":entry["code"],"email":email,"confirmed":confirmed}
            self.post("/tasks",payload,code=400)
        entry["contact"]={"name":entry["code"],"email":"verified@example.test","confirmed":True}
        self.post("/tasks",payload,actor="min-read",code=403)
        task=self.post("/tasks",payload)["ids"][0]
        with closing(connect(self.database)) as db, db:
            notice=one(db,"select * from notice where kind='矿产调查下发' and ref like ?",task+"@%")
            self.assertEqual(prepare(db,notice,date.today())["recipient"],"verified@example.test")
            self.assertIsNone(one(db,"select 1 from contact where supplier='T-MIN-A'"))
            db.execute("update account set enabled=0 where supplier='T-MIN-A'")
            self.assertIsNone(prepare(db,notice,date.today()))
        self.assertIn("未找到启用",self.get("/suppliers?q=T-MIN-A").json["items"][0]["pending"])
        self.post("/tasks",payload,code=400)

    def test_explicit_shared_address_requires_own_live_registration(self):
        from notification_worker import prepare
        address="shared@example.test"
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into contact(supplier,email) values(?,?)",
                           [("T-MIN-A",address),("T-MIN-B",address)])
        entry={"code":"T-MIN-A","factories":["M"],
               "contact":{"name":"T-MIN-A","email":address,"confirmed":True}}
        payload={"title":"共享收件地址","suppliers":[entry]}
        task=self.post("/tasks",payload)["ids"][0]
        with closing(connect(self.database)) as db, db:
            notice=one(db,"select * from notice where kind='矿产调查下发' and ref like ?",task+"@%")
            self.assertEqual(prepare(db,notice,date.today())["recipient"],address)
            db.execute("""insert into contact_preference(contact_id,gender,remark,mail_enabled)
                           select id,'','',0 from contact where supplier='T-MIN-A'""")
            self.assertIsNone(prepare(db,notice,date.today()))
        entry["factories"]=["N"]
        self.post("/tasks",payload,code=400)

    def test_issue_with_multiple_confirmed_addresses_and_per_recipient_live_checks(self):
        from notification_worker import prepare
        from mineral_mail import notify_task, DUE
        addresses=[f"qa{n}@example.test" for n in range(5)]
        def payload(emails,code="T-MIN-A"):
            return {"title":"多个收件人","suppliers":[{"code":code,"factories":["M","N"],
                    "contact":{"name":code,"confirmed":True,"emails":emails}}]}
        with closing(connect(self.database)) as db, db:
            db.execute("insert into contact(supplier,email) values('T-MIN-B','other@example.test')")
        for bad in ([],addresses+["other@example.test"],addresses+["bad"],addresses+[None],addresses*5):
            self.post("/tasks",payload(bad),code=400)
        ids=self.post("/tasks",payload(addresses+[addresses[0].upper()]))["ids"]
        self.post("/tasks",payload([addresses[-1]],"T-MIN-B"),code=400)
        with closing(connect(self.database)) as db, db:
            for task in ids:
                messages=list(db.execute("select * from notice where kind='矿产调查下发' and ref like ?",(task+"@%",)))
                self.assertEqual(len(messages),5)
                self.assertEqual({prepare(db,dict(m),date.today())["recipient"] for m in messages},set(addresses))
            self.assertIsNone(one(db,"select 1 from contact where supplier='T-MIN-A'"))
            db.execute("insert into contact(supplier,email) values('T-MIN-B',?)",(addresses[-1],))
            db.execute("insert into contact(supplier,email) values('T-MIN-A',?)",(addresses[-2],))
            db.execute("""insert into contact_preference(contact_id,gender,remark,mail_enabled)
                           select id,'','',0 from contact where supplier='T-MIN-A'""")
            notify_task(db,DUE,ids[0],"test","T-MIN-A")
            recipients={m["recipient"] for m in db.execute("select recipient from notice where kind=?",(DUE,))}
            self.assertEqual(recipients,set(addresses[:3]))
            for m in messages:
                self.assertEqual(prepare(db,dict(m),date.today()) is not None,m["recipient"] in recipients)

    def test_missing_account_does_not_hide_iqc_candidates_or_allow_dispatch(self):
        from mineral_iqc import _today
        day=_today().isoformat()
        with closing(connect(self.database)) as db, db:
            db.execute("update account set enabled=0 where supplier='T-MIN-A'")
            for i in range(37):
                db.execute("insert into mineral_iqc_candidate values(?,'T-MIN-A','T-MIN-A',?,'code',?)",
                           (day,f"Factory {i}",day))
        item=self.get("/suppliers?by=factory&q=Factory%200").json["items"][0]
        self.assertIn("未找到启用",item["pending"])
        self.assertEqual(len(item["iqc_factories"]),37)
        self.assertNotIn("emails",item)
        self.post("/tasks",{"title":"待核实","suppliers":[{"code":"T-MIN-A","factories":["Factory 0"],
                  "contact":{"name":"T-MIN-A","confirmed":True,"emails":["qa@example.test"]}}]},code=400)

    def test_review_filter_includes_open_disputes(self):
        a,b,c=self.post("/tasks",{"title":"审核台账","suppliers":[{"code":"T-MIN-A","factories":["A","B","C"]}]})["ids"]
        with closing(connect(self.database)) as db, db:
            db.execute("update mineral_task set state='SUBMITTED' where id=?",(a,))
            db.execute("update mineral_task set dispute_state='PENDING' where id=?",(b,))
        for state in ("REVIEW","SUBMITTED"):
            self.assertEqual({r["id"] for r in self.get("/tasks?state="+state).json["items"]},{a,b})

    def test_no_survey_candidates_from_history_or_erp(self):
        from datetime import datetime,timedelta,timezone
        from erp_record_details import store_reference
        old=(datetime.now(timezone.utc)-timedelta(days=370)).isoformat()
        ident=self.issue().split("/")[-1]
        with closing(connect(self.database)) as db, db:
            db.execute("update mineral_task set created=? where id=?",(old,ident))
            db.execute("insert into item(code,description) values('T-MIN-P','Demo')")
            db.execute("insert into relation(item,supplier,mpn,brand,active,exempt) values('T-MIN-P','T-MIN-A','model','brand',1,'')")
            source={"item":"T-MIN-P","supplier":"T-MIN-A","mpn":"model","brand":"brand","active":True,
                    "details":{"manufacturer_code":"MC","model_code":"123","model_id":"ID1"}}
            maker={"item":"T-MIN-P","manufacturer_code":"MC","model_code":"123","manufacturer_name":"Actual Factory","active":True,"model_id":"ID1"}
            store_reference(db,"sources",["T-MIN-P","T-MIN-A","model","brand"],source)
            store_reference(db,"manufacturers",["T-MIN-P","MC","123"],maker)
        result=self.get("/suppliers?by=factory&q=actual").get_json()["items"]
        self.assertEqual(result,[])
        self.assertEqual(self.get("/suppliers?by=factory&q=model").get_json()["items"],[])
        with closing(connect(self.database)) as db, db:
            store_reference(db,"manufacturers",["T-MIN-P","MC","123"],{**maker,"model_id":"different"})
        self.assertEqual(self.get("/suppliers?by=factory&q=actual").get_json()["items"],[])

    def test_returned_task_requires_changed_response_or_note_and_records_batch_note(self):
        s="T-MIN-A"
        ids=self.post("/tasks",{"title":"复核","suppliers":[{"code":s,"factories":["A","B","C"]}]})["ids"]
        paths=["/tasks/"+ident for ident in ids]
        self.reference("Q1","Conformant")
        def batch(selected,code=200,note=""):
            return self.post("/tasks/batch-submit",{"ids":selected,"note":note},actor=s,code=code)
        for path,factory in zip(paths,"ABC"):
            self.pair(path,factory)
        batch(ids[:2])
        for path in paths[:2]:self.legacy_review(path)
        for path in paths[:2]:self.post(path+"/decision",{"action":"return","note":"请核对最新联络记录"})
        self.assertEqual(self.post(paths[0]+"/decision",{"action":"submit","note":"   "},actor=s,code=400)["error"].split(" 的资料")[0],"A")
        self.get(paths[0],actor="T-MIN-B",code=404)
        self.post(paths[0]+"/decision",{"action":"submit","note":"改了"},actor="T-MIN-B",code=404)
        self.assertTrue(self.report(paths[0],"CMRT",b"CMRT",factory="A")["duplicate"])
        self.report(paths[0],"CMRT",b"updated",factory="A")
        self.assertTrue(self.get(paths[0],actor=s).json["can_submit"])
        self.report(paths[0],"CMRT",b"CMRT",factory="A")
        self.assertTrue(self.get(paths[0],actor=s).json["can_submit_with_note"])
        batch(ids,400)
        self.assertEqual(self.get(paths[2]).json["state"],"OPEN")
        self.report(paths[0],"CMRT",b"new evidence",factory="A")
        self.assertTrue(self.get(paths[0],actor=s).json["can_submit"])
        note="已电话复核，原厂将于周五回复。"
        batch(ids,200,note)
        self.assertEqual({r["id"]:r["correction_note"] for r in self.get("/tasks").json["items"]},
                         {ids[0]:note,ids[1]:note,ids[2]:None})
        for i in (0,1):
            detail=self.get(paths[i],actor=s).json
            self.assertTrue(any(e["action"]=="整改资料复验后送审" and e["note"]==note for e in detail["history"]))
            self.assertFalse(any("指纹" in e["action"] for e in detail["history"]))
        workbook=load_workbook(io.BytesIO(self.get("/export.xlsx").data),read_only=True)
        try:
            values=list(workbook.active.values)
            self.assertIn("最近整改说明",values[0])
            self.assertEqual(sum(dict(zip(values[0],r)).get("最近整改说明")==note for r in values[1:]),2)
        finally:
            workbook.close()
        self.legacy_review(paths[0])
        self.post(paths[0]+"/decision",{"action":"return","note":"请说明时间"})
        self.assertTrue(self.get(paths[0],actor=s).json["needs_correction_note"])
        self.post(paths[0]+"/decision",{"action":"submit","note":"今天已重查"},actor=s)

    def test_iqc_import_revalidates_delivery_identity_and_template_at_issue(self):
        import mineral_survey
        request={"title":"IQC","template_ids":{},"suppliers":[{"code":"T-MIN-A","iqc_name":"T-MIN-A","factories":["M"]}]}
        self.post("/tasks",request,code=400)
        with closing(connect(self.database)) as db,db:
            db.execute("insert into mineral_iqc_candidate values(?,'T-MIN-A','T-MIN-A','M','code','sync')",
                       (mineral_survey._today().isoformat(),))
        self.post("/tasks",{**request,"template_ids":{"CMRT":"stale"}},code=400)
        request["suppliers"][0]["iqc_name"]="Other company"
        self.post("/tasks",request,code=400)
        request["suppliers"][0]["iqc_name"]="T-MIN-A"
        self.assertEqual(self.post("/tasks",request)["count"],1)
        with closing(connect(self.database)) as db,db:
            db.execute("update supplier_master set name='Changed' where code='T-MIN-A'")
        self.post("/tasks",request,code=400)

    def test_missing_factory_requires_manual_input_and_exact_live_recipient(self):
        import mineral_iqc as iqc
        from mineral_resources import iqc_recipients
        day=iqc._today()
        with closing(connect(self.database)) as db,db:
            raw=dict(source="query_iqc",structuredContent=[
                {"供应商代码":"T-MIN-A","供应商名称":"T-MIN-A","厂家":"","送检时间":str(day)}])
            iqc.synchronize(db,day,raw,preview=False)
            item=iqc_recipients(db,["T-MIN-A"],day)["T-MIN-A"]
            self.assertEqual(item["iqc_factories"],[])
            self.assertFalse(item["pending"])
        entry={"code":"T-MIN-A","iqc_name":"T-MIN-A","factories":[]}
        request={"title":"IQC","suppliers":[entry]}
        self.post("/tasks",request,code=400)
        entry["factories"]=["手工核实原厂"]
        self.assertEqual(self.post("/tasks",request)["count"],1)
        with closing(connect(self.database)) as db,db:
            db.execute("update supplier_master set active=0 where code='T-MIN-A'")
        self.post("/tasks",request,code=400)
        with closing(connect(self.database)) as db,db:
            db.execute("update supplier_master set active=1,name='Other' where code='T-MIN-A'")
        self.post("/tasks",request,code=400)

    def test_withdraw_current_list_pauses_cmrt_until_replacement(self):
        doc=self.reference("Current","Conformant")["id"]
        path=self.issue()
        for maker in ("M","N"):self.pair(path,maker)
        self.assertTrue(self.get(path,actor="T-MIN-A").json["can_submit"])
        self.post("/resources/"+doc+"/retire",{"withdraw_current":True})
        self.assertFalse(self.get(path,actor="T-MIN-A").json["can_submit"])
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A",code=400)
        self.assertEqual(self.get(path+"/resources-index",actor="T-MIN-A").json["items"],[])
        self.get(path+"/resources.zip",actor="T-MIN-A",code=400)
        self.reference("Replacement","Conformant")
        self.assertTrue(self.get(path,actor="T-MIN-A").json["can_submit"])

    def test_supplier_live_download_uses_parallel_versions_and_rechecks_list(self):
        old=self.reference("old","Conformant")["id"]
        path=self.issue()
        self.get(path+"/resources.zip",actor="T-MIN-A")
        new=self.reference("new","Active")["id"]
        url="/resources/activation"
        self.post(url,{"active":True,"ids":[old]},actor="T-MIN-A",code=403)
        self.post(url,{"active":True,"ids":[old]})
        files=self.get("/resources-index",actor="T-MIN-B").json["items"]
        self.assertEqual({i["id"] for i in files},{old,new})
        for endpoint in (path+"/resources.zip","/resources.zip"):
            reply=self.get(endpoint,actor="T-MIN-A")
            self.assertTrue(reply.cache_control.no_store)
            with ZipFile(io.BytesIO(reply.data)) as archive:
                self.assertEqual(set(archive.namelist()),{"RMAP/list.xlsx","RMAP/RMAP-old-list.xlsx"})
                self.assertEqual(archive.read("RMAP/list.xlsx"),b"Active")
        self.post(url,{"active":False,"ids":[new]},code=400)
        self.assertEqual(self.get(path+"/resources-index",actor="T-MIN-A").json["items"],files)
        self.post(url,{"active":False,"ids":[new],"confirm_list":True})
        self.assertEqual([r["id"] for r in self.get("/resources-index",actor="T-MIN-B").json["items"]],[old])
        from mineral_survey import _ref
        with closing(connect(self.database)) as db:
            self.assertEqual(_ref(db),({"CID000001":"Conformant"},"old"))
        self.post(url,{"active":False,"ids":[old,"missing"],"confirm_list":True},code=400)
        self.assertEqual(len(self.get("/resources-index",actor="T-MIN-B").json["items"]),1)

    def test_parallel_template_versions_are_checked_before_issuing(self):
        with patch("mineral_survey.validate_template"):
            ids=[self.post("/resources",{"kind":"CMRT","version":v,"keep_active":"1",
                    "file":(io.BytesIO(v.encode()),"template.xlsx")},form=True)["id"] for v in ("V1","V2")]
        docs=self.get("/resources").json
        self.assertIn("V2 或 V1",docs["defaults"]["requirements"])
        request={"title":"调查","suppliers":[{"code":"T-MIN-A","factories":["M"]}]}
        self.post("/tasks",{**request,"template_ids":{"CMRT":ids[1]}},code=400)
        self.post("/tasks",{**request,"template_ids":{"CMRT":ids[::-1]}})

    def test_invalid_resource_is_not_served_in_zip_or_individual_download(self):
        doc=self.reference("Q1","Conformant")["id"]
        path=self.issue()
        with closing(connect(self.database)) as db,db:
            db.execute("update mineral_blob set data=? where sha=(select sha from mineral_file where id=?)",
                       (b"incomplete",doc))
        for url in (path+"/resources.zip","/files/"+doc):
            response=self.get(url,actor="T-MIN-A",code=400)
            self.assertIn("校验失败",response.json["error"])
            self.assertNotIn("Content-Disposition",response.headers)
        self.assertFalse(any(e["action"]=="下载整套调查资料" for e in self.get(path).json["history"]))

    def test_same_template_names_download_with_distinct_employee_names(self):
        with patch("mineral_survey.validate_template"):
            for kind,version in (("CMRT","6.6"),("EMRT","2.1")):
                self.post("/resources",{"kind":kind,"version":version,
                          "file":(io.BytesIO(kind.encode()),"template.xlsx")},form=True)
        path=self.issue()
        docs=self.get(path+"/resources-index").json["items"]
        self.assertEqual({d["download_name"] for d in docs},
                         {"CMRT-6.6-template.xlsx","EMRT-2.1-template.xlsx"})
        for doc in docs:
            url="/files/"+doc["id"]+"?named=1"
            response=self.get(url)
            self.assertIn(doc["download_name"],response.headers["Content-Disposition"])
            self.assertEqual(response.data,doc["kind"].encode())
            original=self.get(url,actor="T-MIN-A")
            self.assertIn("filename=template.xlsx",original.headers["Content-Disposition"])

    def test_old_task_can_audit_original_but_always_downloads_current_set(self):
        old=self.reference("Q1","Conformant")["id"]
        path=self.issue()
        new=self.reference("Q2","Active")["id"]
        self.post("/resources/"+old+"/retire",{},actor="min-read",code=403)
        self.post("/resources/"+new+"/retire",{},code=409)
        for _ in range(2):self.post("/resources/"+old+"/retire",{})
        self.assertEqual(self.get("/files/"+old,actor="T-MIN-A").data,b"Conformant")
        self.get("/files/"+old,actor="T-MIN-B",code=404)
        files=self.get(path+"/resources-index",actor="T-MIN-A").json["items"]
        self.assertEqual(files,[{"id":new,"kind":"RMAP","version":"Q2","filename":"list.xlsx"}])
        self.get(path+"/resources-index",actor="T-MIN-B",code=404)
        res=self.clients["T-MIN-A"].get(self.base+path+"/resources.zip",headers={"Range":"bytes=0-1"})
        self.assertEqual(res.status_code,200)
        self.assertEqual(res.mimetype,"application/zip")
        self.assertEqual(res.content_length,len(res.data))
        with ZipFile(io.BytesIO(res.data)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist(),["RMAP/list.xlsx"])
            self.assertEqual(archive.read("RMAP/list.xlsx"),b"Active")

    def test_legacy_return_and_concurrent_retry_are_scoped_to_one_round(self):
        s="T-MIN-A"
        path=self.issue()
        ident=path.split("/")[-1]
        self.reference("Q1","Conformant")
        for name in ("M","N"):
            self.pair(path,name)
        self.post(path+"/decision",{"action":"submit"},actor=s)
        self.legacy_review(path)
        self.post(path+"/decision",{"action":"return","note":"补充来源"},actor="min-review")
        with closing(connect(self.database)) as db,db:
            db.execute("delete from mineral_event where task=? and action='退回资料指纹'",(ident,))
        self.post(path+"/decision",{"action":"submit"},actor=s,code=400)
        self.report(path,"CMRT",b"new")
        self.assertTrue(self.get(path,actor=s).json["can_submit"])
        clients=[self.app.test_client(),self.app.test_client()]
        for client in clients:sign_in_fixture(client,self.database,s)
        barrier=Barrier(2)
        def submit(client):
            barrier.wait(8)
            return client.post(self.base+path+"/decision",headers=HEADERS,json={"action":"submit"}).status_code
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(submit,clients)),[200,400])
        detail=self.get(path).json
        self.assertEqual(sum(e["action"]=="整改资料复验后送审" for e in detail["history"]),1)

    def test_supplier_isolation_and_versioned_review(self):
        path=self.issue()
        supplier_view=self.get(path,actor="T-MIN-A").get_json()
        self.assertNotIn("creator",supplier_view)
        self.assertIsNone(supplier_view["history"][0]["actor"])
        staff_view=self.get(path).get_json()
        self.assertEqual(staff_view["history"][0]["actor"],staff_view["creator"])
        self.get(path,actor="T-MIN-B",code=404)
        self.assertEqual(self.get("/tasks",actor="T-MIN-B").get_json()["total"],0)
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A",code=400)
        self.reference("Q1","Conformant")
        first=self.report(path,"CMRT")
        alt=self.report(path,"CMRT",b"corrected","revised.xlsx")
        self.assertNotEqual(first["id"],alt["id"])
        self.get("/files/"+first["id"],actor="T-MIN-B",code=404)
        self.assertEqual(self.get("/files/"+alt["id"],actor="T-MIN-A").data,b"corrected")
        self.report(path,"EMRT")
        self.pair(path,"N")
        task=self.get(path,actor="T-MIN-A").get_json()
        self.assertTrue(task["can_submit"])
        self.assertNotIn("archive",task["factories"][0])
        self.assertTrue(all("rows" not in r and "list_version" not in r for r in task["factories"][0]["reports"]))
        self.assertNotIn("rows",first)
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A")
        self.legacy_review(path)
        self.post(path+"/decision",{"action":"return","note":"请补件"})
        same=self.report(path,"CMRT",b"corrected","revised.xlsx")
        self.assertTrue(same["duplicate"])
        self.assertFalse(self.get(path,actor="T-MIN-A").json["can_submit"])
        self.report(path,"CMRT",b"new revision","after-review.xlsx")
        self.assertEqual(self.get(path).get_json()["state"],"REMEDIATION")
        self.assertTrue(self.get(path,actor="T-MIN-A").json["can_submit"])
        self.report(path,"EMRT",b"second revision","after-review-emrt.xlsx")
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A")
        self.assertEqual(self.get(path).get_json()["state"],"COMPLETE")
        self.post(path+"/decision",{"action":"approve"},code=400)
        self.assertEqual(self.get(path).get_json()["state"],"COMPLETE")
        impact=self.reference("Q2","Non-Conformant")["impact"]
        self.assertEqual(impact, {"reports":2,"suppliers":1,"factories":2})
        self.assertEqual(self.get(path).get_json()["state"],"REMEDIATION")
        self.post(path+"/unavailable",{"factory":"M","reason":"联系不上"},actor="T-MIN-A",form=True,code=400)
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A",code=400)
        self.post(path+"/dispute",{"note":"厂商名称有变","file":(io.BytesIO(b"proof"),"support.pdf")},
                  actor="T-MIN-A",form=True)
        self.post(path+"/decision",{"action":"accept_dispute","note":"已核实证明"})
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A")
        self.post(path+"/decision",{"action":"approve"})
        self.assertEqual(self.get(path).get_json()["state"],"COMPLETE")
        self.assertEqual(self.get("/export.xlsx?mode=detail").data[:2],b"PK")
        self.get("/export.xlsx",actor="T-MIN-A",code=403)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from task")["n"],0)
            self.assertEqual(one(db,"select count(*) n from material")["n"],0)

    def test_batch_atomicity_and_reference_access(self):
        self.post("/tasks",{"title":"批量","suppliers":[{"code":"T-MIN-A"},{"code":"missing"}]},code=400)
        self.assertEqual(self.get("/tasks").get_json()["total"],0)
        path=self.issue()
        old=self.reference("Q1","Conformant")["id"]
        new=self.reference("Q2","Non-Conformant")["id"]
        self.assertEqual(self.get("/files/"+new,actor="T-MIN-A").data,b"Non-Conformant")
        self.assertEqual(self.get("/files/"+old,actor="T-MIN-A").data,b"Conformant")
        self.get("/files/"+old,actor="T-MIN-B",code=404)
        self.assertEqual(self.get(path+"/resources.zip",actor="T-MIN-A").data[:2],b"PK")
        self.get(path+"/resources.zip",actor="T-MIN-B",code=404)
        history=self.get(path).get_json()["history"]
        self.assertTrue(any(r["action"]=="下载整套调查资料" for r in history))

    def test_draft_hidden_until_submission_and_supplier_only_removal(self):
        path=self.issue()
        actor="T-MIN-A"
        initial=self.get(path).json
        first=self.report(path,"CMRT",b"mistake","private-draft.xlsx")
        url="/files/"+first["id"]
        for role in ("min-review","min-read","T-MIN-B"):
            self.get(url,actor=role,code=404)
            self.assertEqual(self.clients[role].head(self.base+url).status_code,404)
        self.assertEqual(self.clients[actor].head(self.base+url).status_code,200)
        self.assertEqual(self.get(url,actor=actor).data,b"mistake")
        self.post(path+"/unavailable",{"factory":"M","reason":"联系不上"},actor=actor,form=True,code=400)
        self.post(path+"/decision",{"action":"submit"},actor=actor,code=400)
        self.assertEqual(self.get(path).json,initial)
        factory=self.get(path,actor=actor).json["factories"][0]
        self.assertTrue(factory["reports"][0]["can_remove"])
        self.assertFalse(factory["reports"][0]["can_restore"])
        self.assertNotIn("archive",factory)
        remove=path+"/remove-report"
        self.post(remove,{"file_id":first["id"]},actor="T-MIN-B",code=404)
        self.post(remove,{"file_id":first["id"]},code=403)
        self.post(remove,{"file_id":first["id"]},actor=actor)
        self.post(remove,{"file_id":first["id"]},actor=actor,code=400)
        self.get(url,actor=actor,code=404)
        self.assertEqual(self.get(path,actor=actor).json["factories"][0]["reports"],[])
        self.assertEqual(self.get(path).json,initial)
        self.assertEqual(self.get("/suppliers?q=%25").get_json()["items"],[])
        self.assertEqual(self.get("/tasks?q=_").get_json()["total"],0)

    def test_supplier_progress_and_correction_delete_preserve_submission(self):
        actor="T-MIN-A"
        self.reference("Q1","Conformant")
        path="/tasks/"+self.post("/tasks",{"title":"复核","suppliers":[{"code":actor,"factories":["M"]}]})["ids"][0]
        self.report(path,"EMRT")
        original=self.unlisted_report(path)
        with patch("mineral_survey.parse_report",return_value=[
                {"cid":"CID000002","name":"Outside","status":"","metal":"Gold","country":"CN"},
                {"cid":"CID000003","name":"Other","status":"","metal":"Tin","country":"CN"}]):
            extra=self.post(path+"/upload",{"factory":"M","kind":"CMRT","mode":"append",
                "file":(io.BytesIO(b"second"),"second.xlsx")},actor=actor,form=True)["id"]
        listing=self.get("/tasks?state=PENDING&q=M",actor=actor).json
        self.assertEqual(listing["state_counts"],{"all":1,"PENDING":1,"OPEN":1})
        row,=listing["items"]
        self.assertEqual(row["report_counts"],{"CMRT":2,"EMRT":1})
        self.assertEqual(row["unlisted_count"],2)
        self.assertNotIn("CID000",str(row))
        self.assertNotIn("report_counts",self.get("/tasks").json["items"][0])
        self.assertEqual(self.get("/tasks",actor="T-MIN-B").json["state_counts"]["all"],0)
        self.post(path+"/remove-report",{"file_id":extra,"mode":"delete"},actor=actor)
        self.assertEqual(self.get("/tasks",actor=actor).json["items"][0]["unlisted_count"],1)
        self.save_plan(path,original,"已通知采购团队更换冶炼厂并在完成后提交新版报告。")
        self.assertEqual(self.get("/tasks",actor=actor).json["items"][0]["unlisted_count"],0)
        self.post(path+"/decision",{"action":"submit"},actor=actor)
        detach={"file_id":original,"mode":"detach"}
        self.post(path+"/remove-report",detach,actor=actor,code=400)
        self.post(path+"/decision",{"action":"return","note":"请更换来源"})
        self.post(path+"/remove-report",detach,actor="T-MIN-B",code=404)
        self.post(path+"/remove-report",detach,actor=actor)
        self.assertEqual(self.get("/files/"+original).data,b"unknown")
        self.get("/files/"+original,actor=actor,code=404)
        self.assertEqual(self.get(path,actor=actor).json["remaining"],1)
        self.post(path+"/decision",{"action":"submit"},actor=actor,code=400)
        self.report(path,"CMRT",b"revised")
        self.post(path+"/decision",{"action":"submit"},actor=actor)
        self.assertEqual(self.get(path+"/submission-history").json["total"],4)

    def test_review_and_export_keep_last_submission_until_correction_submitted(self):
        path=self.issue()
        actor="T-MIN-A"
        def exported():
            book=load_workbook(io.BytesIO(self.get("/export.xlsx?mode=detail").data),read_only=True)
            try:
                values=list(book.active.values)
                return [dict(zip(values[0],r))["报告"] for r in values[1:]]
            finally:
                book.close()
        self.reference("Q1","Conformant")
        cmrt,emrt=self.pair(path,"M")
        self.pair(path,"N")
        self.assertEqual(exported(),[])
        self.post(path+"/decision",{"action":"submit"},actor=actor)
        self.assertEqual(len(exported()),4)
        self.legacy_review(path)
        self.post(path+"/decision",{"action":"return","note":"核对原厂"},actor="min-review")
        published=self.get(path).json
        self.post(path+"/remove-report",{"file_id":cmrt},actor=actor,code=400)
        previous=self.report(path,"CMRT",b"incorrect","wrong.xlsx")
        draft=self.report(path,"CMRT",b"replaced","new.xlsx")
        self.assertTrue(draft["can_restore"])
        self.assertEqual(self.get(path).json,published)
        self.get("/files/"+draft["id"],code=404)
        self.get("/files/"+previous["id"],code=404)
        self.assertEqual(self.get("/files/"+cmrt).data,b"CMRT")
        self.assertNotIn("new.xlsx",exported())
        undo=self.post(path+"/remove-report",{"file_id":draft["id"]},actor=actor)
        self.assertEqual(undo["restored_id"],cmrt)
        self.assertTrue(self.get(path,actor=actor).json["needs_correction_note"])
        self.assertEqual(self.get(path).json,published)
        self.get("/files/"+draft["id"],actor=actor,code=404)
        new_id=self.report(path,"CMRT",b"corrected","fixed.xlsx")["id"]
        self.post(path+"/decision",{"action":"submit"},actor=actor)
        self.assertEqual(self.get("/files/"+new_id).data,b"corrected")
        self.get("/files/"+cmrt,code=404)
        self.get("/files/"+emrt)
        self.assertEqual(exported().count("fixed.xlsx"),1)
        factory=self.get(path).json["factories"][0]
        self.assertNotIn("archive",factory)
        self.assertEqual({f["id"] for f in factory["reports"]},{new_id,emrt})
        self.assertNotIn("wrong.xlsx",str(self.get(path).json))

    def test_recalculate_draft_privately_and_undo_uses_current_list(self):
        path=self.issue()
        actor="T-MIN-A"
        self.reference("Q1","Conformant")
        original=self.report(path,"CMRT",b"version one")
        newer=self.report(path,"CMRT",b"version two")
        self.reference("Q2","Non-Conformant")
        self.post(path+"/remove-report",{"file_id":newer["id"]},actor=actor)
        restored=self.get(path,actor=actor).json["factories"][0]["reports"][0]
        self.assertEqual(restored["id"],original["id"])
        self.assertNotIn("list_version",restored)
        self.assertNotIn("rows",restored)
        self.assertTrue(self.get(path,actor=actor).json["bad_count"])
        self.assertEqual(self.get(path).json["state"],"OPEN")
        self.assertEqual(self.get(path).json["bad_count"],0)
        self.assertFalse(any(e["action"]=="生成整改要求" for e in self.get(path).json["history"]))

    def test_only_new_noncompliant_cids_notify_and_preserve_return_reason(self):
        actor="T-MIN-A"
        path=self.issue()
        self.reference("Q1","Conformant")
        self.pair(path,"M")
        self.pair(path,"N")
        self.post(path+"/decision",{"action":"submit"},actor=actor)
        self.legacy_review(path)
        self.post(path+"/decision",{"action":"return","note":"核对 M 原厂"},actor="min-review")
        initial=self.get(path).json
        self.reference("Q2","Non-Conformant")
        staff=self.get(path).json
        self.assertEqual(staff["correction_due"],initial["correction_due"])
        events=[e for e in staff["history"] if e["action"]=="生成整改要求"]
        self.assertEqual(len(events),1)
        self.assertIn("核对 M 原厂",events[0]["note"])
        self.assertTrue(self.get(path,actor=actor).json["needs_correction_note"])
        self.post(path+"/dispute",{"note":"已核实","file":(io.BytesIO(b"proof"),"proof.pdf")},actor=actor,form=True)
        self.reference("Q3","Non-Conformant")
        self.assertEqual(self.get(path).json["dispute"]["state"],"PENDING")
        self.assertEqual(self.get("/tasks?state=PENDING",actor=actor).json["total"],0)
        self.assertEqual(sum(e["action"]=="生成整改要求" for e in self.get(path).json["history"]),1)

    def test_old_submitted_emrt_ignores_list_without_side_effects(self):
        actor="T-MIN-A"
        path=self.issue()
        self.reference("Q1","Conformant")
        _,emrt=self.pair(path,"M")
        self.pair(path,"N")
        self.post(path+"/decision",{"action":"submit"},actor=actor)
        legacy=json.dumps([{"cid":"CID000001","status":"","verdict":"not_applicable","list_version":""}])
        with closing(connect(self.database)) as db,db:
            db.execute("update mineral_file set list_version='',evaluated=? where id=?",(legacy,emrt))
        view=self.get(path).json
        report=next(r for r in view["factories"][0]["reports"] if r["id"]==emrt)
        self.assertEqual(report["list_version"],"")
        self.assertEqual(report["rows"][0]["verdict"],"not_applicable")
        self.assertEqual(view["state"],"COMPLETE")
        self.assertFalse(any(e["action"]=="生成整改要求" for e in view["history"]))
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select evaluated from mineral_file where id=?",emrt)["evaluated"],legacy)

    def test_upgrade_only_publishes_proven_active_submissions(self):
        from database import migrate,postgres
        from pathlib import Path
        self.reference("Q1","Conformant")
        a,b,c=self.post("/tasks",{"title":"升级","suppliers":[{"code":"T-MIN-A","factories":["A","B","C"]}]})["ids"]
        self.pair("/tasks/"+a,"A")
        self.report("/tasks/"+b,"CMRT",b"discarded",factory="B")
        confirmed=self.pair("/tasks/"+b,"B")
        _,unchanged=self.pair("/tasks/"+c,"C")
        self.post("/tasks/batch-submit",{"ids":[b,c]},actor="T-MIN-A")
        self.legacy_review("/tasks/"+c)
        self.post("/tasks/"+c+"/decision",{"action":"return","note":"更新 CMRT"})
        self.report("/tasks/"+c,"CMRT",b"new draft",factory="C")
        with closing(connect(self.database)) as db,db:
            db.execute("delete from workbench_migration where name='mineral_submitted_reports_v1'")
            db.execute("update mineral_file set submitted=0,replaces=''")
            for _ in range(2):
                if postgres(self.database):
                    sql_path=Path(__file__).resolve().parents[1]/"deploy"/"mineral_submissions.sql"
                    for statement in sql_path.read_text(encoding="utf8").split(";"):
                        if statement.strip():
                            db.execute(statement)
                else:
                    migrate(db,False)
                self.assertEqual({r["id"] for r in db.execute("select id from mineral_file where submitted=1")},
                                 {*confirmed,unchanged})
