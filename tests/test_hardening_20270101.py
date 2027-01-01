"""Regression tests for Jan 1, 2027 full-system hardening (P0/P1/P2 audit fixes)."""
import base64
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import io
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook

import auth_sessions
from core import connect, one, rows
from mineral_excel import parse_report
import notification_worker as nw
import onboarding_actions
from reports import ROHS_KEYS
import rohs_jobs
from supplier_interpretation import _preliminary
from test_workflows import CAS, HEADERS, ITEM, MATERIAL, SUPPLIER, WorkbenchCase, pdf_fixture


class Hardening20270101Test(WorkbenchCase):
    def _seed_base(self):
        self.act("item", {"item": ITEM, "description": "合成测试物料"}, "erp")
        self.act("chemical", {"cas": CAS, "name": "测试铅", "aliases": ["Lead"]}, "review")

    def _packet(self, **extra):
        today = date.today().isoformat()
        defaults = dict(
            request_id=extra.pop("request_id", "hardening-req-1"),
            material=MATERIAL,
            name="合成材料",
            **{"class": "塑胶"},
            model="M-1",
            maker="Maker",
            supplier=SUPPLIER,
            components=[{"cas": CAS, "percent": "100"}],
            reports=[
                dict(kind="TEST", number="ROHS-ORIG-1", issued=today, filename="rohs1.pdf",
                     data=base64.b64encode(pdf_fixture("ROHS-ORIG-1")).decode(),
                     values=dict.fromkeys(ROHS_KEYS, "ND")),
                dict(kind="MSDS", issued=today, filename="msds1.pdf",
                     data=base64.b64encode(pdf_fixture("MSDS-ORIG-1")).decode()),
            ],
            submit=False,
        )
        defaults.update(extra)
        return defaults

    def test_returned_linked_material_can_be_amended_while_parent_task_in_review(self):
        self._seed_base()
        self.act("relation", {"item": ITEM, "supplier": SUPPLIER, "brand": "B-1", "mpn": "MPN-1", "active": True}, "erp")
        tid = self.act("order", dict(event_id="ord-1", order_no="PO-1", line="1",
                                     item=ITEM, supplier=SUPPLIER, mpn="MPN-1", brand="B-1"), "erp")["task"]
        self.act("receive", {"task": tid}, "vendor")
        self.act("material_packet", self._packet(submit=True, request_id="m-sub-1"), "vendor")
        self.act("link", {**self.link(path=[{"name": "外壳", "qty": 1}]), "task": tid}, "vendor")
        with closing(connect(self.database)) as db, db:
            db.execute("update task set state='REVIEW' where id=?", (tid,))
        self.act("reject", {"material": MATERIAL, "revision": 1, "reason": "核对铅数值",
                            "material_return_note_only": True}, "review")
        archive = self.get("/api/material", {"material": MATERIAL}, "vendor").get_json()
        test_rep = next(r for r in archive["reports"] if r["kind"] == "TEST")
        # Amending RoHS readings AND report metadata while parent task is still REVIEW must succeed.
        res = self.act("material_packet", self._packet(
            request_id="m-amend-1", revision=1, reports=[], submit=True,
            correction_note="已修正铅读数和报告编号",
            rohs_correction={"evidence_id": test_rep["id"], "source_sha": test_rep["sha"],
                             "values": {**dict.fromkeys(ROHS_KEYS, "ND"), "Pb": 12}, "exemptions": {}},
            report_corrections=[{"kind": "TEST", "evidence_id": test_rep["id"], "source_sha": test_rep["sha"],
                                 "number": "ROHS-ORIG-1-FIXED", "issued": test_rep["issued"], "issuer": "SGS"}],
        ), "vendor")
        self.assertEqual(res["state"], "REVIEW")
        after = self.get("/api/material", {"material": MATERIAL}, "vendor").get_json()
        updated = next(r for r in after["reports"] if r["kind"] == "TEST")
        self.assertEqual(updated["number"], "ROHS-ORIG-1-FIXED")
        self.assertEqual(json.loads(updated["values_json"])["Pb"], 12)

    def test_draft_replace_pdf_allows_earlier_date_and_same_number_and_halogen_values(self):
        self._seed_base()
        today = date.today()
        later = today.isoformat()
        earlier = (today - timedelta(days=30)).isoformat()
        hal = dict(kind="HALOGEN", number="HAL-001", issued=later, filename="hal1.pdf",
                   data=base64.b64encode(pdf_fixture("HAL-1")).decode(),
                   values={"F": "ND", "Cl": "50", "Br": "ND"}, conclusion="PASS")
        self.act("material_packet", self._packet(
            request_id="rep-init",
            reports=[
                dict(kind="TEST", number="ROHS-DUP-1", issued=later, filename="rohs-bad.pdf",
                     data=base64.b64encode(pdf_fixture("ROHS-BAD-SCAN")).decode(),
                     values=dict.fromkeys(ROHS_KEYS, "ND")),
                dict(kind="MSDS", issued=later, filename="msds-bad.pdf",
                     data=base64.b64encode(pdf_fixture("MSDS-BAD")).decode()),
                hal,
            ],
            submit=False,
        ), "vendor")
        archive = self.get("/api/material", {"material": MATERIAL}, "vendor").get_json()
        old_rohs = next(r for r in archive["reports"] if r["kind"] == "TEST")
        old_hal = next(r for r in archive["reports"] if r["kind"] == "HALOGEN")

        # 1) Explicit replace with SAME report number AND EARLIER issued date succeeds on DRAFT.
        res = self.act("material_packet", self._packet(
            request_id="rep-replace", revision=1, submit=False,
            reports=[
                dict(kind="TEST", number="ROHS-DUP-1", issued=earlier, filename="rohs-clear.pdf",
                     replace_evidence_id=old_rohs["id"],
                     data=base64.b64encode(pdf_fixture("ROHS-CLEAR-SCAN")).decode(),
                     values={**dict.fromkeys(ROHS_KEYS, "ND"), "Pb": 5}),
            ],
        ), "vendor")
        self.assertEqual(res["state"], "DRAFT")
        after = self.get("/api/material", {"material": MATERIAL}, "vendor").get_json()
        active_rohs = [r for r in after["reports"] if r["kind"] == "TEST"]
        self.assertEqual(len(active_rohs), 1)
        self.assertEqual(active_rohs[0]["issued"], earlier)
        self.assertEqual(active_rohs[0]["number"], "ROHS-DUP-1")
        self.assertEqual(json.loads(active_rohs[0]["values_json"])["Pb"], 5)
        # Original mistakenly uploaded PDF stays immutable and retrievable by its original ID.
        self.assertEqual(self.get(f"/api/evidence/{old_rohs['id']}", user="vendor").data, pdf_fixture("ROHS-BAD-SCAN"))

        # 2) Halogen draft readings can be amended without re-uploading PDF.
        sub = self.act("material_packet", self._packet(
            request_id="rep-hal-amend", revision=1, reports=[], submit=True,
            report_corrections=[{"kind": "HALOGEN", "evidence_id": old_hal["id"],
                                 "source_sha": old_hal["sha"],
                                 "values": {"F": "ND", "Cl": "ND", "Br": "ND"}}],
        ), "vendor")
        self.assertEqual(sub["state"], "REVIEW")
        after2 = self.get("/api/material", {"material": MATERIAL}, "vendor").get_json()
        hal_after = next(r for r in after2["reports"] if r["kind"] == "HALOGEN")
        self.assertEqual(json.loads(hal_after["values_json"])["Cl"], "ND")

    def test_batch_receive_records_activity_timeline_and_skips_non_open(self):
        self._seed_base()
        self.act("relation", {"item": ITEM, "supplier": SUPPLIER, "brand": "B1", "mpn": "M1", "active": True}, "erp")
        self.act("relation", {"item": ITEM, "supplier": SUPPLIER, "brand": "B2", "mpn": "M2", "active": True}, "erp")
        t1 = self.act("order", dict(event_id="br-1", order_no="PO-B1", line="1",
                                    item=ITEM, supplier=SUPPLIER, mpn="M1", brand="B1"), "erp")["task"]
        t2 = self.act("order", dict(event_id="br-2", order_no="PO-B2", line="1",
                                    item=ITEM, supplier=SUPPLIER, mpn="M2", brand="B2"), "erp")["task"]
        with closing(connect(self.database)) as db, db:
            db.execute("update task set state='CLOSED' where id=?", (t2,))
        res = self.act("batch_receive", {"task_ids": [t1, t2]}, "vendor")
        self.assertEqual(res["received_count"], 1)
        self.assertEqual(res["skipped_count"], 1)
        detail = self.get(f"/api/tasks/{t1}", user="vendor").get_json()
        self.assertTrue(any(n["action"] == "供应商签收" for n in detail["nodes"]))
        self.assertTrue(any(a["action"] == "确认收到需求" for a in detail["activity"]))

    def test_batch_receive_blocks_employee_in_production_mode(self):
        self._seed_base()
        self.act("relation", {"item": ITEM, "supplier": SUPPLIER, "brand": "B3", "mpn": "M3", "active": True}, "erp")
        t1 = self.act("order", dict(event_id="br-3", order_no="PO-B3", line="1",
                                    item=ITEM, supplier=SUPPLIER, mpn="M3", brand="B3"), "erp")["task"]
        with patch.dict(self.app.config, {"AUTH_MODE": "iam_supplier"}):
            with self.clients["review"].session_transaction() as st:
                st["auth_method"] = "iam"
            resp = self.clients["review"].post("/api/action/batch_receive", json={"task_ids": [t1]}, headers=HEADERS)
            self.assertEqual(resp.status_code, 403)

    def test_retry_pending_applies_on_activation_and_confirm_contact_clears_stale_pending(self):
        with closing(connect(self.database)) as db, db:
            db.execute("""insert into supplier_onboarding_pending
                          (supplier, signature, addresses, actor)
                          values (?, 'sig-1', ?, 'staff')""",
                       (SUPPLIER, json.dumps({"multiple": True, "emails": ["a@example.test"], "state": "retry"})))
            # Previously 'retry' returned False; now apply_pending handles 'retry' (and transitions to 'review' if ref changed).
            self.assertTrue(onboarding_actions.apply_pending(db, SUPPLIER))
            row_after = one(db, "select addresses from supplier_onboarding_pending where supplier=?", SUPPLIER)
            self.assertEqual(json.loads(row_after["addresses"])["state"], "review")
            # Confirming all 3 roles preserves state='review' (staff gate), while clearing stale 'uncertain'/'retry'/'sent'.
            db.execute("update supplier_onboarding_pending set addresses=? where supplier=?",
                       (json.dumps({"multiple": True, "emails": ["b@example.test"], "state": "uncertain"}), SUPPLIER))
        for role_idx, role in enumerate(("环保负责人", "业务负责人", "公司负责人"), 1):
            self.post("/api/supplier/role-contact", {
                "role": role, "name": f"人{role_idx}", "phone": f"1380013800{role_idx}",
                "email": f"r{role_idx}@example.test",
            }, "vendor")
        self.post("/api/supplier/contact-confirmation", {}, "vendor")
        with closing(connect(self.database)) as db, db:
            self.assertIsNone(one(db, "select 1 from supplier_onboarding_pending where supplier=?", SUPPLIER))
            # Verify state='review' is NOT cleared by confirm_contact.
            db.execute("""insert into supplier_onboarding_pending
                          (supplier, signature, addresses, actor)
                          values (?, 'sig-2', ?, 'staff')""",
                       (SUPPLIER, json.dumps({"multiple": True, "emails": ["c@example.test"], "state": "review"})))
        self.post("/api/supplier/contact-confirmation", {}, "vendor")
        with closing(connect(self.database)) as db:
            kept = one(db, "select addresses from supplier_onboarding_pending where supplier=?", SUPPLIER)
            self.assertIsNotNone(kept)
            self.assertEqual(json.loads(kept["addresses"])["state"], "review")

    def test_sliding_session_touch_extends_expiry(self):
        with closing(connect(self.database)) as db, db:
            tok = auth_sessions.new_session(db, "vendor", now=1000)
            self.assertFalse(auth_sessions.touch_session(db, "vendor", tok, now=1500))
            self.assertTrue(auth_sessions.touch_session(db, "vendor", tok, now=1000 + 3600))
            self.assertEqual(auth_sessions.session_expiry(db, "vendor", tok, now=1000 + 3600),
                             1000 + 3600 + auth_sessions.LIFETIME_SECONDS)

    def test_bilingual_emrt_empty_declaration_matches_chinese_q1(self):
        wb = Workbook()
        ws = wb.active
        ws.title = "Declaration"
        ws.append(["", "Company Name *", "", "Demo Corp"])
        ws.append(["", "Declaration Scope *", "", "Company"])
        ws.append(["", "Contact Name *", "", "Alice"])
        ws.append(["", "Authorizer *", "", "Bob"])
        ws.append(["", "Effective Date *", "", "2026-12-01"])
        ws.append(["", "Select Minerals/Metals in Scope", "", "Cobalt", "Mica"])
        ws.append(["", "1) Is any of the mineral intentionally added?", "", "Answer"])
        ws.append(["", "钴", "", "No"])
        ws.append(["", "云母", "", "No"])
        ws.append(["", "锂", "", ""])
        sm = wb.create_sheet("Smelter List")
        sm.append(["Metal", "Smelter Identification Number", "Smelter Name", "Country"])
        buf = io.BytesIO()
        wb.save(buf)
        self.assertEqual(parse_report(buf.getvalue(), "EMRT"), [])

    def test_preliminary_does_not_pass_heavy_metal_double_dash(self):
        readings = [{"key": k, "value": "NA" if k == "Pb" else "ND", "raw": "--" if k == "Pb" else "ND",
                     "unit": "ppm", "limit_raw": "1000", "page": 1} for k in ROHS_KEYS]
        verdict = _preliminary("TEST", readings, {}, False, [])
        self.assertEqual(verdict["status"], "pending")
        self.assertTrue(any(r.get("key") == "Pb" and r.get("reason") == "unresolved" for r in verdict["reasons"]))

    def test_notification_chunk_claim_rolls_back_prior_chunks_on_error(self):
        self._seed_base()
        with closing(connect(self.database)) as db, db:
            db.execute("insert into contact(supplier,name,job,email,phone) values(?,'联系人','环保','v@example.test','13800138000')", (SUPPLIER,))
            for idx in range(405):
                tid = db.execute(
                    "insert into task(item,supplier,kind,mpn,brand,issued,due,state,reason) values(?,?,'首次认证',?,?,'2027-01-01','2027-01-31','OPEN','test')",
                    (ITEM, SUPPLIER, f"MPN-{idx}", f"B-{idx}")
                ).lastrowid
                db.execute("insert into notice(kind,ref,recipient,status) values('任务下发',?,'v@example.test','待投递')", (str(tid),))
            notice_ids = [r["id"] for r in rows(db, "select id from notice where status='待投递' order by id")]

        now = datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)
        calls = {"n": 0}
        orig = nw._source_batch

        def fail_second_chunk(db, page, today):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom on chunk 2")
            return orig(db, page, today)

        with closing(connect(self.database)) as db:
            with patch.object(nw, "_source_batch", side_effect=fail_second_chunk):
                with self.assertRaises(RuntimeError):
                    nw.claim_notices(db, SUPPLIER, notice_ids, now, lambda: now, ())
            stuck = one(db, "select count(*) n from notice where status='投递中'")["n"]
            due = one(db, "select count(*) n from notice where status='待投递'")["n"]
            self.assertEqual(stuck, 0)
            self.assertEqual(due, 405)

    def test_rohs_jobs_maps_sqlite_busy_to_queue_busy(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = f"{td}/test.sqlite"
            with patch.object(rohs_jobs, "_create", side_effect=sqlite3.OperationalError("database is locked")):
                with self.assertRaises(rohs_jobs.QueueBusy):
                    rohs_jobs.start(db_path, "owner", b"%PDF-1.4\n", {"source_sha": "a" * 64, "page_count": 1}, "req-1")


if __name__ == "__main__":
    unittest.main()
