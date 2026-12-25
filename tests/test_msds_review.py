"""Check that local MSDS reading preserves source meaning and ambiguity."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from private_samples import private_sample_manifest
from msds_review import _extract, all_pages_without_text, read_msds


class MsdsExtractionTest(unittest.TestCase):
    def test_late_hazard_column_and_unparsed_ingredients_are_visible_to_reviewers(self):
        rows=_extract([(1,"""3. Composition/information on ingredients
Chemical name    Content (wt %)    CAS No.    Hazards
Copper           90%               7440-50-8   H410
Other            10%               Unknown     H360
Resin            EC 200-123-1      Proprietary
4. First aid measures""")], image_pages={1})
        self.assertEqual((rows[0]["cas"],rows[0]["content"]),("7440-50-8","90%"))
        self.assertEqual(len(rows),4)
        self.assertTrue(all(row["issues"] for row in rows[1:]))
        self.assertIn("图片",rows[-1]["issues"][0])

    def test_bilingual_concentration_before_cas_is_not_a_single_fixed_value(self):
        rows=_extract([(1,"""3. 成分/组成信息 COMPOSITION / INFORMATION ON INGREDIENTS
               成份名称                含量
組成比例 (重量%)           COMPOSITION        CONTENT        CAS NO.
COMPOSITION PROPORTION (WEIGHT %)       玻璃纤维布GLASS FABRIC     3.5~35%    65997-17-3
                                       铜箔   COPPER FOIL        4~25% 7440-50-8
4. 急救措施 FIRST-AID MEASURES
                                       Lead                    20% 7439-92-1""")])
        self.assertEqual([(r["name"],r["cas"],r["content"],r["mass_basis"]) for r in rows],[
            ("玻璃纤维布GLASS FABRIC","65997-17-3","3.5~35%",True),("铜箔 COPPER FOIL","7440-50-8","4~25%",True)])

    def test_traditional_chinese_withheld_cas_and_unsigned_percentage(self):
        rows=_extract([(2,"""三、成份辨識資料：
危害物質成份之中英文名稱      濃度或濃度範圍(成份百分比)      化學文摘社登記號碼(CAS. No.)
壓克力樹脂(Acrylic Resin)              35                       －
鈦白粉(Titanium Dioxide)               10                       13463-67-7
四、急救措施：
假列                                    50                       7440-50-8""")])
        self.assertEqual(len(rows),2)
        self.assertIsNone(rows[0]["cas"])
        self.assertTrue(rows[0]["cas_withheld"])
        self.assertEqual((rows[1]["cas"],rows[1]["content"],rows[1]["mass_basis"]),("13463-67-7","10 %",False))

    def test_formula_column_and_page_footer_are_not_ingredient_amounts_or_section_boundaries(self):
        rows=_extract([(2,"3、材料成分信息\n2 /14"),(3,"""物质     化学文摘社号码    化学式     重量%
Substance    CAS No.       Formula      Weigh %
三氧化二铝    1344-28-1     Al O         74.8~85.0%
铜           7440-50-8     Cu
四、急救措施""")])
        self.assertEqual([(r["cas"],r["content"]) for r in rows],[("1344-28-1","74.8~85.0%"),("7440-50-8",None)])
    def test_standard_english_sds_excludes_exposure_table(self):
        rows = _extract([
            (2, """3. Composition/information on ingredients
Substance/mixture: Mixture"""),
            (3, """Chemical name           CAS No.     Concentration or concentration range (% w/w)
Lead                    7439-92-1   ≥ 90 -≤ 100
Tin                     7440-31-5   ≥ 5 -< 10
4. First aid measures"""),
            (4, """8. Exposure controls
Lead                    7439-92-1   0.05 mg/m³"""),
        ])
        self.assertEqual([("Lead", "7439-92-1", "≥ 90 -≤ 100 % w/w"),
                          ("Tin", "7440-31-5", "≥ 5 -< 10 % w/w")],
                         [(row["name"], row["cas"], row["content"]) for row in rows])
        self.assertEqual([3, 3], [row["page"] for row in rows])
        self.assertTrue(all(row["read_source"] == "TEXT" for row in rows))
        self.assertTrue(all(row["mass_basis"] for row in rows))

    def test_percent_in_one_ingredient_cannot_supply_the_next_row_unit_or_mass_basis(self):
        rows = _extract([(1, """3. Composition/information on ingredients
