"""Synthetic PDF pairs and review records. No network access or production material."""
import base64
from contextlib import closing
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import a18_policy
from core import Problem, connect, one
from material_auto import ACTOR, review_material
from reports import ROHS_KEYS, max_expiry
from test_workflows import MATERIAL, SUPPLIER, WorkbenchCase
from test_supplier_draft import text_pdf


class MaterialAutoTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.marker=Path(self.enterContext(TemporaryDirectory())) / "pause"
        self.enterContext(patch("certification_auto.PAUSE_MARKER",self.marker))

    def test_pause_during_recheck_prevents_material_publication(self):
        import material_auto
        from certification_auto import run_materials
        self.prepare(verified=False)
        screen=material_auto._screen
        def pause_on_write(*args,**kwargs):
            result=screen(*args,**kwargs)
            if kwargs.get("cache_only"):
                self.marker.touch()
            return result
        cursor=self.marker.with_name("material")
        with patch.object(material_auto,"_screen",side_effect=pause_on_write):
            self.assertEqual(run_materials(self.database,apply=True,cursor=cursor),{"PAUSED":1})
        self.assertFalse(cursor.exists())
        with closing(connect(self.database)) as db,db:
            self.assertEqual(review_material(db,MATERIAL,apply=True)["status"],"PAUSED")
            self.assertEqual(review_material(db,MATERIAL)["status"],"ELIGIBLE")
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"REVIEW")

    def test_page_identifiers_and_accreditation_keep_negative_and_mixed_results_manual(self):
        from material_auto import _accredited, _numbered_page, supported_category, category_reason
        for stamp in ("第 1 页，共 8 页","Page No. 1 of 8","頁碼：１／８","Page: 1/8"):
            self.assertTrue(_numbered_page(stamp,1,8), stamp)
            self.assertFalse(_numbered_page(stamp+" Page 1 of 9",1,8))
            self.assertFalse(_numbered_page(stamp,2,8))
        self.assertFalse(_numbered_page("sample 1/8",1,8))
        stamp = "实验室ＩＳＯ／ＩＥＣ １７０２５认可证书，编号ＣＮＡＳ Ｌ１２３４５号"
        self.assertTrue(_accredited(stamp))
        for marker in ("认可失效","未获得 CNAS 认可","不在认可范围","not accredited","accreditation suspended"):
            self.assertFalse(_accredited(stamp + " " + marker))
        for marker in ("ISO/IEC 17025 CNAS L12","ISO/IEC 17025 CNAS L12345X",
                       "ISO/IEC 170250 CNAS L12345","CNAS L12345"):
            self.assertFalse(_accredited(marker))
        categories = ["胶粘剂","其他","表面金属镀层","油漆油墨"]
        self.assertFalse(any(map(supported_category,categories)))
        self.assertEqual(len(set(map(category_reason,categories))),4)

    def prepare(self, *, content="100%", model="CU101", verified=True, accreditation=True, dehp="ND", msds_pdf=None,
                category="metal"):
        self.act("standard", a18_policy.company_standard())
        self.act("chemical", {"cas":"7440-50-8", "name":"Copper"})
        self.act("material", {"material":MATERIAL, "name":"Copper", "class":category, "maker":"Demo Metals",
                              "model":"CU101", "supplier":SUPPLIER}, "vendor")
        self.act("composition", {"material":MATERIAL, "cas":"7440-50-8", "ppm":1000000}, "vendor")
        today = date.today().isoformat()
        cover = ["Page 1 of 1", "Product name: Copper", "Model: CU101", "Supplier: Demo Metals", "Issue date: "+today]
        msds = [x.replace("CU101",model) for x in cover] + [
            "3. Composition / information on ingredients", "Chemical name      CAS number   Content (wt %)",
            "Copper             7440-50-8    "+content, "4. First aid measures"]
        values = dict.fromkeys(ROHS_KEYS,"ND")
        values["DEHP"] = dehp
        test = cover+["Test Report No.: SYNTHETIC-R","Testing Laboratory: Synthetic Labs",
                     "ISO/IEC 17025   CNAS L12345" if accreditation else "No accreditation",
                     "Conclusion: Pass"]+[f"{k}: --" if v=="NA" else f"{k}: {v} ppm" for k,v in values.items()]
        for kind,lines,number in [("TEST",test,"SYNTHETIC-R"),("MSDS",msds,"SYNTHETIC-S")]:
            eid = self.act("evidence", {"material":MATERIAL, "kind":kind, "number":number, "filename":number+".pdf",
                "data":base64.b64encode(msds_pdf if kind=="MSDS" and msds_pdf else text_pdf(lines)).decode(),
                "issued":today, "expires":max_expiry(kind,today),
                "values": values if kind=="TEST" else {}}, "vendor")["id"]
            if kind=="TEST":
                self.report = eid
        with closing(connect(self.database)) as db, db:
            row = one(db, "select * from evidence where id=?", self.report)
            db.execute("""insert into report_metadata(evidence_id,issuer,conclusion) values(?,?,?)
                on conflict(evidence_id) do update set issuer=excluded.issuer,conclusion=excluded.conclusion""",
                       (self.report, "Synthetic Labs", "Pass"))
            fields = dict(number=row["number"], issued=today, issuer="Synthetic Labs", sample_name="Copper",
                          sample_model="CU101", supplier_name="Demo Metals", conclusion="Pass")
            self.summary = dict(version="1.5", source_sha=row["sha"], kind="TEST", sample="", available_samples=[],
                page_count=1,completed_pages=[1],whole_report=True,unread_pages=[],
                fields={key:dict(value=value,page=1) for key,value in fields.items()},
                spec_check=dict(standard="A18", source_sha=a18_policy.SHA256, status="checked", hits=[]),
                preliminary=dict(status="pass", reasons=[]),
                readings=[dict(key=k,raw="--" if v=="NA" else str(v),value=v,unit="ppm",page=1) for k,v in values.items()])
            db.execute("insert into supplier_report_reading(evidence_id,summary_json) values(?,?)",
                       (self.report,json.dumps(self.summary)))
            if verified:
                db.execute("""insert into evidence_pdf_comparison(evidence_id,sha,version,status,official_sha,
                    reference,details,actor,created_at) select id,sha,1,'IDENTICAL',sha,'测试回执','{}','review',
                    '2026-12-17' from evidence where id=?""",(self.report,))
        self.act("submit", {"material":MATERIAL}, "vendor")

    def legacy_submission(self, **kwargs):
        self.prepare(**kwargs)
        with closing(connect(self.database)) as db,db:
            db.execute("delete from flow_review_archive where ref=? and subject='material'",(MATERIAL,))
            db.execute("update flow_review_stage set reviewer='review' where subject='material'")
        detail = self.get("/api/material",{"material":MATERIAL},"vendor").json
        return dict(material=MATERIAL,revision=1,basis=detail["reconfirmation_basis"])

    def test_supplier_reconfirms_legacy_material_without_fabricating_old_snapshot(self):
        payload = self.legacy_submission()
        old = self.get("/api/overview",user="vendor").json["materials"][0]
        self.assertTrue(old["archive_gap"])
        self.assertNotIn("reconfirmation_basis",self.get("/api/material",{"material":MATERIAL}).json)
        report = self.get("/api/operations",{"section":"reviews"}).json
        self.assertEqual(report["missing_material_archives"],1)
        self.assertEqual(report["archive_cases"][0]["ref"],MATERIAL)
        self.assertIn("请供应商",report["archive_cases"][0]["follow_up"])
        with closing(connect(self.database)) as db,db:
            self.assertEqual(review_material(db,MATERIAL)["status"],"MANUAL")
        for user in ("review","other"):
            self.act("reconfirm_material",payload,user,400)
        self.act("reconfirm_material",dict(payload,revision=2),"vendor",400)
        self.act("reconfirm_material",dict(payload,basis="stale"),"vendor",400)
        self.act("reconfirm_material",payload,"vendor")
        self.act("reconfirm_material",payload,"vendor",400)
        self.assertNotIn("archive_gap",self.get("/api/overview",user="vendor").json["materials"][0])
        self.assertEqual(self.get("/api/operations",{"section":"reviews"}).json["missing_material_archives"],0)
        with closing(connect(self.database)) as db,db:
            event = one(db,"select * from flow_review_archive where subject='material'")
            self.assertEqual((event["actor"],event["action"],event["revision"]),("vendor","submit",1))
            self.assertIn("重新送审",json.loads(event["snapshot"])["note"])
            self.assertEqual(one(db,"select count(*) n from audit where action='submit'")["n"],2)
            current = one(db,"select reviewer,round_token from flow_review_stage where subject='material'")
            self.assertEqual(current["reviewer"],"review")
            self.assertNotEqual(current["round_token"],old["review_round"])
            self.assertEqual(review_material(db,MATERIAL)["status"],"ELIGIBLE")
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"REVIEW")

    def test_reconfirmation_preserves_legacy_drafts_and_requires_manual_rectification(self):
        from core import audit
        payload = self.legacy_submission()
        with closing(connect(self.database)) as db,db:
            db.execute("insert into material_draft_form(material,revision,fields) values(?,1,'{}')",(MATERIAL,))
        self.act("reconfirm_material",payload,"vendor",400)
        with closing(connect(self.database)) as db,db:
            self.assertEqual(one(db,"select fields from material_draft_form where material=?",MATERIAL)["fields"],"{}")
            db.execute("delete from material_draft_form where material=?",(MATERIAL,))
            audit(db,"review","reject",dict(material=MATERIAL))
            audit(db,"vendor","submit",dict(material=MATERIAL,revision=1))
        self.assertNotIn("archive_gap",self.get("/api/overview",user="vendor").json["materials"][0])
        self.assertNotIn("reconfirmation_basis",self.get("/api/material",{"material":MATERIAL},"vendor").json)
        self.act("reconfirm_material",payload,"vendor",400)
        self.assert_manual()

    def test_legacy_hint_requires_matching_submit_event_in_both_portals(self):
        self.legacy_submission()
        with closing(connect(self.database)) as db,db:
            db.execute("delete from audit where action='submit'")
        self.assertNotIn("archive_gap",self.get("/api/overview",user="vendor").json["materials"][0])
        self.assertNotIn("reconfirmation_basis",self.get("/api/material",{"material":MATERIAL},"vendor").json)
        report = self.get("/api/operations",{"section":"reviews"}).json
        self.assertEqual(report["missing_material_archives"],1)
        self.assertIn("审核员",report["archive_cases"][0]["follow_up"])

    def test_material_reconfirmation_rechecks_inputs_and_respects_employee_claim(self):
        payload = self.legacy_submission()
        with closing(connect(self.database)) as db,db:
            db.execute("update material set model='changed' where id=?",(MATERIAL,))
        self.act("reconfirm_material",payload,"vendor",400)
        current=self.get("/api/material",{"material":MATERIAL},"vendor").json
        self.post("/api/reviews/start",dict(material=MATERIAL,revision=1))
        self.act("reconfirm_material",dict(payload,basis=current["reconfirmation_basis"]),"vendor",400)
        self.assertNotIn("reconfirmation_basis",self.get("/api/material",{"material":MATERIAL},"vendor").json)
        with closing(connect(self.database)) as db,db:
            self.assertIsNone(one(db,"select 1 from flow_review_archive where subject='material'"))

    def test_reconfirmation_still_requires_composition_but_not_issuer_lookup(self):
        payload = self.legacy_submission(verified=False)
        with closing(connect(self.database)) as db,db:
            db.execute("update composition set ppm=100 where material=?",(MATERIAL,))
        current=self.get("/api/material",{"material":MATERIAL},"vendor").json
        self.act("reconfirm_material",dict(payload,basis=current["reconfirmation_basis"]),"vendor",400)
        with closing(connect(self.database)) as db,db:
            self.assertIsNone(one(db,"select 1 from flow_review_archive where subject='material'"))
            db.execute("update composition set ppm=1000000 where material=?",(MATERIAL,))
        self.act("reconfirm_material",payload,"vendor")
        with closing(connect(self.database)) as db:
            self.assertEqual(review_material(db,MATERIAL)["status"],"ELIGIBLE")

    def test_verified_pair_preview_publish_and_repeat(self):
        self.prepare()
        request = dict(section='review-check',subject='material',ref=MATERIAL,revision='1')
        self.get('/api/operations',request,'vendor',403)
        result = self.get('/api/operations',request)
        self.assertEqual(result.json,dict(status='ELIGIBLE',reasons=[]))
        self.assertIn('no-store',result.headers['Cache-Control'])
        with closing(connect(self.database)) as db, db:
            db.execute("begin immediate")
            count = one(db, "select count(*) as n from notice")
            self.assertEqual(review_material(db,MATERIAL), dict(status="ELIGIBLE",reasons=[]))
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"REVIEW")
            self.assertEqual(review_material(db,MATERIAL,apply=True), dict(status="PUBLISHED",reasons=[]))
            self.assertEqual(review_material(db,MATERIAL,apply=True)["status"], "SKIPPED")
            self.assertTrue(one(db,"select 1 from material_revision where material=?",MATERIAL))
            self.assertTrue(one(db,"select 1 from flow_review_archive where action='approve' and actor=?",ACTOR))
            self.assertTrue(one(db,"select 1 from audit where action='approve' and actor=?",ACTOR))
            self.assertFalse(one(db,"select 1 from account where name=?",ACTOR))
            self.assertEqual(count,one(db, "select count(*) as n from notice"))
        self.get('/api/operations',request,status=400)
        self.assertEqual(self.get('/api/overview').json['materials'][0]['approved_by'],'automatic')
        self.assertNotIn('approved_by',self.get('/api/overview',user='vendor').json['materials'][0])

    def test_exact_weight_fraction_and_approval_history(self):
        from portal import material_review_events
        from flow_review_archive import history
        self.prepare(content="100 wt%")
        with closing(connect(self.database)) as db, db:
            self.assertEqual(review_material(db,MATERIAL),dict(status="ELIGIBLE",reasons=[]))
            self.assertEqual(review_material(db,MATERIAL,apply=True)["status"],"PUBLISHED")
            timeline=material_review_events(db,MATERIAL)
            self.assertEqual([e["action"] for e in timeline if e.get("automatic")],["审核通过"])
            events=history(db,dict(id=MATERIAL,supplier=SUPPLIER),dict(role="reviewer"))["events"]
            self.assertEqual([e["action"] for e in events if e.get("automatic")],["approve"])

    def test_dotted_weight_percent_in_real_pdf_allows_verified_material(self):
        self.prepare(content="100 wt.%")
        with closing(connect(self.database)) as db, db:
            self.assertEqual(review_material(db,MATERIAL), dict(status="ELIGIBLE",reasons=[]))

    def test_literal_mass_suffix_and_numeric_zero_are_exact_and_do_not_waive_limits(self):
        self.prepare(dehp=0)
        with closing(connect(self.database)) as db, db:
            reading = next(r for r in self.summary["readings"] if r["key"]=="DEHP")
            for raw in (0,"0 ppm","0.00 mg / kg","０．０ mg／kg","0.01 ppm","<0.1 mg/kg","0 ug/cm²","0%","0²"):
                with self.subTest(raw=raw):
                    reading["raw"] = raw
                    db.execute("update supplier_report_reading set summary_json=? where evidence_id=?",
                               (json.dumps(self.summary), self.report))
                    status = review_material(db,MATERIAL)["status"]
                    self.assertEqual(status,"ELIGIBLE" if raw in (0,"0 ppm","0.00 mg / kg","０．０ mg／kg") else "MANUAL")

    def test_exact_mass_units_only(self):
        from material_auto import _mass_ppm
        for unit in ("wt.%","% wt","% (w/w)","%m/m","％"):
            self.assertEqual(_mass_ppm("10 "+unit),100000)
        for unit in ("ppm","mg/kg"):
            self.assertEqual(_mass_ppm("100 "+unit),100)
        for value in ("10–30 %","< 10%","10% (v/v)","0.4","1 ml/kg","100.1%","1% (m/w)"):
            self.assertIsNone(_mass_ppm(value))

    def assert_manual(self):
        with closing(connect(self.database)) as db, db:
            self.assertEqual(review_material(db,MATERIAL)["status"],"MANUAL")
            db.execute("begin immediate")
            result = review_material(db,MATERIAL,apply=True)
            self.assertEqual(result["status"],"MANUAL",result)
            self.assertTrue(result["reasons"])
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"REVIEW")

    def test_manual_mismatch_blocks_auto_publication_even_after_successful_preview(self):
        self.prepare()
        with closing(connect(self.database)) as db, db:
            self.assertEqual(review_material(db,MATERIAL)["status"],"ELIGIBLE")
            db.execute("""insert into evidence_verification select id,sha,1,'MISMATCH','issuer_reply','private',
                'private','review','2026-12-30' from evidence where id=?""",(self.report,))
            result=review_material(db,MATERIAL,apply=True)
            self.assertEqual(result["status"],"MANUAL")
            self.assertIn("人工标记为不一致",str(result))
            self.assertNotIn("private",str(result))
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"REVIEW")
        hint=self.get("/api/material",{"material":MATERIAL}).json["automatic_review_hint"]
        self.assertIn("人工标记为不一致",hint["issues"][0]["reason"])
        self.assertNotIn("private",str(hint))
        self.assertNotIn("automatic_review_hint",self.get("/api/material",{"material":MATERIAL},"vendor").json)

    def test_glass_organic_dash_requires_manual_review(self):
        self.prepare(category="玻璃",dehp="NA")
        with closing(connect(self.database)) as db,db:
            for apply in (False,True):
                result=review_material(db,MATERIAL,apply=apply)
                self.assertEqual(result["status"],"MANUAL",result)
                self.assertIn("DEHP",str(result))
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"REVIEW")
        hint=self.get("/api/material",{"material":MATERIAL}).json["automatic_review_hint"]
        self.assertIn("DEHP",str(hint["issues"]))

    def test_metal_organic_dash_still_allowed(self):
        self.prepare(dehp="NA")
        with closing(connect(self.database)) as db,db:
            result=review_material(db,MATERIAL)
            self.assertEqual(result["status"],"ELIGIBLE",result)

    def test_material_auto_approves_without_issuer_history_or_network(self):
        self.prepare(verified=False)
        with closing(connect(self.database)) as db, db, \
                patch("report_authenticity.verification_result",side_effect=AssertionError), \
                patch("report_issuer._lookup",side_effect=AssertionError):
            db.execute("begin immediate")
            self.assertEqual(review_material(db,MATERIAL),dict(status="ELIGIBLE",reasons=[]))
            self.assertEqual(review_material(db,MATERIAL,apply=True)["status"],"PUBLISHED")
            self.assertIsNone(one(db,"select 1 from evidence_pdf_comparison where evidence_id=?",self.report))

    def test_no_qr_finishes_other_checks_without_publishing_or_exposing_private_data(self):
        import material_auto
        self.prepare(verified=False,content="90% - 99%")
        with closing(connect(self.database)) as db, db:
            db.execute("""insert into evidence_issuer_lookup(evidence_id,sha,attempt,status,message,
                          issuer,checked_at,actor,link_digest) select id,sha,1,'NO_CODE','private','',
                          '2026-12-20','fixture','' from evidence where id=?""",(self.report,))
            with patch.object(material_auto,"_limits",wraps=material_auto._limits) as limits, \
                    patch.object(material_auto,"_test",wraps=material_auto._test) as test:
                result=review_material(db,MATERIAL)
                limits.assert_called_once()
                test.assert_called_once()
            self.assertEqual(result["status"],"MANUAL")
            self.assertNotIn("二维码",str(result))
            self.assertIn("MSDS",str(result))
            self.assertNotIn("private",str(result))
            self.assertEqual(review_material(db,MATERIAL,apply=True)["status"],"MANUAL")
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"REVIEW")

    def test_old_issuer_states_never_suppress_or_change_content_checks(self):
        self.prepare(verified=False)
        with closing(connect(self.database)) as db,db:
            for attempt,status in enumerate(("NO_CODE","MANUAL","UNAVAILABLE"),1):
                db.execute('''insert into evidence_issuer_lookup(evidence_id,sha,attempt,status,message,
                          issuer,checked_at,actor,link_digest) select id,sha,?,?,'private','test','2026-12-20',
                          'fixture','' from evidence where id=?''',(attempt,status,self.report))
                self.assertEqual(review_material(db,MATERIAL),dict(status="ELIGIBLE",reasons=[]))
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"REVIEW")

    def test_reading_holds_show_safe_actionable_fields_and_series_suffix(self):
        from material_auto import _reading_hold
        from msds_screen import same_grade
        self.assertTrue(same_grade("EK-1700G系列","EK-1700G"))
        self.assertTrue(same_grade("EK-1700G series","EK-1700G"))
        self.assertFalse(same_grade("EK-1700G系列","EK-1700B"))
        self.assertFalse(same_grade("EK-1700G","EK-1701G"))
        issues=[dict(field="检测机构"),dict(field="Pb",unconfirmed=True),dict(field="private")]
        text=_reading_hold(dict(has_reading=True,differences=issues))
        self.assertIn("检测机构与填报不同",text)
        self.assertIn("Pb原文待核对",text)
        self.assertNotIn("private",text)
        self.assertFalse(_reading_hold(dict(has_reading=True)))
        self.assertIn("不符合",_reading_hold(dict(has_reading=True,negative_conclusion={"page":1})))

    def test_msds_closed_range_includes_declared_boundary(self):
        self.prepare(content="90% - 100%",model="CU101HT")
        with closing(connect(self.database)) as db, db:
            self.assertEqual(review_material(db,MATERIAL),dict(status="ELIGIBLE",reasons=[]))

    def test_msds_intervals_are_inclusive_without_changing_units_or_filling_blanks(self):
        from material_auto import _mass_bounds,_check_concentrations,Problem
        from decimal import Decimal
        for content in ("9% - 13%","9~13%","9～13％","9至13 wt.%","9 to 13 % w/w","90000–130000 mg/kg"):
            self.assertEqual(_mass_bounds(content),(90000,130000),content)
        self.assertEqual(_mass_bounds("0~0.0001%"),(0,Decimal(1)))
        for content in ("13% - 9%","<1%","5-10","3%~3ppm","10-11% (v/v)","9,13%","50%~125%","~9%","10% to <20%"):
            self.assertIsNone(_mass_bounds(content),content)
        row=dict(cas="7440-50-8",content="9~13%",mass_basis=True)
        for ppm in (90000,105000,130000):
            _check_concentrations([row],{row["cas"]:dict(ppm=ppm)})
        with self.assertRaisesRegex(Problem,"20%～25%，申报 32%"):
            _check_concentrations([dict(row,content="20-25%"),dict(issues=["unmatched"])],{row["cas"]:dict(ppm=320000)})
        for ppm in (89999.9,130000.01):
            with self.assertRaises(Problem):
                _check_concentrations([row],{row["cas"]:dict(ppm=ppm)})
        with self.assertRaises(Problem):
            _check_concentrations([dict(row,non_mass_basis=True)],{row["cas"]:dict(ppm=130000)})

    def test_msds_compares_both_language_percentages_and_excludes_hazards_and_totals(self):
        from msds_screen import _extract_fields,matches_name,same_grade
        text="""型号: YM-NT603HT
Section 2 - Composition, Information on Ingredients 成分/组成信息
PrincipalconstituentChemicalName 主成分化学名称及含量 CAS Number
Benzimidazole ：0.5% 苯并咪唑：0.50% 51-17-2
CH3COOH: 5% 乙酸：5% 64-19-7
總量 TOTAL 100%
Section 3 -Hazards Identification 危险性概述
Compound X 50% 7440-50-8"""
        fields,_=_extract_fields([(1,text)])
        self.assertTrue(same_grade(fields["model"],"YM-NT603"))
        self.assertEqual([r["cas"] for r in fields["records"]],["51-17-2","64-19-7"])
        self.assertTrue(matches_name(fields["records"][1]["name"],dict(cas="64-19-7",name="乙酸")))
        self.assertFalse(matches_name(fields["records"][1]["name"],dict(cas="7440-50-8",name="铜")))
        self.assertTrue(_extract_fields([(1,text.replace("0.50%","2%"))])[0]["records"][0]["issues"])
        self.assertTrue(same_grade("DH-8000 W169B","DH-8000W169"))
        for a,b in (("YM-NT603HT","YM-NT603HX"),("CU101","CU101A3"),("AB-1","AB-1K"),
                    ("12345","12345B"),("CU101","CU101ABC"),("CU101","CU102"),("CU101","XCU101")):
            self.assertFalse(same_grade(a,b))
        grade,_=_extract_fields([(1,"型号：KB-5150 (CEM-1)")])
        self.assertEqual((grade["primary"],grade["qualified"]),("kb5150","cem1kb5150"))

    def test_msds_conflicting_grade_suffix_in_rohs_cannot_be_accepted(self):
        from material_auto import _msds,Problem
        self.prepare(model="CU101HT")
        with closing(connect(self.database)) as db,db:
            report=one(db,"select * from evidence where kind='MSDS'")
            with self.assertRaisesRegex(Problem,"与 RoHS"):
                _msds(db,dict(model="CU101"),report,{"7440-50-8":{"ppm":1000000}},cache_only=False,rohs_model="CU101HX")

    def test_msds_different_model_requires_human(self):
        self.prepare(model="CU102")
        self.assert_manual()

    def test_msds_focuses_on_grade_and_composition_despite_layout(self):
        import pymupdf
        lines=["Manufacturer model: CU - 101", "3. Composition / Information on Ingredients",
               "Chemical name      CAS Number      Content (wt.%)",
               "Cuprum             7440-50-8       100.00","4. First aid measures"]
        with pymupdf.open(stream=text_pdf(lines),filetype="pdf") as pdf:
            pdf.new_page(pno=0)
            pdf.new_page()
            page=pdf[1]
            logo=pymupdf.Pixmap(pymupdf.csGRAY,(0,0,16,16),False)
            logo.clear_with(100)
            page.insert_image((490,20,510,40),pixmap=logo)
            page.insert_link({"kind":pymupdf.LINK_URI,"from":pymupdf.Rect(490,20,510,40),"uri":"https://example.invalid/"})
            page.insert_text((415,700),"Page 1 of 9")
            pdf[2].insert_image((0,0,500,650),pixmap=logo)
            self.prepare(msds_pdf=pdf.tobytes())
        with closing(connect(self.database)) as db, db:
            self.assertIn("物质名称",str(review_material(db,MATERIAL)))
            db.execute("insert into alias(term,cas) values('Cuprum','7440-50-8')")
            self.assertEqual(review_material(db,MATERIAL),dict(status="ELIGIBLE",reasons=[]))
            db.execute("delete from alias where term='Cuprum'")
            self.assertEqual(review_material(db,MATERIAL,apply=True)["status"],"MANUAL")

    def test_msds_overlapping_artwork_stays_manual(self):
        import pymupdf
        lines=["Model: CU101", "3. Composition / Information on Ingredients",
               "Chemical name      CAS Number      Content (wt.%)","Copper             7440-50-8       100.00"]
        with pymupdf.open(stream=text_pdf(lines),filetype="pdf") as pdf:
            logo=pymupdf.Pixmap(pymupdf.csGRAY,(0,0,16,16),False)
            logo.clear_with(100)
            page=pdf[0]
            page.insert_image(page.search_for("100.00")[0],pixmap=logo)
            self.prepare(msds_pdf=pdf.tobytes())
        with closing(connect(self.database)) as db, db:
            self.assertIn("遮挡",str(review_material(db,MATERIAL)))

    def test_msds_model_and_bilingual_ingredient_labels_preserve_conflicts(self):
        from msds_screen import _extract_fields, matches_name
        fields,_=_extract_fields([(1,"产品型号 Product code    CU-101"),(2,"厂家型号：ＣＵ １０１")])
        self.assertEqual(fields["model"],"cu101")
        fields,_=_extract_fields([(1,"型号：CU-101"),(2,"材料型号: CU101B")])
        self.assertTrue(fields["ambiguous"])
        self.assertFalse(fields["model"])
        for text in ("产品名称 Product Name：CEM-1\n产品型号 Product code KB-5150",
                     "物料编号 PRODUCT CODE   KB-5150 (CEM-1)"):
            fields,_=_extract_fields([(1,text)])
            self.assertEqual(fields["qualified"],"cem1kb5150")
        fields,_=_extract_fields([(1,"Product code KB-5150B")])
        self.assertNotEqual(fields["model"],"kb5150")
        self.assertFalse(fields["qualified"])
        labels=dict(cas="7440-50-8",name="Copper [CAS 7440-50-8]",name_zh="铜",aliases=["Cuprum"])
        for name in ("铜（Copper）","Cuprum/铜","COPPER","铜Copper"):
            self.assertTrue(matches_name(name,labels))
        for name in ("铁 Copper","铜(Lead)","Copper oxide","7440-50-8","Copper+"):
            self.assertFalse(matches_name(name,labels))

    def test_msds_bilingual_and_wrapped_ingredient_headers(self):
        from msds_screen import _extract_fields
        for layout in ("二、主要成份表\n序号 No.   材料名称   WT%   CAS#\n1    铜   100    7440-50-8",
                       "2. Hazardous Ingredients\nCAS. No.\nCommon Name    Chemical Formula    Weight%\n铜    100    7440-50-8"):
            fields,_=_extract_fields([(1,"物品编码 (Productnumber)：CU-101\n"+layout)])
            self.assertEqual(fields["model"],"cu101")
            row,=fields["records"]
            self.assertEqual((row["name"],row["cas"],row["content"],row["mass_basis"]),("铜","7440-50-8","100 %",True))

    def test_missing_accreditation_requires_human(self):
        self.prepare(accreditation=False)
        self.assert_manual()

    def test_excess_optional_phthalate_on_metal_never_passes(self):
        self.prepare(dehp=150)
        self.assert_manual()

    def test_trace_phthalate_needs_scope_review_even_with_legacy_clean_summary(self):
        self.prepare(dehp=20)
        self.assert_manual()

    def test_cache_miss_under_write_lock_defers_without_calling_pdf_reader(self):
        self.prepare()
        with closing(connect(self.database)) as db, db, patch("material_auto._CACHE",{}), \
                patch("material_auto.subprocess.run") as read:
            db.execute("begin immediate")
            self.assertEqual(review_material(db,MATERIAL,apply=True)["status"],"SKIPPED")
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"REVIEW")
            read.assert_not_called()

    def test_reading_incomplete_tampered_disputed_or_exemption_requires_human(self):
        self.prepare()
        with closing(connect(self.database)) as db, db:
            s = self.summary
            for update in (dict(source_sha="stale"),dict(unread_pages=[1]),
                           dict(whole_report=False),dict(completed_pages=[]),
                           dict(readings=[dict(r,read_source="MODEL") for r in s["readings"]]),
                        dict(readings=s["readings"][:-1]),
                        dict(fields={k:v for k,v in s["fields"].items() if k!="conclusion"}),
                        dict(readings=[dict(r,value=5000) if r["key"]=="Pb" else r for r in s["readings"]]),
                        dict(fields={**s["fields"],"sample_model":dict(value="OTHER",page=1)}),
                        dict(spec_check={**s["spec_check"],"hits":[dict(type="exemption")]})):
                with self.subTest(changed=list(update)):
                    db.execute("update supplier_report_reading set summary_json=? where evidence_id=?",
                               (json.dumps({**s,**update}),self.report))
                    self.assertEqual(review_material(db,MATERIAL,apply=True)["status"],"MANUAL")

    def test_rollback_keeps_reviewer_and_human_takeover_blocks_auto(self):
        self.prepare()
        with closing(connect(self.database)) as db, db:
            self.assertEqual(review_material(db,MATERIAL)["status"],"ELIGIBLE")
            db.execute("begin immediate")
            before = one(db,"select * from flow_review_stage where subject='material'")
            with patch("material_auto.workflow.apply",side_effect=Problem("无法通过")) as action:
                self.assertEqual(review_material(db,MATERIAL,apply=True)["status"],"MANUAL")
                action.assert_called_once()
            self.assertEqual(before,one(db,"select * from flow_review_stage where subject='material'"))
            db.execute("update flow_review_stage set started_at=? where subject='material'",("2026-12-18",))
            self.assertEqual(review_material(db,MATERIAL,apply=True)["status"],"SKIPPED")
