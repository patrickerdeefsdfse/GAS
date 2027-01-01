"""Automatic certification must never decide a stale, uncertain or human-owned round."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

import test_certification_screen as fixtures
from certification_auto import review_one, run, run_materials
from core import connect, one, rows
from test_workflows import WorkbenchCase


class AutomaticCertificationTests(WorkbenchCase):
    submit_review = fixtures.CertificationScreenTests.submit_review
    bind_readings = fixtures.CertificationScreenTests.bind_readings
    bind_issuer = fixtures.CertificationScreenTests.bind_issuer

    def setUp(self):
        super().setUp()
        # Isolated test databases must not inherit the deployment's pause state.
        self.marker=Path(self.enterContext(TemporaryDirectory())) / "pause"
        self.enterContext(patch("certification_auto.PAUSE_MARKER", self.marker))

    def prepare(self, *, verified=True):
        self.submit_review()
        with closing(connect(self.database)) as db, db:
            summary = self.bind_readings(db)
            if verified:
                self.bind_issuer(db)
            return summary

    def snapshot(self, db):
        return {
            "state": one(db, "select state from task where id=?", self.task)["state"],
            "stage": one(db, "select * from flow_review_stage where subject='task' and ref=?", str(self.task)),
            "assessments": rows(db, "select id,actor,verdict from assessment order by id"),
            "certification": one(db, "select * from task_certification where task_id=?", self.task),
            "history": rows(db, "select id,action,actor from flow_review_archive order by id"),
            "audits": rows(db, "select id,actor,action from audit order by id"),
            "notices": rows(db, "select * from notice order by id"),
        }

    def assert_preserved(self, db, expected):
        before = self.snapshot(db)
        result = review_one(db, self.task, apply=True)
        self.assertEqual(result["status"], expected, result)
        self.assertEqual(self.snapshot(db), before)

    def test_paused_workers_do_not_read_or_apply_any_batch(self):
        self.marker.touch()
        with patch("certification_auto.connect",side_effect=AssertionError):
            for worker in (run_materials,run):
                self.assertEqual(worker(self.database,apply=True),{"PAUSED":1})

    def test_pause_after_preview_does_not_close_or_advance_cursor(self):
        self.prepare(verified=False)
        cursor=self.marker.with_name("position")
        def pause_after_preview(db,task_id,*,apply=False):
            result=review_one(db,task_id,apply=apply)
            if not apply and result["status"]=="ELIGIBLE":
                self.marker.touch()
            return result
        with patch("certification_auto.review_one",side_effect=pause_after_preview):
            self.assertEqual(run(self.database,apply=True,cursor=cursor),{"PAUSED":1})
        self.assertFalse(cursor.exists())
        with closing(connect(self.database)) as db,db:
            self.assertEqual(review_one(db,self.task)["status"],"ELIGIBLE")
            self.assert_preserved(db,"PAUSED")
            self.marker.unlink()
            from certification_auto import review_data
            def pause_in_review(*args,**kwargs):
                result=review_data(*args,**kwargs)
                self.marker.touch()
                return result
            with patch("certification_auto.review_data",side_effect=pause_in_review):
                self.assert_preserved(db,"PAUSED")

    def test_read_only_preview_then_automatic_closure_of_assigned_but_unstarted_task(self):
        self.prepare(verified=False)
        with closing(connect(self.database)) as db, db:
            db.execute("update flow_review_stage set reviewer='review' where subject='task' and ref=?",
                       (str(self.task),))
        with closing(connect(self.database)) as db, db:
            if isinstance(db, sqlite3.Connection):
                db.execute("pragma query_only=ON")
            db.execute("begin")
            before = self.snapshot(db)
            self.assertEqual(before["stage"]["reviewer"], "review")
            self.assertIsNone(before["stage"]["started_at"])
            preview = review_one(db, self.task)
            self.assertEqual(preview["status"], "ELIGIBLE", preview)
            self.assertEqual(self.snapshot(db), before)
        with patch("notification_worker.SmtpSender.__call__") as send, closing(connect(self.database)) as db, db:
            db.execute("begin immediate")
            result = review_one(db, self.task, apply=True)
            self.assertEqual(result["status"], "CLOSED", result)
            after = self.snapshot(db)
            self.assertEqual(after["state"], "CLOSED")
            self.assertIsNone(after["stage"])
            self.assertEqual(after["notices"], before["notices"])
            self.assertEqual(len(after["assessments"]), len(before["assessments"])+1)
            self.assertEqual(after["assessments"][-1]["verdict"], "PASS")
            self.assertIsNotNone(after["certification"])
            resolution = json.loads(after["certification"]["snapshot"])["assessment"]["employee_decision"]
            self.assertTrue(resolution["automatic"])
            self.assertNotIn("验真",str(resolution))
            self.assertNotIn("unverified_count",resolution["screen"])
            self.assertFalse(resolution["override"])
            self.assertEqual(resolution["actor"], "GPM自动审核")
            from portal import task_flow_events
            from flow_review_archive import history
            task=one(db,"select * from task where id=?",self.task)
            events=history(db,task,dict(role="reviewer"))["events"]
            self.assertEqual([e["action"] for e in events if e.get("automatic")],["approve"])
            self.assertEqual([e["action"] for e in task_flow_events(db,task) if e.get("automatic")],["认证审核通过"])
            self.assertEqual(resolution["screen"]["status"], "ELIGIBLE")
            events = rows(db, "select actor,detail from audit where action='close'")
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["actor"], "GPM自动审核")
            self.assertEqual(json.loads(events[0]["detail"])["task"], self.task)
            self.assert_preserved(db, "SKIPPED")
            send.assert_not_called()
        with closing(connect(self.database)) as db:
            self.assertEqual(self.snapshot(db), after)

    def test_effective_manual_mismatch_blocks_automatic_task_only_for_this_original(self):
        self.prepare()
        with closing(connect(self.database)) as db, db:
            def record(version,status,stale=False):
                db.execute("""insert into evidence_verification
                    select id,case when ?=1 then 'obsolete' else sha end,?,?,'issuer_reply','private','private',
                    'review','2026-12-30' from evidence where id=?""",(int(stale),version,status,self.report))
            record(1,"MISMATCH",True)
            self.assertEqual(review_one(db,self.task)["status"],"ELIGIBLE")
            record(1,"MISMATCH")
            record(2,"UNCONFIRMED")
            before=self.snapshot(db)
            blocked=review_one(db,self.task,apply=True)
            self.assertEqual(blocked["status"],"MANUAL")
            self.assertIn("人工标记为不一致",str(blocked))
            self.assertNotIn("private",str(blocked))
            self.assertEqual(self.snapshot(db),before)
            record(3,"MATCH")
            self.assertEqual(review_one(db,self.task)["status"],"ELIGIBLE")

    def test_no_issuer_check_needed_but_changed_report_reading_needs_a_person(self):
        summary = self.prepare(verified=False)
        check=self.get('/api/operations',dict(section='review-check',subject='task',ref=str(self.task))).json
        self.assertEqual(check['status'],'ELIGIBLE')
        self.assertFalse(check['reasons'])
        with closing(connect(self.database)) as db, db:
            db.execute("begin immediate")
            self.assertEqual(review_one(db, self.task)["status"], "ELIGIBLE")
            db.execute("update relation set active=0")
            self.assert_preserved(db, "MANUAL")
            db.execute("update relation set active=1")
            db.execute("insert into gate(supplier,frozen) select supplier,1 from task where id=?", (self.task,))
            self.assert_preserved(db, "MANUAL")
            db.execute("update gate set frozen=0")
            # A preview does not authorize a later decision if the source data has changed.
            lead = next(r for r in summary["readings"] if r["key"]=="Pb")
            lead.update(value=1, raw="1.00")
            db.execute("update supplier_report_reading set summary_json=? where evidence_id=?",
                       (json.dumps(summary), self.report))
            self.assert_preserved(db, "MANUAL")

    def test_worker_advances_past_manual_cases_and_wraps_without_repeating_closure(self):
        self.prepare()
        manual = self.task + 1
        with closing(connect(self.database)) as db, db:
            db.execute("insert into task(id,kind,state) values(?,'首次认证','REVIEW')", (manual,))
            db.execute("insert into flow_review_stage(subject,ref,round_token) values('task',?,'test')",
                       (str(manual),))
        with TemporaryDirectory() as tmp, patch("certification_auto.BATCH", 1):
            cursor = Path(tmp) / "position"
            self.assertEqual(run(self.database, cursor=cursor), {"ELIGIBLE": 1})
            self.assertFalse(cursor.exists())
            cursor.write_text(str(self.task), encoding="ascii")
            self.assertEqual(run(self.database, apply=True, cursor=cursor), {"MANUAL": 1})
            self.assertEqual(cursor.read_text("ascii"), str(manual))
            self.assertEqual(run(self.database, apply=True, cursor=cursor), {"CLOSED": 1})
            self.assertEqual(cursor.read_text("ascii"), str(self.task))
            self.assertEqual(run(self.database, apply=True, cursor=cursor), {"MANUAL": 1})
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select state from task where id=?", manual)["state"], "REVIEW")
            self.assertEqual(one(db, "select state from task where id=?", self.task)["state"], "CLOSED")
            self.assertEqual(one(db, "select count(*) n from audit where action='close'")["n"], 1)

    def test_manual_claim_takes_precedence(self):
        self.prepare()
        claimed = self.post("/api/reviews/start", {"task_id": self.task}).get_json()
        self.assertTrue(claimed["started_at"])
        with closing(connect(self.database)) as db, db:
            db.execute("begin immediate")
            self.assert_preserved(db, "SKIPPED")

    def test_busy_writer_defers_unchanged_cursor_for_either_worker(self):
        self.prepare()
        class LockWait(Exception):
            sqlstate="55P03"
        with TemporaryDirectory() as tmp:
            cursor=Path(tmp)/"position"
            cursor.write_text("0",encoding="ascii")
            with closing(connect(self.database)) as db,db:
                db.execute("update material set state='REVIEW'")
            for runner,method in ((run,"certification_auto.review_one"),(run_materials,"material_auto.review_material")):
                with self.subTest(worker=method),patch(method,side_effect=[dict(status="ELIGIBLE"),LockWait()]):
                    self.assertEqual(runner(self.database,apply=True,cursor=cursor),{"DEFERRED":1})
                    self.assertEqual(cursor.read_text("ascii"),"0")

    def test_withdrawn_submission_cannot_be_automatically_approved(self):
        self.prepare()
        self.post("/api/reviews/withdraw", {"task_id": self.task}, "vendor")
        with closing(connect(self.database)) as db, db:
            db.execute("begin immediate")
            self.assertEqual(self.snapshot(db)["state"], "OPEN")
            self.assert_preserved(db, "SKIPPED")