Chemical name       CAS No.       Concentration
Lead                7439-92-1     2%
Tin                 7440-31-5     5""")])
        self.assertEqual([row["content"] for row in rows], ["2%", None])
        self.assertFalse(any(row["mass_basis"] for row in rows))

    def test_mass_units_reach_the_exact_review_without_guessing(self):
        from material_auto import _mass_ppm
        def ingredient(header, value, title="Content"):
            rows = _extract([(1, "3. Composition/information on ingredients\n"
                             f"Chemical name      CAS number     {title} {header}\n"
                             f"Copper             7440-50-8      {value}\n"
                             "4. First aid measures")])
            self.assertEqual(len(rows), 1)
            return rows[0]

        for header, value in (("wt.%", "10"), ("mass %", "10"), ("% w/w", "10"), ("mg/kg", "100000")):
            with self.subTest(unit_only=header):
                row = ingredient(header, value, title="")
                self.assertTrue(row["mass_basis"])
                self.assertEqual(_mass_ppm(row["content"]), 100000)

        for header, value in (("", "10wt%"), ("", "10 wt.%"), ("", "10% wt"),
                              ("", "10 %(m/m)"), ("", "10% w/w"), ("", "100000 mg/kg"),
                              ("(wt.%)", "10"), ("(% m/m)", "10"), ("(mg/kg)", "100000"),
                              ("(mg / kg)", "100000 mg/kg"), ("(ppm by mass)", "100000")):
            with self.subTest(header=header, value=value):
                row = ingredient(header, value)
                self.assertFalse(row["issues"])
                self.assertTrue(row["mass_basis"])
                self.assertFalse(row.get("non_mass_basis"))
                self.assertEqual(_mass_ppm(row["content"]), 100000)

        for header, value in (("", "10"), ("", "10%"), ("", "10 ppm"), ("", "10%(w/v)"),
                              ("(v/v)", "10 wt.%"), ("(mol%)", "10 wt.%"), ("(w/v)", "10% m/m"),
                              ("(mg/kg)", "10%"), ("(wt.%)", "10 mg/kg"), ("(mg/kg or %)", "10"),
                              ("(mg/kg)", "1000001"), ("", "10-20 wt.%"), ("", "<10% m/m")):
            with self.subTest(header=header, value=value):
                row = ingredient(header, value)
                self.assertTrue(row["issues"] or not row["mass_basis"] or row.get("non_mass_basis")
                                or _mass_ppm(row["content"]) is None)

    def test_missing_invalid_and_unreliable_values_are_flagged(self):
        rows = _extract([(1, """第三部分：成分/组成信息
物质名称      CAS 号         含量（%）
未披露        Confidential    2.0%
材料甲        7440-31-0      ≥5 – <10
材料乙        7440-31-5
材料丙        7440-22-4      150%
材料丁        7440-50-8      10% - 1000 ppm
材料戊        7440-31-5 7439-92-1   25%
第四部分：急救措施
材料己        7439-92-1      11%
""")])
        self.assertEqual(len(rows), 6)
        fields = [(x["name"], x["cas"], x["content"], x["status"]) for x in rows]
        self.assertEqual(fields, [(None, None, "2.0%", "缺项／待核对"),
                                  ("材料甲", None, "≥5 - <10 %", "缺项／待核对"),
                                  ("材料乙", "7440-31-5", None, "缺项／待核对"),
                                  ("材料丙", "7440-22-4", None, "缺项／待核对"),
                                  ("材料丁", "7440-50-8", None, "缺项／待核对"),
                                  (None, None, None, "缺项／待核对")])
        self.assertTrue(all(row["issues"] and row["read_source"] == "TEXT" for row in rows))
        self.assertIn("校验位", " ".join(rows[1]["issues"]))

    def test_image_only_pdf_keeps_manual_review_warning(self):
        import pymupdf

        with pymupdf.open() as original:
            page = original.new_page(width=480, height=640)
            image = pymupdf.Pixmap(pymupdf.csGRAY, (0, 0, 24, 32), False)
            image.clear_with(180)
            page.insert_image(page.rect, pixmap=image)
            result = read_msds(original.tobytes())
        self.assertEqual(result["records"], [])
        self.assertIn("第 1 页无可读文字", result["warning"])
        self.assertIn("人工核对", result["warning"])

    def test_native_text_probe_can_detect_scan_pages_in_nested_forms(self):
        import pymupdf

        with pymupdf.open() as scan, pymupdf.open() as document:
            page = scan.new_page(width=480, height=640)
            image = pymupdf.Pixmap(pymupdf.csGRAY, (0, 0, 24, 32), False)
            image.clear_with(180)
            page.insert_image(page.rect, pixmap=image)
            for _ in range(2):
                wrapper = document.new_page(width=480, height=640)
                wrapper.show_pdf_page(wrapper.rect, scan, 0)
            original = document.tobytes()
            self.assertTrue(all_pages_without_text(original, 2))
            self.assertFalse(all_pages_without_text(original, 1))
            document[1].insert_text((28, 40), "Native PDF text")
            self.assertFalse(all_pages_without_text(document.tobytes(), 2))
        result = read_msds(original)
        self.assertEqual(result["records"], [])
        self.assertIn("第 1、2 页无可读文字", result["warning"])

    def test_native_probe_failure_defers_to_existing_parser(self):
        with patch("pymupdf.open", side_effect=RuntimeError("invalid object stream")):
            self.assertFalse(all_pages_without_text(b"placeholder", 1))

    @unittest.skipUnless(os.environ.get("ENV_LOCAL_REPORT_SAMPLES"), "MSDS sample folder not configured")
    def test_real_ptc_pdf_preserves_disclosed_rows_and_confidential_fields(self):
        sample = private_sample_manifest().get("msds")
        if not sample:
            self.skipTest("Private MSDS sample manifest not configured")
        original = Path(os.environ["ENV_LOCAL_REPORT_SAMPLES"]) / sample["file"]
        result = read_msds(original.read_bytes())
        # An image review notice is not an additional undisclosed ingredient.
        rows, notices = [], []
        for row in result["records"]:
            if row["issues"] == ["成分章节含图片，请核对是否另有成分或含量"]:
                self.assertTrue(all(row[key] is None for key in ("component", "cas", "content", "name")))
                self.assertEqual(row["status"], "缺项／待核对")
                self.assertIs(row["component_table"], False)
                self.assertIs(row["mass_basis"], False)
                notices.append(row)
            else:
                rows.append(row)
        self.assertLessEqual(len(notices), 1)
        self.assertEqual(len(rows), sample["count"])
        self.assertEqual(sum(not row["cas"] for row in rows), sample["no_cas"])
        self.assertEqual(sum(not row["name"] for row in rows), sample["no_name"])
        fields = {(row['component'], row["name"], row["cas"], row["content"]) for row in rows}
        for expected in sample["reference_rows"]:
            self.assertIn(tuple(expected), fields)
