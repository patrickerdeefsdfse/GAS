"""Employee dashboard and scheduled health checks on disposable fixtures only."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import operations
import operations_check as checks
from core import connect, initialize
from test_workflows import DatabaseCase, WorkbenchCase, account, sign_in_fixture


NOW = datetime(2026,12,21,8,0,tzinfo=checks.BEIJING)


def sample(now):
    return dict(checked=now.isoformat(),services=[],alerts=[dict(text="异常")],erp=42,
                http=dict(errors=1,slow=3,requests=124))


class DashboardAccess(WorkbenchCase):
    @patch.object(operations, "current", return_value=None)
    def test_mes_vendor_summary_shows_only_aggregate_counts_for_admins(self, current):
        empty = self.get("/api/operations").json["mes_vendor"]
        self.assertEqual(empty, dict(queried=0, last_attempt=None, last_success=None, failed=0,
                                     row_count=0, pending=0, added=0, disabled=0, resumed=0))
        t1, t2, t3 = ("2026-12-30T0" + str(i) + ":00:00+00:00" for i in (1, 2, 3))
        with closing(connect(self.database)) as db, db:
            db.executemany("""insert into mes_vendor_sync_state(supplier,attempted_at,success_at,status,
                row_count,pending,added,disabled,resumed,message) values(?,?,?,?,?,?,?,?,?,?)""",
                [("INTERNAL-VENDOR-A", t1, t1, "success", 300, 5, 7, 0, 2, "private"),
                 ("INTERNAL-VENDOR-B", t1, t1, "success", 120, 3, 0, 1, 2, "private"),
                 ("INTERNAL-VENDOR-C", t3, t2, "failed", 900, 99, 99, 99, 99, "private"),
                 ("INTERNAL-VENDOR-D", t3, "", "failed", 0, 0, 0, 0, 0, "private")])
            account(db, "reader", secrets.token_urlsafe(18), "reader")
        response = self.get("/api/operations", {"section":"health"})
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.json["mes_vendor"], dict(queried=4, last_attempt=t3, last_success=t2, failed=2,
                                                           row_count=420, pending=8, added=7, disabled=1, resumed=4))
        self.assertNotIn(b"INTERNAL-VENDOR", response.data)
        self.assertNotIn(b"private", response.data)
        self.clients["reader"] = self.app.test_client()
        sign_in_fixture(self.clients["reader"], self.database, "reader")
        self.assertNotIn("mes_vendor", self.get("/api/operations", user="reader").json)
        for user in ("vendor", "erp"):
            self.get("/api/operations", user=user, status=403)

    def test_employee_only_and_no_shared_cache(self):
        with patch.object(operations,"current",return_value=None):
            for section in ("health","reviews","suppliers","expiry","item"):
                query=dict(section=section,code="not-found")
                self.get("/api/operations",query,"vendor",403)
                result=self.get("/api/operations",query)
                self.assertIn("no-store",result.headers["Cache-Control"])
            self.get("/api/operations",{"section":"suppliers","page":"0"},status=400)
            self.get("/api/operations",{"section":"unknown"},status=400)

    def test_home_adds_only_compact_cached_status(self):
        with TemporaryDirectory() as folder, patch.object(checks,"STATUS",Path(folder)/"status.json"), \
                patch.object(checks,"collect",side_effect=AssertionError), \
                patch.object(checks,"service_results",side_effect=AssertionError), \
                patch.object(operations,"suppliers",side_effect=AssertionError), \
                patch.object(operations,"expiry",side_effect=AssertionError), \
                patch("review_insights.summary",side_effect=AssertionError):
            checks.save(sample(datetime.now(checks.BEIJING)))
            data=self.get("/api/admin/workspace",dict(section="home",paged="1")).get_json()
            self.assertEqual(set(data["inspection"]),{"checked","stale","alerts"})
            self.assertFalse(data["inspection"]["stale"])
            self.assertEqual(data["inspection"]["alerts"],1)


class Metrics(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=self.enterContext(closing(connect(self.database)))
        self.db.execute("insert into item(code,description) values('P','Part')")

    def test_first_decision_only_and_beijing_midnight(self):
        db=self.db
        db.execute("insert into item(code,description) values('QA-PILOT-P','Demo')")
        db.executemany("""insert into task(id,item,kind,supplier,state,due) values(?,?,?,?,?,?)""",
            [(1,"P","首次认证","S","CLOSED",""),(2,"P","首次认证","S","CLOSED",""),
             (3,"P","首次认证","S","CLOSED",""),(4,"P","首次认证","S","OPEN","2026-12-20"),
             (5,"P","首次认证","S","REVIEW","2026-12-20"),(6,"P","首次认证","S","OPEN","2026-12-21"),
             (7,"P","环保调查","S","OPEN","2026-12-01"),(8,"QA-PILOT-P","首次认证","S","OPEN","2026-12-01"),
             (9,"P","首次认证","QA-S","OPEN","2026-12-01"),(10,"P","首次认证","S","CLOSED","")])
        db.executemany("""insert into flow_review_archive(subject,ref,supplier,action,actor,captured_at,digest,snapshot)
                       values('task',?,'S',?,'review',?,'fixture','{}')""",[
            ("1","reject","2026-09-22T16:00:00+00:00"),("1","approve","2026-12-01T10:00:00+00:00"),
            ("2","reject","2026-09-22T15:59:59+00:00"),("2","approve","2026-11-01T10:00:00+00:00"),
            ("3","approve","2026-12-21T15:59:59+00:00"),("10","approve","2026-12-21T16:00:00+00:00")])
        data=operations.suppliers(db,NOW.date())
        self.assertEqual(data["start"],"2026-09-23")
        self.assertEqual(data["count"],1)
        r=data["rows"][0]
        self.assertEqual((r["waiting"],r["overdue"],r["reviewing"]),(2,1,1))
        self.assertEqual((r["decided"],r["returned"],r["passed"]),(2,1,1))
        self.assertEqual((r["pass_rate"],r["return_rate"],r["late_rate"]),("50.0%",)*3)

    def test_item_distinguishes_missing_reports_and_uncovered_sources(self):
        db=self.db
        self.assertFalse(operations.item_check(db,"NONE",NOW.date())["found"])
        db.executemany("insert into relation(item,supplier,mpn,brand,active) values('P',?,?,'B',?)",
                       [("S","1",1),("S","2",1),("T","1",1),("X","1",0)])
        db.execute("insert into material(id,supplier,state) values('M','S','PUBLISHED')")
        db.execute("""insert into link(item,material,valid_revision,weight,quantity,unit)
                      values('P','M',0,0,1,'g')""")
        db.execute("""insert into evidence(material,revision,kind,number,issued,expires,sha)
                      values('M',1,'TEST','R','2025-01-01','2030-01-01','example')""")
        data=operations.item_check(db," P ",NOW.date())
        self.assertEqual(data["sources"],2)
        self.assertEqual([r["code"] for r in data["missing"]],["T"])
        self.assertEqual(data["incomplete"],1)
        for reason in ("关联版本待确认","用量待核对","RoHS 有效期待核对","缺 MSDS 报告"):
            self.assertIn(reason,data["rows"][0]["issues"])

    def test_expiry_last_published_revision_while_update_is_pending(self):
        db=self.db
        for i,days in enumerate([-1,0,30,31,60,61,90,91,180,181]):
            mid=f"M{i}"
            db.execute("insert into material(id,supplier,state) values(?,'S','PUBLISHED')",(mid,))
            db.execute("""insert into evidence(material,revision,kind,number,issued,expires)
                          values(?,1,?,'R','2026-12-01',?)""",
                       (mid,"TEST" if i%2 else "MSDS",(NOW.date()+timedelta(days=days)).isoformat()))
        db.execute("insert into material_revision(material,revision,snapshot,action) values('M0',1,'{}','approve')")
        db.execute("update material set revision=2,state='DRAFT' where id='M0'")
        db.execute("""insert into evidence(material,revision,kind,number,issued,expires)
                      values('M0',2,'MSDS','R2','2026-12-02','2026-12-25')""")
        result=operations.expiry(db,NOW.date())
        self.assertEqual([r["total"] for r in result["buckets"]],[1,2,2,2,2])
        self.assertEqual((result["count"],result["rows"][0]["version"]),(9,1))

    def test_paused_certification_is_informational_and_other_services_still_alert(self):
        with TemporaryDirectory() as folder, patch("certification_auto.PAUSE_MARKER",Path(folder)/"pause") as marker, \
                patch.object(checks.subprocess,"check_output",return_value=""), \
                patch.object(checks,"backup_status",return_value={"status":"complete","message":"已完成"}):
            marker.touch()
            jobs=checks.service_results(NOW)
            self.assertEqual(next(r["status"] for r in jobs if r["label"]=="自动审核"),"已暂停")
            alerts=[r["text"] for r in checks.collect(self.db,NOW,jobs)["alerts"]]
            self.assertFalse(any("自动审核" in t for t in alerts))
            self.assertIn("通知投递 · 待核实",alerts)
            marker.unlink()
            jobs=checks.service_results(NOW)
            self.assertIn("自动审核 · 待核实",[r["text"] for r in checks.collect(self.db,NOW,jobs)["alerts"]])

    def test_erp_reminder_excludes_weekend_and_uses_latest_receipt(self):
        friday=datetime(2026,12,18,9,tzinfo=checks.BEIJING)
        receipts=[dict(latest=(friday-timedelta(days=3)).isoformat()),dict(latest=friday.isoformat())]
        self.assertIsNone(checks.erp_silence(receipts,friday+timedelta(hours=72,minutes=-1)))
        self.assertIn("12-18 09:00",checks.erp_silence(receipts,friday+timedelta(hours=72)))
        self.assertIsNone(checks.erp_silence([],friday))

    def test_alerts_and_last_24_hours_omit_business_payloads(self):
        db=self.db
        epoch=int(NOW.timestamp())
        db.executemany("""insert into request_log(occurred_at,occurred_epoch,actor,role,supplier,method,path,
                      status,duration_ms,request_id,outcome) values('',?,'secret-name','','','GET','/',?,?,?,'')""",
                       [(epoch,503,2000,"a"),(epoch-1,429,10,"b"),(epoch-86401,500,2400,"old")])
        # Count the latest ID per (kind, message_id), even if timestamps tie.
        db.executemany("""insert into erp_legacy_message(kind,message_id,digest,raw_payload,received_at,row_count,result)
                        values(?,?,?,'private-data','2026-12-21',3,?)""",[
            ("syncbom","A","v1",'{"pending":3}'),("syncbom","A","v2",'{"pending":0}'),
            ("syncbom","B","v1",'{"pending":1}'),("syncitem","A","v1",'{"pending":1}')])
        db.execute("insert into notice(kind,ref,recipient,status) values('A','B','private-mail','缺联系人')")
        db.execute("""insert into ai_provider_call(occurred_at,occurred_epoch,provider,model,outcome,duration_ms)
                      values('',?,'provider','model','TIMEOUT',200)""",(epoch,))
        with patch.object(checks,"backup_status",return_value={"status":"complete","message":"已完成"}):
            result=checks.collect(db,NOW,[dict(label="MES 来料",status="失败"),dict(label="自动审核",status="执行中")])
        self.assertEqual(result["http"],{"requests":2,"errors":1,"slow":1,"limited":1})
        self.assertEqual((result["erp"],result["missing"],result["ai"]["errors"]),(2,1,1))
        self.assertEqual({r["kind"]:r["outstanding"] for r in result["receipts"]},{"syncbom":1,"syncitem":1})
        alerts=" ".join(a["text"] for a in result["alerts"])
        self.assertIn("MES 来料",alerts)
        self.assertNotIn("自动审核",alerts)
        for value in ("private-data","secret-name","private-mail"):
            self.assertNotIn(value,json.dumps(result))


class ScheduledHealth(unittest.TestCase):
    def test_cached_file_boundaries_and_one_per_beijing_day(self):
        with TemporaryDirectory() as folder, patch.object(checks,"STATUS",Path(folder)/"status.json"):
            self.assertIsNone(checks.current(NOW))
            checks.STATUS.write_text("{broken",encoding="utf8")
            self.assertIsNone(checks.current(NOW))
            for i in range(33,-1,-1):
                checks.save(sample(NOW-timedelta(days=i)))
            checks.save(dict(sample(NOW),erp=99))
            status=checks.current(NOW)
            self.assertEqual(len(status["daily"]),30)
            self.assertEqual(status["daily"][0]["erp"],99)
            self.assertEqual(status["daily"][-1]["day"],"2026-11-22")
            self.assertFalse(checks.current(NOW+timedelta(minutes=25))["stale"])
            self.assertTrue(checks.current(NOW+timedelta(minutes=26))["stale"])
            self.assertTrue(checks.current(NOW-timedelta(minutes=6))["stale"])

    def test_pause_reconciles_cached_warning_but_preserves_actual_failure_and_history(self):
        with TemporaryDirectory() as folder, patch.object(checks,"STATUS",Path(folder)/"test.json"), \
                patch.object(checks,"approval_paused",return_value=True):
            for status in ("待核实","超时未更新","失败","执行中"):
                data=sample(NOW)
                data["services"]=[dict(label="自动审核",status=status)]
                if status!="执行中":
                    data["alerts"].append(dict(text="自动审核 · "+status))
                checks.save(data)
                view=checks.current(NOW)
                self.assertEqual(view["services"][0]["status"],status if status in ("失败","执行中") else "已暂停")
                self.assertEqual(view["daily"][0]["alerts"],len(data["alerts"]))
                self.assertEqual(checks.current(NOW,brief=True)["alerts"],2 if status=="失败" else 1)
                self.assertEqual(checks._read()["services"],data["services"])

    @patch.object(checks,"approval_paused",return_value=False)
    def test_service_states_and_beijing_display(self, unpaused):
        ts=NOW.astimezone(timezone.utc).strftime("%a %Y-%m-%d %H:%M:%S UTC")
        raw="\n\n".join(f"Id=env-workbench-{name}.service\nActiveState={state}\nResult={result}\nExecMainExitTimestamp={ts}"
              for name,state,result in [("backup","inactive","success"),("iqc","failed","exit-code"),
                                        ("certification","inactive","success"),("issuer","activating","success")])
        with patch.object(checks.subprocess,"check_output",return_value=raw):
            data={r["label"]:r for r in checks.service_results(NOW+timedelta(hours=1))}
        self.assertEqual(data["数据备份"]["finished"],"12-21 08:00")
        self.assertEqual(data["MES 来料"]["status"],"失败")
        self.assertEqual(data["自动审核"]["status"],"超时未更新")
        self.assertNotIn("报告验真",data)
        self.assertEqual(data["通知投递"]["status"],"待核实")
