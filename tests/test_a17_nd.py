import unittest

from a17_bounds import _original_cr6_unit, nd_applications, resolve_a17_nd, validate_nd_bounds
from a17_policy import company_standard


def detail(substances, limit=80, **extra):
    return dict({"source":"公司","version":"A17","path":"test","op":"<=","limit":limit,
                 "substances":substances,"verdict":"PENDING","measured":None,"missing":substances.copy()},**extra)


class A17DetectionLimitTest(unittest.TestCase):
    def test_options_follow_active_a17_rules_by_class_application_and_unit(self):
        rules=[("公司","A17","anchor",r) for r in company_standard()["rules"]]
        rules.append(("客户","A17","anchor",{**rules[0][3],"substances":["DEHP"]}))
        values=dict.fromkeys(["Hg","Pb","Cr6+","PBB","DEHP"],"ND")
        values.update(Cd="NA",BBP=0)
        by_app,notes=nd_applications(rules,"金属",values,"unknown")
        self.assertEqual(by_app,{"普通":["Hg","Cr6+"],"包装":["Pb","Hg","Cr6+"],"电池":["Pb","Hg"]})
        self.assertFalse(any(notes.values()))
        by_app,notes=nd_applications(rules,"金属",values,"area")
        self.assertEqual(by_app["包装"],["Pb","Hg"])
        self.assertTrue(notes["包装"])
        self.assertFalse(notes["电池"])
        self.assertEqual(nd_applications(rules,"表面金属镀层",values,"area")[0]["普通"],["Hg"])
        self.assertFalse(nd_applications(rules,"其他",values,"unknown")[0]["普通"])

    def test_read_original_unit_only_for_a_matching_nd_result_and_sample(self):
        def reading(sample,unit):
            return {"sample":sample,"unit":unit,"key":"Cr6+","value":"ND","issue":""}
        area,mass=reading("A1","µg/cm²"),reading("A2","mg/kg")
        draft={"samples":["A1","A2"],"records":[area,mass]}
        self.assertEqual(_original_cr6_unit(draft,None),"unknown")
        self.assertEqual(_original_cr6_unit(draft,"A1"),"area")
        self.assertEqual(_original_cr6_unit(draft,"A2"),"ppm")
        self.assertEqual(_original_cr6_unit(draft,"A3"),"unknown")
        draft["records"].append(reading("A2","ug/cm2"))
        self.assertEqual(_original_cr6_unit(draft,"A2"),"conflict")

    def test_mass_proof_cannot_be_carried_from_unknown_or_area_unit(self):
        values={"Cr6+":"ND"}
        old={"Cr6+":{"ppm":2,"page":1}}
        checked={"Cr6+":{**old["Cr6+"],"unit":"ppm"}}
        for dimension in ["area","conflict","unknown"]:
            with self.assertRaises(ValueError):
                validate_nd_bounds(old,values,page_count=2,chromium_unit=dimension)
            row=detail(["Cr6+"])
            resolve_a17_nd([row],values,old,chromium_unit=dimension)
            self.assertEqual(row["verdict"],"PENDING")
        for dimension in ["area","conflict"]:
            with self.assertRaises(ValueError):
                validate_nd_bounds(checked,values,page_count=2,chromium_unit=dimension)
        checked=validate_nd_bounds(checked,values,page_count=2,chromium_unit="unknown")
        row=detail(["Cr6+"])
        resolve_a17_nd([row],values,checked,chromium_unit="unknown")
        self.assertEqual(row["verdict"],"PASS")

    def test_combination_uses_upper_bound_and_keeps_original_reading(self):
        values = {"Pb":50,"Cd":"ND","Hg":20,"Cr6+":5}
        proof = validate_nd_bounds({"Cd":{"ppm":5,"page":2}},values,page_count=2)
        row = detail(list(values))
        resolve_a17_nd([row],values,proof)
        self.assertEqual((row["verdict"],row["upper_bound_ppm"],row["measured"]),("PASS",80,None))
        self.assertEqual(values["Cd"],"ND")
        row = detail(list(values),op="<")
        resolve_a17_nd([row],values,proof)
        self.assertEqual(row["verdict"],"PENDING")

    def test_missing_and_high_detection_limit_remain_pending_and_known_excess_fails(self):
        values = {"Pb":40,"Hg":"NA","Cd":"ND"}
        proof = validate_nd_bounds({"Cd":{"ppm":81,"page":1}},values,page_count=2)
        for row in (detail(["Cd"]),detail(["Cd","Hg"]),detail(["Pb","Hg"])):
            resolve_a17_nd([row],values,proof)
            self.assertEqual(row["verdict"],"PENDING")
        row = detail(["Pb","Cd"],limit=30)
        resolve_a17_nd([row],values,{})
        self.assertEqual(row["verdict"],"FAIL")

    def test_proof_matches_report_and_scope(self):
        values={"铅":"ND","Cd":"NA","Hg":2}
        for key, ppm, page in (("Pb",0,1),("Pb",1,3),("Pb","NaN",1),("Pb",False,1),
                               ("Pb",1,0),("Cd",1,1),("Hg",1,1),("BBP",1,1)):
            with self.subTest(key=key,ppm=ppm,page=page),self.assertRaises(ValueError):
                validate_nd_bounds({key:{"ppm":ppm,"page":page}},values,page_count=2)
        proof=validate_nd_bounds({"Pb":{"ppm":1,"page":1}},values,page_count=2)
        for extra in ({"source":"客户"},{"version":"old"},{"path":"composition"}):
            row=detail(["Pb"],**extra)
            resolve_a17_nd([row],values,proof)
            self.assertEqual(row["verdict"],"PENDING")
