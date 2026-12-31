"""Exercise the engineer's report decision through the normal review and issuer endpoints."""
import base64
import json
import unittest
from contextlib import closing
from unittest.mock import patch

import a18_policy
from core import connect
from engineer_report import _discrepancies, model_review_guide
from prompt_templates import engineer_report_guidance
from report_comparison import ComparisonUnavailable
from reports import ROHS_KEYS
from test_workflows import MATERIAL, RELATION, WorkbenchCase, future_clock, pdf_fixture


class EngineerReadingsTest(unittest.TestCase):
    def test_rohs_negative_means_nd_only_for_chromium_in_the_selected_sample(self):
        source=dict(key="Cr6+",raw="Negative",value=None,issue="请核对原文限定符、单位或读数",
                    unit="µg/cm²",sample="A",page=2)
        report={"kind":"TEST"}
        reading={"sample":"A","readings":[source]}
        self.assertTrue(_discrepancies(report,{},"A",reading,{"Cr6+":"ND"})[0]["unconfirmed"])
        conflict=_discrepancies(report,{},"A",reading,{"Cr6+":0.2})[0]
        self.assertEqual(conflict["field"],"Cr6+")
        self.assertTrue(conflict["unconfirmed"])
        confirmed={**source,"value":"Negative","issue":""}
        reading["readings"]=[confirmed]
        self.assertTrue(_discrepancies(report,{},"A",reading,{"Cr6+":"ND"}))
        self.assertEqual(_discrepancies(report,{},"A",reading,{"Cr6+":"ND µg/cm²"}),[])
        reading["readings"]=[{**source,"issue":"同一样品同一检测项读数不一致，请对照原页"}]
        self.assertTrue(_discrepancies(report,{},"A",reading,{"Cr6+":"ND"})[0]["unconfirmed"])
        reading["readings"]=[{**source,"key":"Cd","unit":"ppm","value":"Negative","issue":""}]
        self.assertEqual(_discrepancies(report,{},"A",reading,{"Cd":"ND"})[0]["field"],"Cd")

    def test_supplemental_conclusion_compares_equivalent_terms_and_preserves_qualifiers(self):
        reading={"fields":{"conclusion":{"value":"PASS","page":1}}}
        report={"kind":"HALOGEN"}
        self.assertEqual(_discrepancies(report,{"conclusion":"合格"},"",reading,{}),[])
        for entered in ("不符合","部分项目合格"):
            with self.subTest(entered=entered):
                self.assertEqual(_discrepancies(report,{"conclusion":entered},"",reading,{})[0]["field"],"报告自身结论")

    def test_chromium_nd_conflicting_mass_and_area_sources_require_review(self):
        from reports import _table_readings
        columns=[("Cr6+","ND","A","mg/kg","ND"),("Cr6+","Negative","A","µg/cm²","Negative")]
        readings,notes,_=_table_readings([("SGS",2,(columns,["A"],False))])
        self.assertFalse(readings)
        self.assertIn("Cr6+",notes)

    def test_converted_reach_concentration_compares_ppm_and_shows_original_percent(self):
        reading={"readings":[dict(key="SVHC",raw="0.15",source_unit="wt%",unit="ppm",value=1500,page=2)]}
        self.assertEqual(_discrepancies({},{},"",reading,{"SVHC":1500}),[])
        finding=_discrepancies({},{},"",reading,{"SVHC":150})[0]
        self.assertEqual((finding["reported"],finding["entered"],finding["page"]),("0.15 wt%","150 ppm",2))

    def test_engineer_model_guide_limits_four_steps_and_prioritizes_blocking_issue(self):
        report=dict(kind="TEST",blockers=["报告已过期"],differences=[{"field":"Cd","page":3}],missing_items=["Pb"],
                    standard_alerts=[])
        def proposed(key,prompt,feature,validate,**kwargs):
            self.assertIn(engineer_report_guidance("TEST"),prompt)
            self.assertNotIn("报告已过期",prompt)
            for term in ("真伪","验真","核验状态","二维码","机构原始报告","官网"):
                self.assertNotIn(term,prompt)
            self.assertEqual(kwargs["max_tokens"],450)
            return validate({"checks":["sample","signatures","difference","coverage"]})
        with patch("ai_review._request_json",side_effect=proposed),patch("ai_review._bounded_file",return_value=""):
            guide=model_review_guide(report)
        self.assertEqual(len(guide["checks"]),4)
        self.assertIn("报告已过期",guide["checks"][0])
        self.assertIn("Cd（第 3 页）",guide["checks"][1])
        self.assertFalse(guide["executed_by_model"])

    def test_report_number_keeps_leading_zeroes_and_revision_letter_case(self):
        for original,entered in (("001203","1203"),("TEST-R1a","TEST-R1A")):
            with self.subTest(original=original):
                reading={"fields":{"number":{"value":original,"page":1}}}
                self.assertEqual(_discrepancies({"number":entered},{},"",reading,{}),[
                    {"field":"报告编号","reported":original,"entered":entered,"page":1}])

    def test_qualified_result_and_surface_unit_and_pages_preserved(self):
        reading={"fields":{},"sample":"B","readings":[
            dict(key="Cd",raw="ND",unit="mg/kg",value="ND",sample="A",page=1),
            dict(key="Cr6+",raw="0.02",unit="µg/cm²",value=0.02,sample="B",page=3),
            dict(key="Hg",raw="<2",unit="ppm",value=None,issue="限定值",sample="B",page=2),
            dict(key="Pb",raw="12",unit="mg/kg",value=12,sample="B",page=1)]}
        rows=_discrepancies({},{},"B",reading,{"Cd":1,"Cr6+":0.02,"Hg":"ND","Pb":12})
        self.assertEqual([(r["field"],r["page"]) for r in rows],[("Cr6+",3),("Hg",2)])
        self.assertEqual(_discrepancies({},{},"A",reading,{})[0]["field"],"样品")


