import importlib.util
import subprocess
import unittest
from unittest.mock import patch

from report_comparison import ComparisonUnavailable, _pdf_worker_slot, compare_pdfs, find_qr


class WorkerBoundaryTest(unittest.TestCase):
    def test_bad_input_is_rejected_before_starting_the_worker(self):
        with patch("report_comparison.subprocess.run") as worker, self.assertRaises(ValueError):
            find_qr(b"not a PDF")
        worker.assert_not_called()

    def test_timeout_returns_a_generic_retryable_error(self):
        failure = subprocess.TimeoutExpired(["internal"], 20)
        with patch("report_comparison.subprocess.run", side_effect=failure), self.assertRaises(ComparisonUnavailable):
            find_qr(b"%PDF-1.4")

    def test_only_one_offline_worker_runs_per_application_process(self):
        with _pdf_worker_slot, patch("report_comparison.subprocess.run") as worker:
            with self.assertRaises(ComparisonUnavailable):
                find_qr(b"%PDF-1.4")
        worker.assert_not_called()


@unittest.skipUnless(importlib.util.find_spec("pymupdf"), "Local PDF rendering dependency missing")
class ReportComparisonTest(unittest.TestCase):
    def pdf(self, text="Report TEST-42: Pb 200 ppm.", *, metadata="revision 1", graphic=False, pages=1):
        import pymupdf
        with pymupdf.open() as document:
            for index in range(pages):
                page = document.new_page(width=240, height=120)
                page.insert_text((10,30), f"{index+1}. {text}")
                if graphic:
                    page.draw_rect(pymupdf.Rect(12,42,35,68), fill=(1,0,0))
            document.set_metadata({"producer":metadata})
            return document.tobytes(no_new_id=True)

    def test_same_bytes_and_metadata_only_change_have_distinct_results(self):
        sample = self.pdf()
        same = compare_pdfs(sample, sample)
        self.assertEqual(same["status"], "IDENTICAL")
        self.assertEqual(same["page_count"], {"submitted":1,"official":1})
        self.assertEqual(same["submitted_sha"], same["official_sha"])
        metadata_only = compare_pdfs(self.pdf(metadata="added locally"), sample)
        self.assertEqual(metadata_only["status"], "DIFFERENT")
        self.assertTrue(metadata_only["detail_complete"])
        self.assertEqual(metadata_only["differences"], [])

    def test_punctuation_values_visual_marks_and_missing_page_are_identified(self):
        official = self.pdf(pages=2)
        submitted = self.pdf("Report TEST-42; Pb 20 ppm.")
        result = compare_pdfs(submitted, official)
        self.assertEqual(result["page_count"], {"submitted":1,"official":2})
        self.assertEqual([row["kind"] for row in result["differences"]], ["TEXT_AND_VISUAL","MISSING_PAGE"])
        self.assertIn("; Pb 20 ppm.", result["differences"][0]["submitted"])
        self.assertIn(": Pb 200 ppm.", result["differences"][0]["official"])
        self.assertEqual(compare_pdfs(self.pdf(graphic=True),self.pdf())["differences"], [{"page":1,"kind":"VISUAL"}])

    def test_comparison_and_invalid_contents_fail_explicitly(self):
        official = self.pdf(pages=41)
        result = compare_pdfs(self.pdf(metadata="another version",pages=41), official)
        self.assertEqual(result["status"], "DIFFERENT")
        self.assertEqual(result["checked_pages"], 40)
        self.assertFalse(result["detail_complete"])
        with self.assertRaises(ValueError):
            compare_pdfs(official, b"%PDF-1.7\ninvalid")

    @unittest.skipUnless(importlib.util.find_spec("zxingcpp"), "Local QR decoder dependency missing")
    def test_qr_url_is_observed_as_metadata_without_returning_its_secret(self):
        import pymupdf
        import zxingcpp
        with pymupdf.open() as document:
            for url in ("https://mycti.cti-cert.com/h5/issuer?token=synthetic-only",
                        "https://example.test/h5/issuer?token=synthetic-only",
                        "http://rohs.sgsonline.com.cn/lookup?token=synthetic-only",
                        "otpauth://issuer/test?secret=synthetic-only"):
                page = document.new_page(width=240,height=140)
                image = memoryview(zxingcpp.create_barcode(url,zxingcpp.BarcodeFormat.QRCode).to_image(scale=3))
                raster = pymupdf.Pixmap(pymupdf.csGRAY,image.shape[1],image.shape[0],image.tobytes(),False)
                page.insert_image(pymupdf.Rect(10,10,130,130),pixmap=raster)
            pdf = document.tobytes()
        self.assertEqual(find_qr(pdf), [
            {"page":1,"scheme":"https","host":"mycti.cti-cert.com"},
            {"page":2,"scheme":"https","host":"example.test"},
            {"page":3,"scheme":"http","host":"rohs.sgsonline.com.cn"},
        ])
