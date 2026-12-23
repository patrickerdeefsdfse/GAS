"""Offline fixtures for explicit HALOGEN/REACH readings and signed summaries."""
from unittest import TestCase
from unittest.mock import patch

from ai_review import AIInvalidResponse, AIUnavailable
from report_vision import _merge_drafts, extract_automatically, recommended_pages, validated_response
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

    def test_bilingual_columns_bracket_units_and_embedded_results(self):
        table=("檢測項目 Test Item(s)  限值 Limit [mg/kg]  方法檢出限 MDL [ppm]  結果 Result(s) [mg/kg]\n"
               "Chlorine (Cl)  900  5  7ppm\nBromine  900  5  N.D. mg/kg")
        result=assay_table("HALOGEN",[(2,"",table)])
        self.assertEqual([(r["key"],r["value"],r["limit_raw"],r["mdl_raw"]) for r in result["records"]],
                         [("Cl",7,"900 mg/kg","5 ppm"),("Br","ND","900 mg/kg","5 ppm")])
        for wrong in ("限值 Result(s)","結果 Limit(s)","方法檢出限 Result(s)"):
            self.assertFalse(assay_table("HALOGEN",[(2,"",table.replace("結果 Result(s)",wrong))])["records"])
        reach="CAS编号  检测结果/Test Results [wt%]\n120-12-7  0.12"
        row,=assay_table("REACH",[(4,"",reach)])["records"]
        self.assertEqual((row["key"],row["value"],row["source_unit"]),("SVHC-004",1200,"wt%"))
        for raw,unit,value in (("0.12 wt%","",1200),("0.12 wt%","ppm",None),("<5 ppm","",None),
                               ("N.D. mg/kg","ppm","ND"),("0.1%","",None),("900 ppm","vol%",None)):
            entry=dict(cas="120-12-7",raw=raw,unit=unit)
            rows,_=validated_response(dict(sample_scope="single",rows=[entry]),"REACH",3)
            self.assertEqual(rows[0]["value"],value,(raw,unit))

    def test_rohs_table_numeric_cells_and_result_units_are_not_limits(self):
        table={"headers":["Test Item","Limit [mg/kg]","MDL [ppm]","Result [ppm]"],
               "rows":[["Pb",1000,5,10.5],["Hg",1000,5,"N.D. mg/kg"],["Cd",100,1,0],
                       ["BBP",1000,1,True],["DEHP",1000,1]]}
        rows,_=validated_response({"test_tables":[table]},"TEST",2,whole_report=True)
        self.assertEqual([(r["key"],r["value"],r["limit_raw"],r["mdl_raw"]) for r in rows],
                         [("Pb",10.5,"1000 mg/kg","5 ppm"),("Hg","ND","1000 mg/kg","5 ppm"),("Cd",0,"100 mg/kg","1 ppm")])
        plain=dict(headers=["Test Item","Result"],rows=[["Pb","19 mg/kg"],["Hg","20"],["Cd","<0.05 ppm"]])
        rows,_=validated_response({"test_tables":[plain]},"TEST",3,whole_report=True)
        self.assertEqual([(r["key"],r["value"]) for r in rows],[("Pb",19)])
        conflict={**table,"rows":[["Pb",1000,5,"19 μg/cm²"]]}
        rows,_=validated_response({"test_tables":[conflict]},"TEST",2,whole_report=True)
        self.assertFalse(any(r["value"] is not None for r in rows))

    def test_partial_read_prioritizes_unparsed_tables_and_scans_without_permission_changes(self):
        pages=[(1,"","Test Results"),(2,"","Test results"),(3,"","Test results"),
               (4,"","Test Item  Unit  Result\nChlorine  ppm  9"),(5,"","Bromine (Br) 10ppm")]
        draft=assay_table("HALOGEN",pages)
        draft.update(vision_candidates=vision_candidates("HALOGEN",pages,[6],draft["records"],6),page_count=6)
        self.assertEqual(recommended_pages(draft,"HALOGEN"),[])
        selected=recommended_pages({**draft,"vision_auto_allowed":True},"HALOGEN")
        self.assertEqual(selected,[5,6,1])

    def test_invalid_first_response_does_not_discard_later_table_or_hide_failed_page(self):
        local=dict(vision_auto_allowed=True,read_status="NO_TEXT_LAYER",page_count=2,records=[],fields={})
        row=assay_table("HALOGEN",[(2,"","Item  Result (ppm)  Limit\nChlorine  12  900")])
        with patch("report_vision.extract_vision",side_effect=[AIInvalidResponse("bad response"),{**row,"fields":{}}]):
            result=extract_automatically(b"synthetic","HALOGEN",local)
        self.assertEqual(result["model_status"],"PARTIAL")
        self.assertEqual(result["model_completed_pages"],[2])
        summary=signed("HALOGEN",result)
        self.assertEqual(summary["unread_pages"],[1])
        self.assertEqual(summary["readings"][0]["value"],12)
        self.assertEqual(summary["preliminary"]["status"],"pending")
        with patch("report_vision.extract_vision",side_effect=AIUnavailable("busy")) as remote:
            result=extract_automatically(b"synthetic","REACH",local)
            remote.assert_called_once()
        self.assertEqual(result["model_status"],"UNAVAILABLE")
        with patch("report_vision.extract_vision",return_value=dict(records=[],fields={"number":{"value":"TEST"}})):
            result=extract_automatically(b"synthetic","REACH",local)
        self.assertEqual(result["read_status"],"METADATA_ONLY")
        self.assertIn("手动填报",result["warning"])
