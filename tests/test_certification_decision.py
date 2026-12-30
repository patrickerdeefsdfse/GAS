import json
import secrets
from unittest.mock import patch
from contextlib import closing

import a18_policy
from app import account
from core import connect, material_rules
from reports import ROHS_KEYS
from test_workflows import ITEM, MATERIAL, SUPPLIER, WorkbenchCase, sign_in_fixture


class CertificationDecisionTests(WorkbenchCase):
    def submit(self, pb=1, usage_path=None, values=None, *, pending=False):
        self.task=self.setup_material()
        self.act("standard",a18_policy.company_standard())
        self.act("chemical",{"cas":"7732-18-5","name":"合成测试用水"})
        self.act("composition",{"material":MATERIAL,"cas":"7732-18-5","ppm":1_000_000},"vendor")
        self.upload("MSDS","SYNTHETIC-SIMPLE-MSDS")
        self.report=self.upload("TEST","SYNTHETIC-SIMPLE-ROHS",values or {**dict.fromkeys(ROHS_KEYS,1),"Pb":pb})
        self.act("submit",{"material":MATERIAL},"vendor")
        if pending:
            self.act("link",{**self.link(path=[{"name":"普通","qty":1}]),"task":self.task},"vendor")
        else:
            self.act("approve",{"material":MATERIAL})
            self.act("link",self.link(path=usage_path),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(self.task)
        self.act("task_submit",{"task_id":self.task},"vendor")

    def read(self):
        return self.get(f"/api/tasks/{self.task}/certification-review").json

    def payload(self,review,choice):
        return {"task":self.task,"decision":choice,"expected_round":review["round_token"],
                "basis":review["decision_token"]}

    def blocked(self, text):
        review = self.read()
        self.assertFalse(review["can_approve"])
        self.assertIn(text, " ".join(review["material_blockers"]))
        self.assertEqual(review["screen"]["status"], "MANUAL")
        listing = self.get("/api/tasks/certification-reviews", {"ids":str(self.task)}).json["reviews"][str(self.task)]
        self.assertEqual(listing["material_blockers"], review["material_blockers"])
        self.assertEqual(listing["material_progress"],review["material_progress"])
        self.assertFalse(listing["can_approve"])
        data = {**self.payload(listing,"approve"),"override":True,"note":"尝试人工通过"}
        self.assertIn(text, self.act("certification_decision",data,status=400)["error"])
        self.assertIn(text, self.act("close",{"task":self.task},status=400)["error"])
        self.assertEqual(self.get(f"/api/tasks/{self.task}").json["task"]["state"],"REVIEW")
        return review

    def test_pending_material_cannot_be_overridden_and_approval_requires_fresh_basis(self):
        self.submit(pending=True)
        before = self.blocked("待审核")
        self.assertEqual(before["material_progress"],dict(linked=1,unapproved=1,reviewing=1,unconfirmed=0))
        with patch('material_auto.review_material',side_effect=AssertionError('No review on read')):
            info=self.get("/api/material",{"material":MATERIAL}).json["automatic_review_hint"]
        self.assertEqual((info["status"],info["revision"]),("MANUAL",1))
        self.assertTrue(any("识别记录" in entry["reason"] for entry in info["issues"]),info)
        self.assertNotIn("automatic_review_hint",self.get("/api/material",{"material":MATERIAL},"vendor").json)
        for token in (ITEM, MATERIAL, "第 1 版"):
            self.assertIn(token, before["material_blockers"][0])
        self.act("approve",{"material":MATERIAL})
        after = self.read()
        self.assertEqual(after["material_progress"],dict(linked=1,unapproved=0,reviewing=0,unconfirmed=0))
        self.assertNotIn("automatic_review_hint",self.get("/api/material",{"material":MATERIAL}).json)
        self.assertEqual(after["material_blockers"],[])
        self.assertTrue(after["can_approve"])
        self.act("certification_decision",self.payload(before,"approve"),status=400)
        self.assertEqual(self.act("certification_decision",self.payload(after,"approve"))["state"], "CLOSED")

    def test_rejected_material_allows_return_but_not_confirmation(self):
        self.submit(pending=True)
        self.act("reject",{"material":MATERIAL,"reason":"请补齐原件"})
        review = self.blocked("驳回")
        stage = self.post("/api/reviews/start",{"task_id":self.task}).json
        path = f"/api/tasks/{self.task}/material-checks"
        checks = self.get(path).json
        form = {"material":MATERIAL,"expected_round":stage["round_token"],"basis":checks["materials"][0]["basis"]}
        self.assertIn("均质材料",self.post(path,{**form,"decision":"确认"},status=400).json["error"])
        self.post(path,{**form,"decision":"需补正","note":"补充原件"})
        self.assertEqual(self.act("certification_decision",self.payload(self.read(),"reject"))["state"],"OPEN")

    def test_only_current_supplier_and_original_placements_can_be_signed(self):
        self.submit()
        with closing(connect(self.database)) as db,db:
            db.execute("insert into material(id,supplier,state,revision) values(?,?,'REVIEW',1)",("M-OTHER","其他供应商"))
            db.execute("""insert into link(item,material,path,quantity,weight,unit,valid_revision)
                          values(?,?,'[]',1,1,'g',1)""",(ITEM,"M-OTHER"))
        self.assertTrue(self.read()["can_approve"])
        with closing(connect(self.database)) as db,db:
            db.execute("update link set valid_revision=0 where material=?",(MATERIAL,))
        self.blocked("关联版本")
        with closing(connect(self.database)) as db,db:
            db.execute("update material set revision=2 where id=?",(MATERIAL,))
            db.execute("update link set valid_revision=2 where material=?",(MATERIAL,))
        self.blocked("送审第 1 版，当前第 2 版")
        with closing(connect(self.database)) as db,db:
            db.execute("update material set supplier=? where id=?",("其他供应商",MATERIAL))
        self.blocked("关联缺失或供应商不符")

    def test_one_missing_of_two_submitted_placements_blocks_all_approval_paths(self):
        self.submit()
        self.act("task_edit",{"task_id":self.task},"vendor")
        second = self.act("link",self.link(path=[{"name":"支架","qty":1}]),"vendor")
        self.act("task_submit",{"task_id":self.task},"vendor")
        self.assertTrue(self.read()["can_approve"])
        with closing(connect(self.database)) as db,db:
            db.execute("delete from link where id=?",(second["link_id"],))
        self.blocked("关联缺失")
        token = self.post("/api/reviews/start",{"task_id":self.task}).json["round_token"]
        checks = self.get(f"/api/tasks/{self.task}/material-checks").json
        data = {"task":self.task,"revision":1,"material":MATERIAL,"customer":"公司",
                "a17_application":"普通","a17_review_note":"原件已核实","expected_round":token,
                "expected_versions":checks["versions"],"basis":checks["materials"][0]["basis"]}
        self.assertIn("关联缺失",self.act("a17_review",data,status=400)["error"])
        with closing(connect(self.database)) as db,db:
            db.execute("delete from flow_review_archive where subject='task' and ref=? and supplier=?",
                       (str(self.task),SUPPLIER))
        self.blocked("送审归档")

    def test_employee_can_approve_despite_packaging_limit_with_automated_finding_on_record(self):
        self.submit(pb=100,usage_path=[{"name":"包装","qty":1}])
        token=self.post("/api/reviews/start",{"task_id":self.task}).json["round_token"]
        path=f"/api/tasks/{self.task}/material-checks"
        checks=self.get(path).json
        self.act("a17_review",{"task":self.task,"revision":1,"material":MATERIAL,"customer":"公司",
            "a17_application":"普通","a17_review_note":"合成历史单据，此前按普通金属判定。",
            "expected_round":token,"expected_versions":checks["versions"],"basis":checks["materials"][0]["basis"]})
        card=self.get(path).json["materials"][0]
        self.post(path,{"material":MATERIAL,"decision":"确认","basis":card["basis"],
                        "expected_round":token,"note":"合成历史单据的逐项意见"})
        review=self.read()
        self.assertTrue(review["can_approve"])
        self.assertIn("103 ppm"," ".join(review["blocking_reasons"]))
        refused=self.act("close",{"task":self.task},status=400)
        self.assertIn("103 ppm",refused["error"])
        result=self.act("certification_decision",self.payload(review,"approve"))
        self.assertEqual(result["state"],"CLOSED")
        self.assertFalse(result["reusable"])
        with closing(connect(self.database)) as db:
            row=db.execute("select actor,detail from assessment order by id desc limit 1").fetchone()
            assessment=json.loads(row["detail"])
            self.assertEqual(row["actor"],"review")
            self.assertEqual(assessment["verdict"],"FAIL")
            findings=assessment["employee_decision"]
            self.assertEqual(findings["decision"],"通过")
            self.assertTrue(findings["override"])
            self.assertEqual(findings["blocking_reasons"],review["blocking_reasons"])
            self.assertEqual(findings["decision_token"],review["decision_token"])
            self.assertTrue(any(r["measured"]==103 and r["verdict"]=="FAIL" for r in assessment["details"]))
            closed_checks=json.loads(db.execute("select result from task_final_material_checks where task_id=?",
                                                (self.task,)).fetchone()["result"])
            self.assertEqual((closed_checks["verdict"],closed_checks["automated_verdict"]),("PASS","FAIL"))
            self.assertEqual(closed_checks["employee_decision"],findings)
            audit=db.execute("select actor,detail from audit where action='close' order by id desc limit 1").fetchone()
            self.assertEqual(audit["actor"],"review")
            self.assertTrue(json.loads(audit["detail"])["override"])
            self.assertIsNone(db.execute("select 1 from task_certification where task_id=?",(self.task,)).fetchone())
        history=self.get(f"/api/tasks/{self.task}/material-checks").json
        self.assertEqual(history["employee_decision"]["blocking_reasons"],review["blocking_reasons"])
        self.assertNotEqual(self.judge()["verdict"],"PASS")

    def test_an_unmapped_material_category_does_not_prevent_a_manual_decision(self):
        self.submit(values=dict.fromkeys(ROHS_KEYS,"ND"))
        with closing(connect(self.database)) as db,db:
            db.execute("update material set class='其他' where id=?",(MATERIAL,))
        review=self.read()
        listing=self.get("/api/tasks/certification-reviews",{"ids":str(self.task)}).json["reviews"][str(self.task)]
        self.assertEqual(listing["decision_token"],review["decision_token"])
        self.assertTrue(listing["can_approve"])
        self.assertTrue(any("未能对应到 A18 检测条款" in text for text in listing["blocking_reasons"]))
        self.assertEqual(self.act("certification_decision",self.payload(listing,"approve"))["state"],"CLOSED")

    def test_return_and_resubmission_accept_one_decision_no_manual_material_signatures(self):
        self.submit()
        initial=self.read()
        self.assertTrue(initial["can_approve"],initial)
        refused=self.act("certification_decision",self.payload(initial,"reject"))
        self.assertEqual(refused["state"],"OPEN")
        with closing(connect(self.database)) as db:
            self.assertTrue(db.execute("select review_note from task_submission where task_id=?",(self.task,)).fetchone()[0])
        self.act("task_submit",{"task_id":self.task,"response":"已复核合成测试资料",
                                "correction_note":"已按退回意见核实报告"},"vendor")
        resubmitted=self.read()
        self.assertNotEqual(initial["round_token"],resubmitted["round_token"])
        self.act("certification_decision",self.payload(initial,"approve"),status=400)
        approved=self.act("certification_decision",self.payload(resubmitted,"approve"))
        self.assertEqual((approved["state"],approved["versions"]),("CLOSED",{"公司":"A18"}))
        with closing(connect(self.database)) as db:
            snapshot=json.loads(db.execute("select snapshot from task_certification where task_id=?",(self.task,)).fetchone()[0])
            self.assertEqual(snapshot["assessment"]["employee_decision"]["actor"],"review")
            self.assertEqual(db.execute("select count(*) from task_a17_review").fetchone()[0],0)
            self.assertEqual(db.execute("select count(*) from task_material_decision").fetchone()[0],0)
        self.act("certification_decision",self.payload(resubmitted,"approve"),status=400)

    def test_customer_scope_permission_changed_evidence_and_exceedance(self):
        self.submit()
        old=self.read()
        form=self.payload(old,"approve")
        self.act("certification_decision",{**form,"customer":"其他标准"},status=400)
        self.act("certification_decision",form,"vendor",400)
        with closing(connect(self.database)) as db,db:
            values=json.loads(db.execute("select values_json from evidence where id=?",(self.report,)).fetchone()[0])
            values["Pb"]=9999
            db.execute("update evidence set values_json=? where id=?",(json.dumps(values),self.report))
        self.act("certification_decision",form,status=400)
        new=self.read()
        self.assertTrue(new["can_approve"])
        self.assertIn("Pb"," ".join(new["blocking_reasons"]))
        self.assertEqual(self.act("certification_decision",self.payload(new,"reject"))["state"],"OPEN")

    def test_signed_review_is_reusable_and_retains_original_qualifier(self):
        raw={**dict.fromkeys(ROHS_KEYS,"ND"),"Cr6+":"Negative ppm"}
        self.submit(values=raw,usage_path=[{"name":"普通","qty":1}])
        review=self.read()
        self.assertTrue(review["can_approve"],review)
        self.assertFalse(review["review_points"],review)
        rows=[r for r in review["materials"][0]["details"] if r["path"]=="test"]
        self.assertTrue(rows)
        self.assertTrue(all(r["verdict"]=="PASS" and r["measured"] is None for r in rows))
        self.assertTrue(any(r["reported_readings"].get("Cr6+")==raw["Cr6+"] for r in rows))
        self.assertTrue(self.act("certification_decision",self.payload(review,"approve"))["reusable"])
        self.assertEqual(self.judge()["verdict"],"PASS")
        historic=self.get(f"/api/tasks/{self.task}/material-checks").json
        self.assertEqual(historic["materials"][0]["readings"],raw)
        self.assertEqual(historic["employee_decision"]["actor"],"review")
        self.assertTrue(all(row["verdict"]=="PASS" for row in historic["materials"][0]["details"]))

    def test_ordinary_component_label_does_not_waive_more_restrictive_uses(self):
        self.submit(values={**dict.fromkeys(ROHS_KEYS,"ND"),"Pb":70}, usage_path=[{"name":"普通","qty":1}])
        review = self.read()
        self.assertIn("包装"," ".join(review["review_points"]))
        self.assertIn("电池"," ".join(review["review_points"]))
        self.assertEqual(review["screen"]["status"],"MANUAL")

    def test_area_negative_cannot_pass_mass_limit_even_after_employee_override(self):
        self.submit(values={**dict.fromkeys(ROHS_KEYS,"ND"),"Cr6+":"Negative µg/cm²"},
                    usage_path=[{"name":"普通","qty":1}])
        review = self.read()
        self.assertEqual(review["screen"]["status"],"MANUAL")
        self.assertIn("六价铬原件单位"," ".join(review["blocking_reasons"]))
        self.assertFalse(self.act("certification_decision",self.payload(review,"approve"))["reusable"])

    def test_all_ten_nd_and_non_equivalent_readings(self):
        rules=[("公司","A18","A18",r) for r in a18_policy.company_standard()["rules"]]
        values={**dict.fromkeys(ROHS_KEYS,"ND"),"Cr6+":"Negative"}
        def assess(values,use="普通"):
            return material_rules(rules,"塑胶",{"test":values},{},"材料",1,a17_application=use)
        panel=assess(values)
        self.assertEqual({r["substances"][0] for r in panel},set(ROHS_KEYS))
        self.assertTrue(all(r["verdict"]=="PASS" and r["measured"] is None for r in panel))
        self.assertEqual(assess(values,"包装")[0]["verdict"],"PASS")
        for label in ("NA","","Negative"):
            with self.subTest(label=label):
                row=next(r for r in assess({**values,"Pb":label}) if r["substances"]==["Pb"])
                self.assertEqual(row["verdict"],"PENDING")
        self.assertEqual(next(r for r in assess({**values,"Pb":91}) if r["substances"]==["Pb"])["verdict"],"FAIL")
        mixed=assess({**values,"Pb":15},"包装")[0]
        self.assertEqual(mixed["verdict"],"PENDING")
        self.assertEqual(mixed["reported_readings"]["Pb"],15)

    def test_existing_review_form_can_sign_all_nd_without_manual_bounds(self):
        self.submit(values={**dict.fromkeys(ROHS_KEYS,"ND"),"Cr6+":"Negative ppm"},
                    usage_path=[{"name":"普通","qty":1}])
        token=self.post("/api/reviews/start",{"task_id":self.task}).json["round_token"]
        path=f"/api/tasks/{self.task}/material-checks"
        checks=self.get(path).json
        self.act("a17_review",{"task":self.task,"revision":1,"material":MATERIAL,"customer":"公司",
            "a17_application":"普通","a17_review_note":"合成测试，报告逐项未检出。",
            "expected_round":token,"expected_versions":checks["versions"],"basis":checks["materials"][0]["basis"]})
        card=self.get(path).json["materials"][0]
        self.post(path,{"material":MATERIAL,"decision":"确认","basis":card["basis"],
                        "expected_round":token,"note":"已核对原件"})
        self.assertTrue(self.act("close",{"task":self.task})["reusable"])

    def test_preexisting_active_reviewer_retains_decision_rights(self):
        self.submit()
        with closing(connect(self.database)) as db,db:
            account(db,"second-reviewer",secrets.token_urlsafe(24),"reviewer","")
        self.clients["second-reviewer"]=self.app.test_client()
        sign_in_fixture(self.clients["second-reviewer"],self.database,"second-reviewer")
        form=self.payload(self.read(),"approve")
        self.post("/api/reviews/start",{"task_id":self.task},"second-reviewer")
        self.act("certification_decision",form,status=400)
        saved=self.act("certification_decision",form,"second-reviewer")
        self.assertEqual(saved["state"],"CLOSED")
