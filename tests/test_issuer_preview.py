"""Online preview is never a success until the exact submitted file is compared."""
import importlib.util
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import issuer_preview as ip
from test_workflows import WorkbenchCase

URL="https://mycti.cti-cert.com/H5/reportQuery.html?reportno=TEST1234&randomno=DEMO7"


class TransportTests(unittest.TestCase):
    def test_broker_stays_on_qr_origin_and_rejects_downloads(self):
        host="https://"+urlsplit(URL).hostname
        def allowed(url,method="GET"):
            return ip._allowed(URL,dict(url=url,method=method,type="document"))
        self.assertTrue(allowed(URL))
        self.assertTrue(allowed(host+"/report/preview.html"))
        for url in (host+"/Download.pdf",host+"/%2Ffoo",host+"/../other",URL+"x",
                    host+".example.com/preview",host+"@localhost/test","file:///tmp/s",
                    "http://mycti.cti-cert.com/test",host+"/x\n"):
            self.assertFalse(allowed(url),url)
        self.assertFalse(allowed(URL,"POST"))
        with self.assertRaises(ValueError):
            ip.preview("https://example.com/")

    def test_gate_and_metadata_never_invoke_compare(self):
        for result in ("pending","gate","no_preview","no_pages","number"):
            with patch.object(ip,"preview",return_value=("MANUAL",ip.MANUAL[result],None)), \
                    patch("report_comparison._run_worker") as parse:
                self.assertEqual(ip.check(URL,b"ignored")[0],"MANUAL")
                parse.assert_not_called()

    def test_same_file_different_filing_must_recheck_number_and_stamp_date(self):
        proof=dict(number="TEST1234",verdict="stamp",dates=["2026-12-30"])
        def bound(number,issued):
            with patch("core.one",return_value=dict(number=number,issued=issued)):
                return ip.bind(None,1,"a"*64,"PREVIEW_MATCH","",proof)[0]
        self.assertEqual(bound("TEST1234","2026-12-30"),"PREVIEW_MATCH")
        self.assertEqual(bound("TEST1234","2026-12-29"),"MANUAL")
        self.assertEqual(bound("TEST12345","2026-12-30"),"MANUAL")

    @unittest.skipUnless(importlib.util.find_spec("pymupdf"),"PDF support required")
    def test_visible_pages_require_both_text_and_rendered_page_equality(self):
        import pymupdf
        from report_comparison import _run_worker
        with pymupdf.open() as doc:
            doc.new_page(width=400,height=500).insert_text((22,40),"Report No. TEST1234 Sample QA")
            pdf=doc.tobytes()
        pages=_run_worker("visible",pdf,dimensions=[[800,1000]])["prints"]
        with patch.object(ip,"preview",return_value=("PREVIEW_PAGES","",pages)):
            self.assertEqual(ip.check(URL,pdf)[0],"PREVIEW_MATCH")
            pages[0][1]="a"*64
            self.assertEqual(ip.check(URL,pdf)[0],"MANUAL")
            pages.append(pages[0])
            self.assertEqual(ip.check(URL,pdf)[0],"MANUAL")

    @unittest.skipUnless(importlib.util.find_spec("pymupdf"),"PDF support required")
    def test_whole_preview_matches_but_a_missing_page_or_changed_reading_cannot(self):
        import pymupdf
        def sample(number="TEST1234",pages=2,value="17"):
            with pymupdf.open() as doc:
                doc.new_page().insert_text((22,40),f"Report No. {number}  Sample name: LAB 2026-12-30")
                if pages>1:
                    doc.new_page().insert_text((22,40),f"Test Results: Pb {value} mg/kg   PASS")
                return doc.tobytes()
        original=sample()
        with patch.object(ip,"preview",return_value=("PREVIEW_PDF","",original)):
            status,msg,data=ip.check(URL,original)
            self.assertEqual((status,data["number"]),("PREVIEW_MATCH","TEST1234"))
            self.assertIn("2 页",msg)
            self.assertEqual(ip.check(URL,sample(value="18"))[0],"PREVIEW_DIFFERENT")
            self.assertEqual(ip.check(URL,sample(pages=1))[0],"MANUAL")
            self.assertEqual(ip.check(URL.replace("TEST1234","TEST12345"),original)[0],"MANUAL")


class PreviewStateTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.setup_material()
        self.rid=self.upload("TEST","TEST1234",{"Pb":17})
        self.path=f"/api/evidence/{self.rid}/authenticity"
        self.sha=self.get(self.path).json["report"]["sha"]

    def scan(self,status):
        with patch("report_issuer.issuer_links",return_value=[URL]), \
                patch("issuer_preview.available",return_value=True), \
                patch("issuer_preview.check",return_value=(status,"已核对",
                      dict(number="TEST1234",verdict="match" if status=="PREVIEW_MATCH" else "difference"))):
            return self.post(self.path+"/automatic",dict(sha=self.sha,version=0)).json

    def test_no_copy_or_qr_secret_in_success(self):
        result=self.scan("PREVIEW_MATCH")
        self.assertEqual(result["verification_result"]["status"],"PREVIEW_MATCH")
        self.assertIsNone(result["comparison"])
        self.assertNotIn("DEMO7",str(result))

    def test_preview_difference_blocks_and_does_not_claim_byte_identity(self):
        result=self.scan("PREVIEW_DIFFERENT")
        self.assertEqual(result["verification_result"]["status"],"DIFFERENT")
        self.assertTrue(result["verification_result"]["blocking"])
