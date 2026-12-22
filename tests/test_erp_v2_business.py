"""Use real isolated business tables; no production records or credentials."""
import unittest
from contextlib import closing
from unittest.mock import patch

from test_workflows import DatabaseCase, WorkbenchCase, ITEM, MATERIAL, RELATION, SUPPLIER
from core import Problem, connect, initialize
from files import attachment_root, evidence_bytes
from a18_policy import company_standard
from reports import ROHS_KEYS
import erp
import erp_v2 as v2


USER={"name":"v2-integration-test","role":"integration"}
SRC={"item":"QA-V2-ITEM","supplier":"QA-V2-VENDOR","mpn":"M-1","brand":"BR"}


class ERPv2BusinessTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=connect(self.database)
        self.addCleanup(self.db.close)
        self.db.execute("begin immediate")

    def send(self,resource,batch,*records):
        return v2.submit(self.db,resource,{"batch_id":batch,"records":list(records)},USER)

    def masters(self,**flags):
        self.assertEqual(self.send("items","initial",{"item":SRC["item"],"description":"合成料号"})["status"],"PROCESSED")
        self.assertEqual(self.send("suppliers","initial",{"code":SRC["supplier"],"active":True,"name":"合成供应商"})["status"],"PROCESSED")
        result=self.send("supply-sources","initial",{**SRC,"active":True,**flags})
        self.assertEqual(result["status"],"PROCESSED",result)

    def request(self,batch,request_id,**extra):
        return self.send("certification-requests",batch,{**SRC,"request_id":request_id,**extra})["rows"][0]

    def test_all_master_resources_use_real_business_tables_and_independent_v2_receipts(self):
        self.masters()
        result=self.send("manufacturer-models","initial",{"item":SRC["item"],"manufacturer_code":"MFR-1",
             "model_code":"M-1","manufacturer_name":"合成制造商","active":True})
        self.assertEqual(result["rows"][0]["status"],"APPLIED",result)
        result=self.send("boms","initial",{"project":"P","bom":"B","version":"R1","source_version":1,
                      "components":[{"item":SRC["item"],"quantity":"2","unit":"EA"}]})
        self.assertEqual(result["rows"][0]["status"],"APPLIED",result)
        self.assertEqual(self.db.execute("select item from bom where project='P' and bom='B'").fetchone()[0],SRC["item"])
        self.assertEqual(self.db.execute("select count(*) from erp_reference where kind='manufacturers'").fetchone()[0],1)
        self.assertIsNone(erp.result_for(self.db,"items","initial"))
        old=erp.receive_batch(self.db,"items",{"batch_id":"initial","records":[{"item":"LEGACY","description":"旧数据"}]},USER)
        self.assertEqual(old["status"],"PROCESSED")
        self.assertEqual(v2.receipt(self.db,"items","initial")["rows"][0]["item"],SRC["item"])
        self.assertIsNone(v2.receipt(self.db,"items","not-received"))

    def test_row_validation_partial_and_batch_conflict_preserve_original(self):
        good={"item":"A","description":"合法"}
        records=[None,good,{"item":"B","description":"含\x00无效字符"},{"item":"C","description":"x","extra":False}]
        first=self.send("items","b",*records)
        self.assertEqual(first["status"],"PARTIAL")
        self.assertEqual([r["row"] for r in first["rows"]],[1,2,3,4])
        self.assertEqual([r["status"] for r in first["rows"]],["ERROR","APPLIED","ERROR","ERROR"])
        self.assertEqual(self.send("items","b",*records),first)
        with self.assertRaises(v2.ERPConflict):
            self.send("items","b",good)
        self.assertEqual(v2.receipt(self.db,"items","b"),first)
        self.assertEqual([r[0] for r in self.db.execute("select code from item")],["A"])

    def test_flow_without_order_idempotency_scope_and_query(self):
        self.masters()
        first=self.request("B1","REQ-1")
        self.assertEqual(first["status"],"APPLIED",first)
        task=first["task_id"]
        row=self.db.execute("select item,supplier,mpn,brand,order_no,line from task where id=?",(task,)).fetchone()
        self.assertEqual(tuple(row[k] for k in (*v2.SOURCE,"order_no","line")),(*SRC.values(),None,None))
        self.assertEqual(self.db.execute("select count(*) from order_line").fetchone()[0],0)
        self.assertEqual(self.request("B2","REQ-1",trigger_mode="automatic"),first)
        conflicting=self.request("B3","REQ-1",trigger_mode="manual")
        self.assertEqual((conflicting["status"],conflicting["code"]),("ERROR","REQUEST_ID_CONFLICT"))
        other=self.request("B4","REQ-2",trigger_mode="manual")
        self.assertEqual((other["status"],other["task_id"]),("REUSED",task))
        out=v2.query_certifications(self.db,{"records":[{"item":SRC["item"],"supplier":SRC["supplier"]},None,
                         {**SRC,"brand":"unmatched"}]})["rows"]
        self.assertEqual(out[0]["sources"][0]["task_id"],task)
        self.assertEqual(out[0]["sources"][0]["workflow_state"],"AWAITING_RECEIPT")
        self.assertIsNone(out[0]["sources"][0]["approved_at"])
        self.assertEqual([r["status"] for r in out],["OK","ERROR","OK"])
        self.assertEqual(out[2]["sources"],[])

    def test_declined_sources_and_missing_dependency_retry(self):
        self.assertEqual(self.request("too-soon","R")["status"],"ERROR")
        self.masters(exempt="明确免认证")
        skipped=self.request("new-batch","R",trigger_mode="manual")
        self.assertEqual((skipped["status"],skipped["task_id"]),("SKIPPED",None))
        self.send("supply-sources","remove-exemption",{**SRC,"active":True})
        self.assertEqual(self.request("replay","R",trigger_mode="manual"),skipped)
        self.send("suppliers","disable",{"code":SRC["supplier"],"active":False,"name":"合成供应商"})
        self.assertEqual(self.request("disabled","F")["status"],"ERROR")
        self.assertEqual(self.db.execute("select count(*) from task").fetchone()[0],0)

    def test_automatic_reuses_confirmed_assessment_manual_can_renew(self):
        self.masters()
        first=self.request("B1","R1")
        task=first["task_id"]
        self.db.execute("update task set state='CLOSED' where id=?",(task,))
        with patch.object(v2,"reusable_certification",return_value={"reason":"有效认证","task":task}):
            second=self.request("B2","R2")
            third=self.request("B3","R3",trigger_mode="manual")
        self.assertEqual((second["status"],second["task_id"]),("REUSED",task))
        self.assertEqual(third["status"],"APPLIED")
        self.assertNotEqual(third["task_id"],task)

    def test_distinct_source_does_not_inherit_other_models_task_or_survey(self):
        self.masters()
        other={**SRC,"mpn":"M-2","active":True}
        self.send("supply-sources","source-2",other)
        first=self.request("B1","R1")
        second=self.request("B2","R2",mpn="M-2")
        self.assertNotEqual(first["task_id"],second["task_id"])
        self.db.execute("update task set kind='环保调查' where id=?",(first["task_id"],))
        area=v2.query_certifications(self.db,{"records":[SRC]})["rows"][0]["sources"][0]
        self.assertEqual(area["workflow_state"],"NOT_STARTED")
        third=self.request("B3","R3")
        self.assertEqual(third["status"],"APPLIED")

    def test_invalid_envelope_and_required_fields_do_not_write(self):
        with self.assertRaises(Problem):
            self.send("certification-requests","a")
        for records in ([],[SRC]*1001,None):
            with self.assertRaises(Problem):
                v2.query_certifications(self.db,{"records":records})
        self.assertEqual(self.request("bad","R",trigger_mode="force")["status"],"ERROR")
        self.assertEqual(self.send("certification-requests","missing",SRC)["status"],"ERROR")
        self.assertEqual(self.db.execute("select count(*) from erp_v2_cert_request").fetchone()[0],0)


