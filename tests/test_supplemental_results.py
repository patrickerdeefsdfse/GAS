import base64
import json
from datetime import date
from files import report_pdf_signature
from packet import draft_form
from supplemental_results import CATALOG, values_for
from test_workflows import MATERIAL, WorkbenchCase, pdf_fixture
import test_packet


class SupplementalResultsTest(WorkbenchCase):
    def test_manual_and_cleared_origins_survive_draft_reopen(self):
        from test_nov19_material_draft import SupplierDraftFormTest
        packet=SupplierDraftFormTest.packet(self)
        form={"supplemental_values":{"HALOGEN":{"Cl":12,"Br":"","F":7}},
              "supplemental_origins":{"HALOGEN":{"Br":"manual","F":"manual"}}}
        result=self.act("material_packet",{**packet,"draft_fields":form},"vendor")
        raw=self.get("/api/material",{"material":result["material"]},"vendor").get_json()["draft_fields"]
        self.assertEqual(raw["supplemental_values"],{"HALOGEN":{"Cl":12,"F":7}})
        self.assertEqual(raw["supplemental_origins"],form["supplemental_origins"])
        for markers in ({"X":"manual"},{"Cl":"invented"},{"Br":"unknown"}):
            with self.assertRaises(ValueError):
                draft_form({**form,"supplemental_origins":{"HALOGEN":markers}})
        old=draft_form({"supplemental_values":{"HALOGEN":{"Cl":12,"F":7}}})
        self.assertNotIn("supplemental_origins",old)

    def test_all_source_rows_stored_in_archive_with_their_report(self):
        values={row["key"]:"ND" for row in CATALOG["REACH"]}
        self.assertEqual(len(values),253)
        values["SVHC-253"]=18.5
        self.assertEqual(set(CATALOG["HALOGEN"][i]["key"] for i in range(3)),{"Cl","Br","F"})
        packet=test_packet.PacketTests.packet(self)
        for kind,results in (("REACH",values),("HALOGEN",{"Cl":3,"Br":"ND","F":"NA"})):
            packet["reports"].append({"kind":kind,"number":kind,"filename":kind+".pdf","issued":date.today().isoformat(),
                                      "values":results,"data":base64.b64encode(pdf_fixture(kind)).decode()})
        self.act("material_packet",packet,"vendor")
        reports=self.get("/api/material",{"material":MATERIAL},"review").get_json()["reports"]
        self.assertEqual(json.loads(next(r["values_json"] for r in reports if r["kind"]=="REACH")),values)
        self.assertEqual(json.loads(next(r["values_json"] for r in reports if r["kind"]=="HALOGEN")),{"Cl":3,"Br":"ND","F":"NA"})

    def test_partial_draft_and_source_validation(self):
        parsed=draft_form({"supplemental_values":{"REACH":{"SVHC-001":"ND","SVHC-002":""}}})
        self.assertEqual(parsed["supplemental_values"], {"REACH":{"SVHC-001":"ND"}})
        for kind,items in (("REACH",{"SVHC-254":"ND"}),("HALOGEN",{"Cl":-1}),("MSDS",{})):
            with self.assertRaises(ValueError):
                values_for(kind,items)
        self.assertTrue(report_pdf_signature(b"% export\r\n%PDF-1.7\n"))
        self.assertFalse(report_pdf_signature(b"invalid binary\x00%PDF-1.5"))
