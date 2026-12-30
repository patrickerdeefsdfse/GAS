"""Reviewer-only decisions for extra seals, using two synthetic PDFs."""
import base64
import hashlib
import importlib.util
import unittest
from unittest.mock import patch

from test_workflows import CAS, MATERIAL, WorkbenchCase, pdf_fixture


@unittest.skipUnless(importlib.util.find_spec("pymupdf") and importlib.util.find_spec("PIL"),
                     "Local PDF and image rendering required")
class StampReviewFlowTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        import pymupdf as fitz
        self.setup_material()
        self.official = pdf_fixture("QA-42 Pb 125 ppm")
        self.other = pdf_fixture("QA-42 Pb 750 ppm")
        with fitz.open(stream=self.official, filetype="pdf") as doc:
            page = doc[0]
            page.draw_oval(fitz.Rect(80, 98, 212, 186), color=(1, 0, 0), width=2)
            for x in (120, 138, 156, 174):
                page.draw_rect(fitz.Rect(x-5, 132, x+5, 150), color=(1, 0, 0), width=1.5)
            self.stamped = doc.tobytes()
        with patch("test_workflows.pdf_fixture", return_value=self.stamped):
            evidence = self.upload("TEST", "QA-42", {"Pb": 125})
        self.path = f"/api/evidence/{evidence}/authenticity"
        self.sha = hashlib.sha256(self.stamped).hexdigest()

    def compare(self, pdf, version=0):
        return self.post(self.path+"/compare", {
            "sha": self.sha, "version": version, "reference": f"QA receipt {version+1}",
            "official_pdf": base64.b64encode(pdf).decode("ascii"),
        }).get_json()

    def test_verified_report_identity_and_blank_margin_seal_allow_automatic_confirmation(self):
        self.check_automatic_stamp(overlap=False)

    def test_verified_report_identity_and_legible_overprinted_text_allow_automatic_confirmation(self):
        self.check_automatic_stamp(overlap=True)

    def check_automatic_stamp(self, *, overlap):
        import pymupdf as fitz
        from datetime import date
        with fitz.open() as doc:
            page=doc.new_page()
            page.insert_text((30,40),"Test Report No. QA-67890    "+date.today().isoformat())
            page.insert_text((30,60),"Sample Name: Synthetic. Test Results: Pb 125 mg/kg. Conclusion: PASS")
            if overlap:
                page.insert_text((94,152),"供应商盖章处",fontname="china-s")
            original=doc.tobytes()
            page.draw_oval(fitz.Rect(80,98,212,186),color=(1,0,0),width=2)
            for x in (120,138,156,174):
                page.draw_rect(fitz.Rect(x-5,132,x+5,150),color=(1,0,0),width=1.5)
            supplied=doc.tobytes()
        with patch("test_workflows.pdf_fixture", return_value=supplied):
            eid=self.upload("TEST","QA-67890",{"Pb":125})
        self.path=f"/api/evidence/{eid}/authenticity"
        self.sha=hashlib.sha256(supplied).hexdigest()
        with patch("report_issuer._lookup",return_value=("OFFICIAL_PDF","取得原档","SGS","b"*64,original)):
            reply=self.post(self.path+"/automatic",dict(sha=self.sha,version=0)).json
        self.assertEqual(reply["verification_result"]["status"],"STAMP_VERIFIED")
        self.assertEqual(reply["comparison"]["stamp_reviewer"],"GPM自动审核")
        self.assertEqual(self.get(self.path+"/original",{"version":1}).data,original)
        self.assertEqual(self.compare(self.other,1)["verification_result"]["status"],"DIFFERENT")

    def confirm(self, state, *, user="review", status=200, **changes):
        body = dict(sha=self.sha, version=state["comparison_version"],
                    official_sha=state["comparison"]["official_sha"], confirmed=True)
        body.update(changes)
        return self.post(self.path+"/confirm-stamp", body, user=user, status=status).get_json()

    def test_only_reviewer_may_view_original_and_confirm_specific_stamp(self):
        compared = self.compare(self.official)
        self.assertTrue(compared["comparison"]["stamp_candidate"])
        self.assertEqual(compared["comparison"]["stamp_pages"], [1])
        self.assertNotEqual(compared["verification_result"]["status"], "STAMP_VERIFIED")
        for role in ("vendor", "erp"):
            self.get(self.path, user=role, status=403)
            self.get(self.path+"/original", {"version": 1}, user=role, status=403)
            self.confirm(compared, user=role, status=403)
        original = self.get(self.path+"/original", {"version": 1})
        self.assertEqual(original.mimetype, "application/pdf")
        self.assertEqual(original.data, self.official)
        confirmed = self.confirm(compared)
        self.assertTrue(confirmed["comparison"]["stamp_confirmed"])
        self.assertEqual(confirmed["comparison"]["stamp_reviewer"],"review")
        self.assertTrue(confirmed["comparison"]["stamp_confirmed_at"])
        for key in ("stamp_reviewer","stamp_confirmed_at"):
            self.assertEqual(confirmed["comparison"][key],confirmed["comparison_history"][0][key])
        self.assertEqual(confirmed["comparison_version"], 1)
        self.assertEqual(len(confirmed["comparison_history"]), 1)
        self.assertEqual(confirmed["verification_result"]["status"], "STAMP_VERIFIED")
        self.assertFalse(confirmed["verification_result"]["blocking"])
        saved = self.get(self.path).get_json()
        self.assertEqual(saved["verification_result"]["status"], "STAMP_VERIFIED")
        self.assertTrue(saved["comparison"]["stamp_confirmed"])
        self.assertEqual(saved["comparison"]["stamp_confirmed_at"],confirmed["comparison"]["stamp_confirmed_at"])
        self.assertEqual(self.get(self.path,user="vendor",status=403).get_json(),{"error":"仅公司审核员可以查阅和登记机构核验"})
        self.assertEqual(self.get(self.path.removesuffix("/authenticity"), user="vendor").data, self.stamped)

    def test_confirmation_rejects_stale_files_and_requires_explicit_consent(self):
        compared = self.compare(self.official)
        self.confirm(compared, confirmed=False, status=400)
        self.confirm(compared, sha="0"*64, status=409)
        self.confirm(compared, official_sha="1"*64, status=409)
        self.confirm(compared, version=0, status=409)
        self.assertFalse(self.get(self.path).get_json()["comparison"].get("stamp_confirmed"))
        different = self.compare(self.other, version=1)
        self.confirm(compared, status=409)
        self.confirm(different, status=400)
        self.assertEqual(self.get(self.path).get_json()["verification_result"]["status"], "DIFFERENT")

    def test_confirming_an_extra_seal_does_not_clear_other_content_differences(self):
        self.compare(self.other)
        candidate = self.compare(self.official, version=1)
        self.assertTrue(candidate["comparison"]["stamp_candidate"])
        confirmed = self.confirm(candidate)
        self.assertEqual(confirmed["comparison_version"], 2)
        self.assertEqual(confirmed["verification_result"]["status"], "DIFFERENT")
        self.assertTrue(confirmed["verification_result"]["blocking"])
        self.assertEqual(self.get(self.path+"/original", {"version": 1}).data, self.other)
        self.assertEqual(self.get(self.path+"/original", {"version": 2}).data, self.official)

    def submit_material(self):
        self.act("composition", {"material":MATERIAL, "cas":CAS, "ppm":1_000_000}, "vendor")
        self.upload("MSDS", "TEST-MSDS")
        self.act("submit", {"material":MATERIAL}, "vendor")

    def archived_report(self, action):
        body = dict(material=MATERIAL, revision=1)
        path = "/api/reviews/archive"
        events = self.post(path, body).get_json()["events"]
        event = next(e for e in events if e["action"] == action)
        saved = self.post(path, {**body, "archive_id":event["id"]}).get_json()
        return saved["snapshot"]["materials"][MATERIAL]["reports"]["TEST"]

    def test_approval_archives_stamp_confirmation_but_not_retroactively(self):
        compared = self.compare(self.official)
        self.submit_material()
        self.confirm(compared)
        self.act("approve", {"material":MATERIAL})
        self.compare(self.other, version=1)
        submitted = self.archived_report("submit")
        signed = self.archived_report("approve")
        self.assertEqual(submitted["verification_status"], "DIFFERENT")
        self.assertFalse(submitted["stamp_confirmed_at"])
        self.assertEqual(signed["verification_status"], "STAMP_VERIFIED")
        self.assertEqual(signed["comparison"], "DIFFERENT")
        self.assertEqual(signed["comparison_version"], 1)
        self.assertEqual(signed["stamp_reviewer"], "review")
        self.assertTrue(signed["stamp_confirmed_at"])
        self.assertEqual(signed["official_sha"], hashlib.sha256(self.official).hexdigest())
        self.assertEqual(self.get(self.path+"/original", {"version":signed["comparison_version"]}).data, self.official)

    def test_archive_preserves_unresolved_difference_despite_later_stamp_confirmation(self):
        self.compare(self.other)
        self.confirm(self.compare(self.official, version=1))
        self.submit_material()
        submitted = self.archived_report("submit")
        self.assertEqual(submitted["verification_status"], "DIFFERENT")
        self.assertEqual(submitted["comparison_version"], 1)
        self.assertFalse(submitted["stamp_reviewer"])
