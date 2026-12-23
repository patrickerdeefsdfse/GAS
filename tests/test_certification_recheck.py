"""An earlier 'checked' receipt cannot override the current A18 screening."""
import json
from unittest import TestCase

import a18_policy
from certification_screen import _reading_issue
from reports import ROHS_KEYS
from supplier_interpretation import _spec


class ReceiptRecheckTests(TestCase):
    def reading(self, key, value, **more):
        return dict(dict(key=key, value=value, raw=str(value), page=1, unit="ppm", sample=""), **more)

    def issue(self, kind, readings, **values):
        summary=dict(version="1.5",source_sha="test",kind=kind,readings=readings,available_samples=[],
                     whole_report=True,page_count=1,completed_pages=[1],unread_pages=[],text_completed_pages=[1],
                     fields={key:dict(page=1,value="label") for key in ("number","issued","issuer","sample_name")},
                     preliminary=dict(status="pass",reasons=[]),
                     spec_check=dict(standard="A18",source_sha=a18_policy.SHA256,status="checked",hits=[]))
        source=dict(sha="test",kind=kind,summary_json=json.dumps(summary),values_json=json.dumps(values))
        return _reading_issue(source,{})

    def test_historical_checked_receipt_without_page_evidence_needs_manual_review(self):
        previous={"source_sha":"test","version":"1.5","kind":"TEST","unread_pages":[],
                  "spec_check":{"status":"checked","hits":[]}}
        issue=_reading_issue(dict(kind="TEST",sha="test",summary_json=json.dumps(previous)),{})
        self.assertIn("逐页",issue)

    def test_halogen_combined_report_threshold_and_fluorine_scope_are_rechecked(self):
        for cl,br,f,expected in ((600,450,0,set()), (600,600,0,{"Cl+Br"}), (700,350,0,set()),
                                 (701,0,0,{"Cl"}), (0,701,0,{"Br"}), (600,600,500,{"Cl+Br","F"}),
                                 (0,0,1,{"F"}), (0,0,51,{"F"})):
            with self.subTest(cl=cl,br=br,f=f):
                rows=[self.reading("Cl",cl), self.reading("Br",br,unit="mg/kg"), self.reading("F",f)]
                spec=_spec(rows,[],[],"A18")
                self.assertEqual({h["key"] for h in spec["hits"]},expected)
                for hit in spec["hits"]:
                    self.assertEqual(hit["type"],"pending_scope")
                    if hit["key"]=="Cl+Br":
                        self.assertEqual(hit["limit"],1050)
                        self.assertEqual(hit["value"],cl+br)
                self.assertEqual(bool(self.issue("HALOGEN",rows)),bool(expected))

    def test_do_not_sum_different_samples_or_invent_an_nd_number(self):
        rows=[self.reading("Cl",600), self.reading("Br",600,sample="other"), self.reading("F",0)]
        self.assertFalse(_spec(rows,[],[],"A18")["hits"])
        self.assertTrue(self.issue("HALOGEN",rows))
        rows[1]=self.reading("Br","ND")
        self.assertFalse(_spec(rows,[],[],"A18")["hits"])
        self.assertTrue(self.issue("HALOGEN",rows))

    def test_nd_requires_mass_in_both_source_and_normalized_fields(self):
        rows=[self.reading(k,"ND") for k in ROHS_KEYS]
        self.assertIsNone(self.issue("TEST",rows))
        for change in (dict(unit="µg/cm²"),dict(unit=""),dict(source_unit="ug/cm2"),dict(raw="ND µg/cm²"),
                       dict(value="Negative μg/cm²"),dict(raw="<LOQ"),dict(raw="10")):
            with self.subTest(change=change):
                altered=[{**r,**change} if r["key"]=="Cr6+" else r for r in rows]
                self.assertTrue(self.issue("TEST",altered))
        self.assertTrue(self.issue("TEST",rows,**{"Cr6+":"ND µg/cm²"}))

    def test_trace_plasticizers_need_a_scope_decision_and_are_not_blanket_failures(self):
        for substance in ("DEHP","DBP","BBP"):
            for value,tag in ((0,None),("ND",None),(0.01,"pending_scope"),(100,"pending_scope"),(101,"over_limit")):
                with self.subTest(substance=substance,value=value):
                    rows=[self.reading(k,value if k==substance else "ND") for k in ROHS_KEYS]
                    hits=_spec(rows,[],[],"A18")["hits"]
                    self.assertEqual([h["type"] for h in hits],[tag] if tag else [])
                    self.assertEqual(bool(self.issue("TEST",rows)),bool(tag))
