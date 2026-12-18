"""Item certification display numbers stay separate from ERP, survey and material keys."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timezone
from threading import Barrier

from core import connect, initialize, one, rows
from notification_worker import source
from task_number import assign_task_number, backfill_task_numbers
from test_workflows import ORDER, WorkbenchCase, DatabaseCase


class NumberTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)

    def allocate(self, db, instant):
        key = db.execute("insert into task(kind) values('首次认证')").lastrowid
        assign_task_number(db, key, instant)
        return one(db,"select flow_no from task_flow_number where task_id=?", key)["flow_no"]

    def test_shanghai_day_rollover_rollback_and_overflow(self):
        before = datetime(2026,12,17,15,59,59,tzinfo=timezone.utc)
        after = datetime(2026,12,17,16,0,tzinfo=timezone.utc)
        with closing(connect(self.database)) as db:
            self.assertEqual(self.allocate(db,before),"PN-202612170001")
            db.commit()
            self.assertEqual(self.allocate(db,after),"PN-202612180001")
            db.rollback()
            self.assertEqual(self.allocate(db,after),"PN-202612180001")
            db.execute("update task_flow_counter set last_number=9998 where business_day='20261218'")
            self.assertEqual(self.allocate(db,after),"PN-202612189999")
            self.assertEqual(self.allocate(db,after),"PN-2026121810000")

    def test_concurrent_insertions_get_unique_global_numbers(self):
        instant = datetime(2026,12,18,10,tzinfo=timezone.utc)
        barrier = Barrier(4)
        def save(_):
            with closing(connect(self.database)) as db, db:
                barrier.wait(timeout=15)
                return self.allocate(db,instant)
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertCountEqual(list(pool.map(save,range(4))),[f"PN-20261218{i:04d}" for i in range(1,5)])

    def test_migration_uses_dispatch_day_in_id_order_and_never_invents_missing_dates(self):
        with closing(connect(self.database)) as db, db:
            db.execute("delete from workbench_migration where name='task_flow_numbers_v1'")
            db.executemany("insert into task(kind,issued,issue_source,state) values(?,?,?,?)", [
                ("首次认证","2026-12-15","recorded","CLOSED"),
                ("环保调查","2026-12-15","recorded","OPEN"),
                ("变更重认证","2026-12-15","audit","REVIEW"),
                ("首次认证","2026-12-16","manual","OPEN"),
                ("首次认证",None,"unknown","OPEN"),
                ("首次认证","2026-02-29","recorded","OPEN"),
                ("变更重认证","2026-12-17","unknown","CLOSED"),
            ])
            before = rows(db, "select * from task order by id")
        initialize(self.database)
        with closing(connect(self.database)) as db, db:
            backfill_task_numbers(db)
            self.assertEqual(rows(db,"select * from task order by id"),before)
            numbers = rows(db,"""select n.flow_no from task t left join task_flow_number n
                                on n.task_id=t.id order by t.id""")
            self.assertEqual([n["flow_no"] for n in numbers],
                             ["PN-202612150001",None,"PN-202612150002","PN-202612160001",None,None,None])
            self.assertEqual(self.allocate(db,datetime(2026,12,15,tzinfo=timezone.utc)),"PN-202612150003")
            self.assertFalse(one(db,"select 1 from notice"))


class NumberDisplayTests(WorkbenchCase):
    def test_replay_preserves_numeric_id_and_flow_no_for_both_portals_and_notice(self):
        key = self.make_order()
        self.assertIsInstance(key,int)
        self.assertEqual(self.act("order",ORDER,"erp")["task"],key)
        numbers = set()
        for user in ("review","vendor"):
            listing = self.get("/api/overview", {"slim":"1"},user).get_json()["tasks"]
            detail = self.get(f"/api/tasks/{key}", user=user).get_json()["task"]
            self.assertEqual(len(listing),1)
            for task in (listing[0],detail):
                self.assertEqual(task["id"],key)
                self.assertRegex(task["flow_no"],r"^PN-[0-9]{8}0001$")
                numbers.add(task["flow_no"])
        self.assertEqual(len(numbers),1)
        self.assertFalse(self.get("/api/overview",user="other").get_json()["tasks"])
        with closing(connect(self.database)) as db:
            notice = one(db,"select * from notice where kind='任务下发' and ref=?", str(key))
            _, message = source(db,notice,date.today())
            self.assertIn(f"#{key}。",message)
            self.assertIn(numbers.pop(),message)
