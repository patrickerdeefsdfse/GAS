from contextlib import closing
from secrets import token_urlsafe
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
