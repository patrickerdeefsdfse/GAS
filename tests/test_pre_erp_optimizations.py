"""Regression tests for pre-ERP-push database, mail, CAS, origin, and backup optimizations."""
import importlib.util
import json
import os
import secrets
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import account, app_for
from core import connect, initialize, notify, one, rows, task_new
from database import Postgres, close_pools, postgres
from erp_legacy_source import catalog_rows
from notification_worker import configured_sender, prune_request_log, run_once
from substances import browse_chemicals, list_chemicals
from test_workflows import DatabaseCase, HEADERS, WorkbenchCase, sign_in_fixture

_PRUNE_SPEC = importlib.util.spec_from_file_location(
    "prune_backups", Path(__file__).resolve().parents[1] / "deploy" / "prune_backups.py"
)
prune_backups = importlib.util.module_from_spec(_PRUNE_SPEC)
_PRUNE_SPEC.loader.exec_module(prune_backups)


class PreERPOptimizationTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)

    def test_notify_skips_noop_updates_and_preserves_status_transitions(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into item values('P1','合成料号')")
            tid = task_new(db, "P1", "S-NOOP", "首次认证", "", {})
            first = one(db, "select id,status from notice where kind='任务下发' and ref=?", str(tid))
            self.assertEqual(first["status"], "缺联系人")
            for _ in range(5):
                notify(db, "任务下发", tid, "S-NOOP")
            # Insert a fresh notice and confirm sequence did not advance during no-op calls.
            tid2 = task_new(db, "P1", "S-NOOP-2", "首次认证", "", {})
            second = one(db, "select id,status from notice where kind='任务下发' and ref=?", str(tid2))
            self.assertEqual(second["id"], first["id"] + 1)
            # Adding an enabled contact still creates the recipient notice.
            db.execute("insert into contact(supplier,email) values('S-NOOP','ok@example.invalid')")
            notify(db, "任务下发", tid, "S-NOOP")
            delivered = one(db, "select status from notice where kind='任务下发' and ref=? and recipient='ok@example.invalid'", str(tid))
            self.assertEqual(delivered["status"], "待投递")

    def test_smtp_batch_session_reuses_single_connection(self):
        now = datetime(2026, 12, 8, 10, tzinfo=timezone.utc)
        with closing(connect(self.database)) as db:
            with db:
                db.execute("insert into item values('P1','合成料号')")
                db.execute("insert into contact(supplier,email) values('S1','s1@example.invalid')")
                db.execute("insert into contact(supplier,email) values('S1','second@example.invalid')")
                db.execute("insert into contact(supplier,email) values('S1','third@example.invalid')")
                for _ in range(3):
                    tid = task_new(db, "P1", "S1", "首次认证", "", {})
                    db.execute("update task set due='2027-01-01' where id=?", (tid,))
            sender = configured_sender({"ENV_SMTP_HOST": "mail.example.invalid", "ENV_SMTP_FROM": "env@example.invalid"})
            with patch("notification_worker.smtplib.SMTP") as factory:
                factory.return_value.__enter__.return_value.noop.return_value = (250, b"OK")
                # The delivery connection is separate from the context-managed preflight.
                factory.return_value.noop.return_value = (250, b"OK")
                result = run_once(db, sender, lambda: now)
                self.assertEqual(result["sent"], 3)
                # 1 call for preflight check() + 1 call shared across all 3 messages in the batch.
                self.assertEqual(factory.call_count, 2)
                relay = factory.return_value
                self.assertEqual(relay.noop.call_count, 2)
                self.assertEqual(relay.starttls.call_count, 1)
                self.assertEqual(relay.send_message.call_count, 3)
                self.assertEqual(relay.quit.call_count, 1)

    def test_prune_request_log_removes_only_expired_rows_in_bounded_batches(self):
        now = datetime(2026, 12, 8, 10, tzinfo=timezone.utc)
        old_epoch = int((now - timedelta(days=200)).timestamp())
        recent_epoch = int((now - timedelta(days=10)).timestamp())
        with closing(connect(self.database)) as db:
            with db:
                for idx in range(5):
                    db.execute(
                        """insert into request_log(occurred_at,occurred_epoch,actor,role,supplier,peer,method,path,status,duration_ms,request_id,outcome)
                           values(?,?,?,?,?,?,?,?,?,?,?,?)""",
                        ("2026-05-01T00:00:00Z", old_epoch + idx, "a", "reader", "", "127.0.0.1", "GET", "/api/overview", 200, 1.0, f"old-{idx}", "成功"),
                    )
                for idx in range(2):
                    db.execute(
                        """insert into request_log(occurred_at,occurred_epoch,actor,role,supplier,peer,method,path,status,duration_ms,request_id,outcome)
                           values(?,?,?,?,?,?,?,?,?,?,?,?)""",
                        ("2026-11-28T00:00:00Z", recent_epoch + idx, "a", "reader", "", "127.0.0.1", "GET", "/api/overview", 200, 1.0, f"new-{idx}", "成功"),
                    )
            self.assertEqual(prune_request_log(db, now, retention_days=0), 0)
            self.assertEqual(prune_request_log(db, now, retention_days=180, batch=3), 3)
            self.assertEqual(prune_request_log(db, now, retention_days=180, batch=3), 2)
            self.assertEqual(prune_request_log(db, now, retention_days=180, batch=3), 0)
            remaining = [r["request_id"] for r in rows(db, "select request_id from request_log order by id")]
            self.assertEqual(remaining, ["new-0", "new-1"])

    def test_short_chemical_search_and_browse_work_consistently(self):
        with closing(connect(self.database)) as db, db:
            db.executemany(
                "insert into chemical(cas,name) values(?,?)",
                [("7439-92-1", "Lead"), ("7440-43-9", "Cadmium"), ("50-00-0", "Formaldehyde zx compound")],
            )
            db.execute("insert into alias(term,cas) values(?,?)", ("Pb", "7439-92-1"))
            self.assertEqual([r["cas"] for r in list_chemicals(db, "Pb")], ["7439-92-1"])
            self.assertEqual([r["cas"] for r in list_chemicals(db, "zx")], ["50-00-0"])
            self.assertIn("7439-92-1", [r["cas"] for r in list_chemicals(db, "74")])
            browsed = browse_chemicals(db, "")
            self.assertEqual(browsed["total"], 3)
            self.assertEqual(len(browsed["chemicals"]), 3)

    def test_postgres_pool_reuse_and_erp_reference_indexes(self):
        if not postgres(self.database):
            self.skipTest("PostgreSQL-only pool and index check")
        close_pools(self.database)
        db1 = connect(self.database)
        raw1 = db1.connection
        db1.execute("select 1").fetchone()
        db1.close()
        db2 = connect(self.database)
        self.assertIs(db2.connection, raw1)
        # Verify dirty uncommitted transaction is rolled back cleanly when returned to pool.
        db2.execute("insert into item values('POOL-ROLLBACK','temp')")
        db2.close()
        with closing(connect(self.database)) as db3:
            self.assertIsNone(one(db3, "select code from item where code='POOL-ROLLBACK'"))
            # Insert ERP references and confirm expression queries work and planner has our indexes.
            with db3:
                db3.execute(
                    "insert into erp_reference(kind,record_key,payload,updated_at) values(?,?,?,?)",
                    ("suppliers", "k-sup", json.dumps({"code": "S-1", "details": {"erp_id": "ERP-S1"}}), "2026-12-08T00:00:00Z"),
                )
                db3.execute(
                    "insert into erp_reference(kind,record_key,payload,updated_at) values(?,?,?,?)",
                    ("manufacturers", "k-mfg", json.dumps({"item": "P-1", "manufacturer_code": "M-1", "brand": "B-1"}), "2026-12-08T00:00:00Z"),
                )
            self.assertEqual(catalog_rows(db3, "suppliers", [("details.erp_id", "ERP-S1")])[0]["code"], "S-1")
            self.assertEqual(catalog_rows(db3, "manufacturers", [("item", "P-1"), ("manufacturer_code", "M-1")])[0]["brand"], "B-1")
            indexes = {r["indexname"] for r in rows(db3, "select indexname from pg_indexes where tablename='erp_reference'")}
            self.assertTrue({"erp_reference_erp_id", "erp_reference_mfg_item", "erp_reference_source_supplier_id"}.issubset(indexes))
            db3.execute("SET LOCAL enable_seqscan = off")
            plan_mfg = "\n".join(r[0] for r in db3.execute(
                "EXPLAIN select payload from erp_reference where kind=%s and payload::jsonb ->> 'item'=%s and payload::jsonb ->> 'manufacturer_code'=%s".replace("%s", "?"),
                ("manufacturers", "P-1", "M-1"),
            ))
            self.assertIn("erp_reference_mfg_item", plan_mfg)
            plan_erp = "\n".join(r[0] for r in db3.execute(
                "EXPLAIN select payload from erp_reference where kind=? and payload::jsonb #>> '{details,erp_id}'=?",
                ("suppliers", "ERP-S1"),
            ))
            self.assertIn("erp_reference_erp_id", plan_erp)


class CustomOriginTests(WorkbenchCase):
    def test_mcp_and_supplier_invite_respect_public_origin_env(self):
        custom = "https://env-stage.megmeet.com"
        with patch.dict(os.environ, {"ENV_IAM_PUBLIC_ORIGIN": custom}):
            from flask import session
            from iam_auth import bind_employee

            emp = self.app.test_client()
            with self.app.test_request_context():
                bind_employee(self.database, "origin-test")
                signed = dict(session)
            with emp.session_transaction() as state:
                state.update(signed)
            catalog = emp.get("/api/mcp/platform").get_json()
            self.assertEqual(catalog["endpoint"], custom + "/mcp")
            self.assertIn("url: " + custom + "/mcp", catalog["dsh_config"])
            token = emp.post("/api/mcp/credential", json={"operation": "issue"}, headers=HEADERS).get_json()["token"]
            ok = self.app.test_client().post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}},
                headers={"Authorization": "Bearer " + token, "Accept": "application/json", "Origin": custom},
            )
            self.assertEqual(ok.status_code, 200)
            bad = self.app.test_client().post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}},
                headers={"Authorization": "Bearer " + token, "Accept": "application/json", "Origin": "https://gpm.megmeet.com"},
            )
            self.assertEqual(bad.status_code, 403)


