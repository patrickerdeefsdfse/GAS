import json
from collections import Counter
from contextlib import closing
from unittest.mock import patch

import test_packet
from test_workflows import ITEM, MATERIAL, WorkbenchCase
from core import connect, one
from rohs_catalog import catalog_reference, deadline_fields, import_rohs_catalog, public_summaries


class RohsCatalogTest(WorkbenchCase):
    def test_company_deadline_cannot_extend_catalog_deadline(self):
        clause={"substance":"Pb","code":"6(b)-I","description":"公司配置","categories":[],"active":True,"expires":"2026-12-10"}
        self.post("/api/material-policy/clause",clause)
        refused=self.post("/api/material-policy/clause",{**clause,"expires":"2027-06-30"},"review",400)
        self.assertIn("不能晚于",refused.json["error"])
        saved=self.get("/api/material-policy",{"category":""}).json["clauses"][0]
        self.assertEqual((saved["config_expires"],saved["source_expires"]),("2026-12-10","2026-12-11"))

    def test_source_dates_enforce_earliest_device_group_deadline_and_employee_limit(self):
        from material_policy import clause_status

        record={"substance":"Pb","code":"6(b) – I","description":"公司编辑后的说明","active":1}
        reference=catalog_reference(record["substance"],record["code"])
        self.assertEqual(reference["source_dates"],["2026-12-11","2027-06-30"])
        self.assertIn("9 industrial monitoring and control instruments",reference["source_expiry_text"])
        with patch("material_policy.policy_today",return_value="2026-12-11"):
            earlier=clause_status(record,"金属",{"categories":"[]","expires":"2026-12-10"})
            later=clause_status(record,"金属",{"categories":"[]","expires":"2028-07-01"})
            self.assertEqual((earlier["expires"],earlier["reason"]),("2026-12-10","条款已到期"))
            self.assertEqual((later["config_expires"],later["expires"],later["reason"]),("2028-07-01","2026-12-11",""))
        with patch("material_policy.policy_today",return_value="2026-12-12"):
            self.assertIn("未记录设备类别",clause_status(record,"金属",{"categories":"[]","expires":""})["reason"])

    def test_reference_summary_and_missing_deadlines_remain_distinct(self):
        from material_policy import clause_status

        summary=public_summaries()
        self.assertEqual(len(summary),48)
        self.assertIn(("Cr6+","9(a)-iii"),summary)
        blank=clause_status({"substance":"Pb","code":"5(a)","description":"员工修订说明","active":1},"玻璃")
        self.assertEqual((blank["source_dates"],blank["expires"],blank["reason"]),([],"",""))
        self.assertEqual(deadline_fields("Renewal requested on 30 June 2027")["source_expires"],"")
        self.assertEqual(catalog_reference("Cd","39(b)")["source_expires"],"2027-12-31")

    def import_catalog(self):
        with closing(connect(self.database)) as db, db:
            db.execute("begin immediate")
            return import_rohs_catalog(db)

    def test_import_preserves_existing_disabled_alias_and_is_repeatable(self):
        manual = {"code": "1(f) – I", "substance": "Hg", "description": "Existing disabled clause", "active": False}
        self.post("/api/material-policy/clause", manual)
        first = self.import_catalog()
        self.assertEqual((first["total"], first["inserted_selectable"], first["existing_preserved"]), (48, 47, 1))
        repeat = self.import_catalog()
        self.assertEqual((repeat["inserted_selectable"], repeat["existing_preserved"]), (0, 48))
        employee = self.get("/api/material-policy").get_json()["clauses"]
        supplier = self.get("/api/material-policy", user="vendor").get_json()["clauses"]
        self.assertEqual(len(employee), 48)
        self.assertIn({**manual, "active": 0}, employee)
        self.assertEqual(Counter(clause["substance"] for clause in supplier), {"Pb": 29, "Hg": 11, "Cd": 6, "Cr6+": 1})
        self.assertEqual({entry["substance"] for entry in employee if entry["code"] == "46"}, {"Cd", "Pb"})
        self.assertTrue(any(entry["substance"] == "Cr6+" and entry["code"] == "9(a)-III" for entry in employee))
        unknown = next(entry for entry in employee if entry["code"] == "5(a)")
        self.assertIn("原表未填写，待核实", unknown["description"])
        with closing(connect(self.database)) as db:
            recorded = one(db, "select detail from audit where action=? order by id desc limit 1", "导入 RoHS 豁免申报参考清单")
            self.assertEqual(json.loads(recorded["detail"]), repeat)

    def test_suppliers_see_reference_clauses_by_substance_and_admin_can_disable(self):
        self.assertEqual(self.import_catalog()["inserted_selectable"], 48)
        supplier = self.get("/api/material-policy", user="vendor").get_json()["clauses"]
        self.assertEqual(Counter(clause["substance"] for clause in supplier), {"Pb": 29, "Hg": 12, "Cd": 6, "Cr6+": 1})
        provision = next(entry for entry in supplier if entry["code"] == "46" and entry["substance"] == "Pb")
        self.assertTrue(provision["description"])
        self.assertNotIn("来源：",provision["description"])
        admin_clause=next(c for c in self.get("/api/material-policy").json["clauses"] if c["code"]=="46" and c["substance"]=="Pb")
        self.assertIn("28 May 2028",admin_clause["description"])
        self.post("/api/material-policy/clause", {**provision, "active": False}, user="vendor", status=403)
        self.post("/api/material-policy/clause", {**admin_clause, "active": False})
        supplier = self.get("/api/material-policy", user="vendor").get_json()["clauses"]
        self.assertNotIn(provision, supplier)
        self.assertIn({**admin_clause, "active": 0}, self.get("/api/material-policy").get_json()["clauses"])

    def test_claim_does_not_make_an_over_limit_result_pass(self):
        self.import_catalog()
        packet = test_packet.PacketTests.packet(self)
        self.standard(limit=50)
        report = next(report for report in packet["reports"] if report["kind"] == "TEST")
        self.post("/api/material-policy/clause",{"substance":"Pb","code":"QA-BASIS","description":"合成适用性范围",
                  "active":True,"review_config":self.claim_basis()})
        report["exemptions"] = {"Pb": "QA-BASIS"}
        self.assertEqual(self.act("material_packet", packet, "vendor")["state"], "REVIEW")
        self.post("/api/reviews/start",{"material":MATERIAL,"revision":1})
        reports=self.get("/api/material",{"material":MATERIAL}).get_json()["reports"]
        evidence=next(r for r in reports if r["kind"]=="TEST")
        self.post("/api/material-policy/confirm",{"evidence_id":evidence["id"],"substance":"Pb","acceptance":"接受",
                  "basis_token":evidence["exemptions"]["Pb"]["review_config"]["basis_token"]})
        self.act("approve", {"material": MATERIAL})
        self.assertEqual(self.act("evaluate", {"item": ITEM, "customer": "公司"})["verdict"], "FAIL")
