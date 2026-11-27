"""Explicit supplementary assays from source rows; other cells stay blank."""
import base64
from unittest.mock import patch

from report_vision import _merge_drafts, validated_response
from supplemental_results import assay_table
from test_supplier_draft import text_pdf
from test_workflows import WorkbenchCase


class SupplementalExtractionTests(WorkbenchCase):
    def test_upload_matches_cas_or_name_only_and_ignores_summary_and_limits(self):
        sets=(("HALOGEN",["Chlorine  7782-50-5  900  mg/kg  12","Bromine  7726-95-6  900  mg/kg  ND"],
               {"Cl":12,"Br":"ND"}),
              ("REACH",["Anthracene  120-12-7  1000  ppm  18","Cobalt dichloride  /  1000  mg/kg  2",
                        "Anthracene  85-68-7  1000  ppm  22"],{"SVHC-004":18,"SVHC-008":2}))
        for kind,rows,expected in sets:
            payload=dict(kind=kind,data=base64.b64encode(text_pdf(["Sample ID: A1","Substance  CAS No.  Limit  Units  Result",*rows,
                "Conclusion: All other substances were not detected"])).decode())
            draft=self.post("/api/supplier/report-draft",payload,"vendor").json
            self.assertEqual({r["key"]:r["value"] for r in draft["records"]},expected)
            self.assertTrue(all(r["sample"]=="A1" and r["page"]==1 for r in draft["records"]))
        empty=assay_table("REACH",[(1,"","Conclusion: All 253 SVHC substances below 0.1%")])
        self.assertEqual(empty["records"],[])

    def test_multiple_samples_unsupported_units_and_conflicts_remain_unfilled(self):
        rows=assay_table("HALOGEN",[(1,"","Test item  Unit  Result\nChlorine  mg/kg  4\nBromine  %  5"),
                                   (2,"","Test item  Unit  Result\nChlorine  ppm  8\nFluorine  ppm  <3")])["records"]
        self.assertTrue(rows and all(r["value"] is None for r in rows))
        multi=assay_table("HALOGEN",[(1,"","Test item  Unit  Sample A  Sample B\nChlorine  ppm  4  18"),
                                       (2,"","Test item  Unit  Result\nBromine  ppm  2")])
        self.assertTrue(multi["supplemental_ambiguous"])
        self.assertIsNone(multi["records"][0]["value"])
        explicit=assay_table("HALOGEN",[(1,"","Test item  Sample ID  Unit  Result\nChlorine  T1  ppm  7\nRegulatory limits\nBromine  T1  ppm  900")])
        self.assertEqual([(r["key"],r["sample"],r["value"]) for r in explicit["records"]],[("Cl","T1",7)])

    def test_model_returns_only_unique_candidates_and_retracts_conflicting_local_reading(self):
        local=assay_table("HALOGEN",[(1,"","Test item  Units  Result\nChlorine  mg/kg  12")])
        model={"sample_scope":"single","rows":[{"name":"Bromine","cas":"7726-95-6","raw":"ND","unit":"mg/kg"},
                {"name":"Chlorine","cas":"7782-50-5","raw":"21","unit":"ppm"},
                {"name":"Fluorine","cas":"7726-95-6","raw":"999","unit":"ppm"}]}
        records,fields=validated_response(model,"HALOGEN",2)
        merged,_=_merge_drafts(local,[{"records":records,"fields":fields}],"HALOGEN")
        self.assertEqual({r["key"]:r["value"] for r in merged["records"]},{"Cl":None,"Br":"ND"})
        self.assertEqual([r["value"] for r in validated_response({**model,"sample_scope":"multiple"},"HALOGEN",2)[0]],[None,None])
        self.assertEqual(validated_response({"fields":{"conclusion":"All SVHC passed"}},"REACH",1)[0],[])
        pdf=base64.b64encode(text_pdf([])).decode()
        with (patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1","ENV_REPORT_VISION_AUTO_ENABLED":"1"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("report_vision._request_json",side_effect=lambda s,p,f,validate,**kw:validate({"sample_scope":"single","rows":[
                   {"name":"Anthracene","cas":"120-12-7","sample":"QA-1","unit":"mg/kg","raw":18}]})) as remote):
            src={"kind":"REACH","data":pdf}
            preview=self.post("/api/supplier/report-draft",src,"vendor").json
            draft=self.post("/api/supplier/report-draft",{**src,"mode":"vision_auto","confirmed":True,
                "vision_token":preview["vision"]["token"]},"vendor").json
            remote.assert_called_once()
        self.assertEqual([(r["key"],r["value"],r["read_source"]) for r in draft["records"]],[("SVHC-004",18,"MODEL")])
