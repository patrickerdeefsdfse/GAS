"""Supplier material form acceptance through the same HTTP endpoint used by the UI."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta

from test_workflows import WorkbenchCase, CAS, HEADERS, MATERIAL, SUPPLIER, pdf_fixture
from core import connect
from files import attachment_root
from reports import ROHS_KEYS


class PacketTests(WorkbenchCase):
    def packet(self):
        self.setup_material()
        reports = []
        for key in ("MSDS", "TEST"):
            number = "SYNTHETIC-" + key
            reports.append({
                "kind": key, "number": number, "filename": number + ".pdf",
                "data": base64.b64encode(pdf_fixture(number)).decode("ascii"),
                "issued": date.today().isoformat(),
                "expires": (date.today() + timedelta(days=20)).isoformat(),
                "values": {name: 80 if name == "Pb" else "ND" for name in ROHS_KEYS} if key == "TEST" else {},
            })
        return {
            **self.link(), "request_id": "FORM-1", "revision": 1,
            "name": "合成材料", "maker": "合成上游", "model": "TEST-1",
            "class": "metal", "supplier": SUPPLIER,
            "components": [{"cas": CAS, "ppm": 75},{"cas":"/","ppm":999925}], "reports": reports,
            "names": ["HF", "POPs"], "submit": True,
        }

    def archive(self):
        return self.get("/api/material", {"material": MATERIAL}, "vendor").get_json()

    def test_submission_and_exact_replay_after_review(self):
        packet = self.packet()
        first = self.act("material_packet", packet, "vendor")
        self.assertEqual(first["state"], "REVIEW")
        self.assertEqual(self.act("material_packet", packet, "vendor"), first)
        archive = self.archive()
        self.assertEqual(len(archive["reports"]), 2)
        self.assertEqual(next(c["ppm"] for c in archive["composition"] if c["cas"]==CAS), 75)
        self.assertEqual(archive["items"][0]["item"], packet["item"])
        with closing(connect(self.database)) as db:
            audit = [r["detail"] for r in db.execute("select detail from audit")]
        for report in packet["reports"]:
            self.assertTrue(any(report["number"] in detail for detail in audit))
            self.assertFalse(any(report["data"] in detail for detail in audit))
        self.act("approve", {"material": MATERIAL})
        self.assertEqual(self.act("material_packet", packet, "vendor"), first)
        self.act("material_packet", {**packet, "names": []}, "vendor", 400)
        self.assertEqual(self.archive()["material"]["state"], "PUBLISHED")

    def test_late_validation_failure_rolls_back_then_retry_is_accepted(self):
        packet = self.packet()
        self.act("composition", {"material": MATERIAL, "cas": CAS, "ppm": 12}, "vendor")
        rollback = {**packet, "model":"SHOULD-ROLL-BACK", "unit":"invalid"}
        self.act("material_packet", rollback, "vendor", 400)
        archive = self.archive()
        self.assertEqual(archive["material"]["model"], "TEST-ALLOY")
        self.assertEqual(archive["material"]["state"], "DRAFT")
        self.assertEqual(archive["composition"][0]["ppm"], 12)
        self.assertEqual(archive["reports"], [])
        self.assertEqual(archive["items"], [])
        with closing(connect(self.database)) as db:
            self.assertFalse(list(attachment_root(db).rglob("*.pdf")))
        self.assertFalse(self.get("/api/overview", user="vendor").get_json()["materials"][0]["surveys"])
        self.assertEqual(self.act("material_packet", packet, "vendor")["state"], "REVIEW")

    def test_wrong_supplier_role_or_stale_version_preserves_record(self):
        packet = self.packet()
        self.act("material_packet", packet, "other", 400)
        self.act("material_packet", {**packet,"supplier":"合成供应商 B"}, "other", 400)
        self.act("material_packet", packet, "erp", 400)
        self.act("material_packet", {**packet,"revision":99}, "vendor", 400)
        archive = self.archive()
        self.assertEqual(archive["material"]["model"], "TEST-ALLOY")
        self.assertFalse(archive["reports"])
        self.assertFalse(archive["composition"])

    def test_invalid_report_is_rejected_and_flat_association_can_omit_path(self):
        packet = self.packet()
        self.act("material_packet", {**packet, "reports":[None]}, "vendor", 400)
        self.assertEqual(self.archive()["reports"], [])
        del packet["path"]
        self.assertEqual(self.act("material_packet", packet, "vendor")["state"], "REVIEW")
        self.assertEqual(self.archive()["items"][0]["item"], packet["item"])

    def test_concurrent_replay_creates_one_packet(self):
        packet = self.packet()
        vendor_cookie = self.clients["vendor"].get_cookie("session")

        def send():
            client = self.app.test_client()
            client.set_cookie("session", vendor_cookie.value)
            response = client.post("/api/action/material_packet", headers=HEADERS, json=packet)
            return response.status_code, response.get_json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(send) for _ in range(2)]
            outputs = [future.result() for future in futures]
        self.assertEqual(outputs[0][0], 200, outputs[0])
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(len(self.archive()["reports"]), 2)

    def test_fixed_rohs_results_and_expiry_are_enforced_in_packet_api(self):
        packet = self.packet()
        test_report = next(report for report in packet["reports"] if report["kind"] == "TEST")
        test_report["values"].pop("Hg")
        self.act("material_packet", packet, "vendor", 400)
        test_report["values"]["Hg"] = "<0.1"
        self.act("material_packet", packet, "vendor", 400)
        test_report["values"]["Hg"] = "na"
        original_expiry = test_report.pop("expires")
        test_report["expires"] = (date.today() + timedelta(days=370)).isoformat()
        self.act("material_packet", packet, "vendor", 400)
        del test_report["expires"]
        self.assertEqual("REVIEW", self.act("material_packet", packet, "vendor")["state"])
        archive = self.archive()
        self.assertEqual("UNDER_REVIEW", archive["material"]["library_status"])
        report = next(row for row in archive["reports"] if row["kind"] == "TEST")
        self.assertGreater(report["expires"], original_expiry)
        self.assertIn('"Hg": "NA"', report["values_json"])
        self.standard(substances=["Hg"])
        verdict = self.act("preview", dict(material=MATERIAL, path="test", values={"Hg": "NA"}), "vendor")
        self.assertEqual("PENDING", verdict["verdict"])
        self.assertEqual({"Hg": "NA"}, verdict["details"][0]["qualifiers"])

    def test_report_renewal_carries_other_valid_original_and_preserves_history(self):
        packet = self.packet()
        self.act("material_packet", packet, "vendor")
        self.act("approve", {"material": MATERIAL})
        self.assertEqual("VALID", self.archive()["material"]["library_status"])
        renewal = {"material":MATERIAL,"revision":1,"report_kind":"TEST"}
        started = self.act("revise",renewal,"vendor")
        self.assertEqual(started,self.act("revise",renewal,"vendor"))
        self.act("revise",{**renewal,"report_kind":"MSDS"},"vendor",400)
        archive = self.archive()
        self.assertEqual("PENDING_UPDATE", archive["material"]["library_status"])
        self.assertEqual({"MSDS"}, {r["kind"] for r in archive["reports"] if r["revision"] == 2})
        self.assertEqual({"TEST", "MSDS"}, {r["kind"] for r in archive["reports"] if r["revision"] == 1})
        self.assertEqual({1, 2}, {r["revision"] for r in archive["composition"]})

    def test_review_token_detects_same_revision_resubmission(self):
        packet = self.packet()
        self.act("material_packet",packet,"vendor")
        record = self.get("/api/material",{"material":MATERIAL}).get_json()
        old_token = record["review_token"]
        self.assertTrue(old_token)
        self.act("link",self.link(weight=200),"vendor",400)
        self.act("reject",{"material":MATERIAL,"revision":1,"review_token":old_token,"reason":"复核成分"})
        self.act("composition",{"material":MATERIAL,"cas":"/","ppm":999450},"vendor")
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":550},"vendor")
        self.act("submit",{"material":MATERIAL},"vendor")
        new_token = self.get("/api/material",{"material":MATERIAL}).get_json()["review_token"]
        self.assertNotEqual(old_token,new_token)
        self.act("approve",{"material":MATERIAL,"revision":1,"review_token":old_token},status=400)
        self.assertEqual("REVIEW",self.archive()["material"]["state"])
        self.act("approve",{"material":MATERIAL,"revision":1,"review_token":new_token})
        self.assertEqual("PUBLISHED",self.archive()["material"]["state"])

    def test_report_upload_validates_pdf_and_never_replaces_same_number(self):
        packet = self.packet()
        document = {**packet["reports"][0],"material":MATERIAL}
        invalid = base64.b64encode(b"%PDF-1.7\nnot a document\n%%EOF").decode("ascii")
        self.act("evidence",{**document,"data":invalid},"vendor",400)
        self.assertFalse(self.archive()["reports"])
        first = self.act("evidence",document,"vendor")["id"]
        self.assertEqual(first,self.act("evidence",document,"vendor")["id"])
        changed = base64.b64encode(pdf_fixture("OTHER-REPORT")).decode("ascii")
        self.act("evidence",{**document,"data":changed},"vendor",400)
        saved = self.get(f"/api/evidence/{first}",user="vendor")
        self.assertEqual(saved.data,base64.b64decode(document["data"]))
        self.assertEqual(1,len(self.archive()["reports"]))

    def test_original_report_comparison_is_internal_and_conservative(self):
        packet = self.packet()
        test_report = next(report for report in packet["reports"] if report["kind"] == "TEST")
        test_report["data"] = base64.b64encode(
            pdf_fixture("REPORT) Tj 0 -20 Td (Pb 50 ppm) Tj 0 -20 Td (Cd ND) Tj 0 -20 Td (LIMIT Hg 100 ppm")
        ).decode("ascii")
        self.act("material_packet", packet, "vendor")
        report = next(row for row in self.archive()["reports"] if row["kind"] == "TEST")
        url = f"/api/report-review/{report['id']}"
        outsider = self.clients["vendor"].post(url, json={}, headers=HEADERS)
        self.assertIn(outsider.status_code, (400, 403))
        compared = self.post(url, {}).get_json()
        self.assertEqual(compared["recognized"], 2)
        self.assertEqual(compared["records"][0]["comparison"], "有差异")
        self.assertEqual(compared["records"][1]["comparison"], "一致")
        self.assertEqual(compared["records"][2]["comparison"], "人工核对")
        self.assertEqual((compared["records"][0]["read_page"],compared["records"][0]["read_unit"]), (1,"ppm"))
        self.assertIn("第 1 页",compared["return_draft"])
        self.assertIn("50 ppm",compared["return_draft"])
        preview=f"/api/evidence/{report['id']}?inline=1"
        self.assertTrue(self.get(preview).headers["Content-Disposition"].startswith("inline;"))
        self.get(preview,user="other",status=400)
        self.assertEqual(self.archive()["material"]["state"],"REVIEW")

    def test_review_respects_supplier_selected_sample_and_labels_original_units(self):
        from test_supplier_draft import HEAD, VALUES, text_pdf
        self.setup_material()
        document=dict(material=MATERIAL,kind="TEST",number="TWO-SAMPLES",filename="comparison.pdf",
                      data=base64.b64encode(text_pdf([HEAD,VALUES])).decode(),issued=date.today().isoformat(),
                      values={"Pb":12},sample="A2")
        report_id=self.act("evidence",document,"vendor")["id"]
        check=self.post(f"/api/report-review/{report_id}",{}).json
        lead=next(row for row in check["records"] if row["key"]=="Pb")
        self.assertEqual((lead["report_value"],lead["read_sample"],lead["read_page"],lead["read_unit"],lead["comparison"]),
                         (12,"A2",1,"mg/kg","一致"))
