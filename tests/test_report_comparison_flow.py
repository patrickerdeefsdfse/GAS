"""Internal report verification with synthetic originals and optional local QR samples."""
import base64
import hashlib
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from app import account
from core import connect, one
from private_samples import private_sample_manifest
from report_comparison import ComparisonUnavailable
from test_workflows import HEADERS, MATERIAL, WorkbenchCase, pdf_fixture, sign_in_fixture


class ReportComparisonFlowTests(WorkbenchCase):
    def document(self, report_id):
        return f"/api/evidence/{report_id}/authenticity"

    def compare_payload(self, sha, raw, version=0, reference="合成测试：机构回执 1"):
        return dict(sha=sha, version=version, reference=reference,
                    official_pdf=base64.b64encode(raw).decode("ascii"))

    def test_exact_replay_and_stale_version_do_not_require_an_available_pdf_worker(self):
        self.setup_material()
        submitted = pdf_fixture("QA Retry 125 ppm")
        changed = pdf_fixture("QA Retry 135 ppm")
        report_id = self.upload("TEST", "QA Retry 125 ppm", {"Pb": 125})
        path = self.document(report_id)
        sha = self.get(path).get_json()["report"]["sha"]
        original_request = self.compare_payload(sha, submitted)
        saved = self.post(path + "/compare", original_request).get_json()

        with patch("report_comparison.compare_pdfs", side_effect=ComparisonUnavailable("本地核验繁忙")) as worker:
            replay = self.post(path + "/compare", original_request).get_json()
            self.assertEqual(replay["comparison"], saved["comparison"])
            self.post(path + "/compare", self.compare_payload(sha, changed), status=409)
            worker.assert_not_called()

    def test_not_obtained_note_allows_newlines_but_rejects_other_control_characters(self):
        self.setup_material()
        report_id = self.upload("TEST", "QA Multiline", {"Pb": 125})
        path = self.document(report_id)
        sha = self.get(path).get_json()["report"]["sha"]
        note = "机构已核对报告编号。\r\nPDF 原件待对方回传。"
        result = self.post(path + "/compare", {"sha": sha, "version": 0, "reason": note}).get_json()
        self.assertEqual(result["comparison"]["summary"], note.replace("\r\n", "\n"))
        self.post(path + "/compare", {"sha": sha, "version": 1, "reason": "不允许\u0000保存"}, status=400)

    def test_two_reviewers_cannot_save_different_comparisons_for_the_same_version(self):
        self.setup_material()
        report_id = self.upload("TEST", "QA Concurrent", {"Pb": 125})
        path = self.document(report_id)
        sha = self.get(path).get_json()["report"]["sha"]
        with closing(connect(self.database)) as db, db:
            account(db, "iam:qa-second-reviewer", secrets.token_urlsafe(18), "reviewer")
        other = self.app.test_client()
        sign_in_fixture(other, self.database, "iam:qa-second-reviewer")
        both_ready = Barrier(2, timeout=15)

        def finish_pdf(submitted, official):
            both_ready.wait()
            return {"status": "DIFFERENT", "summary": "隔离样件比对", "differences": []}

        with patch("report_comparison.compare_pdfs", side_effect=finish_pdf):
            with ThreadPoolExecutor(2) as pool:
                first = pool.submit(self.clients["review"].post, path + "/compare", headers=HEADERS,
                                    json=self.compare_payload(sha, pdf_fixture("Agency revision A")))
                second = pool.submit(other.post, path + "/compare", headers=HEADERS,
                                     json=self.compare_payload(sha, pdf_fixture("Agency revision B")))
                codes = sorted((first.result().status_code, second.result().status_code))
        self.assertEqual(codes, [200, 409])
        state = self.get(path).get_json()
        self.assertEqual(state["comparison_version"], 1)
        self.assertEqual(len(state["comparison_history"]), 1)

    def test_exact_copy_changed_text_history_and_local_only_storage(self):
        self.setup_material()
        submitted = pdf_fixture("QA Pb 125.0 ppm")
        changed = pdf_fixture("QA Pb 125,0 ppm")
        report_id = self.upload("TEST", "QA Pb 125.0 ppm", {"Pb": 125})
        path = self.document(report_id)
        files = Path(os.environ["ENV_ATTACHMENT_DIR"])
        stored = list(files.rglob("*.pdf"))
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].read_bytes(), submitted)
        with patch("socket.socket.connect", side_effect=AssertionError("external report request")) as outbound:
            initial = self.get(path).get_json()
            self.assertIsNone(initial["comparison"])
            self.assertEqual(initial["comparison_version"], 0)
            sha = initial["report"]["sha"]
            self.assertEqual(sha, hashlib.sha256(submitted).hexdigest())

            same = self.post(path + "/compare", self.compare_payload(sha, submitted)).get_json()
            self.assertEqual(same["comparison"]["status"], "IDENTICAL")
            self.assertEqual(same["comparison_version"], 1)
            retry = self.post(path + "/compare", self.compare_payload(sha, submitted)).get_json()
            self.assertEqual(retry["comparison_version"], 1)
            self.post(path + "/compare", self.compare_payload(sha, changed), status=409)

            different = self.post(path + "/compare", self.compare_payload(sha, changed, 1)).get_json()
            self.assertEqual(different["comparison"]["status"], "DIFFERENT")
            self.assertEqual(different["comparison_version"], 2)
            self.assertTrue(any(row["page"] == 1 for row in different["comparison"]["differences"]))
            self.assertTrue(different["comparison"]["summary"])
            self.assertEqual(different["comparison"]["official_sha"], hashlib.sha256(changed).hexdigest())
            self.assertEqual(self.get(path).get_json()["comparison"], different["comparison"])

            reason = "演练：机构只提供查询结果"
            unavailable = self.post(path + "/compare", dict(sha=sha, version=2, reason=reason)).get_json()
            self.assertEqual(unavailable["comparison"]["status"], "NOT_OBTAINED")
            self.assertEqual(unavailable["comparison"]["summary"], reason)
            self.assertEqual([row["status"] for row in unavailable["comparison_history"]],
                             ["NOT_OBTAINED", "DIFFERENT", "IDENTICAL"])
            outbound.assert_not_called()

        self.assertEqual(list(files.rglob("*.pdf")), stored)
        self.assertEqual(self.get(f"/api/evidence/{report_id}", user="vendor").data, submitted)
        stored_result = self.get("/api/material", {"material": MATERIAL}, user="vendor").get_json()
        self.assertNotIn("comparison_history", str(stored_result))
        self.assertNotIn(hashlib.sha256(changed).hexdigest(), str(stored_result))
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select state from material where id=?", MATERIAL)["state"], "DRAFT")

    def test_role_boundaries_rohs_only_and_stale_original(self):
        self.setup_material()
        report_id = self.upload("TEST", "QA-ACCESS", {"Pb": 125})
        path = self.document(report_id)
        sha = self.get(path).get_json()["report"]["sha"]
        raw = pdf_fixture("QA-ACCESS")
        correct = self.compare_payload(sha, raw)
        reader = self.app.test_client()
        with closing(connect(self.database)) as db, db:
            account(db, "qa-report-reader", secrets.token_urlsafe(18), "reader")
        sign_in_fixture(reader, self.database, "qa-report-reader","service")
        self.clients["reader"] = reader
        for user in ("vendor", "reader", "erp"):
            self.get(path, user=user, status=403)
            self.post(path + "/compare", correct, user=user, status=403)
            self.post(path + "/qr", {"sha": sha}, user=user, status=403)
        anon = self.app.test_client()
        self.assertEqual(anon.post(path + "/compare", json=correct, headers=HEADERS).status_code, 401)

        self.post(path + "/qr", {"sha": "0" * 64}, status=409)
        self.post(path + "/compare", {**correct, "sha": "0" * 64}, status=409)
        self.post(path + "/compare", {**correct, "reference": " "}, status=400)
        self.post(path + "/compare", {**correct, "official_pdf": "bad payload"}, status=400)
        self.post(path + "/compare", {**correct, "reason": "二选一"}, status=400)
        qr = self.post(path + "/qr", {"sha": sha}).get_json()
        self.assertEqual(qr["codes"], [])
        self.assertTrue(qr["warning"])
        self.assertIsNone(self.get(path).get_json()["comparison"])
        msds = self.document(self.upload("MSDS", "QA-MSDS"))
        msds_sha = self.get(msds).get_json()["report"]["sha"]
        self.post(msds + "/compare", self.compare_payload(msds_sha, raw), status=400)
        self.post(msds + "/qr", {"sha": msds_sha}, status=400)

    def test_old_and_new_report_instances_keep_separate_records_for_same_bytes(self):
        self.setup_material()
        first = self.publish()
        first_path = self.document(first)
        sha = self.get(first_path).get_json()["report"]["sha"]
        self.post(first_path + "/compare", self.compare_payload(sha, pdf_fixture("TEST-1")))
        self.act("revise", {"material": MATERIAL, "revision": 1, "report_kind": "TEST"}, "vendor")
        later = self.upload("TEST", "TEST-1", {"Pb": 300})
        self.assertNotEqual(later, first)
        later_path = self.document(later)
        current = self.get(later_path).get_json()
        self.assertEqual(current["report"]["sha"], sha)
        self.assertIsNone(current["comparison"])
        self.post(later_path + "/compare", dict(sha=sha, version=0, reason="演练：尚未取回机构原件"))
        self.assertEqual(self.get(first_path).get_json()["comparison"]["status"], "IDENTICAL")
        self.assertEqual(self.get(later_path).get_json()["comparison"]["status"], "NOT_OBTAINED")

    def test_sample_qr_results_keep_private_urls_inside_the_decoder(self):
        directory = os.environ.get("ENV_LOCAL_REPORT_SAMPLES")
        if not directory:
            self.skipTest("Set ENV_LOCAL_REPORT_SAMPLES to the provided 测试数据 folder")
        samples = private_sample_manifest().get("qr_samples")
        if not samples:
            self.skipTest("Private QR sample manifest not configured")
        self.setup_material()
        for index, (filename, host) in enumerate(samples, 1):
            with self.subTest(sample=index):
                raw = (Path(directory) / filename).read_bytes()
                report_id = self.act("evidence", {
                    "material": MATERIAL, "kind": "TEST", "number": f"QR-QA-{index}",
                    "filename": f"sample-{index}.pdf", "data": base64.b64encode(raw).decode("ascii"),
                    "issued": date.today().isoformat(), "expires": (date.today() + timedelta(days=30)).isoformat(),
                    "values": {"Pb": 125},
                }, "vendor")["id"]
                path = self.document(report_id)
                sha = self.get(path).get_json()["report"]["sha"]
                with patch("socket.socket.connect", side_effect=AssertionError("external QR request")) as outbound:
                    qr = self.post(path + "/qr", {"sha": sha}).get_json()
                    outbound.assert_not_called()
                matches = [entry for entry in qr["codes"] if entry["host"] == host]
                self.assertTrue(matches, "Expected official host on the first page")
                self.assertTrue(any(entry["page"] == 1 for entry in matches))
                for entry in qr["codes"]:
                    self.assertEqual(set(entry), {"page", "host", "scheme"})
