"""Monitoring must preserve business results and keep credentials out of diagnostics."""
import json
import os
import secrets
import tempfile
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from test_workflows import HEADERS, ITEM, SUPPLIER, WorkbenchCase, pdf_fixture
from app import account
from core import Problem, audit, connect, initialize, one, rows
from monitoring import backup_status, scan_storage, utc_now, write_request_log


class MonitoringTest(WorkbenchCase):
    def logs(self):
        with closing(connect(self.database)) as db:
            return rows(db, "select * from request_log order by id desc")

    def add_log(self, *, status=200, actor="合成监控员工", **overrides):
        record = dict(occurred_at=utc_now(), occurred_epoch=int(time.time()), actor=actor, role="reviewer",
                      supplier="", peer="192.0.2.20", method="GET", path="/api/overview", status=status,
                      duration_ms=12.5, request_id=secrets.token_hex(16), outcome="拒绝" if status >= 400 else "成功")
        record.update(overrides)
        write_request_log(self.database, record)

    def clear_logs(self):
        with closing(connect(self.database)) as db, db:
            db.execute("delete from request_log")

    def test_employee_permissions_and_monitor_read_does_not_log_itself(self):
        with closing(connect(self.database)) as db, db:
            account(db, "monitor-reader", "synthetic-reader-password", "reader")
        reader = self.app.test_client()
        with reader.session_transaction() as state:
            state.update(name="monitor-reader", credential_version=1)
        self.assertEqual(reader.get("/api/monitoring").status_code, 200)
        initial = len(self.logs())
        first = self.get("/api/monitoring").get_json()
        self.get("/api/monitoring", {"kind": "audit"})
        self.assertEqual(len(self.logs()), initial)
        self.assertEqual(first["kind"], "requests")
        for user in ("vendor", "erp"):
            self.get("/api/monitoring", user=user, status=403)
        self.assertEqual(self.app.test_client().get("/api/monitoring").status_code, 401)
        self.assertEqual([r["status"] for r in self.logs()[:3]], [401, 403, 403])

    def test_failure_requests_are_durable_and_have_route_only_metadata(self):
        client = self.app.test_client()
        self.assertEqual(client.get("/api/overview").status_code, 401)
        self.assertEqual(client.post("/api/action/item", json={"password": "DO_NOT_LOG_BODY"}).status_code, 403)
        self.act("freeze", {"supplier": SUPPLIER, "frozen": True, "reason": "合成冻结"})
        response = self.post("/api/control/promise", {"supplier": SUPPLIER}, "erp", 409)
        record = self.logs()[0]
        self.assertEqual((record["status"], record["actor"], record["path"], record["outcome"]),
                         (409, "erp", "/api/control/<operation>", "拒绝"))
        self.assertEqual(record["request_id"], response.headers["X-Request-ID"])
        self.assertGreaterEqual(record["duration_ms"], 0)
        self.assertTrue({401, 403, 409}.issubset({r["status"] for r in self.logs()}))
        with closing(connect(self.database)) as db:
            self.assertTrue(one(db, "select id from audit where action='业务卡控'"))

    def test_never_persists_credentials_query_unmatched_paths_or_headers(self):
        marker = "SYNTHETIC_PRIVATE_SENTINEL"
        response = self.clients["review"].get("/api/" + marker + "?code=" + marker + "&state=" + marker,
            headers={"Authorization": "Bearer " + marker, "X-Request-ID": marker, "X-Forwarded-For": "198.51.100.99"},
            environ_overrides={"REMOTE_ADDR": "192.0.2.7"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.logs()[0]["path"], "未匹配接口")
        self.assertEqual(self.logs()[0]["peer"], "192.0.2.7")
        self.assertNotEqual(response.headers["X-Request-ID"], marker)
        self.clients["review"].get("/api/assessment/9123?token=" + marker)
        self.assertEqual(self.logs()[0]["path"], "/api/assessment/<int:id>")
        self.clients["review"].post("/api/login?secret=" + marker,
            json={"name": marker, "password": marker}, headers=HEADERS)
        encoded = json.dumps(self.logs(), ensure_ascii=False)
        self.assertNotIn(marker, encoded)
        self.assertNotIn("198.51.100.99", encoded)

    def test_rollback_finishes_before_log_transaction_and_500_is_correlated(self):
        marker = "DO_NOT_EXPOSE_EXCEPTION_SECRET"

        def crash(db, action, payload, user):
            db.execute("insert into item values(?,?)", ("ROLLBACK-ONLY", "synthetic"))
            raise RuntimeError(marker)

        with patch("app.apply", side_effect=crash), self.assertLogs(self.app.logger,level="ERROR") as logged:
            response = self.post("/api/action/item", {"item": "unused"}, status=500)
        result = response.get_json()
        self.assertIn("app.py:",logged.output[0])
        self.assertIn(result["request_id"],logged.output[0])
        self.assertNotIn(marker,logged.output[0])
        self.assertNotIn(marker, json.dumps(result))
        record = self.logs()[0]
        self.assertEqual(record["status"], 500)
        self.assertEqual(record["outcome"], "异常")
        self.assertEqual(record["request_id"], result["request_id"])
        self.assertEqual(record["request_id"], response.headers["X-Request-ID"])
        with closing(connect(self.database)) as db:
            self.assertIsNone(one(db, "select code from item where code='ROLLBACK-ONLY'"))

        def rejected(db, action, payload, user):
            db.execute("insert into item values(?,?)", ("REJECT-ONLY", "synthetic"))
            raise Problem("合成拒绝")

        with patch("app.apply", side_effect=rejected):
            self.post("/api/action/item", {}, status=400)
        self.assertEqual(self.logs()[0]["status"], 400)
        with closing(connect(self.database)) as db:
            self.assertIsNone(one(db, "select code from item where code='REJECT-ONLY'"))

    def test_monitor_persistence_failure_does_not_change_business_result(self):
        with patch("monitoring.write_request_log", side_effect=OSError("PRIVATE_STORAGE_ERROR")):
            self.act("item", {"item": ITEM, "description": "successful business write"}, "erp")
            self.act("freeze", {"supplier": SUPPLIER, "frozen": True, "reason": "合成冻结"})
            response = self.post("/api/control/promise", {"supplier": SUPPLIER}, "erp", 409)
            with patch("app.apply", side_effect=RuntimeError("PRIVATE_APPLICATION_ERROR")):
                failed = self.post("/api/action/item", {}, status=500)
        self.assertFalse(response.get_json()["allowed"])
        self.assertIn("request_id", failed.get_json())
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select description from item where code=?", ITEM)["description"], "successful business write")

    def test_pagination_status_search_and_filter_validation(self):
        self.clear_logs()
        for status in (200, 400, 200, 500, 403):
            self.add_log(status=status, actor="分页关键词_100%")
        page = self.get("/api/monitoring", {"limit": 2, "search": "关键词_100%"}).get_json()
        self.assertEqual(len(page["records"]), 2)
        self.assertIsNotNone(page["next_before"])
        second = self.get("/api/monitoring", {"limit": 2, "before_id": page["next_before"], "search": "关键词_100%"}).get_json()
        self.assertFalse({r["id"] for r in page["records"]} & {r["id"] for r in second["records"]})
        errors = self.get("/api/monitoring", {"status": "error", "search": "192.0.2.20"}).get_json()
        self.assertEqual([r["status"] for r in errors["records"]], [403, 500, 400])
        self.assertEqual(errors["summary"]["requests_24h"]["count"], 5)
        self.assertEqual(errors["summary"]["requests_24h"]["error_count"], 3)
        for query in ({"limit": "0"}, {"limit": "101"}, {"before_id": "-1"}, {"before_id": "1;drop"},
                      {"kind": "secret"}, {"status": "wat"}, {"search": "x" * 201}):
            self.get("/api/monitoring", query, status=400)

    def test_audit_details_are_redacted_and_times_are_utc(self):
        marker = "PRIVATE_AUDIT_SENTINEL"
        detail = {"supplier": SUPPLIER, "password": marker, "token": marker, "body": {"name": marker},
                  "unknown": marker, "before": {"secret": marker, "name": "合成材料"},
                  "reason": "password=" + marker + " https://private.invalid/?code=" + marker, "allowed": False}
        with closing(connect(self.database)) as db, db:
            audit(db, "合成员工", "业务卡控", detail)
        data = self.get("/api/monitoring", {"kind": "audit", "status": "error", "search": "合成员工"}).get_json()
        self.assertEqual(len(data["records"]), 1)
        row = data["records"][0]
        self.assertNotIn(marker, json.dumps(row, ensure_ascii=False))
        self.assertEqual(row["detail"]["supplier"], SUPPLIER)
        self.assertEqual(row["detail"]["before"]["name"], "合成材料")
        self.assertTrue(row["occurred_at"].endswith("Z"))

    def test_summary_has_storage_retention_disk_warning_and_safe_backup(self):
        self.clear_logs()
        self.add_log(status=200)
        self.add_log(status=500)
        self.add_log(status=500, occurred_epoch=int(time.time()) - 90000)
        backup = Path(os.environ["ENV_ATTACHMENT_DIR"]).parent / "backup-status.json"
        backup.write_text(json.dumps(dict(status="failed", finished_at=utc_now(), backup_id=None,
                                         message="secret=DO_NOT_EXPOSE_BACKUP_MESSAGE")), encoding="utf-8")
        usage = type("Usage", (), dict(total=100 * 1024**3, free=1024**3, used=99 * 1024**3))()
        with patch.dict(os.environ, {"ENV_BACKUP_STATUS_FILE": str(backup)}), patch("monitoring.shutil.disk_usage", return_value=usage):
            summary = self.get("/api/monitoring").get_json()["summary"]
        self.assertEqual(summary["requests_24h"]["count"], 2)
        self.assertEqual(summary["requests_24h"]["error_count"], 1)
        self.assertEqual(summary["backup"]["status"], "failed")
        self.assertNotIn("DO_NOT_EXPOSE_BACKUP_MESSAGE", json.dumps(summary))
        self.assertTrue(summary["disk"]["warning"])
        self.assertEqual(summary["attachments"]["retention"], "permanent")
        self.assertFalse(summary["storage"]["retention"]["expiry_deletes_original"])
        self.assertIsNone(summary["storage"]["retention"]["delete_after"])
        self.assertEqual(summary["tasks"], {"open": 0, "overdue": 0})
        for raw in ("not JSON", '{"status":"complete","finished_at":5}', '{"status":"complete"}', '[]'):
            backup.write_text(raw, encoding="utf-8")
            with patch.dict(os.environ, {"ENV_BACKUP_STATUS_FILE": str(backup)}):
                self.assertEqual(backup_status()["status"], "unknown")
        old = (datetime.now(timezone.utc)-timedelta(hours=48)).isoformat()
        backup.write_text(json.dumps(dict(status="complete",finished_at=old,backup_id="backup-previous")),encoding="utf-8")
        with patch.dict(os.environ,{"ENV_BACKUP_STATUS_FILE":str(backup)}):
            self.assertEqual(backup_status()["status"],"stale")

    def test_successful_supplier_login_has_verified_identity_and_schema_is_idempotent(self):
        with closing(connect(self.database)) as db, db:
            account(db, "portal-monitor", "synthetic-supplier-password", "supplier", "S-MON")
        client = self.app.test_client()
        response = client.post("/api/login", json={"name": "portal-monitor", "password": "synthetic-supplier-password"}, headers=HEADERS)
        self.assertEqual(response.status_code, 200)
        record = self.logs()[0]
        self.assertIn("portal-monitor", record["actor"])
        self.assertEqual(record["role"], "supplier")
        self.assertEqual(client.get("/api/monitoring").status_code, 403)
        initialize(self.database)
        initialize(self.database)
        self.assertIn("peer", self.logs()[0])

    def test_iam_callback_log_uses_verified_employee_and_omits_oauth_parameters(self):
        origin = "https://gas.megmeet.com"
        config = SimpleNamespace(base_url="https://iam.megmeet.com", public_origin=origin,
                                 client_id="synthetic-client", redirect_uri=origin + "/api/iam/callback")
        self.app.config["AUTH_MODE"] = "iam_supplier"
        client = self.app.test_client()
        # Do not inherit the host's production callback registration in this synthetic domain.
        with patch.dict(os.environ, {"ENV_IAM_EXTERNAL_ORIGIN": ""}), \
             patch("iam_auth.IAMConfig.load", return_value=config), \
             patch("iam_auth.identity_from_code", return_value="SYNTHETIC-MONITOR-EMPLOYEE"):
            begin = client.get("/api/iam/login", base_url=origin)
            self.assertEqual(begin.status_code, 303)
            state = parse_qs(urlsplit(begin.location).query)["state"][0]
            result = client.get("/api/iam/callback", query_string={"state": state, "code": "PRIVATE-OAUTH-CODE"}, base_url=origin)
        self.assertEqual((result.status_code, result.location), (303, "/"))
        record = self.logs()[0]
        self.assertEqual((record["actor"], record["role"]), ("iam:SYNTHETIC-MONITOR-EMPLOYEE", "reviewer"))
        self.assertNotIn(state, json.dumps(self.logs()))
        self.assertNotIn("PRIVATE-OAUTH-CODE", json.dumps(self.logs()))

    def test_attachment_inventory_counts_preserved_originals_without_loading_their_contents(self):
        self.setup_material()
        self.publish()
        scan_storage.cache_clear()
        with patch("monitoring.Path.read_bytes", side_effect=AssertionError("monitoring must not load PDFs")):
            storage = self.get("/api/monitoring").get_json()["summary"]["attachments"]
        self.assertEqual(storage["record_count"], 2)
        self.assertEqual(storage["unique_files"], 2)
        self.assertEqual(storage["stored_bytes"], len(pdf_fixture("MSDS-1")) + len(pdf_fixture("TEST-1")))
        self.assertTrue(storage["available"])

    def test_previous_monitor_table_migrates_peer_without_losing_logs(self):
        before = [r["request_id"] for r in self.logs()]
        with closing(connect(self.database)) as db, db:
            db.execute("alter table request_log drop column peer")
            db.execute("delete from workbench_migration where name=?", ("request_log_peer_v1",))
        initialize(self.database)
        after = self.logs()
        self.assertEqual([r["request_id"] for r in after], before)
        self.assertTrue(all(r["peer"] == "" for r in after))

    def test_rejected_iam_redirect_counts_as_error_without_retaining_parameters(self):
        self.clear_logs()
        self.app.config["AUTH_MODE"] = "iam_supplier"
        marker = "PRIVATE-CALLBACK-STATE-AND-CODE"
        response = self.app.test_client().get("/api/iam/callback", query_string={"state": marker, "code": marker})
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.location.startswith("/?iam_error="))
        self.app.config["AUTH_MODE"] = "local"
        page = self.get("/api/monitoring", {"status": "error"}).get_json()
        self.assertEqual(len(page["records"]), 1)
        record = page["records"][0]
        self.assertEqual((record["status"], record["outcome"]), (303, "拒绝"))
        self.assertEqual(record["request_id"], response.headers["X-Request-ID"])
        self.assertEqual(page["summary"]["requests_24h"]["error_count"], 1)
        self.assertEqual(page["summary"]["requests_24h"]["latest_errors"][0]["request_id"], record["request_id"])
        self.assertNotIn(marker, json.dumps(self.logs()))

    def test_production_machine_reader_cannot_read_employee_monitoring(self):
        self.app.config['AUTH_MODE']='iam_supplier'
        with closing(connect(self.database)) as db, db:
            account(db,'machine-monitor-reader','synthetic-machine-password','reader')
        client=self.app.test_client()
        response=client.post('/api/login',json={'name':'machine-monitor-reader',
                     'password':'synthetic-machine-password'},headers=HEADERS)
        self.assertEqual(response.status_code,200)
        self.assertEqual(client.get('/api/monitoring').status_code,403)
        self.assertEqual(client.get('/api/overview').status_code,200)
