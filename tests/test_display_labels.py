import unittest

from display_labels import display_label, display_model
from erp_legacy_bom import PROJECT
from erp_legacy_source import MANUFACTURER_LABEL, MODEL_LABEL


class DisplayLabelTest(unittest.TestCase):
    def test_keep_business_values(self):
        for value in (None, 0, "", "001234", "ACME · Electronics", "ERP-02", "新旧 ERP 系统"):
            self.assertEqual(display_label(value), value)
        self.assertEqual(display_label(MANUFACTURER_LABEL + "国巨"), "国巨")
        self.assertEqual(display_label("A · B · " + MODEL_LABEL + "10226650"), "A · B")
        self.assertEqual(display_label(MODEL_LABEL + "10226650 · AC0805FR"), "AC0805FR")
        self.assertEqual(display_label("旧ERP型号ID·001"), "")
        self.assertEqual(display_label(PROJECT), "BOM（按母件）")
        self.assertEqual(display_label("旧 ERP 接收修订 12"), "接收修订 12")

    def test_numeric_names_are_not_model_identifiers(self):
        self.assertEqual(display_model(MODEL_LABEL + "162133", "162133", "162133"), "")
        self.assertEqual(display_model("", "162133", 162133), "")
        self.assertEqual(display_model("162133", "162133", "162133"), "162133")
        self.assertEqual(display_model(None, "00133", "162133"), "00133")
        self.assertEqual(display_model(None, None, None), "")
