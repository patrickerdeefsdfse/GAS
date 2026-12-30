"""Regression coverage for table columns and PDF extraction permissions."""

import json
import subprocess
import sys
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.constants import UserAccessPermissions
from pypdf.generic import DictionaryObject, NameObject

import reports
from report_sgs import sgs_table
from test_workflows import pdf_fixture


class ReportTableTests(unittest.TestCase):
    def test_bilingual_rohs_table_requires_both_names_and_the_code_to_agree(self):
        labels = {
            "铅 Lead(Pb)": "Pb",
            "镉 Cadmium(Cd)": "Cd",
            "汞 Mercury(Hg)": "Hg",
            "六价铬 Hexavalent Chromium(Cr(VI))": "Cr6+",
            "多溴联苯 Polybrominated Biphenyls(PBBs)": "PBB",
            "多溴二苯醚 Polybrominated Diphenyl Ethers(PBDEs)": "PBDE",
            "邻苯二甲酸二正丁酯 Dibutyl phthalate(DBP)": "DBP",
            "邻苯二甲酸丁苄酯 Butylbenzyl phthalate(BBP)": "BBP",
            "邻苯二甲酸二(2-乙基)己酯 Di-(2-ethylhexyl) Phthalate(DEHP)": "DEHP",
            "邻苯二甲酸二异丁酯 Di-iso-butyl phthalate(DIBP)": "DIBP",
            "Mercury (Hg) / 汞": "Hg",
            "汞 / Lead(Pb)": None,
            "Cadmium (Pb) 镉": None,
            "多溴联苯 Polybrominated diphenyl ethers(PBDEs)": None,
            "一溴联苯 Mono-bromobiphenyl": None,
            "邻苯二甲酸二正丁酯 Dibutyl phthalate(DBP) + lead": None,
            "邻苯二甲酸二正丁酯 Dibutyl phthalate(DBP) CAS#:84-74-2": "DBP",
            "邻苯二甲酸丁基苄基酯（CAS No. 85-68-7）": "BBP",
            "DEHP CAS # 117-81-7": "DEHP",
            "DIBP (CAS:84-69-5)": "DIBP",
            "DIBP CAS#:84-74-2": None,
            "DBP BBP CAS#:85-68-7": None,
        }
        for label, expected in labels.items():
            with self.subTest(label=label):
                self.assertEqual(reports.table_reading_key(label), expected)

    def test_rohs_group_rows_use_the_sample_column_and_ignore_congener_continuations(self):
        from supplier_draft import rohs_draft
        page2=("Test Item(s)  Limit  Unit(s)  MDL  A1\n"
               "Polybromobiphenyl (PBB)  1000  mg/kg  -  ND\n"
               "Polybromodiphenyl ether(PBDE)  1000  mg/kg  -  ND")
        page3=("Test Item(s)  Limit  Unit(s)  MDL  A1\n"
               "Octabrominated diphenyl ether (OctaBDE)  -  mg/kg  5  39\n"
               "Nonabrominated diphenyl ether (NonaBDE)  -  mg/kg  5  ND\n"
               "Decabrominated diphenyl ether (DecaBDE)  -  mg/kg  5  ND")
        page4=("Test Item(s)  Unit(s)  MDL  A1\n"
               "Sum of PBBs  mg/kg  -  ND\n"
               "多溴二苯醚總量  mg/kg  -  ND\n"
               "Sum of PBBs and PBDEs  mg/kg  5  67")
        for layout in (page2,page4):
            result=rohs_draft([(2,layout,layout),(3,page3,page3)])
            self.assertEqual([(r["key"],r["value"],r["page"],r["sample"]) for r in result["records"]],
                             [("PBB","ND",2,"A1"),("PBDE","ND",2,"A1")])
            values,_,warning=reports._table_readings([("SGS",2,sgs_table(layout)),("SGS",3,sgs_table(page3))])
            self.assertIsNone(warning)
            self.assertEqual({k:(v["value"],v["page"]) for k,v in values.items()},{"PBB":("ND",2),"PBDE":("ND",2)})

    def test_pdf_aes_permissions_and_missing_server_component(self):
        for password,accepted in (("",True),("fixture-password",False)):
            writer=PdfWriter(clone_from=BytesIO(pdf_fixture("AES")))
            writer.encrypt(password,owner_password="owner-fixture",algorithm="AES-256",
                           permissions_flag=UserAccessPermissions.PRINT)
            out=BytesIO()
            writer.write(out)
            self.assertEqual(reports.validate_pdf(out.getvalue()),accepted)
        with patch("reports.subprocess.run",return_value=subprocess.CompletedProcess([],3,b"")):
            with self.assertRaisesRegex(reports.PDFValidationUnavailable,"服务器缺少"):
                reports.validate_pdf(out.getvalue())

    def test_sgs_continuation_keeps_only_exact_results_with_source(self):
        first = sgs_table(
            "Test Item(s)  Limit  Unit(s)  MDL  A1\n"
            "Lead (Pb)  1000  mg/kg  2  3800\n"
            "Hexavalent Chromium (Cr(VI))  1000  µg/cm²  0.1  ND\n"
        )
        continued = sgs_table(
            "Test Item(s)  Limit  Unit(s)  MDL  A1\n"
            "Octabrominated diphenyl ether  -  mg/kg  25  ND\n"
            "(OctaBDE)\n"
            "Bis(2-ethylhexyl) phthalate (DEHP)  1000  mg/kg  50  ND\n"
            "Test Item(s)  CAS No.  Unit(s)  MDL  A1\n"
            "Dibutyl phthalate (DBP)  84-74-2  %  0.003  0.08\n"
        )
        values, notes, warning = reports._table_readings([("SGS", 2, first), ("SGS", 3, continued)])
        self.assertIsNone(warning)
        self.assertEqual({key: data["value"] for key,data in values.items()}, {"Pb": 3800, "DEHP": "ND"})
        self.assertEqual(values["DEHP"], {"value":"ND", "page":3, "sample":"A1", "source":"TABLE"})
        self.assertIn("Cr6+", notes)

    def test_two_specimens_cannot_be_combined(self):
        table = [sgs_table(f"Test Item(s)  Limit  Unit(s)  MDL  A{i}\nLead (Pb)  1000  mg/kg  2  50")
                 for i in (1, 2)]
        values, _, warning = reports._table_readings([("SGS", i, result) for i,result in enumerate(table, 1)])
        self.assertEqual(values, {})
        self.assertIn("多个样品", warning)

    def test_pdf_open_permission_and_extraction_permission_are_separate(self):
        def protected(password):
            pdf = PdfWriter(clone_from=BytesIO(pdf_fixture("Pb 50 ppm")))
            pdf.encrypt(password, owner_password="pdf-fixture-owner", permissions_flag=UserAccessPermissions.PRINT)
            output = BytesIO()
            pdf.write(output)
            return output.getvalue()

        readable = protected("")
        self.assertTrue(reports.validate_pdf(readable))
        self.assertFalse(reports.validate_pdf(protected("pdf-fixture-user")))
        command = [sys.executable, str(Path(reports.__file__).resolve()), "--read-rohs"]
        result = subprocess.run(command, input=readable, capture_output=True, check=True, timeout=12)
        detected = json.loads(result.stdout)
        self.assertNotIn("readings", detected)
        self.assertIn("禁止提取文字", detected["warning"])

    def test_only_pure_image_resources_skip_text_extraction(self):
        for subtype, extra, expected in (
            ("/Image", None, True),
            ("/Form", None, False),
            ("/Image", "/Font", False),
            ("/Image", "/Pattern", False),
        ):
            with self.subTest(subtype=subtype, extra=extra):
                images = DictionaryObject({NameObject("/Scan"): DictionaryObject({
                    NameObject("/Subtype"): NameObject(subtype),
                })})
                resources = DictionaryObject({NameObject("/XObject"): images})
                if extra:
                    resources[NameObject(extra)] = DictionaryObject()
                page = DictionaryObject({NameObject("/Resources"): resources})
                self.assertEqual(reports._image_only_page(page), expected)

    def test_scan_without_text_is_flagged_for_manual_reading(self):
        pdf = PdfWriter()
        pdf.add_blank_page(160, 120)
        output = BytesIO()
        pdf.write(output)
        result = reports._compare(output.getvalue())
        self.assertEqual(result["readings"], {})
        self.assertIn("第 1 页", result["warning"])
        self.assertIn("人工核对", result["warning"])
