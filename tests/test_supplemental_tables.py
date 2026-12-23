"""Offline fixtures for explicit HALOGEN/REACH readings and signed summaries."""
from unittest import TestCase
from unittest.mock import patch

from report_vision import _merge_drafts, recommended_pages, validated_response
from supplemental_results import assay_table
from supplier_draft import extract_draft, report_fields, vision_candidates
from supplier_interpretation import _limits, attach, verify
from test_supplier_draft import text_pdf


def signed(kind,draft):
    draft.setdefault("source_sha","a"*64)
    attach(draft,kind,b"synthetic")
    envelope,=draft["interpretations"].values()
    return verify(envelope,b"synthetic")


class SupplementalTableTests(TestCase):
    def setUp(self):
        # Exercise the exact lookup key without reading the external A18 document
        # or persisting synthetic responses in its process-wide lookup cache.
        self.enterContext(patch("supplier_interpretation._limits",_limits.__wrapped__))
        self.lookup=self.enterContext(patch("a18_policy.scope_limits",return_value=[]))

    def test_pdf_parenthesized_headers_and_per_column_limits(self):
        cases=[
            ("HALOGEN",["Tested Item(s)  Unit(s)  MDL  Result(s)  Limit",
                        "Chlorine (Cl)  mg/kg  5  12  900"],"Cl",12,"5","900"),
            ("REACH",["CAS No.  Result(s) (% (w/w))  MDL (ppm)  Limit (mg/kg)",
                      "120-12-7  0.12  10  1000"],"SVHC-004",1200,"10 ppm","1000 mg/kg"),
        ]
        for kind,lines,key,value,mdl,limit in cases:
            with self.subTest(kind=kind):
                draft=extract_draft(text_pdf(lines),kind)
                row,=signed(kind,draft)["readings"]
                self.assertEqual((row["key"],row["value"],row["page"]),(key,value,1))
                self.assertEqual((row["mdl_raw"],row["limit_raw"]),(mdl,limit))

    def test_element_name_must_be_one_unambiguous_element(self):
        names=["氯 Chlorine (Cl)","Bromine (Br) / 溴","F 氟","Cl+Br","氯 Bromine","氯/溴总量"]
        text="测试项目  单位  测试结果\n"+"\n".join(f"{name}  mg/kg  {i}" for i,name in enumerate(names,1))
        local=assay_table("HALOGEN",[(2,"",text)])
        model=dict(sample_scope="single",rows=[dict(name=n,unit="ppm",raw=str(i)) for i,n in enumerate(names,1)])
        scanned,_=validated_response(model,"HALOGEN",2)
        for rows in (signed("HALOGEN",local)["readings"],scanned):
            self.assertEqual([(r["key"],r["value"]) for r in rows],[("Cl",1),("Br",2),("F",3)])
        model["rows"]=[dict(name=n,cas="7782-50-5",unit="ppm",raw="10") for n in names[3:]]
        self.assertFalse(validated_response(model,"HALOGEN",2)[0])
        cas_only="CAS No.  Result(s) (ppm)\n7782-50-5  10"
        self.assertEqual(assay_table("HALOGEN",[(2,"",cas_only)])["records"][0]["key"],"Cl")

    def test_cas_hyphens_preserve_source_without_waiving_identity_or_scope_check(self):
        layout="CAS No.  Result(s) (ppm)\n120‑12‑7  18"
        row,=signed("REACH",assay_table("REACH",[(2,"",layout)]))["readings"]
        self.lookup.assert_called_once_with(name="SVHC-004",cas="120-12-7")
        self.assertEqual((row["key"],row["cas"],row["value"]),("SVHC-004","120‑12‑7",18))
        model=dict(sample_scope="single",rows=[dict(name="Anthracene",cas="85‑68‑7",unit="ppm",raw="6")])
        self.assertFalse(validated_response(model,"REACH",1)[0])

    def test_unambiguous_sample_codes_and_competing_columns(self):
        for sample in ("S-01","SN1","C001-A"):
            table=f"Tested Item(s)  Unit(s)  {sample}\nChlorine (Cl)  ppm  12"
            row,=signed("HALOGEN",assay_table("HALOGEN",[(2,"",table)]))["readings"]
            self.assertEqual((row["sample"],row["value"]),(sample,12))
        mixed="Tested Item(s)  Unit(s)  S-01  SN1\nChlorine (Cl)  ppm  12  20"
        self.assertTrue(assay_table("HALOGEN",[(2,"",mixed)])["supplemental_ambiguous"])
        metadata="Tested Item(s)  Sample  Unit  Limit\nChlorine  001  ppm  900"
        self.assertFalse(assay_table("HALOGEN",[(2,"",metadata)])["records"])

    def test_unassigned_rows_remain_in_evidence_without_becoming_cover_sample_results(self):
        for kind,text in (("HALOGEN","Test Item  Unit  Result\nChlorine  ppm  12"),
                          ("REACH","CAS No.  Result  Unit\n120-12-7  12  ppm")):
            cover=(1,"","Sample ID: A1")
            page=(2,"",text)
            local=assay_table(kind,[cover,page])
            merged,_=_merge_drafts(assay_table(kind,[cover]),[{**assay_table(kind,[page]),"fields":{}}],kind)
            for draft in (local,merged):
                summary=signed(kind,draft)
                self.assertTrue(draft["supplemental_ambiguous"])
                self.assertEqual(summary["readings"],[])
                self.assertEqual(summary["preliminary"]["status"],"pending")
                self.assertFalse(summary["readings_by_sample"]["A1"])
                row,=summary["readings_by_sample"][""]
                self.assertEqual((row["raw"],row["sample"],row["page"],row["value"]),("12","",2,None))

    def test_limits_and_summaries_do_not_establish_individual_readings(self):
        for layout in ("Conclusion: All SVHC below 0.1%",
                       "CAS No.  Limit (ppm)  MDL (ppm)\n120-12-7  1000  5",
                       "CAS No.  Result(s)  Unit  Units\n120-12-7  18  ppm  wt%"):
            self.assertFalse(assay_table("REACH",[(2,"",layout)])["records"])
        for layout in ("CAS No.  Result(s) (mg/kg)\n120-12-7  <5",
                       "CAS No.  Result(s) (wt%)  Unit\n120-12-7  18  ppm"):
            row,=assay_table("REACH",[(2,"",layout)])["records"]
            self.assertIsNone(row["value"])
            self.assertTrue(row["issue"])

    def test_select_assay_page_without_increasing_automatic_page_budget(self):
        for kind,table in (("HALOGEN","Chlorine (Cl) mg/kg 12"),("REACH","120-12-7 mg/kg 18")):
            pages=[(1,"","Conclusion: Pass"),(2,"","Test result"),(3,"","Test result"),(4,"",table)]
            choices=vision_candidates(kind,pages,[],[],4)
            draft=dict(vision_auto_allowed=True,vision_candidates=choices,page_count=4)
            selected=recommended_pages(draft,kind)
            self.assertIn(4,selected)
            self.assertIn(1,selected)
            self.assertEqual(len(selected),3)
            self.assertFalse(assay_table(kind,pages)["records"])

    def test_cover_fields_survive_prioritizing_a_late_results_page(self):
        pages=[(1,"","Conclusion: Pass"),
               (2,"","Report No.: DEMO-127\nTesting Laboratory: Demo Lab\nDate of Issue: 2025-11-21"),
               (3,"","Test results"),(4,"","Chlorine (Cl) mg/kg 12"),(5,"","Bromine (Br) ppm 18")]
        fields=report_fields(pages)
        self.assertEqual(set(fields),{"number","issued","issuer"})
        choices=vision_candidates("HALOGEN",pages,[],[],5,fields)
        draft=dict(vision_auto_allowed=True,vision_candidates=choices,page_count=5,fields=fields)
        self.assertEqual(set(recommended_pages(draft,"HALOGEN")),{1,2,4})
        supplement={"records":[],"fields":{k:{"value":"conflicting transcription","page":4} for k in fields}}
        merged,_=_merge_drafts(draft,[supplement],"HALOGEN")
        self.assertEqual(merged["fields"],fields)
