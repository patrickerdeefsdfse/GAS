import hashlib
import unittest
from contextlib import closing
from pathlib import Path

import test_packet
from test_workflows import MATERIAL, WorkbenchCase
from a17_policy import ANCHOR, DOCUMENT_CODE, SHA256, VERSION, applies_to, company_standard, review_requirements
from core import connect, rule_detail


class A17PolicyTest(unittest.TestCase):
    def setUp(self):
        self.rules = company_standard()["rules"]

    def applicable(self, category, application):
        return {tuple(r["substances"]): r for r in self.rules if applies_to(r, category, application)}

    def test_reference_and_rows_are_traceable(self):
        original = Path(__file__).resolve().parents[1] / "references" / "standard-a17.pdf"
        self.assertEqual(hashlib.sha256(original.read_bytes()).hexdigest(), SHA256)
        self.assertIn(DOCUMENT_CODE, ANCHOR)
        self.assertEqual(company_standard()["version"], VERSION)
        self.assertTrue(all(DOCUMENT_CODE in r["reference"] and "表一第" in r["reference"] for r in self.rules))
        self.rules[0]["substances"].clear()
        self.assertEqual(len(company_standard()["rules"][0]["substances"]), 4)

    def test_packaging_is_a_use_not_a_base_material(self):
        metals = ("Cd","Cr6+","Hg","Pb")
        for category in ("纸类","plastic","金属","其他"):
            with self.subTest(category=category):
                packaging = self.applicable(category,"包装")
                self.assertEqual(set(packaging), {metals})
                for lead, expected in ((22,"PASS"),(23,"FAIL"),("ND","PENDING")):
                    readings = dict(zip(metals, (16,21,21,lead)))
                    self.assertEqual(rule_detail(packaging[metals],readings,{})["verdict"],expected)
                self.assertNotIn(metals,self.applicable(category,"普通"))
                self.assertEqual(self.applicable(category,None),{})

    def test_battery_limits_are_scoped_and_independent(self):
        battery = self.applicable("金属","电池")
        self.assertEqual({k:r["ppm"] for k,r in battery.items()}, {("Pb",):100,("Hg",):5,("Cd",):20})
        self.assertEqual(rule_detail(battery[("Cd",)],{"Cd":21},{})["verdict"],"FAIL")
        self.assertNotIn(("Cr6+",),battery)

    def test_general_materials_and_methods(self):
        self.assertEqual({k:r["ppm"] for k,r in self.applicable("glass","普通").items()},
                         {("Pb",):700,("Hg",):100,("Cd",):70,("Cr6+",):700})
        self.assertEqual(self.applicable("玻璃","普通"), self.applicable("glass","普通"))
        self.assertNotIn(("Cr6+",),self.applicable("皮革","普通"))
        self.assertNotIn(("Cr6+",),self.applicable("leather","普通"))
        self.assertNotIn(("Cr6+",),self.applicable("表面金属镀层","普通"))
        self.assertNotIn(("Pb",),self.applicable("塑胶","普通"))
        self.assertEqual(self.applicable("其他未核实类别","普通"),{})
        self.assertTrue(any("µg/cm²" in s for s in review_requirements("metal plating")))
        self.assertTrue(any("RoHS 十项" in s for s in review_requirements("陶瓷")))

    def test_customer_conditional_rows_are_not_global_limits(self):
        pending = [r for r in self.rules if r["manual"]]
        self.assertTrue(any(r["substances"]==["Pb"] and r["ppm"]==90 for r in pending))
        self.assertTrue(any(r["substances"]==["BBP"] and r["ppm"]==300 for r in pending))
        for rule in pending:
            for use in ("普通","包装","电池",None):
                self.assertFalse(applies_to(rule,"plastic",use))
        prompts = " ".join(review_requirements("塑胶"))
        for requirement in ("DBP","100 ppm","0.1%","50 mg/kg","ISO/IEC 17025","H02","书面无卤"):
            self.assertIn(requirement,prompts)


class SupplierLimitPreviewTest(WorkbenchCase):
    def preview(self, category, application=None):
        query = {"category": category}
        if application is not None:
            query["application"] = application
        return self.get("/api/material-policy", query, "vendor").get_json()

    def test_a17_is_scoped_and_group_limit_is_not_a_single_limit(self):
        self.act("standard", company_standard())
        self.standard(customer="合成其他客户", limit=1)
        unknown = self.preview("玻璃")
        self.assertIsNone(unknown["version"])
        for mode in ("普通", "包装", "电池"):
            self.assertEqual(self.preview("玻璃",mode)["limits"],{})
        self.assertEqual(set(self.get("/api/material-policy",{"category":"玻璃","scope":"exemptions"},"vendor").json),{"clauses"})

    def test_preview_does_not_change_archived_limits_or_submission(self):
        self.act("standard", company_standard())
        packet = test_packet.PacketTests.packet(self)
        self.preview("metal","电池")
        self.act("material_packet",packet,"vendor")
        def archived():
            archive = self.get("/api/material", {"material": MATERIAL}, "vendor").get_json()
            report = next(r for r in archive["reports"] if r["kind"] == "TEST")
            return archive["material"]["state"], report["rohs_policy"]
        state, policy = archived()
        self.assertEqual(state, "REVIEW")
        self.assertEqual((policy["version"], policy["limits"]), (None, {}))
        self.preview("metal","包装")
        self.preview("metal","普通")
        self.assertEqual(archived(), (state, policy))

    def test_other_versions_preserve_existing_limit_shape_and_categories(self):
        self.standard(limit=50)
        for application in (None, "普通", "包装"):
            preview = self.preview("metal", application)
            self.assertEqual({k:v for k,v in preview.items() if k!="clauses"},
                             {"version":"TEST1","limits":{"Pb":{"op":"<=","ppm":50}}})

    def test_partial_glass_report_requires_review_again_after_carry_forward(self):
        packet = test_packet.PacketTests.packet(self)
        packet["class"] = "玻璃"
        report = next(r for r in packet["reports"] if r["kind"]=="TEST")
        report["values"] = dict.fromkeys(("Pb","Cd","Hg","Cr6+"), 1)
        self.act("material_packet", packet, "vendor")
        def archive():
            return self.get("/api/material", {"material": MATERIAL}).get_json()
        def compare(eid):
            result = self.post(f"/api/report-review/{eid}", {}).get_json()
            return result, next(r["comparison"] for r in result["records"] if r["key"] == "PBB")

        original = next(r for r in archive()["reports"] if r["kind"]=="TEST")
        self.assertEqual(compare(original["id"])[1], "选测未填")
        self.act("standard", company_standard())
        comparison, missing = compare(original["id"])
        self.assertEqual(missing, "选测未填")
        self.assertNotIn("A17",comparison.get("read_warning") or "")
        self.act("approve", {"material":MATERIAL})
        self.act("revise", {"material":MATERIAL,"revision":1,"report_kind":"MSDS"}, "vendor")
        current = archive()
        self.assertNotIn("a17_review",current)
        carried = next(r for r in current["reports"] if r["kind"]=="TEST" and r["revision"]==2)
        self.assertEqual(carried["sha"], original["sha"])
        self.assertEqual(compare(carried["id"])[1], "选测未填")
        self.upload("MSDS","A17-RENEW-MSDS")
        self.act("submit", {"material":MATERIAL}, "vendor")
        self.act("approve", {"material":MATERIAL})
