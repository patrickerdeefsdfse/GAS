from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from secrets import token_urlsafe
from threading import Barrier
from unittest.mock import patch

from app import account
from core import connect
from test_workflows import CAS, ITEM, MATERIAL, WorkbenchCase, sign_in_fixture


class ReviewControlsTest(WorkbenchCase):
    def test_material_inbox_shows_the_same_claim_availability_as_the_review_stage(self):
        self.setup_material()
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1_000_000},"vendor")
        self.upload("TEST","R-1",{"Pb":1})
        self.upload("MSDS","S-1")
        doc={"material":MATERIAL,"revision":1}
        self.act("submit",doc,"vendor")
        with closing(connect(self.database)) as db,db:
            account(db,"colleague",token_urlsafe(24),"reviewer")
        self.clients["colleague"]=self.app.test_client()
        sign_in_fixture(self.clients["colleague"],self.database,"colleague")
        def listing():
            return next(m for m in self.get("/api/overview",user="colleague").json["materials"] if m["id"]==MATERIAL)
        self.assertIsNone(listing().get("current_reviewer"))
        self.post("/api/reviews/start",doc)
        self.assertEqual(listing()["current_reviewer"],"review")
        supplier_listing=self.get("/api/overview",user="vendor").json["materials"][0]
        supplier_stage=self.get("/api/material",{"material":MATERIAL},"vendor").json["review_stage"]
        for record in (supplier_listing,supplier_stage):
            self.assertIs(record["under_review"],True)
            self.assertTrue({"reviewer","current_reviewer","reviewer_name","can_reassign"}.isdisjoint(record))
        self.assertFalse(listing()["can_reassign"])
        self.post("/api/reviews/start",doc,user="colleague",status=400)
        for role,enabled in (("reader",1),("reviewer",0)):
            with self.subTest(role=role,enabled=enabled):
                with closing(connect(self.database)) as db,db:
                    db.execute("update account set role=?,enabled=? where name=?", (role,enabled,"review"))
                material=listing()
                stage=self.get("/api/material",{"material":MATERIAL},"colleague").json["review_stage"]
                self.assertEqual(material["current_reviewer"],stage["reviewer"])
                self.assertTrue(stage["can_reassign"])
                self.assertTrue(material["can_reassign"])
        self.post("/api/reviews/start",doc,user="colleague")
        self.assertEqual(listing()["current_reviewer"],"colleague")
        self.assertFalse(listing()["can_reassign"])

    def test_certification_claim_withdraw_correction_and_version_receipt(self):
        task=self.setup_material()
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.publish()
        self.act("link",self.link(weight=3,unit="g"),"vendor")
        self.upload_test_weight(task)
        self.act("task_submit",{"task_id":task,"response":"初次送审"},"vendor")
        detail=lambda:self.get("/api/tasks/"+str(task)).get_json()
        current=lambda:{"task_id":task,"expected_round":detail()["review_stage"]["round_token"]}
        first=current()
        self.post("/api/reviews/withdraw",first,"other",400)
        self.post("/api/reviews/withdraw",first,"vendor")
        self.act("task_submit",{"task_id":task},"vendor")
        self.post("/api/reviews/start",first,status=400)
        self.post("/api/reviews/start",current(),"vendor",400)
        self.post("/api/reviews/start",current())
        self.post("/api/reviews/withdraw",current(),"vendor",400)
        self.act("task_edit",current(),"vendor",400)
        self.assertEqual(detail()["review_stage"]["reviewer"],"review")
        fix={"target":"物料关联与用量","category":"关联或用量错误","checklist":["请核对单重"]}
        self.post("/api/admin/task_return",{**current(),"reason":"用量异常","rectification":fix})
        revised=self.act("link",self.link(weight=5,unit="g"),"vendor")
        self.act("task_submit",{"task_id":task},"vendor",400)
        self.act("task_submit",{"task_id":task,"correction_note":"单重改为 5 g"},"vendor")
        self.act("confirm_link",{"link_id":revised["link_id"]})
        case=detail()["rectification"]
        self.assertTrue(any(r["field"].endswith("单重") and (r["before"],r["after"])==(3,5) for r in case["differences"]))
        self.post("/api/reviews/correction-advice",{"task_id":task},"vendor",400)
        with patch("ai_review.correction_advice",return_value={"summary":"请核对单重及单位。"}) as invoked:
            advice=self.post("/api/reviews/correction-advice",{"task_id":task}).get_json()
            self.assertIn("单重",advice["summary"])
            self.assertEqual(invoked.call_args.args[0]["differences"],case["differences"])
        self.assertIn("标准",self.act("close",{"task":task,"expected_versions":{}},"review",400)["error"])
        self.standard()
        self.standard(customer="QA客户",version="QA2")
        versions={"公司":"TEST1","QA客户":"QA2"}
        base={"task":task,"customer":"QA客户","expected_round":current()["expected_round"]}
        self.act("close",{**base,"expected_versions":{"公司":"TEST1"}},"review",400)
        self.confirm_task_materials(task,"QA客户")
        self.act("close",{**base,"expected_versions":versions})
        self.assertEqual(detail()["flow_records"][-1]["versions"],versions)
        self.post("/api/reviews/withdraw",{"task_id":task},"vendor",400)

    def test_material_withdraw_and_changes_recorded_before_approval(self):
        self.setup_material()
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1000000},"vendor")
        self.upload("TEST","R-1",{"Pb":1})
        self.upload("MSDS","S-1")
        doc={"material":MATERIAL,"revision":1}
        archive=lambda:self.get("/api/material",{"material":MATERIAL}).get_json()
        self.act("submit",doc,"vendor")
        self.post("/api/reviews/withdraw",doc,"vendor")
        self.act("submit",doc,"vendor")
        self.post("/api/reviews/start",doc)
        self.post("/api/reviews/withdraw",doc,"vendor",400)
        fix={"target":"基础资料","category":"数据不一致","checklist":["更正材料型号"]}
        self.act("reject",{**doc,"rectification":fix,"reason":"型号不一致"})
        with closing(connect(self.database)) as db,db:
            db.execute("update material set model='改正型号' where id=?",(MATERIAL,))
        self.act("submit",doc,"vendor",400)
        self.act("submit",{**doc,"correction_note":"已更正材料型号"},"vendor")
        self.assertEqual(archive()["rectification"]["differences"][0]["after"],"改正型号")
        self.act("approve",{**doc,"expected_versions":{}},"review",400)
        self.standard()
        self.act("approve",{**doc,"expected_versions":{"公司":"TEST1"}})
        self.assertEqual(archive()["review_events"][-1]["versions"],{"公司":"TEST1"})

    def test_supplier_withdraws_claimed_material_and_stale_round_cannot_decide_or_withdraw(self):
        self.setup_material()
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1000000},"vendor")
        report=self.upload("TEST","R-1",{"Pb":1})
        self.upload("MSDS","S-1")
        doc={"material":MATERIAL,"revision":1}
        archive=lambda:self.get("/api/material",{"material":MATERIAL}).json
        self.act("submit",doc,"vendor")
        claimed=self.post("/api/reviews/start",doc).json
        first={**doc,"expected_round":claimed["round_token"]}
        old_token=archive()["review_token"]
        original=self.get(f"/api/evidence/{report}",user="vendor").data
        for user,request in (("other",first),("review",first),("vendor",{**first,"revision":2}),
                             ("vendor",{**first,"expected_round":None})):
            self.post("/api/reviews/withdraw",request,user,400)
        self.assertEqual(self.post("/api/reviews/withdraw",first,"vendor").json["state"],"DRAFT")
        returned=archive()
        self.assertIsNone(returned["review_stage"])
        self.assertEqual(returned["material"]["state"],"DRAFT")
        self.assertEqual(returned["review_events"][-1]["action"],"撤回材料审核")
        self.assertEqual(self.get(f"/api/evidence/{report}",user="vendor").data,original)
        self.assertEqual(sum(r["ppm"] for r in returned["composition"]),1000000)
        self.act("reject",{**first,"review_token":old_token,"reason":"过期操作"},"review",400)
        self.act("submit",doc,"vendor")
        second=archive()
        self.assertNotEqual(second["review_token"],old_token)
        self.assertNotEqual(second["review_stage"]["round_token"],first["expected_round"])
        self.assertIsNone(second["review_stage"]["reviewer"])
        self.post("/api/reviews/withdraw",first,"vendor",400)
        self.post("/api/reviews/start",first,status=400)
        self.act("approve",{**first,"review_token":old_token},"review",400)
        second_round={**doc,"expected_round":second["review_stage"]["round_token"]}
        self.post("/api/reviews/start",second_round)
        # A reviewer and supplier can both have the same round open. Only one may finish it.
        barrier=Barrier(2)
        def attempt(user,url,payload):
            barrier.wait(timeout=10)
            return self.clients[user].post(url,json=payload,headers={"X-Workbench":"1"}).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            withdrawing=pool.submit(attempt,"vendor","/api/reviews/withdraw",second_round)
            deciding=pool.submit(attempt,"review","/api/action/approve",{**second_round,"review_token":second["review_token"]})
            statuses=(withdrawing.result(timeout=20),deciding.result(timeout=20))
        self.assertCountEqual(statuses,[200,400])
        done=archive()
        self.assertEqual(done["material"]["state"],"DRAFT" if statuses[0]==200 else "PUBLISHED")
        self.assertIsNone(done["review_stage"])

    def test_supplier_withdraws_legacy_material_without_review_stage(self):
        self.setup_material()
        with closing(connect(self.database)) as db,db:
            db.execute("update material set state='REVIEW' where id=?",(MATERIAL,))
        doc={"material":MATERIAL,"revision":1,"expected_round":None}
        self.assertIsNone(self.get("/api/material",{"material":MATERIAL},"vendor").json["review_stage"])
        self.assertEqual(self.post("/api/reviews/withdraw",doc,"vendor").json["state"],"DRAFT")
