"""Formal A17 publication, material review, legacy recertification and delivery."""
from contextlib import closing
import hashlib
import json
from core import connect
from test_workflows import BOM, CAS, HEADERS, MATERIAL, ORDER, RELATION, SUPPLIER, WorkbenchCase
from a17_policy import company_standard
from reports import ROHS_KEYS


class A17MaterialReviewTest(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.task=self.setup_material()

    def evidence(self, readings=None):
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1_000_000},"vendor")
        self.upload("MSDS","A17-MSDS")
        self.upload("TEST","A17-TEST",{**dict.fromkeys(ROHS_KEYS,1),**(readings or {})})
        self.act("submit",{"material":MATERIAL},"vendor")

    def detail(self, user="review"):
        return self.get("/api/material",{"material":MATERIAL},user).get_json()


    def begin(self, readings=None, train=True):
        if readings is not None:
            self.act("standard",company_standard())
            self.evidence(readings)
            self.act("approve",{"material":MATERIAL})
            self.act("link",self.link(),"vendor")
        if train:
            self.post("/api/learning/attend",{},"vendor")
            self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(self.task)
        self.act("task_submit",{"task_id":self.task},"vendor")
        self.round=self.post("/api/reviews/start",{"task_id":self.task}).json["round_token"]
        self.path=f"/api/tasks/{self.task}/material-checks"

    def review(self, application="普通", customer="公司", status=200, **extra):
        check=self.get(self.path,{"customer":customer}).json
        card=check["materials"][0]
        return self.act("a17_review",dict({"task":self.task,"revision":1,"material":MATERIAL,"customer":customer,
            "a17_application":application,"a17_review_note":"原件第 1 页及受控记录 QA-17 已核对",
            "expected_round":self.round,"expected_versions":check["versions"],"basis":card["basis"]},**extra),status=status)

    def confirm(self,customer="公司"):
        card=self.get(self.path,{"customer":customer}).json["materials"][0]
        result=self.post(self.path+"?customer="+customer,{"material":MATERIAL,"basis":card["basis"],
            "decision":"确认","expected_round":self.round})
        self.assertEqual(result.json["verdict"],"PASS")

    def test_approved_basis_scope_and_supplier_visibility(self):
        altered=company_standard()
        altered["rules"]=altered["rules"][:1]
        self.act("standard",altered,status=400)
        self.begin({"Cd":21,"Pb":28,"Hg":21,"Cr6+":11})
        self.assertEqual(self.detail()["material"]["state"],"PUBLISHED")
        self.assertNotIn("a17_review",self.detail("vendor"))
        self.get(self.path,user="vendor",status=403)
        self.act("a17_review",{"material":MATERIAL},status=400)
        for application in ("包装","电池"):
            self.assertIn("超出",self.review(application,status=400)["error"])
        self.review(expected_round="old round",status=400)
        self.review(task=999,status=400)
        self.review(basis="stale",status=400)
        self.review()
        self.assertEqual(self.judge()["verdict"],"PENDING")
        self.confirm()
        self.assertEqual(self.act("close",{"task":self.task})["verdict"],"PASS")
        self.assertEqual(self.judge()["verdict"],"PASS")
        self.act("revise",{"material":MATERIAL,"revision":1,"reason":"需要复测","report_kind":"TEST"},"vendor")
        self.assertEqual(self.judge()["verdict"],"PENDING")
        self.assertTrue(self.get(self.path).json["snapshot"])

    def test_nd_uses_actual_pdf_page_and_does_not_overwrite_test(self):
        self.begin({"Pb":"ND"})
        status=self.get(self.path).json["materials"][0]["a17_review"]
        self.assertEqual(status["nd_substances"],["Pb"])
        for proof in ({},{"Pb":{"ppm":1,"page":2}},{"Pb":{"ppm":99,"page":1}}):
            self.review("包装",status=400,a17_nd_bounds=proof)
        self.review("包装",a17_nd_bounds={"Pb":{"ppm":5,"page":1}})
        self.confirm()
        self.act("close",{"task":self.task})
        row=next(r for r in self.judge()["details"] if len(r["substances"])==4)
        self.assertEqual((row["upper_bound_ppm"],row["qualifiers"],row["measured"]),(8,{"Pb":"ND"},None))

    def test_application_changes_preserve_old_evidence_without_using_it_as_a_new_confirmation(self):
        self.begin({"Pb":"ND","Cd":"ND","PBB":"ND"})
        def card():
            return self.get(self.path).json["materials"][0]
        first=card()
        original={k:v for k,v in first.items() if k not in ("manual","basis")}
        original["a17_review"]={k:v for k,v in original["a17_review"].items()
                                if k not in ("nd_by_application","nd_unit_notes","cr6_nd_unit")}
        expected=json.dumps([original,{"公司":"A17"}],sort_keys=True,ensure_ascii=False)
        self.assertEqual(first["basis"],hashlib.sha256(expected.encode()).hexdigest())
        cd={"Cd":{"ppm":"2","page":1}}
        pb={"Pb":{"ppm":"3","page":1}}
        self.review("包装",a17_nd_bounds={**cd,**pb})
        self.review("普通",a17_nd_bounds=cd)
        self.assertEqual(card()["a17_review"]["record"]["nd_bounds"],{**cd,**pb})
        self.review("普通",a17_nd_bounds={**cd,"Pb":{"ppm":3,"page":1}})
        self.review("普通",status=400,a17_nd_bounds={**cd,"Pb":{"ppm":4,"page":1}})
        self.review("普通",status=400,a17_nd_bounds={**cd,"PBB":{"ppm":"1","page":1}})
        self.review("包装",status=400,a17_nd_bounds=cd)
        self.confirm()
        signed=card()
        self.review("普通",a17_nd_bounds=cd)
        self.assertEqual(card()["basis"],signed["basis"])
        self.assertEqual(card()["manual"],signed["manual"])
        self.act("close",{"task":self.task})
        self.assertEqual(self.get(self.path).json["materials"][0]["basis"],signed["basis"])

    def test_missing_legacy_chromium_unit_blocks_new_confirmation_and_pending_close(self):
        self.begin({"Cr6+":"ND"})
        proof={"Cr6+":{"ppm":"2","page":1}}
        self.assertEqual(self.get(self.path).json["materials"][0]["a17_review"]["cr6_nd_unit"],"unknown")
        self.review("普通",status=400,a17_nd_bounds=proof)
        self.review("普通",a17_nd_bounds={"Cr6+":{**proof["Cr6+"],"unit":"ppm"}})
        self.confirm()
        # Reproduce a previously saved pending first-stage decision made before unit confirmations existed.
        with closing(connect(self.database)) as db,db:
            params=(self.task,self.round,"公司")
            snapshot=db.execute("select assessment from task_first_stage_approval where task_id=? and round_token=? and customer=?",params).fetchone()
            assessment=json.loads(snapshot[0])
            for row in assessment["details"]:
                if "Cr6+" in row.get("nd_bounds",{}):
                    row["nd_bounds"]["Cr6+"].pop("unit",None)
            db.execute("update task_first_stage_approval set assessment=? where task_id=? and round_token=? and customer=?",
                       (json.dumps(assessment),*params))
            db.execute("update task_a17_review set nd_bounds=? where task_id=? and round_token=? and customer=?",
                       (json.dumps(proof),*params))
        current=self.get(self.path).json
        self.assertEqual(current["verdict"],"PENDING")
        self.assertIsNone(current["materials"][0]["manual"])
        self.assertIn("原件单位",self.act("close",{"task":self.task},status=400)["error"])

    def test_na_and_customer_exceedance_cannot_be_confirmed_by_employee(self):
        self.begin({"Cd":"NA","Pb":24})
        self.standard("收货客户",limit=10)
        self.assertIn("NA",self.review("电池",status=400)["error"])
        self.assertIn("超出",self.review(customer="收货客户",status=400)["error"])

    def test_unclassified_base_material_needs_evidence_of_applicable_limits(self):
        self.act("material",{"material":MATERIAL,"class":"其他","supplier":SUPPLIER,
                             "model":"T-OTHER","name":"其他材料","maker":"生产厂"},"vendor")
        self.begin({})
        self.assertIn("修正",self.review(status=400)["error"])
        self.review("包装")

    def test_erp_old_current_becomes_needs_review_and_requires_new_task(self):
        def status():
            return self.get("/api/erp/v1/certifications",RELATION,"erp").json["DATA"]["sources"][0]["certification_state"]
        self.standard()
        self.evidence({"Cd":21,"Pb":81})
        self.act("approve",{"material":MATERIAL})
        self.act("link",self.link(),"vendor")
        self.act("close",{"task":self.task})
        self.assertEqual(status(),"CURRENT")
        self.act("standard",company_standard())
        self.assertEqual(status(),"NEEDS_REVIEW")
        self.template("公司")
        self.post("/api/delivery",{**BOM,"customers":["公司"],"preview":False},status=409)
        order=self.act("order",{**ORDER,"order_no":"PO-A17","event_id":"PO-A17-1"},"erp")
        self.assertEqual(order["status"],"OPEN")
        self.task=order["task"]
        self.act("receive",{"task":self.task},"vendor")
        self.begin()
        self.review()
        self.confirm()
        from unittest.mock import patch
        with patch("core.material_rules",side_effect=AssertionError("unexpected A17 re-evaluation")):
            self.assertEqual(self.act("close",{"task":self.task})["verdict"],"PASS")
            self.assertEqual(status(),"CURRENT")
            self.assertEqual(self.judge()["verdict"],"PASS")
            self.assertTrue(self.post("/api/delivery",{**BOM,"customers":["公司"],"preview":True}).json["ready"])
            other_source={**RELATION,"mpn":"UNREVIEWED-MPN"}
            self.act("relation",{**other_source,"active":True})
            self.assertEqual(status(),"CURRENT")
            self.assertNotEqual(self.get("/api/erp/v1/certifications",other_source,"erp").json["DATA"]["sources"][0]["certification_state"],"CURRENT")
            self.assertFalse(self.post("/api/delivery",{**BOM,"customers":["公司"],"preview":True}).json["ready"])

    def test_parallel_review_forms_cannot_overwrite_each_other(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        self.begin({})
        checks=self.get(self.path).json
        form={"task":self.task,"revision":1,"material":MATERIAL,"customer":"公司","a17_application":"普通",
              "expected_round":self.round,"expected_versions":checks["versions"],"basis":checks["materials"][0]["basis"]}
        session=self.clients["review"].get_cookie("session").value
        start=Barrier(2)
        def save(note):
            client=self.app.test_client()
            client.set_cookie("session",session)
            start.wait(timeout=10)
            return note,client.post("/api/action/a17_review",json={**form,"a17_review_note":note},headers=HEADERS).status_code
        with ThreadPoolExecutor(max_workers=2) as workers:
            attempts=dict(workers.map(save,["报告第1页依据甲","报告第1页依据乙"]))
        self.assertEqual(sorted(attempts.values()),[200,400])
        kept=self.get(self.path).json["materials"][0]["a17_review"]["record"]["note"]
        self.assertEqual(attempts[kept],200)

    def test_round_and_customer_review_are_independent(self):
        self.begin({})
        self.standard("另一个客户")
        self.review()
        foreign=self.get(self.path,{"customer":"另一个客户"}).json["materials"][0]
        self.assertIsNone(foreign["a17_review"]["record"])
        self.confirm()
        self.post("/api/admin/task_return",{"task_id":self.task,"reason":"重新核对","expected_round":self.round,
                                           "rectification":{"target":"检测报告","category":"其他","checklist":["重新核对样品"]}})
        self.act("task_submit",{"task_id":self.task,"correction_note":"已再次核对"},"vendor")
        self.round=self.post("/api/reviews/start",{"task_id":self.task}).json["round_token"]
        self.assertIsNone(self.get(self.path).json["materials"][0]["a17_review"]["record"])
        self.act("close",{"task":self.task},status=400)
        self.review()
        self.confirm()
        self.act("close",{"task":self.task})
