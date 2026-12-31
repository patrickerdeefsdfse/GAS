import base64
from io import BytesIO
import secrets
from contextlib import closing
from datetime import date,timedelta
from unittest.mock import patch
from openpyxl import load_workbook

from app import account,app_for
from core import connect,generate_reminders,one,rows
from test_workflows import DatabaseCase,HEADERS,sign_in_fixture


class FeedbackPortalTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict("os.environ",{"ENV_AUTH_MODE":"iam_supplier","ENV_HTTPS":"0","ENV_IAM_ADMIN_NAMES":"qa-admin","ENV_ERP_V1_AUTH":"session"}):
            self.app=app_for(self.database)
        self.env=patch.dict("os.environ",{"ENV_IAM_ADMIN_NAMES":"qa-admin"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.password=secrets.token_urlsafe(18)
        with closing(connect(self.database)) as db, db:
            account(db,"qa-erp",self.password,"integration")
            account(db,"iam:qa-admin",self.password,"reviewer")
            account(db,"iam:qa-reviewer",self.password,"reviewer")
            account(db,"iam:qa-reader",self.password,"reader")
        self.admin=self.employee("qa-admin")
        self.reviewer=self.employee("qa-reviewer")
        self.erp=self.app.test_client()
        self.post(self.erp,"/api/login",{"name":"qa-erp","password":self.password})
        vendors=[{"code":code,"name":"Synthetic "+code,"address":"","active":True} for code in ("QA-V1","QA-V2")]
        self.batch("suppliers","vendors",*vendors)
        for code in ("QA-V1","QA-V2"):
            with closing(connect(self.database)) as db, db:
                account(db,code,self.password,"supplier",code)
        self.v1=self.supplier("QA-V1")
        self.v2=self.supplier("QA-V2")

    def employee(self,username):
        client=self.app.test_client()
        sign_in_fixture(client,self.database,"iam:"+username)
        return client

    def supplier(self,code):
        client=self.app.test_client()
        self.post(client,"/api/login",{"name":code,"password":self.password,"entry":"supplier"})
        return client

    def test_mes_pcn_only_employees_can_query(self):
        path="/api/mes/pcn"
        self.assertEqual(self.app.test_client().get(path).status_code,401)
        for outsider in (self.v1,self.erp):
            self.assertEqual(outsider.get(path).status_code,403)
        for employee in (self.employee("qa-reader"),self.reviewer):
            response=employee.get(path,query_string={"code":"QA-ABSENT"})
            self.assertEqual(response.status_code,200)
            self.assertEqual((response.json["records"],response.json["pcn_count"],response.json["total"]),([],0,0))
        for invalid in ({"page":"0"},{"page":"1.5"},{"page":"9"*20},{"query":"a"*257}):
            self.assertEqual(self.reviewer.get(path,query_string=invalid).status_code,400)

    def test_survey_return_only_needs_a_note_and_preserves_corrections(self):
        self.post(self.reviewer,"/api/admin/survey",{"title":"QA","prompt":"请反馈",
                  "suppliers":["QA-V1"],"due":date.today().isoformat()})
        task=self.v1.get("/api/overview").json["tasks"][0]["id"]
        detail=lambda: self.v1.get(f"/api/tasks/{task}").json
        self.post(self.v1,"/api/action/receive",{"task":task})
        self.post(self.v1,"/api/action/survey_reply",{"task_id":task,"response":"初次"})
        ref={"task_id":task,"expected_round":detail()["review_stage"]["round_token"]}
        self.post(self.reviewer,"/api/reviews/start",ref)
        action="/api/admin/survey_review"
        for invalid in ("   ","字"*2001):
            self.post(self.reviewer,action,{**ref,"approve":False,"reason":invalid},400)
        self.post(self.admin,action,{**ref,"approve":False,"reason":"其他审核人"},400)
        self.post(self.reviewer,action,{**ref,"approve":False,"reason":"错误轮次","expected_round":"old"},400)
        self.assertIsNone(detail()["rectification"])
        note="请补充客户要求的证明材料。"
        self.post(self.reviewer,action,{**ref,"approve":False,"reason":" "+note+" "})
        returned=detail()
        self.assertEqual(returned["task"]["review_note"],note)
        self.assertEqual(returned["flow_records"][-1]["note"],note)
        case=returned["rectification"]
        self.assertEqual((case["target"],case["category"],case["checklist"]),("","",[note]))
        response={"task_id":task,"response":"已补充"}
        self.post(self.v1,"/api/action/survey_reply",response,400)
        self.post(self.v1,"/api/action/survey_reply",{**response,"correction_note":"核对完成"})
        updated=detail()
        self.assertEqual(updated["rectification"]["differences"],
                         [{"field":"调查反馈","before":"初次","after":"已补充"}])
        self.post(self.reviewer,action,{"task_id":task,"approve":True,
                                        "expected_round":updated["review_stage"]["round_token"]})
        self.assertEqual(detail()["task"]["state"],"CLOSED")

    def post(self,client,path,data,status=200):
        reply=client.post(path,json=data,headers=HEADERS)
        self.assertEqual(reply.status_code,status,reply.get_json())
        return reply.get_json()

    def batch(self,kind,ident,*records,client=None,code=200):
        return self.post(client or self.erp,"/api/erp/v1/batches/"+kind,
                         {"batch_id":ident,"records":list(records)},code)["DATA"]

    def task_chain(self):
        self.batch("items","items",{"item":"QA-P","description":"Synthetic part"})
        base={"item":"QA-P","brand":"M-1","mpn":"MD-1"}
        a,b={**base,"supplier":"QA-V1"},{**base,"supplier":"QA-V2"}
        self.batch("sources","relationships",{**a,"active":True},{**b,"active":False})
        a={**a,"event_id":"evt-1","order_no":"PO-01","line":"001"}
        b={**b,"event_id":"evt-2","order_no":"PO-01","line":"002"}
        return a,b

    def test_erp_rows_preserve_variant_and_replay_without_duplicate_tasks(self):
        a,b=self.task_chain()
        self.batch("orders","attempt",a,client=self.reviewer,code=403)
        invalid={**a,"item":"not-synced"}
        result=self.batch("orders","events",a,a,b,invalid)
        self.assertEqual(result["status"],"PARTIAL")
        one_task,repeat,skipped,bad=result["rows"]
        self.assertEqual(one_task["task"],repeat["task"])
        self.assertEqual((skipped["status"],bad["status"]),("SKIPPED","ERROR"))
        self.assertEqual(self.batch("orders","events",a,a,b,invalid),result)
        self.batch("orders","events",b,code=400)
        self.assertEqual(self.erp.get("/api/erp/v1/batches/orders?batch_id=events").json["DATA"],result)
        task_id=one_task["task"]
        task=self.v1.get(f"/api/tasks/{task_id}").json["task"]
        self.assertEqual((task["order_no"],task["line"]),("PO-01","001"))
        self.assertEqual(date.fromisoformat(task["due"])-date.fromisoformat(task["issued"]),timedelta(days=30))
        self.assertEqual(self.v2.get(f"/api/tasks/{task_id}/download").status_code,404)
        status=self.erp.get("/api/erp/v1/certifications?item=QA-P&supplier=QA-V1").json["DATA"]["sources"][0]
        self.assertEqual((status["task_id"],status["workflow_state"],status["certification_state"]),
                         (task_id,"AWAITING_RECEIPT","NEEDS_REVIEW"))
        self.assertEqual(self.erp.post("/api/erp/FLOW",json={},headers=HEADERS).status_code,404)

    def test_erp_order_waits_for_its_exact_source_and_replays_original_receipts(self):
        order, _ = self.task_chain()
        order = {**order,"mpn":"MD-2"}
        early = self.batch("orders","orders-before-source",order)
        self.assertEqual((early["status"],early["rows"][0]["status"]),("ERROR","ERROR"))
        self.assertIn("请先同步",early["rows"][0]["reason"])
        with closing(connect(self.database)) as db:
            self.assertIsNone(one(db,"select 1 from event where id=?",order["event_id"]))
            self.assertIsNone(one(db,"select 1 from order_line where order_no=? and line=?",order["order_no"],order["line"]))
        source = {key:order[key] for key in ("item","supplier","mpn","brand")}
        self.batch("sources","late-source",{**source,"active":True})
        self.assertEqual(self.batch("orders","orders-before-source",order),early)
        applied = self.batch("orders","orders-after-source",order)
        self.assertEqual(applied["rows"][0]["status"],"OPEN")
        self.assertEqual(self.erp.get("/api/erp/v1/batches/orders?batch_id=orders-after-source").json["DATA"],applied)

        self.batch("sources","inactive-source",{**source,"active":False})
        inactive = {**order,"event_id":"evt-inactive-source","line":"004"}
        self.assertEqual(self.batch("orders","orders-inactive-source",inactive)["rows"][0]["status"],"SKIPPED")
        self.batch("sources","exempt-source",{**source,"active":True,"exempt":"批准免触发"})
        exempt = {**order,"event_id":"evt-exempt-source","line":"005"}
        skipped = self.batch("orders","orders-exempt-source",exempt)["rows"][0]
        self.assertEqual((skipped["status"],skipped["reason"]),("SKIPPED","批准免触发"))

        with closing(connect(self.database)) as db, db:
            db.execute("delete from relation where item=? and supplier=? and mpn=? and brand=?",tuple(source.values()))
        replay = self.batch("orders","orders-historical-replay",order)["rows"][0]
        self.assertEqual(replay,applied["rows"][0])

    def test_survey_and_certification_have_supplier_actions_and_employee_review(self):
        a,_=self.task_chain()
        task_id=self.batch("orders","trigger",a)["rows"][0]["task"]
        self.post(self.v1,"/api/action/task_submit",{"task_id":task_id},400)
        self.post(self.v1,"/api/action/receive",{"task":task_id})
        with closing(connect(self.database)) as db, db:
            db.execute("""insert into material(id,supplier,state) values('QA-M','QA-V1','REVIEW')""")
            db.execute("""insert into link(item,material,path,quantity,weight,unit,valid_revision)
                          values('QA-P','QA-M','[]',2,12.5,'g',1)""")
        self.upload_test_weight(task_id, client=self.v1)
        self.assertIn("首单",self.post(self.v1,"/api/action/task_submit",{"task_id":task_id,"response":"Ready"},400)["error"])
        self.post(self.v1,"/api/learning/attend",{})
        self.assertFalse(self.post(self.v1,"/api/learning/quiz",{"answers":[1,1,1]})["passed"])
        self.assertTrue(self.post(self.v1,"/api/learning/quiz",{"answers":[0,1,2]})["passed"])
        self.assertEqual(self.post(self.v1,"/api/action/task_submit",{"task_id":task_id,"response":"Ready"})["state"],"REVIEW")
        data=self.admin.get(f"/api/tasks/{task_id}").json
        self.assertEqual((data["links"][0]["grams"],data["task"]["supplier_feedback"]),(25,"Ready"))
        self.assertEqual(data["item_weight_g"],25)
        self.assertEqual([(r["node"],r["result"]) for r in data["flow_records"]],
                         [("下发任务","发起"),("供应商填写","提交")])
        fix={"target":"物料关联与用量","category":"关联或用量错误","checklist":["核对用量"]}
        self.post(self.reviewer,"/api/admin/task_return",{"task_id":task_id,"reason":"Verify material"},400)
        self.post(self.reviewer,"/api/admin/task_return",{"task_id":task_id,"reason":"Verify material","rectification":fix})
        returned=self.v1.get(f"/api/tasks/{task_id}").json
        self.assertEqual(returned["task"]["review_note"],"Verify material")
        final=returned["flow_records"][-1]
        self.assertEqual((final["node"],final["result"],final["note"]),("环保审核","驳回","Verify material"))
        internal=self.reviewer.get(f"/api/tasks/{task_id}").json["flow_records"]
        self.assertEqual(internal[-1]["actor"],"iam:qa-reviewer")
        self.assertEqual(final,{**internal[-1],"actor":None})
        self.assertEqual(returned["flow_records"][:-1],internal[:-1])

        self.post(self.reviewer,"/api/admin/survey",{"title":"QA investigation","prompt":"Please respond",
                                                   "suppliers":["QA-V2"],"due":date.today().isoformat()})
        survey=self.v2.get("/api/overview").json["tasks"][0]["id"]
        self.assertEqual(self.v1.get(f"/api/tasks/{survey}").status_code,404)
        download=self.v2.get(f"/api/tasks/{survey}/download")
        self.assertEqual(download.status_code,200)
        book=load_workbook(BytesIO(download.data),read_only=True,data_only=True)
        fields=dict(list(book.active.values)[1:])
        book.close()
        self.assertEqual(fields["环保调查主题"],"QA investigation")
        self.assertEqual(fields["调查要求"],"Please respond")
        self.assertTrue({"物料编号","物料描述","品牌","厂家型号"}.isdisjoint(fields))
        download.close()
        activity=self.reviewer.get(f"/api/tasks/{survey}").json["activity"]
        self.assertEqual([row["action"] for row in activity],["下载需求"])
        self.post(self.v2,"/api/action/receive",{"task":survey})
        self.post(self.v2,"/api/action/survey_reply",{"task_id":survey,"response":"Complete"})
        self.post(self.reviewer,"/api/admin/survey_review",{"task_id":survey,"approve":False,"reason":"Check details",
                  "rectification":{**fix,"target":"调查反馈"}})
        self.post(self.v2,"/api/action/survey_reply",{"task_id":survey,"response":"Corrected"},400)
        self.post(self.v2,"/api/action/survey_reply",{"task_id":survey,"response":"Corrected","correction_note":"补充明细"})
        self.post(self.reviewer,"/api/admin/survey_review",{"task_id":survey,"approve":True})
        closed=self.v2.get(f"/api/tasks/{survey}").json
        self.assertEqual(closed["task"]["state"],"CLOSED")
        self.assertIsNone(closed["item_weight_g"])
        self.assertEqual(closed["rectification"]["differences"],[{"field":"调查反馈","before":"Complete","after":"Corrected"}])
        self.assertEqual([(r["node"],r["result"]) for r in closed["flow_records"]],
                         [("下发任务","发起"),("供应商填写","提交"),("环保审核","驳回"),
                          ("供应商填写","提交"),("环保审核","通过")])
        self.assertIsNone(closed["flow_records"][0]["actor"])
        self.assertEqual(closed["flow_records"][1]["actor"],"QA-V2")
        self.assertNotIn("iam:qa-reviewer",str(closed))
        self.assertEqual(closed["flow_records"][2]["note"],"Check details")

    def test_review_can_be_reclaimed_after_original_reviewers_access_changes(self):
        target = "iam:qa-reviewer"
        for role, enabled, older_claim in (("reviewer", False, False),
                                            ("reader", True, True)):
            with self.subTest(role=role, enabled=enabled, older_claim=older_claim):
                self.post(self.admin, "/api/admin/user_role", {"name":target, "role":"reviewer", "enabled":True})
                reviewer = self.employee("qa-reviewer")
                self.post(self.admin, "/api/admin/survey", {"title":"交接演练", "prompt":"请确认",
                          "suppliers":["QA-V2"], "due":date.today().isoformat()})
                task = self.v2.get("/api/overview").json["tasks"][0]["id"]
                self.post(self.v2, "/api/action/receive", {"task":task})
                self.post(self.v2, "/api/action/survey_reply", {"task_id":task, "response":"已核对原件"})
                detail = self.admin.get(f"/api/tasks/{task}").json
                current = {"task_id":task, "expected_round":detail["review_stage"]["round_token"]}
                self.post(reviewer, "/api/reviews/start", current)
                listing=next(r for r in self.v2.get("/api/overview?slim=1").json["tasks"] if r["id"]==task)
                public=self.v2.get(f"/api/tasks/{task}").json
                for record in (listing,public["task"],public["review_stage"]):
                    self.assertIs(record["under_review"],True)
                    self.assertTrue({"reviewer","current_reviewer","reviewer_name","can_reassign"}.isdisjoint(record))
                self.assertEqual(public["review_stage"]["round_token"],current["expected_round"])
                self.post(self.admin, "/api/reviews/start", current, 400)
                if older_claim:
                    # Model assignments left behind before this fix reached existing databases.
                    with closing(connect(self.database)) as db, db:
                        db.execute("update account set role=?,enabled=? where name=?",(role,int(enabled),target))
                else:
                    self.post(self.admin, "/api/admin/user_role", {"name":target, "role":role, "enabled":enabled})
                detail = self.admin.get(f"/api/tasks/{task}").json
                self.assertEqual(detail["review_stage"]["reviewer"], target)
                self.assertTrue(detail["review_stage"]["started_at"])
                self.assertTrue(detail["review_stage"]["can_reassign"])
                self.assertTrue(detail["task"]["can_reassign"])
                self.assertEqual(detail["task"]["survey_response"], "已核对原件")
                self.post(self.v2, "/api/reviews/withdraw", current, 400)
                self.post(self.admin, "/api/admin/survey_review", {**current, "approve":True}, 400)
                self.assertEqual(self.post(self.admin, "/api/reviews/start", current)["reviewer"], "iam:qa-admin")
                self.post(self.admin, "/api/reviews/start", current)
                self.post(self.admin, "/api/admin/survey_review", {**current, "approve":True})
                self.post(self.admin, "/api/admin/survey_review", {**current, "approve":True}, 400)
                self.assertEqual(self.v2.get(f"/api/tasks/{task}").json["task"]["state"], "CLOSED")

    def test_survey_files_are_download_only_and_scoped_to_the_recipients(self):
        content = b"<html><title>Test survey evidence</title></html>"
        submitted = {"title":"Attachment survey","prompt":"Read the files","suppliers":["QA-V2","QA-V2"],
                     "due":date.today().isoformat(),
                     "new_attachments":[{"filename":filename,"data":base64.b64encode(content).decode()}
                                        for filename in ("调查 附件+.html","第二份.7z")]}
        self.post(self.v1,"/api/admin/survey",submitted,403)
        result=self.post(self.employee("qa-reader"),"/api/admin/survey",submitted)
        self.assertEqual(result["task_count"],1)
        self.assertFalse(self.v1.get("/api/overview").json["tasks"])
        target=self.v2.get("/api/overview").json["tasks"][0]["id"]
        attachments=self.v2.get(f"/api/tasks/{target}").json["survey_attachments"]
        self.assertEqual({entry["filename"] for entry in attachments},{"调查 附件+.html","第二份.7z"})
        self.assertEqual(self.reviewer.get(f"/api/tasks/{target}").json["survey_attachments"],attachments)
        for entry in attachments:
            self.assertEqual(entry["size"],len(content))
            with self.v2.get(entry["url"]) as received:
                self.assertEqual(received.status_code,200)
                self.assertEqual(received.data,content)
                self.assertEqual(received.mimetype,"application/octet-stream")
                self.assertTrue(received.headers["Content-Disposition"].startswith("attachment;"))
                self.assertTrue(received.cache_control.no_store)
            self.assertEqual(self.v1.get(entry["url"]).status_code,404)
            self.assertEqual(self.erp.get(entry["url"]).status_code,403)
            with self.employee("qa-reader").get(entry["url"]) as employee_download:
                self.assertEqual(employee_download.data,content)

    def test_survey_reply_files_and_text_remain_task_and_submission_scoped(self):
        def file(name,content):
            return {"filename":name,"data":base64.b64encode(content).decode()}
        issued=file("需求模板.xlsx",b"company original")
        self.post(self.reviewer,"/api/admin/survey",{"title":"逐轮核对","prompt":"回传证明",
                  "suppliers":["QA-V1","QA-V2"],"due":date.today().isoformat(),"new_attachments":[issued]})
        task=self.v2.get("/api/overview").json["tasks"][0]["id"]
        other=self.v1.get("/api/overview").json["tasks"][0]["id"]
        detail=lambda client:client.get(f"/api/tasks/{task}").json
        self.assertEqual(self.v2.get(detail(self.v2)["survey_attachments"][0]["url"]).data,b"company original")
        self.post(self.v2,"/api/action/receive",{"task":task})
        url="/api/action/survey_reply"
        submission={"task_id":task,"attachments":[file("报告 +.pdf",b"first"),file("附表.xlsx",b"sheet")]}
        self.post(self.v1,url,submission,400)
        self.post(self.v2,url,{"task_id":task},400)
        self.post(self.v2,url,{**submission,"attachments":[*submission["attachments"],file("empty.pdf",b"")]},400)
        self.assertEqual(detail(self.v2)["survey_reply_rounds"],[])
        first=self.post(self.v2,url,submission)
        self.assertEqual(first,self.post(self.v2,url,submission))
        files=detail(self.reviewer)["survey_reply_attachments"]
        self.assertEqual(len(files),2)
        link=next(f["url"] for f in files if f["filename"]=="报告 +.pdf")
        self.assertEqual(self.v2.get(link).data,b"first")
        self.assertEqual(self.employee("qa-reader").get(link).data,b"first")
        self.assertEqual(self.erp.get(link).status_code,403)
        self.assertEqual(self.app.test_client().get(link).status_code,401)
        self.assertEqual(self.v1.get(link).status_code,404)
        self.assertEqual(self.v1.get(link.replace(f"/tasks/{task}/",f"/tasks/{other}/")).status_code,404)
        def reject():
            self.post(self.reviewer,"/api/admin/survey_review",{"task_id":task,"approve":False,"reason":"请补正",
                "rectification":{"target":"调查反馈","category":"其他","checklist":["补正"]}})
        reject()
        fixed={"task_id":task,"attachments":[file("报告 +.pdf",b"revised")]}
        self.post(self.v2,url,fixed,400)
        self.post(self.v2,url,{**fixed,"correction_note":"已修正附件"})
        files=detail(self.reviewer)["survey_reply_attachments"]
        self.assertEqual([(f["round"],f["current"]) for f in files],[(2,True),(1,False),(1,False)])
        self.assertEqual(self.reviewer.get(files[0]["url"]).data,b"revised")
        self.assertEqual(self.reviewer.get(link).data,b"first")
        self.assertTrue(any(diff["field"]=="调查反馈附件" for diff in detail(self.reviewer)["rectification"]["differences"]))
        reject()
        self.post(self.v2,url,{"task_id":task,"response":"已核对原件","correction_note":"已补充说明"})
        self.post(self.reviewer,"/api/admin/survey_review",{"task_id":task,"approve":True})
        closed=detail(self.v2)
        self.assertEqual(closed["task"]["state"],"CLOSED")
        self.assertEqual([entry["round"] for entry in closed["survey_reply_rounds"]],[3,2,1])
        self.assertFalse(any(f["current"] for f in closed["survey_reply_attachments"]))
        self.assertEqual(self.v2.get(link).data,b"first")

    def test_invalid_survey_upload_rolls_back_dispatch(self):
        bad={"title":"Attachment rollback","prompt":"Review","suppliers":["QA-V1","QA-V2"],
             "due":date.today().isoformat(),
             "new_attachments":[{"filename":"first.tmp","data":"QQ=="},{"filename":"../second.tmp","data":"Qg=="}]}
        result=self.post(self.reviewer,"/api/admin/survey",bad,400)
        self.assertIn("附件文件名",result["error"])
        self.assertFalse(self.v1.get("/api/overview").json["tasks"])
        self.assertFalse(self.v2.get("/api/overview").json["tasks"])
        with closing(connect(self.database)) as db:
            self.assertFalse(rows(db,"select 1 from survey_batch"))
            self.assertFalse(rows(db,"select 1 from survey_attachment"))

    def test_settings_and_reminder_cadence_apply_to_queue(self):
        a,_=self.task_chain()
        task_id=self.batch("orders","trigger",a)["rows"][0]["task"]
        self.post(self.v1,"/api/action/contact",{"supplier":"QA-V1","name":"Contact","job":"QA",
                                                 "email":"qa@example.invalid","phone":"555-1001"})
        self.assertTrue(self.v1.get("/api/overview").json["contact_confirmation"]["due"])
        self.post(self.v1,"/api/supplier/contact-confirmation",{},400)
        for role in ("环保负责人","业务负责人","公司负责人"):
            self.post(self.v1,"/api/supplier/role-contact",{"role":role,"name":"Contact","email":"qa@example.invalid","phone":"555-1001"})
        self.assertFalse(self.post(self.v1,"/api/supplier/contact-confirmation",{})["due"])
        for target in ("iam:qa-admin","iam:qa-reviewer","iam:qa-reader"):
            self.post(self.reviewer,"/api/admin/user_role",{"name":target,"role":"reviewer","enabled":False},403)
        self.post(self.admin,"/api/admin/user_role",{"name":"iam:qa-admin","role":"reviewer","enabled":False},400)
        self.post(self.admin,"/api/admin/user_role",{"name":"iam:qa-reader","role":"reviewer","enabled":False})
        self.post(self.admin,"/api/admin/user_role",{"name":"iam:qa-reader","role":"reviewer","enabled":True})
        policy={"kind":"task","lead_days":3,"interval_days":2,"enabled":True}
        self.post(self.reviewer,"/api/admin/reminder_policy",policy,403)
        self.post(self.admin,"/api/admin/reminder_policy",policy)
        due=date.today()+timedelta(days=30)
        with closing(connect(self.database)) as db, db:
            survey_id=db.execute("""insert into task(item,supplier,kind,issued,due)
                                   select item,supplier,'环保调查',issued,due from task where id=?""",
                                 (task_id,)).lastrowid
            for offset in (4,3,2,1,0):
                generate_reminders(db,due-timedelta(days=offset))
            actual=rows(db,"select ref from notice where kind='认证催办' order by id")
            surveys=rows(db,"select ref from notice where kind='调查催办' order by id")
        self.assertEqual([row["ref"] for row in actual],[f"{task_id}@{due}"])
        self.assertEqual([row["ref"] for row in surveys],
                         [f"{survey_id}@{due-timedelta(days=3)}",f"{survey_id}@{due-timedelta(days=1)}"])

    def test_bom_version_control_and_purchase_control(self):
        self.task_chain()
        source={"project":"QA-J","bom":"QA-B","version":"R2","source_version":2,"items":["QA-P"]}
        self.assertEqual(self.batch("bom","bom-2",source)["rows"][0]["status"],"APPLIED")
        self.assertEqual(self.batch("bom","old",{**source,"source_version":1})["rows"][0]["status"],"SKIPPED")
        self.assertEqual(self.batch("bom","conflict",{**source,"version":"R2-other"})["rows"][0]["status"],"ERROR")
        self.assertEqual(self.batch("bom","missing",{**source,"source_version":3,"items":["UNKNOWN"]})["rows"][0]["status"],"ERROR")
        with closing(connect(self.database)) as db, db:
            self.assertEqual(one(db,"select version from erp_bom_snapshot where project='QA-J'")["version"],"R2")
        self.assertTrue(self.post(self.erp,"/api/erp/v1/control/purchase",{"supplier":"QA-V1"})["DATA"]["allowed"])
        self.assertFalse(self.post(self.erp,"/api/erp/v1/control/promise",{"supplier":"INVALID"},404)["DATA"]["allowed"])
        self.batch("suppliers","inactive",{"code":"QA-V1","name":"Synthetic supplier","active":False})
        self.assertTrue(self.post(self.erp,"/api/erp/v1/control/promise",{"supplier":"QA-V1"},409)["DATA"]["supplier_inactive"])
