"""Account revocation, shared throttling, migration, and immutable history."""
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import account, app_for
from core import connect, initialize, one, rows
from history import capture_link, capture_material, material_history, recent_events, record_event
from manage import update_account
from test_workflows import DatabaseCase, HEADERS


class AccountHistoryTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.app = app_for(self.database)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        self.client = self.app.test_client()
        self.password = "synthetic-password-test"
        with self.db:
            account(self.db, "review", self.password, "reviewer")

    def login(self, client, password):
        return client.post("/api/login", json={"name":"review","password":password}, headers=HEADERS)

    def test_legacy_cookie_revoked_on_disable_and_password_rotation(self):
        with self.client.session_transaction() as cookie:
            cookie["name"] = "review"
        self.assertEqual(self.client.get("/api/overview").status_code, 200)
        with self.db:
            update_account(self.db, "review", "disable")
        self.assertEqual(self.client.get("/api/overview").status_code, 401)
        self.assertEqual(self.login(self.client, self.password).status_code, 401)
        with self.db:
            update_account(self.db, "review", "enable")
        self.assertEqual(self.client.get("/api/overview").status_code, 401)
        self.assertEqual(self.login(self.client, self.password).status_code, 200)
        with self.db:
            update_account(self.db, "review", "set-password", self.password + "2")
        self.assertEqual(self.client.get("/api/overview").status_code, 401)
        self.assertEqual(self.login(self.client, self.password).status_code, 401)
        self.assertEqual(self.login(self.client, self.password + "2").status_code, 200)

    def test_throttle_is_shared_across_app_instances_and_expires(self):
        second = app_for(self.database).test_client()
        with self.db:
            for n in range(11):
                self.db.execute("insert into login_attempt values(?,?,?)", (str(n),"127.0.0.1",int(time.time())))
        self.assertEqual(self.login(self.client, "wrong").status_code, 401)
        self.assertEqual(self.login(second, self.password).status_code, 429)
        with self.db:
            self.db.execute("update login_attempt set at_epoch=0")
        self.assertEqual(self.login(second, self.password).status_code, 200)
        with self.db:
            self.assertEqual(one(self.db, "select count(*) as n from login_attempt")["n"], 0)

    def test_public_password_failures_do_not_distinguish_employee_from_unknown_account(self):
        for attempt in range(6):
            known=self.login(self.client,"incorrect")
            other=self.client.post("/api/login",json={"name":"unknown","password":"incorrect"},headers=HEADERS)
            self.assertEqual(known.status_code,401 if attempt<5 else 429)
            self.assertEqual((known.status_code,known.json),(other.status_code,other.json))
        invalid=self.client.post("/api/login",json={"name":"a\0b","password":"incorrect"},headers=HEADERS)
        self.assertEqual(invalid.status_code,400)

    def test_employee_overview_keeps_only_the_two_ordered_event_lists_in_slim_mode(self):
        with self.db:
            for i in range(360):
                eid = f"E-{i:03}"
                self.db.execute("insert into event(id,payload,result) values(?,?,'{}')",(eid,json.dumps({"i":i})))
                kind = ("order","change","revision")[i % 3]
                # Equal timestamps need the sequence tiebreaker. Undated legacy orders
                # must still fill the page when fewer than 100 orders are dated.
                stamp = None if kind=="order" and i<120 else f"2026-01-{1+i//18:02}T09:00:00"
                self.db.execute("insert into event_order(event_id,kind,occurred_at,source) values(?,?,?,'recorded')",
                                (eid,kind,stamp))
        self.assertEqual(self.login(self.client,self.password).status_code,200)
        slim=self.client.get("/api/overview?slim=1").json
        full=self.client.get("/api/overview").json
        self.assertEqual(slim["events"],[])
        self.assertEqual(len(full["events"]),100)
        for key,kinds in (("order_events",("order",)),("change_events",("change","revision"))):
            placeholders=",".join("?" for _ in kinds)
            expected=rows(self.db, f"""select e.*,o.kind,o.occurred_at,o.source as order_source from event e
                join event_order o on e.id=o.event_id where o.kind in ({placeholders})
                order by o.occurred_at desc nulls last,o.seq desc limit 100""",*kinds)
            self.assertEqual(slim[key],expected)
            self.assertEqual(slim[key],full[key])

    def test_snapshots_and_chronology_use_original_values_and_timestamp(self):
        with self.db:
            self.db.execute("insert into item values('P','x')")
            self.db.execute("insert into material(id,name,state,revision) values('M','old','PUBLISHED',1)")
            link=self.db.execute("insert into link(item,material,path,weight,valid_revision) values('P','M','[]',2,1)").lastrowid
            capture_link(self.db, link, None, "review", "link")
            capture_material(self.db, "M", "review", "approve")
            old=one(self.db, "select * from link where id=?",link)
            self.db.execute("update link set weight=8 where id=?", (link,))
            capture_link(self.db, link, old, "review", "link")
            self.db.execute("update material set name='edited' where id='M'")
            capture_material(self.db, "M", "review", "approve")
            for eid in ("Z-older", "A-newer"):
                self.db.execute("insert into event(id,payload) values(?,?)", (eid,json.dumps({"order_no":eid,"line":"1"})))
                record_event(self.db, eid)
            record_event(self.db, "Z-older")
            event_rows=recent_events(self.db, ("order",))
        self.assertEqual([r["id"] for r in event_rows], ["A-newer","Z-older"])
        self.assertTrue(all(r["occurred_at"] and r["order_source"]=="recorded" for r in event_rows))
        with self.db:
            saved=material_history(self.db, "M")
        self.assertEqual(len(saved["revisions"]), 1)
        self.assertEqual(saved["revisions"][0]["snapshot"]["material"]["name"], "old")
        self.assertEqual(saved["revisions"][0]["snapshot"]["links"][0]["weight"], 2)
        changed=saved["link_history"][0]
        self.assertEqual((changed["before"]["weight"],changed["after"]["weight"]), (2,8))


