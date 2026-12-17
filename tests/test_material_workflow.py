import base64
import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import COMPANY, Problem, assess, connect, initialize, one, rows
from files import evidence_bytes
from workflow import apply
from test_workflows import DatabaseCase, pdf_fixture


class MaterialWorkflowTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        self.reviewer = dict(name="review", role="reviewer", supplier="")
        self.supplier = dict(name="seller", role="supplier", supplier="S-01")
        self.other = dict(name="other", role="supplier", supplier="S-02")
        self.integrator = dict(name="sync", role="integration", supplier="")
        self.material = dict(material="MAT", name="铜片", model="A", maker="原料厂", supplier="S-01")
        self.material["class"] = "metal"
        self.act("material", self.material, self.supplier)
        self.act("chemical", dict(cas="7439-92-1", name="铅"))

    def act(self, action, payload, user=None):
        with self.db:
            return apply(self.db, action, payload, user or self.reviewer)

    def publish_rules(self, source, *rules):
        self.act("standard", dict(customer=source, version="sample", anchor="测试样例", rules=list(rules)))

    def rule(self, names, limit, path="test", scope="*", op="<="):
        return dict(substances=names, ppm=limit, path=path, scope=scope, op=op)

    def test_draft_preview_matches_named_material_and_is_read_only(self):
        self.publish_rules(COMPANY, self.rule(["Pb"], 700, scope="metal"))
        self.publish_rules("客户", self.rule(["Pb"], 200, scope="metal"))
        data = dict(material="MAT", path="test", values={"Pb":300}, customer="客户")
        count = one(self.db, "select count(*) as n from audit")["n"]
        result = self.act("preview", data, self.supplier)
        self.assertEqual("FAIL", result["verdict"])
        self.assertEqual(["PASS","FAIL"], [r["verdict"] for r in result["details"]])
        self.assertTrue(result["preliminary"])
        data["class"] = "plastic"
        self.assertEqual("PENDING", self.act("preview", data, self.supplier)["verdict"])
        self.assertEqual("metal", one(self.db,"select class from material where id='MAT'")["class"])
        for state in ["REVIEW","PUBLISHED"]:
            with self.db:
                self.db.execute("update material set state=? where id='MAT'", (state,))
            self.assertEqual("FAIL", self.act("preview", data, self.supplier)["verdict"])
        self.assertEqual(count, one(self.db, "select count(*) as n from audit")["n"])
        with self.assertRaises(Problem):
            self.act("preview", data, self.other)
        draft = dict(data, material="NEW", supplier="S-01")
        self.assertEqual("PENDING", self.act("preview", draft, self.supplier)["verdict"])
        draft["class"] = "metal"
        self.assertEqual("FAIL", self.act("preview", draft, self.supplier)["verdict"])
        self.assertIsNone(one(self.db, "select id from material where id='NEW'"))

    def test_missing_combination_and_decimal_boundary(self):
        self.publish_rules(COMPANY, self.rule(["Cd", "Pb"], .3))
        values = dict(material="MAT", path="test", values={"Cd": .1})
        missing = self.act("preview", values, self.supplier)
        self.assertEqual(["Pb"], missing["details"][0]["missing"])
        self.assertEqual("PENDING", missing["verdict"])
        values["values"]["Pb"] = .2
        self.assertEqual("PASS", self.act("preview", values, self.supplier)["verdict"])
        for bad in [-1, "NaN", "inf", True, "abc"]:
            values["values"]["Pb"] = bad
            with self.subTest(value=bad), self.assertRaises(Problem):
                self.act("preview", values, self.supplier)

    def test_supplier_metadata_uses_immutable_code(self):
        fields = dict(code="S-01", name="示例供应商", address="地址甲")
        with self.assertRaises(Problem):
            self.act("supplier_sync", fields, self.supplier)
        self.act("supplier_sync", fields, self.integrator)
        self.act("contact", dict(supplier="S-01",name="甲",job="工程",phone="555-0123",
                 email="s@example.test"), self.supplier)
        fields.update(name="更名供应商", address="地址乙")
        self.act("supplier_sync", fields, self.integrator)
        self.assertEqual([fields], rows(self.db,"select code,name,address from supplier_master"))
        self.assertEqual("S-01", one(self.db,"select supplier from contact")["supplier"])

    def test_revision_reopens_only_distinct_affected_items(self):
        self.publish_rules(COMPANY, self.rule(["Pb"],700), self.rule(["7439-92-1"],700,path="composition"))
        self.act("composition", dict(material="MAT", cas="7439-92-1", ppm=3), self.supplier)
        self.act("composition", dict(material="MAT", cas="/", ppm=999997), self.supplier)
        pdf = pdf_fixture("REAL-STRUCTURE-SYNTHETIC-REPORT")
        today = date.today()
        for kind in ["MSDS","TEST"]:
            report = self.act("evidence", dict(material="MAT",kind=kind,filename="report.pdf",number=kind,
                issued=today.isoformat(),expires=(today+timedelta(days=30)).isoformat(),values={"Pb":300},
                data=base64.b64encode(pdf).decode("ascii")), self.supplier)
            self.assertEqual(pdf,evidence_bytes(self.db, report["id"]))
        self.act("submit", {"material":"MAT"}, self.supplier)
        self.act("approve", {"material":"MAT"})
        for item in ("IPN-1", "IPN-2"):
            self.act("item", dict(item=item,description="样例"))
            for path in [[],[{"name":"外壳","qty":2}]]:
                self.act("link", dict(item=item,material="MAT",quantity=1,weight=1,unit="g",path=path))
            self.assertEqual("PASS", assess(self.db,item,COMPANY)["verdict"])
        with self.assertRaises(Problem):
            self.act("revise", {"material":"MAT"},self.other)
        upstream = self.act("change", dict(event_id="ERP-01", item="IPN-1", reason="上游物料变更",
                              before={"rev":"A"}, after={"rev":"B"}), self.integrator)
        rev = {"material":"MAT","revision":1, "reason":"供应商更换镀层配方"}
        result = self.act("revise",rev,self.supplier)
        self.assertEqual(result, self.act("revise",rev,self.supplier))
        self.assertEqual(result, self.act("revise",{"material":"MAT"},self.supplier))
        self.assertEqual(["IPN-1","IPN-2"],result["items"])
        self.assertEqual(2,len(result["tasks"]))
        self.assertIn(upstream["tasks"][0], result["tasks"])
        reopened = rows(self.db,"select id,reason from task where supplier='S-01' and state='OPEN'")
        self.assertEqual(2, len(reopened))
        for task in reopened:
            self.assertEqual(1, task["reason"].count(rev["reason"]))
        previous_reason = one(self.db,"select reason from task where id=?",upstream["tasks"][0])["reason"]
        self.assertIn("上游物料变更", previous_reason)
        saved = one(self.db,"select payload from event where id like 'material-revision:%'")
        self.assertIn(rev["reason"], json.loads(saved["payload"])["reason"])
        self.assertEqual({-1},{r["valid_revision"] for r in rows(self.db,"select valid_revision from link")})
        self.assertEqual("PENDING", assess(self.db,"IPN-1",COMPANY)["verdict"])
        self.assertEqual([1,1], [r["revision"] for r in rows(self.db,"select revision from evidence")])


if __name__ == "__main__":
    unittest.main()