class ERPv2DecisionRoundtripTests(WorkbenchCase):
    def test_request_supplier_receipt_review_approval_dates_and_reuse(self):
        source=RELATION
        def send(resource,batch,record):
            with closing(connect(self.database)) as db,db:
                db.execute("begin immediate")
                return v2.submit(db,resource,{"batch_id":batch,"records":[record]},USER)["rows"][0]
        def read():
            with closing(connect(self.database)) as db,db:
                db.execute("begin")
                return v2.query_certifications(db,{"records":[source]})["rows"][0]["sources"][0]

        self.assertEqual(send("items","ref",{"item":ITEM,"description":"合成料号"})["status"],"APPLIED")
        self.assertEqual(send("suppliers","ref",{"code":SUPPLIER,"name":SUPPLIER,"active":True})["status"],"APPLIED")
        self.assertEqual(send("supply-sources","ref",{**source,"active":True})["status"],"APPLIED")
        task=send("certification-requests","B1",{**source,"request_id":"R1"})["task_id"]
        self.assertEqual(read()["workflow_state"],"AWAITING_RECEIPT")
        self.act("receive",{"task":task},"vendor")
        self.assertEqual(read()["workflow_state"],"IN_PROGRESS")
        self.act("standard",company_standard())
        self.act("chemical",{"cas":"7732-18-5","name":"合成测试用水"})
        self.act("material",{"material":MATERIAL,"name":"合成材料","class":"metal","model":"TEST-ALLOY",
                             "maker":"合成厂家","supplier":SUPPLIER},"vendor")
        self.act("composition",{"material":MATERIAL,"cas":"7732-18-5","ppm":1_000_000},"vendor")
        msds=self.upload("MSDS","V2-MSDS")
        rohs=self.upload("TEST","V2-ROHS",dict.fromkeys(ROHS_KEYS,"ND"))
        self.act("submit",{"material":MATERIAL},"vendor")
        self.act("approve",{"material":MATERIAL})
        self.act("link",self.link(path=[{"name":"普通","qty":1}]),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(task)
        self.act("task_submit",{"task_id":task},"vendor")
        self.assertEqual(read()["workflow_state"],"UNDER_REVIEW")
        card=self.get(f"/api/tasks/{task}/certification-review").json
        self.assertTrue(self.act("certification_decision",{"task":task,"decision":"approve",
                    "expected_round":card["round_token"],"basis":card["decision_token"]})["reusable"])
        state=read()
        self.assertEqual((state["workflow_state"],state["certification_state"]),("COMPLETED","CURRENT"))
        self.assertTrue(state["approved_at"])
        self.assertTrue(state["report_valid_until"])
        with closing(connect(self.database)) as db, db:
            def repeated_query(expected):
                with patch("core.evidence_bytes",wraps=evidence_bytes) as verify:
                    records=[source]*25
                    result=v2.query_certifications(db,{"records":records})["rows"]
                    self.assertEqual([row["sources"][0]["certification_state"] for row in result],[expected]*len(records))
                    self.assertCountEqual([call.args[1] for call in verify.call_args_list],[msds,rohs])

            repeated_query("CURRENT")
            digest=db.execute("select sha from evidence where id=?",(rohs,)).fetchone()[0]
            original=attachment_root(db)/digest[:2]/(digest+".pdf")
            content=original.read_bytes()
            try:
                original.write_bytes(content[:-1]+bytes([content[-1]^1]))
                repeated_query("NEEDS_REVIEW")
            finally:
                original.write_bytes(content)
            repeated_query("CURRENT")
        cached=send("certification-requests","B2",{**source,"request_id":"R2"})
        self.assertEqual((cached["status"],cached["task_id"]),("REUSED",task))
        renew=send("certification-requests","B3",{**source,"request_id":"R3","trigger_mode":"manual"})
        self.assertEqual(renew["status"],"APPLIED")
        self.assertNotEqual(renew["task_id"],task)


if __name__=="__main__":
    unittest.main()