class ExistingSqliteTests(unittest.TestCase):
    def seed_legacy_history(self, target):
        with closing(connect(target)) as db, db:
            db.execute("insert into event(id,payload) values('OLD-TRACE','{}')")
            db.execute("""insert into audit(created,action,detail) values('2024-08-15 09:25:02','change',?)""",
                       (json.dumps({"event_id":"OLD-TRACE"}),))
            db.execute("insert into event(id,payload) values('OLD-UNKNOWN','{}')")
            task_ids = [db.execute("insert into task(kind,due) values('首次认证',?)",(due,)).lastrowid
                        for due in (None, "2024-11-01", None)]
            for i, task in enumerate(task_ids[:2]):
                eid = "TASK-ORDER-" + str(i)
                db.execute("insert into event(id,result,payload) values(?,?,?)",
                           (eid,json.dumps({"task":task}),json.dumps({"order_no":eid,"line":"1"})))
                db.execute("insert into audit(created,action,detail) values('2024-08-15 17:00:02','order',?)",
                           (json.dumps({"event_id":eid}),))

    def assert_backfilled_history(self, db):
        by_id = {record["id"]: record for record in recent_events(db)}
        self.assertEqual(by_id["OLD-TRACE"]["order_source"], "audit")
        self.assertTrue(by_id["OLD-TRACE"]["occurred_at"].startswith("2024-08-15T09:25:02"))
        self.assertEqual(by_id["OLD-UNKNOWN"]["order_source"], "unknown")
        self.assertIsNone(by_id["OLD-UNKNOWN"]["occurred_at"])
        tasks = rows(db,"select issued,due,issue_source from task order by id")
        self.assertEqual(tasks[-3:], [
            {"issued":"2024-08-16", "due":"2024-08-31", "issue_source":"audit"},
            {"issued":"2024-08-16", "due":"2024-11-01", "issue_source":"audit"},
            {"issued":None, "due":None, "issue_source":"unknown"},
        ])

    def test_upgrade_synthetic_legacy_workspace(self):
        # This pre-migration subset lets release QA verify the same upgrade without shipping data.
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "legacy.sqlite"
            with closing(connect(target)) as db:
                db.executescript("""
                    CREATE TABLE account(name TEXT PRIMARY KEY, role TEXT NOT NULL, supplier TEXT NOT NULL,
                        salt BLOB NOT NULL, digest BLOB NOT NULL);
                    CREATE TABLE supplier_master(code TEXT PRIMARY KEY,name TEXT NOT NULL,address TEXT NOT NULL,
                        source TEXT NOT NULL,synced_at TEXT NOT NULL);
                    CREATE TABLE item(code TEXT PRIMARY KEY, description TEXT NOT NULL);
                    CREATE TABLE task(id INTEGER PRIMARY KEY,item TEXT REFERENCES item,supplier TEXT,kind TEXT,
                        mpn TEXT,brand TEXT,order_no TEXT,line TEXT,received TEXT,due TEXT,
                        state TEXT NOT NULL DEFAULT 'OPEN',reason TEXT);
                    CREATE TABLE event(id TEXT PRIMARY KEY, fingerprint TEXT, result TEXT, payload TEXT);
                    CREATE TABLE audit(id INTEGER PRIMARY KEY,created TEXT DEFAULT CURRENT_TIMESTAMP,
                        actor TEXT,action TEXT,detail TEXT);
                    CREATE TABLE material(id TEXT PRIMARY KEY,name TEXT,class TEXT,model TEXT,maker TEXT,supplier TEXT,
                        state TEXT,revision INTEGER NOT NULL DEFAULT 1);
                    CREATE TABLE link(id INTEGER PRIMARY KEY,item TEXT REFERENCES item,material TEXT REFERENCES material,
                        path TEXT,quantity REAL,weight REAL,unit TEXT,valid_revision INTEGER NOT NULL,
                        UNIQUE(item,material,path));
                    INSERT INTO account VALUES('legacy-reviewer','reviewer','',X'01',X'00');
                    INSERT INTO supplier_master VALUES('SYNTH-LEGACY','Synthetic vendor','','ERP','2024-08-15');
                    INSERT INTO item VALUES('LEGACY-ITEM','Synthetic item');
                    INSERT INTO material(id,name,state) VALUES('old-draft','Legacy draft','DRAFT'),
                        ('old-published','Original published name','PUBLISHED');
                    INSERT INTO link(item,material,path,quantity,weight,unit,valid_revision)
                        VALUES('LEGACY-ITEM','old-draft','[]',1,1,'g',1),
                              ('LEGACY-ITEM','old-published','[]',2,3,'g',1);
                """)
            self.seed_legacy_history(target)
            initialize(target)
            with closing(connect(target)) as db, db:
                db.execute("update material set name='Updated name' where id='old-published'")
            initialize(target)
            with closing(connect(target)) as db:
                self.assert_backfilled_history(db)
                self.assertEqual(one(db, "select state from material where id='old-draft'")["state"], "DRAFT")
                self.assertEqual(one(db, "select count(*) as n from link")["n"], 2)
                self.assertFalse(material_history(db, "old-draft")["revisions"])
                versions = material_history(db, "old-published")["revisions"]
                self.assertEqual(len(versions), 1)
                self.assertEqual(versions[0]["snapshot"]["material"]["name"], "Original published name")
                self.assertEqual(versions[0]["snapshot"]["links"][0]["weight"], 3)
                self.assertEqual(one(db, "select enabled,credential_version from account"),
                                 {"enabled":1,"credential_version":1})
                self.assertEqual(one(db, "select active,source_version from supplier_master"),
                                 {"active":1,"source_version":None})
                self.assertEqual(rows(db, "pragma foreign_key_check"), [])

    def test_upgrade_original_workspace_copy_without_converting_drafts(self):
        original = Path(__file__).resolve().parents[1] / "data" / "prototype.sqlite"
        if not original.is_file():
            self.skipTest("历史原型数据库未随此部署包分发")
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "copy.sqlite"
            with closing(sqlite3.connect(original.as_uri()+"?mode=ro",uri=True)) as old, closing(sqlite3.connect(target)) as copy:
                old.backup(copy)
            self.seed_legacy_history(target)
            initialize(target)
            initialize(target)
            with closing(connect(target)) as db:
                counts=[one(db,"select count(*) as n from "+t)["n"] for t in ("item","material","link")]
                self.assertEqual(counts,[170,905,905])
                self.assertEqual(one(db,"select count(*) as n from material where state='DRAFT'")["n"],905)
                self.assertEqual(one(db,"select count(*) as n from material_revision")["n"],0)
                self.assert_backfilled_history(db)
