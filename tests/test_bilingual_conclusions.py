"""Bilingual report conclusions, using only synthetic report data."""
import json
from contextlib import closing
from unittest import TestCase

from core import connect
from engineer_report import _discrepancies
from material_auto import review_material
from reports import ROHS_KEYS
from supplier_draft import report_conclusion
from supplier_interpretation import _preliminary, report_conclusion_status
import test_material_auto
from test_workflows import MATERIAL, WorkbenchCase


class BilingualConclusionTests(TestCase):
    def test_complete_synonyms_in_either_order(self):
        for expected,labels in (
            ("pass",("PASS","passed","符合","合格","Compliant","符合 PASS","合格 (PASS)",
                     "PASS / 符合","符合/ Pass","passed（合格）","合格／Compliant")),
            ("fail",("不合格","不符合","Fail","failed","Not compliant","non-compliant",
                     "不合格 FAIL","Failed / 不符合","不符合（Not compliant）","non-compliant (不合格)",
                     "Not Pass","not passed","NG","不符合要求","Fail (see note)","不合格（见备注）")),
        ):
            for label in labels:
                with self.subTest(label=label):
                    self.assertEqual(report_conclusion_status(label),expected)

    def test_incomplete_mixed_and_qualified_labels_remain_unresolved(self):
        for label in (None,"","  ","-","NA","待确认","可能符合","PASS?","合格 (PASS",
                      "符合 / FAIL","不合格 PASS","不符合 (Compliant)","PASS/FAIL","合格 / 不合格",
                      "PASS / 符合 / FAIL","部分项目合格","有条件符合 PASS","符合/ Pass（限样品1）",
                      "PASS (符合) subject to confirmation","PASS with exemption 7(a)","符合（豁免）",
                      "不符合（豁免后符合）","PASS PDF","PASS / 合格*"):
            with self.subTest(label=label):
                self.assertIsNone(report_conclusion_status(label))

    def test_report_text_and_discrepancy_keep_the_original_conclusion(self):
        field=report_conclusion([(2,"","检测结论：符合/ Pass")])
        self.assertEqual(field,dict(value="符合/ Pass",raw="符合/ Pass",page=2))
        def compare(entered):
            return _discrepancies({"kind":"HALOGEN"},{"conclusion":entered},"",
                                  {"fields":{"conclusion":field}}, {})
        self.assertEqual(compare("合格"),[])
        for label in ("不合格 (FAIL)","有条件合格","符合（豁免）"):
            finding,=compare(label)
            self.assertEqual((finding["reported"],finding["entered"],finding["page"]),("符合/ Pass",label,2))

    def test_report_verdict_cannot_override_measured_values(self):
        rows=[dict(key=k,value="ND",raw="ND",unit="ppm",page=2) for k in ROHS_KEYS]
        def evaluate(label):
            return _preliminary("TEST",rows,{"conclusion":{"value":label,"page":1}},False,[])
        negative=evaluate("不合格 (Fail)")
        self.assertEqual(negative["status"],"pending")
        self.assertIn(dict(reason="conclusion_conflict",page=1),negative["reasons"])
        rows[0].update(value=1500,raw="1500",limit_raw="1000")
        positive=evaluate("PASS / 符合")
        self.assertEqual(positive["status"],"fail")
        self.assertIn(dict(reason="conclusion_conflict",page=1),positive["reasons"])


class MaterialConclusionTests(WorkbenchCase):
    def test_only_an_explicit_unqualified_pass_can_clear_the_conclusion_check(self):
        test_material_auto.MaterialAutoTests.prepare(self)
        with closing(connect(self.database)) as db, db:
            for label in ("符合/ Pass","合格 (PASS)","不合格 FAIL","符合 / FAIL","PASS（豁免）","有条件符合","",None):
                with self.subTest(label=label):
                    fields=self.summary["fields"]
                    if label is None:
                        fields.pop("conclusion")
                    else:
                        fields["conclusion"]=dict(value=label,page=1)
                    db.execute("update supplier_report_reading set summary_json=? where evidence_id=?",
                               (json.dumps(self.summary),self.report))
                    result=review_material(db,MATERIAL)
                    expected="ELIGIBLE" if label in ("符合/ Pass","合格 (PASS)") else "MANUAL"
                    self.assertEqual(result["status"],expected,result)
