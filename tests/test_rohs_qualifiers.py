import json
import unittest
from contextlib import closing
from copy import deepcopy
from unittest.mock import patch

import a18_policy
import test_certification_decision as decisions
import test_certification_screen as screens
from certification_review import review_data
from certification_screen import _reading_issue
from core import connect, one, rule_detail
from engineer_report import _discrepancies
from report_vision import validate_rows
from report_cti import cti_table
from reports import ROHS_KEYS, _table_readings
from rohs_qualifiers import effective_rows, metal_area_negative, paired_dash, verified_qualifiers
from supplier_draft import rohs_draft
from supplier_interpretation import _spec, detection_issues
from test_workflows import MATERIAL, WorkbenchCase
from workflow import readings


class QualifierTests(unittest.TestCase):
    def setUp(self):
        fields={key:dict(value=key,page=1) for key in ("number","issued","issuer")}
        self.summary=dict(kind="TEST",version="1.5",source_sha="original",sample="007",available_samples=["007"],
            page_count=2,completed_pages=[1,2],whole_report=True,unread_pages=[],fields=fields,
            preliminary=dict(status="pass",reasons=[]),
            spec_check=dict(standard="A18",source_sha=a18_policy.SHA256,status="checked",hits=[]),
            readings=[dict(key=k,page=2,raw="N.D.",value="ND",unit="mg/kg",sample="007",issue="") for k in ROHS_KEYS])
        self.values=dict.fromkeys(ROHS_KEYS,"ND")
        self.cr=next(r for r in self.summary["readings"] if r["key"]=="Cr6+")
        self.pb=next(r for r in self.summary["readings"] if r["key"]=="Pb")

    def issue(self,category="金属"):
        return _reading_issue(dict(kind="TEST",sha="original",category=category,values_json=json.dumps(self.values),
                                   summary_json=json.dumps(self.summary)),dict(sample="007"))

    def confirmed(self, category="金属"):
        with patch("core.one",return_value=dict(summary_json=json.dumps(self.summary),sample="007")):
            return verified_qualifiers(None,dict(id=1,sha="original"),self.values,category)

    def test_area_qualifiers_do_not_turn_into_ppm(self):
        self.cr.update(unit="μg/cm2",mdl_raw="0.10 µg/cm² (LOQ)")
        self.values["Cr6+"]="ND µg/cm²"
        for raw in ("N.D. ▼","ND","N.D.","Negative","阴性","未检出"):
            with self.subTest(raw=raw):
                self.cr.update(raw=raw,value="Negative" if raw in ("Negative","阴性") else "ND")
                self.assertEqual(readings({"Cr6+":raw},"test")["Cr6+"],raw)
                self.assertFalse(detection_issues("TEST",[self.cr],"金属"))
                self.assertIsNone(self.issue())
                self.assertEqual(self.confirmed(),{"Cr6+"})
                self.assertTrue(self.issue("塑胶"))
                self.assertFalse(self.confirmed("塑胶"))
                self.assertEqual(_discrepancies({"kind":"TEST"},{},"007",dict(readings=[self.cr]),self.values,"金属"),[])
        for change in (dict(raw="Positive"),dict(raw="无法判断"),dict(raw="--"),dict(raw="<LOQ"),dict(value="NA"),
                       dict(raw="0.12",value=0.12),dict(unit=""),dict(source_unit="ppm"),dict(mdl_raw="8 mg/kg")):
            self.assertFalse(metal_area_negative({**self.cr,**change},"金属","ND"),change)
        self.values["Cr6+"]="ND ppm"
        self.assertTrue(self.issue())

    def test_legacy_mass_result_with_unused_area_method_and_conflicts(self):
        original="不同页的补读结果不一致，请核对原页"
        self.cr.update(issue=original,value=None,mdl_raw="8 mg/kg")
        self.summary["readings"].append({**self.cr,"raw":"--","unit":"","mdl_raw":"0.10 μg/cm² (LOQ)"})
        self.summary["preliminary"]=dict(status="pending",reasons=[dict(reason="unresolved",key="Cr6+"),
                                                                 dict(reason="incomplete_panel",keys=["Cr6+"])])
        before=deepcopy(self.summary)
        self.assertIsNone(self.issue("塑胶"))
        self.assertEqual(before,self.summary)
        self.summary["readings"].append({**self.cr,"raw":"53","value":53,"issue":""})
        self.assertTrue(self.issue())

    def test_explicit_dashes_only_and_only_in_this_sample(self):
        # Heavy metals (Pb, Cd, Hg, Cr6+) must NEVER pass via "--"/NA on any category.
        for metal_key in ("Pb","Cd","Hg","Cr6+"):
            self.assertFalse(paired_dash({**self.pb,"key":metal_key,"raw":"--","value":"NA","unit":""},"NA","金属"))
        self.pb.update(raw="--",value="NA",unit="")
        self.values["Pb"]="NA"
        self.assertTrue(self.issue())
        self.assertFalse(self.confirmed())
        self.pb.update(raw="N.D.",value="ND",unit="mg/kg")
        self.values["Pb"]="ND"
        dbp=next(r for r in self.summary["readings"] if r["key"]=="DBP")
        dbp.update(raw="--",value="NA",unit="")
        self.values["DBP"]="NA"
        self.assertIsNone(self.issue())
        self.assertEqual(self.confirmed(),{"DBP"})
        for k in ROHS_KEYS:
            self.assertEqual(paired_dash({**dbp,"key":k},"NA","金属"),k in ("PBB","PBDE","BBP","DBP","DEHP","DIBP"))
        for raw in ("NA","N/A","-","—","",None,"ND","1000"):
            with self.subTest(raw=raw):
                dbp.update(raw=raw)
                self.assertFalse(self.confirmed())
                self.assertTrue(self.issue())
        dbp.update(raw="--",sample="008")
        self.assertFalse(self.confirmed())
        self.assertTrue(self.issue())
        dbp.update(sample="007")
        self.summary.update(source_sha="another")
        self.assertFalse(self.confirmed())
        self.summary.update(source_sha="original",unread_pages=[1])
        self.assertFalse(self.confirmed())
        self.summary.update(unread_pages=[])
        self.summary["readings"].append({**dbp,"raw":"112","value":112,"unit":"ppm"})
        self.assertFalse(self.confirmed())
        self.assertEqual([r["value"] for r in effective_rows(self.summary["readings"]) if r["key"]=="DBP"],[112])

    def test_organic_dashes_need_a_confirmed_four_metal_class(self):
        for key in ("PBB","PBDE","DEHP","DBP","BBP","DIBP"):
            row=next(r for r in self.summary["readings"] if r["key"]==key)
            original=dict(row)
            row.update(raw="--",value="NA",unit="")
            self.values[key]="NA"
            for category in ("金属","metal","不锈钢","金属镀层"):
                with self.subTest(key=key,category=category):
                    self.assertIsNone(self.issue(category))
                    self.assertEqual(self.confirmed(category),{key})
            for category in ("塑胶","plastic","橡胶","玻璃","陶瓷","焊料","无铅焊料","PCB","未知",None):
                with self.subTest(key=key,category=category):
                    self.assertIn(key,self.issue(category))
                    self.assertIn("人工复核",self.issue(category))
                    self.assertFalse(self.confirmed(category))
            row.update(original)
            self.values[key]="ND"

    def test_chromium_needs_a_real_method_and_numeric_mass_keeps_actual_limit(self):
        self.cr.update(raw="--",value="NA")
        self.values["Cr6+"]="NA"
        self.assertTrue(self.issue())
        self.assertFalse(self.confirmed())
        rule=next(r for r in a18_policy.screening_rules() if r["substances"]==["Cr6+"] and "金属" in r["materials"])
        for value,verdict in (("NA","PENDING"),("ND","PASS"),(0,"PASS"),(rule["ppm"],"PASS"),(rule["ppm"]+1,"FAIL")):
            row=rule_detail(rule,{"Cr6+":value},{},accept_rohs_nd=True,confirmed={"Cr6+"})
            self.assertEqual(row["verdict"],verdict)
            self.assertEqual(row["measured"],value if type(value) is int else None)

    def test_mass_result_uses_only_the_matching_metal_threshold(self):
        for value in (12,500,501):
            with self.subTest(value=value):
                self.cr.update(raw=str(value),value=value,unit="mg/kg")
                self.values["Cr6+"]=value
                self.summary["spec_check"]=_spec(self.summary["readings"],[],[],"A18")
                self.assertEqual(bool(self.issue()),value>500)
                self.assertTrue(self.issue("表面金属镀层"))
                self.values["Cr6+"]="ND"
                self.assertTrue(self.issue())

    def test_table_columns_and_per_sample_method_selection(self):
        layout=("Test Item(s)  Unit(s)  MDL  A1  A2\n"
                "Lead (Pb)  mg/kg  2  --  71\n"
                "Hexavalent Chromium (Cr(VI))  mg/kg  8  --  31\n"
                "Hexavalent Chromium (Cr(VI))  μg/cm²  0.10  N.D. ▼  --")
        draft=rohs_draft([(2,layout,layout)])
        self.assertFalse(draft["warning"])
        self.assertEqual({(r["key"],r["sample"]):r["value"] for r in draft["records"]},
                         {("Cr6+","A1"):"ND",("Cr6+","A2"):31,("Pb","A1"):"NA",("Pb","A2"):71})
        table=dict(headers=["Test Item(s)","Result","MDL","Limit"],
                   rows=[["Cr6+","--","8 mg/kg","1000 mg/kg"],["Cr6+","N.D. ▼","0.10 μg/cm² (LOQ)","1000 mg/kg"],
                         ["Pb","--","2 mg/kg","1000 mg/kg"]])
        records=validate_rows(dict(test_tables=[table]),"TEST",1,whole_report=True)
        self.assertEqual([(r["key"],r["raw"],r["value"]) for r in records],[("Cr6+","N.D. ▼","ND"),("Pb","--","NA")])
        table["rows"][0][1]="42 mg/kg"
        records=validate_rows(dict(test_tables=[table]),"TEST",1,whole_report=True)
        self.assertTrue(all(r["issue"] for r in records if r["key"]=="Cr6+"))
        heading="Tested Item(s)                  Result    MDL          Limit"
        cti="\n".join([heading," "*heading.index("Result")+"003",
                      "Hexavalent Chromium (Cr(VI))    --        8 mg/kg         1000 mg/kg",
                      "Hexavalent Chromium (Cr(VI))    N.D. ▼    0.10 µg/cm²     1000 mg/kg"])
        result,notes,warning=_table_readings([("CTI",3,cti_table(cti,include_units=True))])
        self.assertIsNone(warning)
        self.assertFalse(notes)
        self.assertEqual(result["Cr6+"]["unit"],"µg/cm²")
        self.assertEqual(result["Cr6+"]["value"],"ND")


