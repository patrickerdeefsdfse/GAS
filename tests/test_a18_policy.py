from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import a18_policy as policy
from core import Problem, connect, initialize, rule_detail
from manage import publish_a18
from test_workflows import DatabaseCase, MATERIAL, WorkbenchCase


class A18RulesTest(unittest.TestCase):
    def rules(self, category, application):
        return {tuple(rule["substances"]):rule for rule in policy.company_standard()["rules"]
                if policy.applies_to("A18",rule,category,application)}

    def test_product_scope_keeps_published_and_customer_rules_unchanged(self):
        from core import material_rules
        from supplier_interpretation import detection_issues
        published=policy.company_standard()["rules"]
        leather=next(rule for rule in published if rule["materials"]==["皮革"])
        self.assertEqual([rule for rule in published if rule!=leather],policy.screening_rules())
        self.assertEqual(policy.company_standard()["rules"],published)
        for category in ("皮革","leather",None,"","未分类"):
            self.assertNotIn(("Cr6+",),self.rules(category,"普通"))
            row=dict(key="Cr6+",raw="ND",value="ND",unit="ppm",mdl_raw="3.1",limit_raw="1000")
            self.assertEqual(detection_issues("TEST",[row],category),[])
        self.assertEqual(self.rules("塑胶","普通")[("Cr6+",)]["ppm"],500)
        details=material_rules([("公司","A18","controlled",leather),("客户甲","A18","customer",leather)],
                               "皮革",{"test":{"Cr6+":4}},{},"M",1,a17_application="普通")
        self.assertEqual([(r["source"],r["verdict"]) for r in details],[("客户甲","FAIL")])

    @unittest.skipUnless(policy.reference_path().is_file(),"需要内部发行的受控 Word 原件")
    def test_product_lookup_excludes_only_leather_specific_limit(self):
        self.assertTrue(any(row["number"]==2 and row["ppm"]==3 for row in policy.catalogue()))
        for key in ("六价铬","Cr6+","Cr(VI)"):
            limits=policy.scope_limits(key)
            self.assertFalse(any("皮革" in row["scope"] for row in limits))
            self.assertTrue(any(row["ppm"]==500 for row in limits))
            self.assertTrue(any("包装" in row["scope"] for row in limits))
            self.assertTrue(any(row["kind"]=="banned" for row in limits))
        self.assertTrue(any("纺织品" in row["scope"] for row in policy.scope_limits(cas="106-48-9")))

    def test_scope_is_required_and_packaging_is_a_sum(self):
        self.assertEqual(self.rules("塑胶",None),{})
        rules=self.rules("塑胶","普通")
        self.assertEqual(rules[("Cd",)]["ppm"],5)
        self.assertEqual(self.rules("金属","普通")[("Cd",)]["ppm"],20)
        self.assertEqual(self.rules("塑胶",policy.PIGMENT)[("Cr6+",)]["op"],"禁用")
        packaging=self.rules("塑胶","包装")
        key=("Cd","Cr6+","Hg","Pb")
        self.assertEqual(set(packaging),{key})
        self.assertEqual(packaging[key]["ppm"],50)
        self.assertEqual(rule_detail(packaging[key],dict(zip(key,[10,10,10,21])),{})["verdict"],"FAIL")

    def test_qualitative_and_quantitative_limits_are_separate(self):
        rules=self.rules("陶瓷","普通")
        self.assertEqual(rules[("DEHP",)]["ppm"],100)
        for value,verdict in [("ND","PASS"),("NA","PENDING"),(0,"PENDING"),(0.001,"FAIL")]:
            with self.subTest(value=value):
                self.assertEqual(rule_detail(rules[("PBB",)],{"PBB":value},{})["verdict"],verdict)
        self.assertNotIn(("PBB",),self.rules("金属","普通"))
        plating=self.rules("表面金属镀层","普通")[("Cr6+",)]
        self.assertEqual(rule_detail(plating,{"Cr6+":"0.05 µg/cm²"},{})["verdict"],"FAIL")
        self.assertEqual(rule_detail(plating,{"Cr6+":"ND µg/cm²"},{})["verdict"],"PASS")

    def test_individual_nd_acceptance_preserves_measurement_and_legacy_bounds(self):
        from a17_bounds import resolve_a17_nd
        cadmium=self.rules("塑胶","普通")[("Cd",)]
        self.assertEqual(rule_detail(cadmium,{"Cd":5},{})["verdict"],"PASS")
        for mdl,version in ((4.99,"A18"),(5,"A18"),(5.01,"A18"),(5,"A17")):
            with self.subTest(mdl=mdl,version=version):
                row=dict(rule_detail(cadmium,{"Cd":"ND"},{},accept_rohs_nd=version=="A18"),source="公司",version=version)
                resolve_a17_nd([row],{"Cd":"ND"},{"Cd":{"ppm":mdl,"page":1}})
                self.assertEqual(row["verdict"],"PASS")
                self.assertIsNone(row["measured"])
                if version=="A17":
                    self.assertEqual(row["upper_bound_ppm"],mdl)
                else:
                    self.assertEqual(row["reported_readings"],{"Cd":"ND"})

    @unittest.skipUnless(policy.reference_path().is_file(),"需要内部发行的受控 Word 原件")
    def test_decimal_packaging_declaration_at_the_boundary(self):
        parts={"7439-92-1":0.01,"7440-43-9":4.15,"7439-97-6":45.84}
        self.assertEqual(policy.composition_checks(parts,"塑胶","包装",{},"M",1),[])
        parts["7439-92-1"]=0.02
        found=policy.composition_checks(parts,"塑胶","包装",{},"M",1)
        self.assertEqual([(r["measured"],r["verdict"]) for r in found],[(50.01,"FAIL")])

    @unittest.skipUnless(policy.reference_path().is_file(),"需要内部发行的受控 Word 原件")
    def test_complete_catalog_preserves_conditional_and_multiline_cas(self):
        entries=policy.catalogue()
        self.assertEqual(len(entries),304)
        self.assertEqual({r["number"] for r in entries},set(range(1,199)))
        self.assertTrue(policy.scope_limits(cas="68515-48-0"))
        self.assertEqual(policy.scope_limits("PBB")[0]["kind"],"nd")
        dehp=policy.scope_limits("DEHP")[0]
        self.assertIsNone(dehp["ppm"])
        self.assertIn("25g",dehp["limit_text"])
        self.assertEqual(len(policy.scope_limits(cas="7439-92-1")),6)
        before=policy.composition_checks({"7439-92-1":92},"塑胶",None,{},"M1",1)[0]
        self.assertEqual(before["verdict"],"PENDING")
        after=policy.composition_checks({"7439-92-1":92},"塑胶","普通",{},"M1",1)[0]
        self.assertEqual((after["verdict"],after["limit"]),("FAIL",90))
        self.assertIsNotNone(after["scope_limits"])
        cobalt=policy.composition_checks({"7440-48-4":1500},"金属","普通",{},"M1",1)
        self.assertEqual(cobalt[0]["verdict"],"PENDING")
        required=policy.required_scopes(cobalt)
        self.assertEqual(len(required),2)
        skin=next(s for s in required if "皮肤" in s["scope"])
        other=next(s for s in required if "其它材料" in s["scope"])
        def proof(decision):
            return {"decision":decision,"source":"MSDS","page":1}
        submitted={skin["key"]:proof("不适用"),other["key"]:proof("适用且符合")}
        reports={"MSDS":{"id":1,"sha":"source-sha"}}
        for rejected in ({},{skin["key"]:proof("不适用")},{**submitted,skin["key"]:proof("适用且符合")},
                         {skin["key"]:proof("不适用"),other["key"]:proof("不适用")},
                         {**submitted,other["key"]:{**proof("适用且符合"),"page":2}},
                         {**submitted,skin["key"]:proof("适用且不符合")}):
            with self.assertRaises(Problem):
                policy.check_scope_proofs(rejected,required,reports,lambda _:1)
        accepted=policy.check_scope_proofs(submitted,required,reports,lambda _:1)
        self.assertEqual(accepted[skin["key"]]["sha"],"source-sha")
        self.assertEqual(policy.composition_checks({"7440-48-4":1500},"金属","普通",{},"M1",1,accepted)[0]["verdict"],"PASS")