class EngineerDetectionLimitsTest(WorkbenchCase):
    def test_latest_report_uses_verified_class_and_keeps_independent_limits(self):
        from datetime import date
        from core import latest
        from engineer_report import review_report
        self.setup_material()
        evidence=self.upload("TEST","SYNTHETIC-BOUND",dict.fromkeys(ROHS_KEYS,"ND"))
        with closing(connect(self.database)) as db, db:
            report=latest(db,MATERIAL,1)["TEST"]
            def warnings(category,mdl="3",limit="1000"):
                reading={"readings":[dict(key="Cr6+",value="ND",raw="ND",unit="ppm",page=1,
                                          mdl_raw=mdl,limit_raw=limit)]}
                db.execute("update material set class=? where id=?",(category,MATERIAL))
                db.execute("""insert into supplier_report_reading(evidence_id,summary_json,supplier_note)
                              values(?,?,'') on conflict(evidence_id) do update set summary_json=excluded.summary_json""",
                           (evidence,json.dumps(reading)))
                result=review_report(db,report,date.today().isoformat())
                return [r["reason"] for r in result["differences"] if r["field"]=="检出限"]
            for category in ("塑胶","plastic","金属","不锈钢","PCB","皮革","leather","","未分类"):
                self.assertEqual(warnings(category),[],category)
            self.assertFalse(warnings("未分类","3.01"))
            self.assertTrue(any("包装" in r for r in warnings("塑胶","50")))
            self.assertTrue(any("其他材料" in r for r in warnings("金属","500")))
            self.assertTrue(any("报告限值" in r for r in warnings("塑胶","3","3")))
            db.execute("update material set revision=2 where id=?",(MATERIAL,))
            self.assertFalse(warnings("金属"))
            self.assertTrue(any("包装" in r for r in warnings("金属","50")))