class QualifierScreenTests(WorkbenchCase):
    def test_verified_surface_qualifier_does_not_use_a_ppm_concentration(self):
        values={**dict.fromkeys(ROHS_KEYS,"ND"),"Cr6+":"ND µg/cm²","DIBP":0}
        decisions.CertificationDecisionTests.submit(self,values=values,usage_path=[dict(name="普通",qty=1)])
        with closing(connect(self.database)) as db, db:
            task=one(db,"select * from task where id=?",self.task)
            summary=screens.CertificationScreenTests.bind_readings(self,db)
            screens.CertificationScreenTests.bind_issuer(self,db)
            self.assertEqual(review_data(db,task)[2]["screen"]["status"],"MANUAL")
            next(r for r in summary["readings"] if r["key"]=="Cr6+").update(
                raw="N.D. ▼",value="ND",unit="μg/cm2",mdl_raw="0.10 µg/cm² (LOQ)")
            db.execute("update supplier_report_reading set summary_json=? where evidence_id=?",(json.dumps(summary),self.report))
            assessment,_,review=review_data(db,task)
            detail=next(r for r in assessment["details"] if r["substances"]==["Cr6+"])
            self.assertEqual(detail["verdict"],"PASS")
            self.assertIsNone(detail["measured"])
            self.assertEqual(detail["reported_readings"],{"Cr6+":"ND µg/cm²"})
            self.assertEqual(review["screen"]["status"],"ELIGIBLE",review["screen"])

    def test_verified_dash_cannot_clear_required_glass_result_or_sum(self):
        values={**dict.fromkeys(ROHS_KEYS,"ND"),"DBP":"NA","DIBP":0}
        decisions.CertificationDecisionTests.submit(self,values=values,usage_path=[dict(name="普通",qty=1)])
        with closing(connect(self.database)) as db, db:
            db.execute("update material set class='玻璃' where id=?",(MATERIAL,))
            task=one(db,"select * from task where id=?",self.task)
            summary=screens.CertificationScreenTests.bind_readings(self,db)
            screens.CertificationScreenTests.bind_issuer(self,db)
            self.assertEqual(review_data(db,task)[2]["screen"]["status"],"MANUAL")
            next(r for r in summary["readings"] if r["key"]=="DBP").update(raw="--",value="NA",unit="")
            db.execute("update supplier_report_reading set summary_json=? where evidence_id=?",(json.dumps(summary),self.report))
            assessment,_,review=review_data(db,task)
            detail=next(r for r in assessment["details"] if r["substances"]==["DBP"])
            self.assertEqual(detail["verdict"],"PENDING")
            self.assertIsNone(detail["measured"])
            self.assertEqual(detail["qualifiers"],{"DBP":"NA"})
            self.assertEqual(review["screen"]["status"],"MANUAL",review["screen"])
            self.assertIn("DBP",str(review["screen"]["reasons"]))
            self.assertTrue(review["can_approve"])
            from certification_auto import review_one
            with patch("certification_auto.approval_paused",return_value=False):
                self.assertEqual(review_one(db,self.task,apply=True)["status"],"MANUAL")
            self.assertEqual(one(db,"select state from task where id=?",self.task)["state"],"REVIEW")
            total=dict(path="test",op="<=",ppm=50,substances=["Pb","Cr6+","Cd","Hg"])
            self.assertEqual(rule_detail(total,{**values,"Pb":"NA"},{},accept_rohs_nd=True,confirmed={"Pb"})["verdict"],"PENDING")