class BackupRetentionTests(unittest.TestCase):
    def test_daily_weekly_minimum_and_in_progress_protection(self):
        now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            def make_dir(days_ago, status, suffix="AAAAAA"):
                stamp = (now - timedelta(days=days_ago)).strftime("%Y%m%dT%H%M%SZ")
                d = root / f"backup-{stamp}-{suffix}"
                d.mkdir()
                if status is not None:
                    (d / "status").write_text(status + "\n", encoding="utf-8")
                return d

            # 25 daily COMPLETE backups + 1 older than weekly window + 2 FAILED + 1 IN_PROGRESS
            dirs = {d: make_dir(d, "COMPLETE", f"D{d:02d}") for d in range(1, 26)}
            very_old = make_dir(90, "COMPLETE", "OLD90")
            in_prog = make_dir(95, "IN_PROGRESS", "ACT95")
            old_fail = make_dir(20, "FAILED", "FAL20")
            new_fail = make_dir(2, "FAILED", "FAL02")
            current = make_dir(0, "COMPLETE", "CUR00")

            res = prune_backups.prune(
                root, current=current, now=now, keep_daily=14, keep_weekly=8, keep_min=7, keep_failed_days=7
            )
            self.assertTrue(current.exists())
            self.assertTrue(in_prog.exists())
            self.assertTrue(new_fail.exists())
            self.assertFalse(old_fail.exists())
            self.assertFalse(very_old.exists())
            # All last 14 days kept
            for d in range(1, 15):
                self.assertTrue(dirs[d].exists(), f"day {d} should be kept")
            # At least 1 weekly backup kept from days 15..25, and some pruned
            kept_older = [d for d in range(15, 26) if dirs[d].exists()]
            self.assertTrue(1 <= len(kept_older) <= 3)
            self.assertGreaterEqual(len(res["removed"]), 5)


if __name__ == "__main__":
    unittest.main()
