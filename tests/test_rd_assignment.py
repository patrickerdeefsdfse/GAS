"""Routing starts with supplier submission. An assignment is not a started review."""
from contextlib import closing
from secrets import token_urlsafe

from app import account
from core import connect, one
from erp_record_details import store_reference
import flow_review
from test_workflows import CAS, ITEM, MATERIAL, ORDER, RELATION, WorkbenchCase, sign_in_fixture


FIRST, SECOND = "iam:M0088101", "iam:M0088102"
PART = "TEST-P2"
PATH = [{"name":"合成外壳","qty":1}]


class AssignmentTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.task = self.setup_material()
        with closing(connect(self.database)) as db,db:
            for employee,display,item,code,category in (
                (FIRST,"甲员工",ITEM,"2001","电阻"),(SECOND,"乙员工",PART,"2002","电容")
            ):
                account(db,employee,token_urlsafe(24),"reviewer")
                db.execute("insert into iam_directory_account(account_no,display_name,status) values(?,?,1)",
                           (employee[4:],display))
                db.execute("insert into rd_owner(employee,display_name) values(?,?)",(employee[4:],display))
                db.execute("insert into rd_category(id,code,category,owner) values(?,?,?,?)",
                           (code,code,category,employee[4:]))
                store_reference(db,"items",item,dict(item=item,details=dict(category_code=code+category,
                                                                           category_name=category)))
        for employee in (FIRST,SECOND):
            self.clients[employee] = self.app.test_client()
            sign_in_fixture(self.clients[employee],self.database,employee)

    def material_stage(self, user="review"):
        return self.get("/api/material",{"material":MATERIAL},user).json["review_stage"]

    def task_detail(self, user="review"):
        return self.get("/api/tasks/"+str(self.task),user=user).json

    def submit_material(self):
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1_000_000},"vendor")
        self.upload("TEST","R-1",{"Pb":1})
        self.upload("MSDS","S-1")
        self.act("submit",{"material":MATERIAL},"vendor")

    def second_order(self):
        self.act("item", {"item":PART,"description":"第二料号"}, "erp")
        self.act("relation",{**RELATION,"item":PART,"active":True},"erp")
        task=self.act("order",{**ORDER,"item":PART,"event_id":"PO-RD2","line":"2"},"erp")["task"]
        self.act("receive",{"task":task},"vendor")
        return task

    def test_review_claim_requires_owner_but_withdrawal_stays_open_until_claimed(self):
        self.submit_material()
        self.act("approve",{"material":MATERIAL},FIRST)
        self.act("link",self.link(weight=3,unit="g"),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(self.task)
        self.act("task_submit",{"task_id":self.task},"vendor")
        detail=self.task_detail()
        self.assertEqual(detail["task"]["current_reviewer"],FIRST)
        self.assertEqual(detail["task"]["reviewer_name"],"甲员工")
        self.assertEqual(detail["review_stage"]["reviewer_name"],"甲员工")
        self.assertIsNone(detail["review_stage"]["started_at"])
        vendor=self.task_detail("vendor")
        self.assertNotIn(FIRST,str(vendor))
        self.assertNotIn("甲员工",str(vendor))
        self.assertFalse(vendor["review_stage"]["under_review"])
        current={"task_id":self.task,"expected_round":detail["review_stage"]["round_token"]}
        self.post("/api/reviews/start",current,SECOND,400)
        self.post("/api/reviews/withdraw",current,"vendor")
        self.act("task_submit",{"task_id":self.task},"vendor")
        current["expected_round"]=self.task_detail()["review_stage"]["round_token"]
        self.assertTrue(self.post("/api/reviews/start",current,FIRST).json["started_at"])
        self.assertTrue(self.task_detail("vendor")["review_stage"]["under_review"])
        self.post("/api/reviews/withdraw",current,"vendor",400)
        with closing(connect(self.database)) as db,db:
            db.execute("update rd_category set owner=? where code='2001'",(SECOND[4:],))
        self.assertEqual(self.task_detail()["review_stage"]["reviewer"],FIRST)
        rect={"target":"物料关联与用量","category":"关联或用量错误","checklist":["补充说明"]}
        self.post("/api/admin/task_return",{**current,"reason":"需核实","rectification":rect},FIRST)
        self.act("task_submit",{"task_id":self.task,"correction_note":"已核实"},"vendor")
        fresh=self.task_detail()["review_stage"]
        self.assertEqual(fresh["reviewer"],SECOND)
        self.assertNotEqual(fresh["round_token"],current["expected_round"])
        self.post("/api/reviews/start",current,SECOND,400)

    def test_late_links_and_unlink_only_reassign_unclaimed_material(self):
        self.submit_material()
        self.assertEqual(self.material_stage()["reviewer"],FIRST)
        self.act("link",{**self.link(PATH),"task":self.task},"vendor")
        self.assertEqual(self.material_stage()["reviewer"],FIRST)
        self.assertFalse(self.material_stage("vendor")["under_review"])
        item = self.get("/api/overview").json["materials"][0]
        self.assertEqual((item["current_reviewer"],item["reviewer_name"]),(FIRST,"甲员工"))
        other=self.second_order()
        extra={**self.link(PATH),"item":PART,"task":other}
        link=self.act("link",extra,"vendor")
        self.assertEqual(self.material_stage()["reviewer"],FIRST)
        self.act("task_material_detach",{"task_id":other,"link_id":link["link_id"]},"vendor")
        self.assertEqual(self.material_stage()["reviewer"],FIRST)
        self.post("/api/reviews/start",{"material":MATERIAL,"revision":1},FIRST)
        self.act("link",extra,"vendor")
        self.assertEqual(self.material_stage()["reviewer"],FIRST)
        self.assertTrue(self.material_stage("vendor")["under_review"])
        with closing(connect(self.database)) as db,db:
            db.execute("update iam_directory_account set status=0 where account_no=?",(FIRST[4:],))
        self.assertTrue(self.material_stage()["can_reassign"])
        self.assertTrue(self.get("/api/overview").json["materials"][0]["can_reassign"])
        self.post("/api/reviews/start",{"material":MATERIAL,"revision":1},SECOND)
        self.assertEqual(self.material_stage()["reviewer"],SECOND)

    def test_batch_preserves_rotation_unless_current_links_agree(self):
        other=self.second_order()
        self.submit_material()
        self.act("batch_link",{"tasks":[self.task,other],"entries":[self.link(PATH)]},"vendor")
        self.assertEqual(self.material_stage()["reviewer"],FIRST)
        self.post("/api/reviews/withdraw",{"material":MATERIAL,"revision":1},"vendor")
        with closing(connect(self.database)) as db,db:
            db.execute("update rd_category set owner=? where code='2002'",(FIRST[4:],))
        self.act("submit",{"material":MATERIAL},"vendor")
        self.assertEqual(self.material_stage()["reviewer"],FIRST)
        self.post("/api/reviews/withdraw",{"material":MATERIAL,"revision":1},"vendor")
        with closing(connect(self.database)) as db,db:
            db.execute("update rd_category set owner=null where code='2002'")
        self.act("submit",{"material":MATERIAL},"vendor")
        self.assertEqual(self.material_stage()["reviewer"],SECOND)

    def test_change_recertification_routes_and_fallback_excludes_surveys_and_disabled_users(self):
        with closing(connect(self.database)) as db,db:
            old=one(db,"select * from task where id=?",self.task)
            old["state"]="REVIEW"
            legacy=flow_review.start_review(db,old,{},{"name":"review","role":"reviewer"})
            self.assertEqual(legacy["reviewer"],"review")
            for subject,item,wanted in (("变更重认证",ITEM,FIRST),("首次认证","UNMATCHED",FIRST),
                                        ("环保调查",None,None)):
                record=dict(id=self.task+1,kind=subject,item=item)
                flow_review.resubmit(db,record,{})
                self.assertEqual(flow_review.stage(db,record)["reviewer"],wanted)
                flow_review.clear_stage(db,record)
            db.execute("update account set enabled=0 where name=?",(FIRST,))
            record=dict(id=self.task+1,kind="首次认证",item=ITEM)
            flow_review.resubmit(db,record,{})
            self.assertEqual(flow_review.stage(db,record)["reviewer"],SECOND)