class A18PublicationTest(DatabaseCase):
    @unittest.skipUnless(policy.reference_path().is_file(),"需要内部发行的受控 Word 原件")
    def test_replacement_checks_source_and_preserves_history(self):
        initialize(self.database)
        with closing(connect(self.database)) as db, db, TemporaryDirectory() as folder:
            db.execute("begin immediate")
            # Use the exact archived payload without requiring a second confidential fixture.
            import a17_policy
            from workflow import apply
            apply(db,"standard",a17_policy.company_standard(),{"name":"qa","role":"reviewer"})
            wrong=Path(folder)/"wrong.docx"
            wrong.write_bytes(b"incorrect original")
            with self.assertRaises(Problem):
                publish_a18(db,wrong)
            self.assertTrue(publish_a18(db,policy.reference_path()))
            self.assertFalse(publish_a18(db,policy.reference_path()))
            versions=db.execute("select version,active from standard where customer='公司'")
            self.assertEqual({r["version"]:r["active"] for r in versions},{"A17":0,"A18":1})
            self.assertEqual(db.execute("select count(*) from audit where action='standard'").fetchone()[0],2)


@unittest.skipUnless(policy.reference_path().is_file(),"需要内部发行的受控 Word 原件")
class A18FirstStageTest(WorkbenchCase):
    def test_pending_a17_check_is_not_reused_after_switch(self):
        import a17_policy
        from reports import ROHS_KEYS
        task=self.setup_material()
        self.act("standard",a17_policy.company_standard())
        self.act("chemical",{"cas":"7732-18-5","name":"合成测试用水","aliases":[]})
        self.act("chemical",{"cas":"7440-48-4","name":"合成测试用钴","aliases":[]})
        self.act("composition",{"material":MATERIAL,"cas":"7732-18-5","ppm":998500},"vendor")
        self.act("composition",{"material":MATERIAL,"cas":"7440-48-4","ppm":1500},"vendor")
        self.upload("MSDS","SYNTHETIC-A18-MSDS")
        self.upload("TEST","SYNTHETIC-A18-ROHS",dict.fromkeys(ROHS_KEYS,1))
        self.act("submit",{"material":MATERIAL},"vendor")
        self.act("approve",{"material":MATERIAL})
        self.act("link",self.link(),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(task)
        self.act("task_submit",{"task_id":task},"vendor")
        token=self.post("/api/reviews/start",{"task_id":task}).json["round_token"]
        path=f"/api/tasks/{task}/material-checks"
        def review(proofs=None,status=200):
            view=self.get(path).json
            self.act("a17_review",{"task":task,"revision":1,"material":MATERIAL,"customer":"公司",
                "a17_application":"普通","a17_review_note":"合成练习：普通金属，已核实报告第1页及成分资料。",
                "expected_round":token,"expected_versions":view["versions"],"basis":view["materials"][0]["basis"],
                **({"scope_checks":proofs} if proofs is not None else {})},status=status)
        review()
        self.assertEqual(self.get(path).json["materials"][0]["a17_review"]["version"],"A17")
        self.act("standard",policy.company_standard())
        updated=self.get(path).json["materials"][0]
        self.assertEqual(updated["a17_review"]["version"],"A18")
        self.assertIsNone(updated["a17_review"]["record"])
        self.assertIsNone(updated["manual"])
        self.act("close",{"task":task},status=400)
        review(status=400)
        required=updated["a17_review"]["scope_by_application"]["普通"]
        self.assertEqual(len(required),2)
        proofs={s["key"]:{"decision":"不适用" if "皮肤" in s["scope"] else "适用且符合",
                          "source":"受控记录","record":"QA-A18-CO-01"} for s in required}
        review(proofs)
        updated=self.get(path).json["materials"][0]
        self.assertTrue(updated["a17_review"]["record"])
        self.post(path,{"material":MATERIAL,"basis":updated["basis"],"decision":"确认",
                        "note":"已对照合成报告原件和机构查验情况","expected_round":token})
        closed=self.act("close",{"task":task})
        self.assertEqual(closed["versions"],{"公司":"A18"})
        self.assertTrue(self.get(path).json["snapshot"])
        self.assertEqual(self.get(path).json["materials"][0]["a17_review"]["record"]["scope_checks"],proofs)
        self.get("/api/standard-reference/a18",user="vendor",status=403)
        self.assertEqual(self.get("/api/standard-reference/a18").data[:2],b"PK")
