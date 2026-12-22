from contextlib import closing
from unittest.mock import patch

import a18_policy
import test_packet
from core import connect
from test_workflows import CAS, ITEM, MATERIAL, WorkbenchCase


class CertificationExemptionReuseTests(WorkbenchCase):
    def submit_reviewed_solder(self, customer="所有", use="IC", measured_lead=864669):
        packet = test_packet.PacketTests.packet(self)
        self.act("standard", a18_policy.company_standard())
        self.act("chemical", {"cas": "7440-31-5", "name": "合成测试锡"})
        clause = dict(substance="Pb", code="7(a)", description="高熔点焊料中的铅",
                      categories=["金属"], active=True)
        self.post("/api/material-policy/clause", {**clause, "review_config": {
            **self.claim_basis(), "customer": customer, "expires": "2027-06-30",
            "rationale": "已核对本版本高熔点焊料及其铅含量。"}})
        packet.update(name="Solder paste", model="Solder paste", **{"class": "金属"})
        packet["components"] = [{"cas": CAS, "ppm": 925000}, {"cas": "7440-31-5", "ppm": 75000}]
        report = next(r for r in packet["reports"] if r["kind"] == "TEST")
        report["values"]["Pb"] = measured_lead
        report["exemptions"] = {"Pb": "7(a)"}
        packet.pop("item")
        self.act("material_packet", packet, "vendor")
        stage = self.post("/api/reviews/start", {"material": MATERIAL, "revision": 1}).json
        archive = self.get("/api/material", {"material": MATERIAL}).json
        report = next(r for r in archive["reports"] if r["kind"] == "TEST")
        self.post("/api/material-policy/confirm", {
            "evidence_id": report["id"], "substance": "Pb", "acceptance": "接受",
            "expected_round": stage["round_token"],
            "claim_token": report["exemptions"]["Pb"]["review_action"]["claim_token"]})
        self.act("approve", {"material": MATERIAL})
        self.act("link", self.link(path=[{"name": use, "qty": 1}]), "vendor")
        self.post("/api/learning/attend", {}, "vendor")
        self.post("/api/learning/quiz", {"answers": [0, 1, 2]}, "vendor")
        with closing(connect(self.database)) as db:
            task = db.execute("select id from task where item=?", (ITEM,)).fetchone()["id"]
        self.upload_test_weight(task)
        self.act("task_submit", {"task_id": task}, "vendor")
        return task

    def review(self, task):
        return self.get(f"/api/tasks/{task}/certification-review").json

    @patch("material_policy.policy_today", return_value="2026-12-03")
    def test_signed_general_clause_applies_once_to_both_lead_rows(self, _today):
        task = self.submit_reviewed_solder()
        review = self.review(task)
        self.assertTrue(review["can_approve"], review["blocking_reasons"])
        rows = [r for r in review["materials"][0]["details"] if r.get("exemption")]
        self.assertEqual({(r["path"], r["measured"], r["verdict"], r["without_exemption"],
                           r["exemption"]["code"]) for r in rows},
                         {("test", 864669, "PASS", "FAIL", "7(a)"),
                          ("composition", 925000, "PASS", "FAIL", "7(a)")})
        brief = self.get("/api/tasks/certification-reviews", {"ids": task}).json["reviews"][str(task)]
        self.assertEqual(brief["decision_token"], review["decision_token"])
        self.assertTrue(brief["can_approve"])
        self.act("certification_decision", {"task": task, "expected_round": review["round_token"],
                 "basis": review["decision_token"], "decision": "approve"})
        self.assertEqual(self.judge()["verdict"], "PASS")
        with patch("material_policy.policy_today", return_value="2027-07-01"):
            self.assertNotEqual(self.judge()["verdict"], "PASS")

    @patch("material_policy.policy_today", return_value="2026-12-03")
    def test_special_use_not_covered_by_generic_lead_exemption(self, _today):
        review = self.review(self.submit_reviewed_solder(use="包装"))
        self.assertTrue(review["can_approve"])
        self.assertTrue(any("Pb" in reason for reason in review["blocking_reasons"]))
        self.assertFalse(any(r.get("exemption") for r in review["materials"][0]["details"]))

    @patch("material_policy.policy_today", return_value="2026-12-03")
    def test_lead_below_clause_minimum_even_with_explicit_ordinary_use(self, _today):
        task = self.submit_reviewed_solder(use="普通", measured_lead=849999)
        review = self.review(task)
        self.assertTrue(review["can_approve"])
        self.assertTrue(any("Pb" in reason for reason in review["blocking_reasons"]))
        self.assertFalse(any(r.get("exemption") for r in review["materials"][0]["details"]))

    @patch("material_policy.policy_today", return_value="2026-12-03")
    def test_named_customer_approval_does_not_clear_company_stage(self, _today):
        task = self.submit_reviewed_solder(customer="特定客户")
        review = self.review(task)
        self.assertTrue(review["can_approve"])
        self.assertTrue(any("Pb" in reason for reason in review["blocking_reasons"]))
        self.assertFalse(any(r.get("exemption") for r in review["materials"][0]["details"]))
