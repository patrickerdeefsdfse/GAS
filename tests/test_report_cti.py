import unittest

from report_cti import cti_rows, cti_table, has_cti_table_heading


HEADER = " Tested Item(s)               Result               MDL               Limit"
SPECIMEN = "                              003"


class CtiRowsTest(unittest.TestCase):
    def test_symbol_layout_requires_the_result_and_both_mass_units(self):
        rows = [
            HEADER,
            SPECIMEN,
            " Lead (Pb)                    37 mg/kg             2 mg/kg          1000 mg/kg",
            " Cadmium (Cd)                 N.D.                 2 mg/kg           100 mg/kg",
            " Hexavalent Chromium (Cr(VI))  N.D.                 0.1 µg/cm²       1000 mg/kg",
            " Polybrominated Biphenyls (PBBs)",
            " Monobromobiphenyl            N.D.                 5 mg/kg",
            HEADER,
            SPECIMEN,
            " Phthalates (DBP, BBP, DEHP, DIBP)",
            " Dibutyl phthalate (DBP)      N.D.                50 mg/kg          1000 mg/kg",
            " CAS#:84-74-2",
            " Sample/Part Description",
            " Mercury (Hg)                N.D.                 2 mg/kg          1000 mg/kg",
        ]
        symbol = str.maketrans({low: 0xF000 + low for low in range(0x20, 0x100)})
        self.assertEqual(cti_rows("\n".join(rows).translate(symbol)), [
            ("Pb", 37.0, "003"), ("Cd", "ND", "003"), ("Cr6+", None, "003"), ("DBP", "ND", "003"),
        ])

    def test_wrong_columns_and_multiple_specimens_do_not_supply_a_reading(self):
        row = " Lead (Pb)                    37 mg/kg             2 mg/kg          1000 mg/kg"
        self.assertEqual(cti_rows("\n".join([HEADER.replace("Result", "Method"), SPECIMEN, row])), [])
        self.assertEqual(cti_rows("\n".join([HEADER, SPECIMEN + "     004", row])), [])

    def test_missing_result_is_not_replaced_with_the_detection_limit(self):
        row = " Lead (Pb)                                      2 mg/kg          1000 mg/kg"
        self.assertEqual(cti_rows("\n".join([HEADER, SPECIMEN, row])), [("Pb", None, "003")])

    def test_specimen_heading_is_tracked_even_if_no_readings_can_be_parsed(self):
        blocks = [HEADER, SPECIMEN, HEADER, SPECIMEN.replace("003", "004"), " Unknown other reading"]
        self.assertEqual(cti_table("\n".join(blocks)), ([], {"003", "004"}, False))
        self.assertTrue(cti_table("\n".join([HEADER, SPECIMEN + "   004"]))[2])
        self.assertTrue(cti_table(HEADER)[2])

    def test_detects_private_use_heading_in_plain_extraction_order(self):
        symbol = str.maketrans({low: 0xF000 + low for low in range(0x20, 0x100)})
        self.assertTrue(has_cti_table_heading("LimitMDLResultTested Item(s) 003".translate(symbol)))
        self.assertTrue(has_cti_table_heading("LimitMDLResultResultTested Item(s) 003 004".translate(symbol)))
        self.assertFalse(has_cti_table_heading("Sample Limit MDL Test"))


if __name__ == "__main__":
    unittest.main()
