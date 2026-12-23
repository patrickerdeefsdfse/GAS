import base64
import json
from contextlib import closing
from datetime import date
from unittest import TestCase
from unittest.mock import patch

from core import connect
from reports import ROHS_KEYS
from supplier_interpretation import attach,document_exemptions,read_saved
from supplier_draft import report_fields
from supplemental_results import assay_table
from test_supplier_draft import HEAD,VALUES,text_pdf
from test_workflows import WorkbenchCase
import test_packet


class SupplierReferenceTests(TestCase):
    def test_reach_mass_percentage_uses_exact_boundary_and_keeps_original_unit(self):
        from report_vision import validated_response
        for raw,unit,value,over in [("0.15","wt%",1500,True),("0.10","% (w/w)",1000,False),
                                    ("0.15","vol%",None,False),("0.15","%",None,False)]:
            page=f"CAS No.  Result  Unit\n101-77-9  {raw}  {unit}"
            result=assay_table("REACH",[(2,page,page)])
            vision,_=validated_response({"sample_scope":"single","rows":[dict(name="",cas="101-77-9",raw=raw,unit=unit,sample="")]},
                                        "REACH",2)
            for row in (result["records"][0],vision[0]):
                self.assertEqual(row["value"],value)
                self.assertEqual(row.get("source_unit",row["unit"]),unit)
                result.update(records=[row],source_sha="a"*64)
                attach(result,"REACH",b"qa")
                preliminary=json.loads(result["interpretations"][""]["data"])["preliminary"]
                self.assertEqual(preliminary["status"],"fail" if over else "pending")
                self.assertEqual(any(r["reason"]=="svhc_above_threshold" for r in preliminary["reasons"]),over)
        page="CAS No.  Result (wt%)  Limit (mg/kg)  MDL (wt%)\n101-77-9  0.08  900  0.001"
        draft=assay_table("REACH",[(2,page,page)])
        self.assertEqual(draft["records"][0]["limit_raw"],"900 mg/kg")
        self.assertEqual(draft["records"][0]["mdl_raw"],"0.001 wt%")
        draft["source_sha"]="a"*64
        attach(draft,"REACH",b"qa")
        self.assertEqual(json.loads(draft["interpretations"][""]["data"])["preliminary"]["status"],"pending")

    def test_units_in_distinct_result_and_limit_headers_and_single_sample_caption(self):
        from report_vision import validated_response
        expected={"Pb":34,"Cd":2,"Hg":1,"Cr6+":3,"PBB":4,"PBDE":6,"BBP":8,"DBP":10,"DEHP":12,"DIBP":14}
        table=dict(headers=["Test item","Result (mg/kg)","MDL (mg/kg)","Limit (mg/kg)"],
                   rows=[[k,str(v),"0.1","100" if k=="Cd" else "1000"] for k,v in expected.items()])
        for quote,sample in [("",""),("Sample ID: S1","S1"),("Sample ID: S1, S2","")]:
            rows,_=validated_response({"fields":{},"rows":[],"test_tables":[dict(table,sample_quote=quote)]},"TEST",2,whole_report=True)
            self.assertEqual({r["key"]:r["value"] for r in rows},expected)
            self.assertEqual({r["sample"] for r in rows},{sample})
            self.assertEqual({r["mdl_raw"] for r in rows},{"0.1 mg/kg"})
            self.assertEqual(next(r["limit_raw"] for r in rows if r["key"]=="Cd"),"100 mg/kg")

    def test_report_expiry_and_printed_unlisted_substances_keep_their_source(self):
        page="Report No.: DEMO-2026-R1\nDate of Issue: 2026-01-05\nValid until: 2026-08-12"
        fields=report_fields([(1,page,page)])
        self.assertEqual(fields["expires"]["value"],"2026-08-12")
        extra="Substance name  CAS No.  Result  Unit\nSynthetic Compound  99999-99-9  28  ppm"
        output=assay_table("REACH",[(2,extra,extra)])
        self.assertFalse(output["records"])
        self.assertEqual([(x["key"],x["value"],x["page"]) for x in output["observations"]],[("Synthetic Compound",28,2)])
        high=assay_table("REACH",[(2,extra,extra.replace("  28  ","  1500  "))])
        high["source_sha"]="a"*64
        attach(high,"REACH",b"qa")
        initial=json.loads(high["interpretations"][""]["data"])["preliminary"]
        self.assertEqual(initial["status"],"pending")
        self.assertTrue(any(r["reason"]=="unmatched_above_threshold" and r["cas"]=="99999-99-9" for r in initial["reasons"]))
        claims=document_exemptions([(2,"","Client declaration: Pb exemption 7(a)\nNo exemption: 7(b)")])
        self.assertEqual([(r["code"],r["key"]) for r in claims],[("7(a)","Pb")])


