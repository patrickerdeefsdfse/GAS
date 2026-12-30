"""Only unchanged, legible originals with seal-like additions merit review."""
import importlib.util
from io import BytesIO
import unittest
from unittest.mock import patch

import report_comparison as comparison


@unittest.skipUnless(importlib.util.find_spec("pymupdf") and importlib.util.find_spec("PIL"),
                     "PDF and image rendering required")
class StampReviewTests(unittest.TestCase):
    def setUp(self):
        import pymupdf as fitz
        self.fitz = fitz
        self.doc = fitz.open()
        self.addCleanup(self.doc.close)
        for n in range(2):
            self.doc.new_page(width=420, height=420).insert_text(
                (30, 42), f"TEST {n+1}. Sample C-42. Lead: 200 ppm. PASS")
        self.official = self.doc.tobytes()

    def add_seal(self, page=0, x=150, y=150, color=(1, 0, 0), lettering=True):
        target = self.doc[page]
        target.draw_oval(self.fitz.Rect(x-67, y-47, x+67, y+47), color=color, width=2)
        if lettering:
            # Outlined glyphs, no actual supplier data.
            for dx in (-27, -9, 9, 27):
                target.draw_rect(self.fitz.Rect(x+dx-5, y-9, x+dx+5, y+9), color=color, width=1.5)

    def different(self, official=None):
        result = comparison._compare(self.fitz, self.doc.tobytes(), official or self.official)
        self.assertEqual(result["status"], "DIFFERENT")
        self.assertFalse(result.get("stamp_candidate"))
        self.assertNotIn("stamp_pages", result)

    def test_separate_seals_in_whitespace_are_review_candidates_never_auto_verified(self):
        self.add_seal()
        self.add_seal(x=245, y=235)  # bounding boxes overlap, the two seals do not
        self.add_seal(page=1)
        result = comparison.compare_pdfs(self.doc.tobytes(), self.official)
        self.assertTrue(result["stamp_candidate"])
        self.assertEqual(result["stamp_pages"], [1, 2])
        self.assertEqual(result["status"], "DIFFERENT")
        self.assertEqual([r["kind"] for r in result["differences"]], ["VISUAL", "VISUAL"])
        self.assertIn("请对照机构原件", result["summary"])
        self.assertFalse(comparison._compare(self.fitz, self.official, self.doc.tobytes()).get("stamp_candidate"))

    def test_stamp_surrounding_unchanged_reading_preserves_the_reading(self):
        self.doc[0].insert_text((116, 174), "200 ppm")
        original = self.doc.tobytes()
        self.add_seal()
        result = comparison._compare(self.fitz, self.doc.tobytes(), original)
        self.assertTrue(result["stamp_candidate"])
        self.assertNotIn("空白处", result["summary"])
        self.assertNotIn("stamp_fields", result)

    def test_partially_overlapping_chinese_text_with_verified_fields_is_eligible(self):
        page = self.doc[0]
        page.insert_text((30, 60), "Report No. QA-67890    2026-12-28")
        page.insert_text((30, 80), "Sample Name: Synthetic. Test Results: Pb 200 mg/kg. Conclusion: PASS")
        page.insert_text((88, 160), "供应商盖章处", fontname="china-s")
        original = self.doc.tobytes()
        self.add_seal()
        # Verify this test covers actual overprinting on dark pixels.
        def raster(data):
            with self.fitz.open(stream=data, filetype="pdf") as doc:
                return doc[0].get_pixmap(clip=self.fitz.Rect(90, 141, 181, 163)).samples
        before, after = raster(original), raster(self.doc.tobytes())
        self.assertTrue(any(before[i] < 40 and after[i] > 180 for i in range(0, len(before), 3)))
        result = comparison.compare_pdfs(self.doc.tobytes(), original)
        self.assertEqual(result["status"], "DIFFERENT")
        self.assertTrue(result["stamp_candidate"])
        self.assertEqual(result["stamp_fields"], dict(number="QA-67890", dates=["2026-12-28"]))

    def test_heavily_overprinted_test_reading_is_excluded(self):
        self.doc[0].insert_text((116, 149), "200.5 ppm")
        original = self.doc.tobytes()
        self.add_seal()
        self.different(original)

    def test_whiteout_in_the_interior_of_a_red_stamp_is_excluded(self):
        page = self.doc[0]
        page.insert_text((116, 174), "200 ppm")
        original = self.doc.tobytes()
        page.draw_rect(self.fitz.Rect(115, 164, 122, 175), color=None, fill=(1, 1, 1))
        self.add_seal()
        self.different(original)

    def test_non_text_under_seal_requires_review(self):
        self.doc[0].draw_rect(self.fitz.Rect(107, 148, 119, 152), color=None, fill=(0, 0, 0))
        original = self.doc.tobytes()
        self.add_seal()
        self.different(original)

    def test_changed_result_elsewhere_or_clipped_scope_prevents_confirmation(self):
        self.add_seal()
        with patch.object(comparison, "MAX_COMPARE_PAGES", 1):
            self.different()
        self.doc[1].insert_text((80, 104), "Pb < 2 ppm")
        self.different()

    def test_transparent_ink_does_not_create_spurious_differences_in_other_text(self):
        from PIL import Image, ImageDraw
        seal = Image.new("RGBA", (250, 166), (0, 0, 0, 0))
        drawing = ImageDraw.Draw(seal)
        drawing.ellipse((4, 4, 245, 161), outline="red", width=5)
        for x in (55, 95, 135, 175):
            drawing.rectangle((x, 65, x+19, 100), outline="red", width=4)
        buffer = BytesIO()
        seal.save(buffer, format="PNG")
        self.doc[0].insert_image(self.fitz.Rect(89, 110, 250, 215), stream=buffer.getvalue())
        result = comparison._compare(self.fitz, self.doc.tobytes(), self.official)
        self.assertTrue(result.get("stamp_candidate"))
        self.assertEqual(result["stamp_pages"], [1])

    def test_empty_rings_do_not_qualify(self):
        self.add_seal(lettering=False)
        self.different()

    def test_every_stray_mark_must_be_accounted_for(self):
        self.add_seal(page=1)
        self.doc[1].draw_rect(self.fitz.Rect(44, 180, 46, 182), color=(1, 0, 0))
        self.different()

    def test_a_non_red_graphic_is_not_a_candidate(self):
        self.add_seal(color=(0, 0, 1))
        self.different()

    def test_changed_invisible_link_and_extra_attachments_require_investigation(self):
        page = self.doc[0]
        page.insert_link({"kind": self.fitz.LINK_URI, "from": self.fitz.Rect(20, 40, 100, 67),
                          "uri": "https://issuer.invalid/report/12"})
        page = self.doc.reload_page(page)
        original = self.doc.tobytes()
        self.add_seal()
        self.assertTrue(comparison._compare(self.fitz, self.doc.tobytes(), original).get("stamp_candidate"))
        link = page.get_links()[0]
        page.update_link(dict(link, uri="https://issuer.invalid/report/34"))
        self.different(original)
        page.update_link(link)
        self.doc.embfile_add("extra.txt", b"extra")
        self.different(original)

    def test_partial_replacement_and_disguised_tampering_are_excluded(self):
        self.add_seal()
        page = self.doc[0]
        page.draw_rect(self.fitz.Rect(100, 32, 180, 43), color=None, fill=(1, 1, 1))
        self.different()

    def test_unsupported_image_analysis_preserves_the_normal_comparison(self):
        self.add_seal()
        with patch.object(comparison, "_stamp_only", side_effect=RuntimeError()):
            self.different()
