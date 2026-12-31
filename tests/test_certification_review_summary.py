import json
import unittest
from contextlib import closing

import a18_policy
from core import connect
from reports import ROHS_KEYS
from test_workflows import MATERIAL, WorkbenchCase


@unittest.skipUnless(a18_policy.reference_path().is_file(),"需要受控 A18 原件")
class CertificationSummaryTests(WorkbenchCase):
    def submit_item(self):
        task=self.setup_material()
        self.act("standard",a18_policy.company_standard())
        self.act("chemical",{"cas":"7732-18-5","name":"合成测试用水","aliases":[]})
        self.act("composition",{"material":MATERIAL,"cas":"7732-18-5","ppm":1_000_000},"vendor")
        self.upload("MSDS","SUMMARY-MSDS")
        self.report=self.upload("TEST","SUMMARY-ROHS",dict.fromkeys(ROHS_KEYS,1))
        self.act("submit",{"material":MATERIAL},"vendor")
        self.act("approve",{"material":MATERIAL})
        self.act("link",self.link(),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(task)
        self.act("task_submit",{"task_id":task},"vendor")
        return task

    def test_rohs_overall_conclusion_and_ambiguous_reading_do_not_invent_declaration_errors(self):
        task=self.submit_item()
        path=f"/api/tasks/{task}/certification-review"
        reading={"version":"1.4","fields":{"conclusion":{"value":"PASS","page":1}},"readings":[
            {"key":"PBDE","value":None,"issue":"不同页的补读结果不一致，请核对原页","page":3}]}
        def save_reading():
            with closing(connect(self.database)) as db,db:
                db.execute("""insert into supplier_report_reading(evidence_id,summary_json,supplier_note)
                              values(?,?,'') on conflict(evidence_id) do update set summary_json=excluded.summary_json""",
                           (self.report,json.dumps(reading)))
        save_reading()
        review=self.get(path).json
        self.assertTrue(review["can_approve"],review["blocking_reasons"])
        self.assertTrue(any("PBDE" in p and "第3页" in p for p in review["review_points"]))
        self.assertNotIn("PBDE",review["return_reason"])
        self.assertNotIn("报告自身结论",review["return_reason"])
        reading["fields"]["conclusion"]["value"]="FAIL"
        save_reading()
        negative=self.get("/api/tasks/certification-reviews",{"ids":str(task)}).json["reviews"][str(task)]
        self.assertTrue(any("第1页" in p and "不合格" in p for p in negative["review_points"]))
        self.assertIn("不合格",negative["summary"])
        reading["readings"].append({"key":"Pb","value":20,"unit":"ppm","page":2})
        save_reading()
        mismatch=self.get(path).json
        self.assertTrue(mismatch["can_approve"])
        self.assertTrue(any("Pb" in p for p in mismatch["blocking_reasons"]))
        self.assertIn("Pb",mismatch["return_reason"])
        self.assertNotIn("PBDE",mismatch["return_reason"])

    def test_list_detail_same_evidence_no_supplier_visibility_or_claim(self):
        task=self.submit_item()
        path=f"/api/tasks/{task}/certification-review"
        card=self.get(path).json
        listing="/api/tasks/certification-reviews"
        query={"ids":f"{task},999999,{task}"}
        payload=self.get(listing,query).json["reviews"]
        self.assertEqual(list(payload),[str(task)])
        self.assertEqual(payload[str(task)],{k:v for k,v in card.items() if k!="materials"})
        self.assertTrue(card["summary"])
        self.assertEqual((card["standard"],card["material_count"]),("A18",1))
        self.assertEqual(card["materials"][0]["number"],"SUMMARY-ROHS")
        self.assertEqual(card["materials"][0]["readings"]["Pb"],1)
        self.assertNotIn("a17_review",card["materials"][0])
        self.get(listing,query,user="vendor",status=403)
        self.get(path,user="vendor",status=403)
        self.get(listing,{"ids":",".join(["1"]*31)},status=400)
        with closing(connect(self.database)) as db:
            row=db.execute("select reviewer from flow_review_stage where subject='task' and ref=?",(str(task),)).fetchone()
            self.assertIsNone(row["reviewer"])
        with closing(connect(self.database)) as db,db:
            db.execute("""insert into evidence_verification
                select id,sha,1,'MISMATCH','官方回执','内部证据编号','仅供员工的核查结论','review','2026-01-01'
                from evidence where id=?""",(self.report,))
        flagged=self.get(path).json
        self.assertTrue(flagged["can_approve"])
        self.assertEqual(flagged["blocking_reasons"],card["blocking_reasons"])
        self.assertEqual(flagged["return_reason"],card["return_reason"])
        self.assertEqual(flagged["decision_token"],card["decision_token"])
        self.assertNotIn("仅供员工",str(flagged))

    def test_expired_report_changes_summary_but_allows_employee_approval(self):
        task=self.submit_item()
        path=f"/api/tasks/{task}/certification-review"
        initial=self.get(path).json
        with closing(connect(self.database)) as db,db:
            db.execute("update evidence set issued='2020-01-01',expires='2020-06-01' where id=?",(self.report,))
        changed=self.get(path).json
        self.assertTrue(changed["can_approve"])
        self.assertNotEqual(initial["decision_token"],changed["decision_token"])
        self.assertIn("过期"," ".join(changed["blocking_reasons"]))
        self.assertIn("过期",changed["materials"][0]["summary"])
        self.assertNotIn("缺有效 TEST"," ".join(changed["blocking_reasons"]))
        self.assertNotIn("缺少有效的 RoHS 报告"," ".join(changed["blocking_reasons"]))
        with closing(connect(self.database)) as db,db:
            db.execute("update evidence set values_json='invalid' where id=?",(self.report,))
        listing=self.get("/api/tasks/certification-reviews",{"ids":str(task)}).json["reviews"][str(task)]
        self.assertTrue(listing["can_approve"])
        self.assertIn("无法读取"," ".join(listing["blocking_reasons"]))
        saved=self.act("certification_decision",{"task":task,"decision":"approve",
            "expected_round":listing["round_token"],"basis":listing["decision_token"]})
        self.assertEqual(saved["state"],"CLOSED")