@unittest.skipUnless(a18_policy.reference_path().is_file(),"需要受控 A18 原件")
class EngineerReportFlowTests(WorkbenchCase):
    def begin(self, supplemental_kind=None):
        task=self.setup_material()
        self.act("standard",a18_policy.company_standard())
        self.act("chemical",{"cas":"7732-18-5","name":"合成测试用水","aliases":[]})
        self.act("composition",{"material":MATERIAL,"cas":"7732-18-5","ppm":1_000_000},"vendor")
        self.upload("MSDS","SYNTHETIC-A18-MSDS")
        number="SYNTHETIC-ENGINEER-TEST"
        self.report_id=self.upload("TEST",number,dict.fromkeys(ROHS_KEYS,1))
        if supplemental_kind:
            self.upload(supplemental_kind,"SYNTHETIC-TERM-"+supplemental_kind,life=0)
        self.original=pdf_fixture(number)
        self.act("submit",{"material":MATERIAL},"vendor")
        self.act("approve",{"material":MATERIAL})
        self.act("link",self.link(),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(task)
        self.act("task_submit",{"task_id":task},"vendor")
        self.task=task
        self.path=f"/api/tasks/{task}/material-checks"
        self.issuer=f"/api/evidence/{self.report_id}/authenticity"
        self.sha=self.get(self.issuer).json["report"]["sha"]
        self.token=self.post("/api/reviews/start",{"task_id":task}).json["round_token"]
        checks=self.get(self.path).json
        self.act("a17_review",{"task":task,"revision":1,"material":MATERIAL,"customer":"公司",
            "a17_application":"普通","a17_review_note":"合成练习：普通金属，已核实报告第1页。",
            "expected_round":self.token,"expected_versions":checks["versions"],"basis":checks["materials"][0]["basis"]})

    def card(self):
        return self.get(self.path).json["materials"][0]

    def historical_result(self):
        return self.get(self.issuer).json["verification_result"]

    def confirm(self,card,note="",status=200):
        return self.post(self.path,{"material":MATERIAL,"decision":"确认","basis":card["basis"],
                                    "note":note,"expected_round":self.token},status=status)

    def compare(self,pdf,version=0,status=200):
        return self.post(self.issuer+"/compare",dict(version=version,sha=self.sha,reference="机构回执 TEST-001",
                  official_pdf=base64.b64encode(pdf).decode()),status=status)

    def test_unavailable_allows_close_and_preserves_snapshot_after_issuer_update(self):
        self.begin()
        self.post(self.issuer+"/compare",dict(sha=self.sha,version=0,reason="机构系统需要验证码"))
        card=self.card()
        self.assertNotIn("third_party",card["engineer_reports"][0])
        self.assertEqual(self.historical_result()["status"],"UNVERIFIABLE")
        self.confirm(card,"已逐项核对原件。")
        self.act("close",{"task":self.task})
        self.compare(pdf_fixture("different"),1)
        self.assertEqual(self.historical_result()["status"],"DIFFERENT")
        self.assertEqual(self.card()["engineer_reports"],card["engineer_reports"])
        self.assertEqual(self.get("/api/erp/v1/certifications",RELATION,"erp").json["DATA"]["sources"][0]
                         ["certification_state"],"CURRENT")
        self.get(self.path,user="vendor",status=403)
        self.post(f"/api/tasks/{self.task}/report-advice",{},user="vendor",status=403)
        self.assertNotIn("third_party",str(self.get("/api/tasks/"+str(self.task),user="vendor").json))

    def test_history_is_retained_but_is_not_part_of_the_new_content_review(self):
        self.begin()
        self.confirm(self.card(),"已逐项核过合成报告。")
        signed=self.card()
        self.compare(pdf_fixture("SYNTHETIC CHANGED VALUE"))
        self.post(self.issuer+"/compare",dict(sha=self.sha,version=1,reason="本次未能取回原件"))
        card=self.card()
        self.assertEqual(self.historical_result()["status"],"DIFFERENT")
        self.assertEqual(card["basis"],signed["basis"])
        self.assertEqual(card["manual"],signed["manual"])
        self.assertNotIn("third_party",card["engineer_reports"][0])
        self.act("close",{"task":self.task})

    def test_previously_closed_certificate_keeps_its_original_reuse_basis(self):
        import core
        self.begin()
        basis=core.certification_basis
        with patch.object(core,"certification_basis",side_effect=lambda db,s,c:basis(db,s,c,legacy=True)):
            self.confirm(self.card(),"已核对。")
            self.act("close",{"task":self.task})
        def state():
            return self.get("/api/erp/v1/certifications",RELATION,"erp").json["DATA"]["sources"][0]["certification_state"]
        self.assertEqual(state(),"CURRENT")
        with closing(connect(self.database)) as db,db:
            db.execute("""insert into report_metadata(evidence_id,issuer,conclusion) values(?, 'Synthetic', 'changed')
                        on conflict(evidence_id) do update set conclusion=excluded.conclusion""",(self.report_id,))
        self.assertEqual(state(),"NEEDS_REVIEW")

    def test_verification_cites_the_receipt_that_determined_the_outcome(self):
        self.begin()
        self.compare(self.original)
        self.assertEqual(self.historical_result()["reference"],"机构回执 TEST-001")
        with patch("report_comparison.compare_pdfs",side_effect=ComparisonUnavailable("稍后重试")):
            self.post(self.issuer+"/compare",dict(version=1,sha=self.sha,reference="机构复核件 TEST-002",
                      official_pdf=base64.b64encode(pdf_fixture("reissued example")).decode()),status=503)
        pending=self.historical_result()
        self.assertEqual((pending["status"],pending["reference"]),("AWAITING_COMPARISON","机构复核件 TEST-002"))
        self.post(self.issuer,dict(sha=self.sha,version=0,source="issuer_reply",status="MISMATCH",
                  reference="机构书面更正 TEST-003",note="机构确认送审件所列样品与其登记不符"))
        card=self.card()
        conclusion=self.historical_result()
        self.assertEqual((conclusion["status"],conclusion["reference"]),("DIFFERENT","机构书面更正 TEST-003"))
        self.assertIn("样品",conclusion["note"])
        self.assertNotIn("third_party",card["engineer_reports"][0])

    def test_unreadable_official_upload_does_not_leave_a_permanent_review_block(self):
        self.begin()
        broken=b"%PDF-1.7\ntruncated laboratory download"
        self.compare(broken,status=400)
        self.assertEqual(self.historical_result()["status"],"NOT_CHECKED")
        with patch("report_comparison.compare_pdfs",side_effect=ComparisonUnavailable("稍后重试")):
            self.compare(self.original,status=503)
        self.compare(broken,status=400)
        pending=self.historical_result()
        self.assertEqual(pending["status"],"AWAITING_COMPARISON")
        self.assertEqual(len(pending["pending"]),1)
        self.compare(self.original)
        verified=self.historical_result()
        self.assertEqual((verified["status"],verified["pending"]),("IDENTICAL",[]))
        self.compare(pdf_fixture("different official original"),version=1)
        self.compare(broken,version=2,status=400)
        self.assertEqual(self.historical_result()["status"],"DIFFERENT")

    def test_issuer_pending_does_not_block_but_source_mismatch_needs_review_note(self):
        self.begin()
        with patch("report_comparison.compare_pdfs",side_effect=ComparisonUnavailable("稍后重试")):
            self.compare(self.original,status=503)
        self.assertEqual(self.historical_result()["status"],"AWAITING_COMPARISON")
        self.assertNotIn("third_party",self.card()["engineer_reports"][0])
        self.compare(self.original)
        original_reading={"version":"1.4","source_sha":self.sha,"kind":"TEST","fields":{},"readings":[
            {"key":"Pb","value":12,"raw":"12","unit":"ppm","sample":"","page":2}],
            "preliminary":{"status":"pending"},"remark_text":"核对报告第2页"}
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_report_reading(evidence_id,summary_json,supplier_note) values(?,?,?)",
                       (self.report_id,json.dumps(original_reading),"供应商说明"))
        card=self.card()
        item=card["engineer_reports"][0]
        self.assertNotIn("third_party",item)
        self.assertEqual(item["differences"][0]["page"],2)
        self.assertIn("供应商说明",item["remarks"])
        self.assertEqual(item["suggestion"],"人工核对")
        self.confirm(card,status=400)
        with patch("engineer_report.model_review_guide",return_value={"checks":["对照第2页"],"executed_by_model":False}):
            advice=self.post(f"/api/tasks/{self.task}/report-advice",dict(customer="公司",material=MATERIAL,
                basis=card["basis"],evidence=self.report_id)).json
        self.assertFalse(advice["executed_by_model"])
        self.confirm(card,"合成演练：核实第2页，黄铜合金样品B，识别列错误，申报为1 ppm。")

    def test_signed_halogen_report_expires_before_closure(self):
        self.begin("HALOGEN")
        self.confirm(self.card(),"已核对当日有效的报告。")
        with patch("core.date",future_clock(1)):
            self.act("close",{"task":self.task},status=400)

    def test_closed_reach_report_expiry_updates_erp_but_keeps_historical_approval(self):
        self.begin("REACH")
        self.confirm(self.card(),"已核对当日有效的报告。")
        self.act("close",{"task":self.task})
        def erp_status():
            return self.get("/api/erp/v1/certifications",RELATION,"erp").json["DATA"]["sources"][0]
        self.assertEqual(erp_status()["certification_state"],"CURRENT")
        with patch("core.date",future_clock(1)):
            status=erp_status()
            self.assertEqual(status["certification_state"],"NEEDS_REVIEW")
            self.assertEqual(status["workflow_state"],"COMPLETED")
            self.assertTrue(self.get(self.path).json["snapshot"])