class SupplierReadingTests(WorkbenchCase):
    def test_signed_page_supplement_recalculates_reach_and_preserves_sample_boundaries(self):
        digest="a"*64
        def reading(key,value,page,sample="S1",sha=digest):
            draft=dict(source_sha=sha,read_source="vision",page_count=3,model_completed_pages=[page],
                       samples=[sample] if sample else [],records=[dict(key=key,sample=sample,
                       value=value,raw=str(value),unit="ppm",page=page,issue="",mdl_raw="1",limit_raw="")])
            attach(draft,"REACH",self.app.secret_key)
            return next(iter(draft["interpretations"].values()))
        original=reading("SVHC-001",1000,1)
        addition=reading("SVHC-002",1500,2)
        path="/api/supplier/report-draft/merge-page"
        def merge(prior,page,status=200):
            return self.post(path,dict(kind="REACH",source_sha=digest,prior=prior,page=page),"vendor",status).json
        for prior,count in [(None,1),(original,2)]:
            merged=merge(prior,addition)
            summary=json.loads(merged["interpretations"]["S1"]["data"])
            self.assertFalse(summary["whole_report"])
            self.assertEqual(summary["completed_pages"],[2] if prior is None else [1,2])
            self.assertEqual(summary["unread_pages"],[1,3] if prior is None else [3])
            self.assertEqual(len(summary["readings"]),count)
            self.assertEqual(summary["preliminary"]["status"],"fail")
            self.assertEqual([(r["key"],r["page"]) for r in summary["preliminary"]["reasons"]
                              if r["reason"]=="svhc_above_threshold"],[("SVHC-002",2)])
        self.assertEqual(json.loads(original["data"])["preliminary"]["status"],"pending")
        mixed=merge(original,reading("SVHC-002",1500,2,"S2"))
        mixed_summary=json.loads(mixed["interpretations"][""]["data"])
        self.assertEqual(mixed_summary["preliminary"]["status"],"pending")
        self.assertEqual(set(mixed_summary["readings_by_sample"]),{"S1","S2"})
        self.assertFalse(mixed_summary["readings"])
        mixed=merge(reading("SVHC-001",10,1,""),addition)
        self.assertTrue(mixed["supplemental_ambiguous"])
        self.assertEqual(set(json.loads(mixed["interpretations"][""]["data"])["readings_by_sample"]),{"","S1"})
        merge({**original,"data":original["data"].replace("1000","12")},addition,400)
        merge(original,reading("SVHC-003",1600,3,sha="b"*64),400)

    def test_record_is_bound_to_original_sample_and_persists_after_submit(self):
        packet=test_packet.PacketTests.packet(self)
        pdf=base64.b64encode(text_pdf(["Report No.: DEMO-READ-R1",HEAD,VALUES,"Conclusion: Pass"])).decode()
        draft=self.post("/api/supplier/report-draft",{"kind":"TEST","data":pdf},"vendor").json
        receipts=draft["interpretations"]
        source=json.loads(receipts["A2"]["data"])
        self.assertEqual(source["sample"],"A2")
        self.assertEqual(source["readings"][0]["raw"],"12")
        self.assertEqual(source["readings"][0]["limit_raw"],"1000")
        self.assertEqual(source["conclusion_raw"],"Pass")
        self.assertEqual(source["preliminary"]["status"],"pending")
        doc=dict(kind="TEST",number="DEMO-READ-R1",filename="synthetic.pdf",data=pdf,sample="A2",
                 issued=date.today().isoformat(),issuer="Synthetic laboratory",values={k:12 if k=="Pb" else "NA" for k in ROHS_KEYS},
                 reading=receipts["A2"],supplier_note="Confirm coating location, page 1")
        msds=next(r for r in packet["reports"] if r["kind"]=="MSDS")
        self.act("material_packet",{**packet,"reports":[msds,{**doc,"reading":receipts["A1"]}]},"vendor",400)
        self.act("material_packet",{**packet,"reports":[msds,{**doc,"reading":{**receipts["A2"],"data":receipts["A2"]["data"].replace("12","99")}}]},"vendor",400)
        completed=self.act("material_packet",{**packet,"reports":[msds,doc]},"vendor")
        self.assertEqual(completed["state"],"REVIEW")
        with closing(connect(self.database)) as db:
            evidence=db.execute("select id from evidence where number='DEMO-READ-R1'").fetchone()
            persisted=read_saved(db,evidence["id"])
            self.assertEqual(persisted["readings"],source["readings"])
            self.assertEqual(persisted["supplier_note"],doc["supplier_note"])


