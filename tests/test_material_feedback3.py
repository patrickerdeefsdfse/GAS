"""Acceptance regressions for material entry, verification metadata and retention."""
import base64
from contextlib import closing
from datetime import date

from core import connect, one
from files import evidence_bytes
from reports import ROHS_KEYS, max_expiry
from supplier_draft import report_conclusion, report_fields
from test_workflows import SUPPLIER, WorkbenchCase, pdf_fixture


class MaterialFeedbackTests(WorkbenchCase):
    def document(self, kind):
        number = f"SYNTHETIC-{kind}"
        return {"kind": kind, "number": number, "issued": date.today().isoformat(),
                "issuer": "演练检测机构", "filename": number + ".pdf",
                "data": base64.b64encode(pdf_fixture(number)).decode("ascii"),
                "values": dict.fromkeys(ROHS_KEYS, "ND") if kind == "TEST" else {}}

    def packet(self, **changes):
        return {"request_id": "FEEDBACK-3-MATERIAL", "material": "", "supplier": SUPPLIER,
                "name": "演练材料", "class": "玻璃", "model": "TEST-3", "maker": "演练制造商",
                "components": [{"cas": "/", "percent": 100, "remark": "演练其他成分"}],
                "reports": [], **changes}

    def test_auto_code_other_note_and_delete_keep_original(self):
        packet = self.packet(reports=[{**self.document("HALOGEN"), "conclusion": "See page 2"}, self.document("REACH")])
        self.act("material_packet", {**packet, "components": [{"cas": "/", "percent": 100}]}, "vendor", 400)
        self.assertEqual(self.get("/api/overview", user="vendor").get_json()["materials"], [])
        first = self.act("material_packet", packet, "vendor")
        self.assertRegex(first["material"], r"^MAT-[0-9]{8}0001$")
        self.assertEqual(first, self.act("material_packet", packet, "vendor"))
        query = {"material": first["material"]}
        details = self.get("/api/material", query, "vendor").get_json()
        self.assertEqual(details["composition"][0]["remark"], "演练其他成分")
        self.assertEqual({r["kind"] for r in details["reports"]}, {"REACH", "HALOGEN"})
        for report in details["reports"]:
            self.assertEqual(report["issuer"], "演练检测机构")
            self.assertEqual(report["expires"], max_expiry(report["kind"], report["issued"]))
        self.assertEqual({r["kind"]: r["conclusion"] for r in details["reports"]},
                         {"HALOGEN": "See page 2", "REACH": ""})
        params = {**query, "revision": 1}
        self.act("delete_material", params, "other", 400)
        self.act("delete_material", params, "review", 400)
        deletion = self.act("delete_material", params, "vendor")
        self.assertTrue(deletion["deleted"])
        self.assertEqual(deletion, self.act("delete_material", params, "vendor"))
        self.assertEqual(self.get("/api/overview", user="vendor").get_json()["materials"], [])
        self.get("/api/material", query, "vendor", 400)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select state from material where id=?", params["material"])["state"], "DELETED")
            self.assertEqual(evidence_bytes(db, details["reports"][0]["id"]),
                             pdf_fixture(details["reports"][0]["number"]))

    def test_revision_copies_other_note_and_nonreplaced_issuers(self):
        initial = self.act("material_packet", self.packet(reports=[self.document(kind)
                           for kind in ("MSDS", "TEST", "REACH")], submit=True), "vendor")
        params = {"material": initial["material"], "revision": 1}
        self.act("delete_material", params, "vendor", 400)
        self.act("approve", params)
        self.act("revise", {**params, "report_kind": "TEST"}, "vendor")
        archive = self.get("/api/material", {"material": params["material"]}, "vendor").get_json()
        self.assertEqual({c["revision"]: c["remark"] for c in archive["composition"]},
                         {1: "演练其他成分", 2: "演练其他成分"})
        self.assertEqual({r["kind"]: r["issuer"] for r in archive["reports"] if r["revision"] == 2},
                         {"MSDS": "演练检测机构", "REACH": "演练检测机构"})
        self.assertTrue(self.get("/api/overview", user="vendor").get_json()["materials"][0]["can_delete"])

    def test_document_summary_prefills_unambiguous_labeled_values(self):
        fields = report_fields([(1, "", "Report No.: RPT-003\nDate: Oct 5, 2025\n"
                                          "Testing Laboratory: Synthetic Laboratory")])
        self.assertEqual({key: data["value"] for key, data in fields.items()},
                         {"number": "RPT-003", "issued": "2025-10-05", "issuer": "Synthetic Laboratory"})
        separate = report_fields([(1, "", "Report No.: RPT-003\nReport Date: Oct 6, 2025\nDate: Oct 5, 2025")])
        self.assertNotIn("issued", separate)
        self.assertEqual(report_conclusion([(3, "", "Test conclusion: See table 2")])["page"], 3)
        self.assertIsNone(report_conclusion([(1, "", "Conclusion: A"), (2, "", "Conclusion: B")]))