class SupplierVerdictTests(TestCase):
    def test_signed_whole_report_requires_known_page_count_and_all_successful_pages(self):
        for change,complete,unread,whole in (
                (dict(text_completed_pages=[1,2,3]),[1,2,3],[],True),
                (dict(text_completed_pages=[1,3]),[1,3],[2],False),
                (dict(text_completed_pages=[1,2,3],model_completed_pages=[2]),[2],[1,3],False),
                (dict(model_completed_pages=[1,2,3],model_failed_pages=[2]),[1,3],[2],False),
                (dict(model_completed_pages=[1,2,3]),[1,2,3],[],True),
                (dict(read_source="vision",page_count=1,model_completed_pages=[1]),[1],[],False),
                (dict(model_pages=[1,2]),[],[1,2,3],False),
                (dict(page_count=None),[],[],False)):
            with self.subTest(change=change):
                data=dict(source_sha="a"*64,page_count=3)
                data.update(change)
                attach(data,"TEST",b"qa")
                signed=json.loads(data["interpretations"][""]["data"])
                self.assertEqual((signed["completed_pages"],signed["unread_pages"],signed["whole_report"]),
                                 (complete,unread,whole))

    def test_nd_mass_bounds_include_category_packaging_and_fluorine(self):
        from supplier_interpretation import detection_issues
        def nd(key,mdl):
            return dict(key=key,raw="N.D.",value="ND",unit="ppm",mdl_raw=mdl,limit_raw="1000")
        self.assertTrue(detection_issues("TEST",[nd("Cd","10")],"塑胶"))
        self.assertFalse(detection_issues("TEST",[nd("Cd","10")],"金属"))
        self.assertTrue(detection_issues("TEST",[nd("Cd","1 µg/cm²")],"金属"))
        bundle=[nd("Cd","3"),nd("Cr6+","20"),nd("Hg","10"),nd("Pb","18")]
        self.assertIn("包装",detection_issues("TEST",bundle,"塑胶")[0])
        self.assertTrue(detection_issues("HALOGEN",[nd("F","60")]))
        self.assertFalse(detection_issues("HALOGEN",[nd("F","2")]))

    def test_plain_nd_and_qualified_results_are_distinct_from_company_scope_checks(self):
        def limits(key,cas):
            return [{"number":4,"scope":"电池","ppm":40,"limit_text":"40 ppm","kind":"numeric","reference":"4.1"},
                    {"number":4,"scope":"普通","ppm":500,"limit_text":"500 ppm","kind":"numeric","reference":"4.1"}] if key=="Pb" else []
        result={"kind":"TEST","source_sha":"7"*64,"records":[dict(key=k,sample="",value=300 if k=="Pb" else "ND",unit="mg/kg",
                raw="300" if k=="Pb" else "N.D.",page=2,limit_raw="1000",mdl_raw="2") for k in ROHS_KEYS]}
        with patch("supplier_interpretation._limits",limits):
            attach(result,"TEST",b"key")
            source=json.loads(result["interpretations"][""]["data"])
            self.assertEqual(source["preliminary"]["status"],"pass")
            self.assertEqual([h["type"] for h in source["spec_check"]["hits"]],["pending_scope"])
            for raw,bound,expected in [("N.D.","1000","pending"),("N.D.","","pass"),("<LOQ","1100","pending"),
                                       ("<MDL","1000","pending"),("<LOQ","5","pass"),("<LOQ","","pending")]:
                with self.subTest(raw=raw, bound=bound):
                    result["records"][1].update(raw=raw,mdl_raw=bound)
                    attach(result,"TEST",b"key")
                    reading=json.loads(result["interpretations"][""]["data"])
                    self.assertEqual(reading["preliminary"]["status"],expected)
                    self.assertEqual(reading["readings"][1]["raw"],raw)
                    self.assertEqual(bool(result["records"][1].get("qualified_for_review")),expected=="pending")
                    self.assertEqual(reading["version"],"1.5")
