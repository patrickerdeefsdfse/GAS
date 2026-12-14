from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime,timezone
from threading import Barrier

from core import Problem
from database import connect,initialize
from material_number import next_material_number
from test_workflows import DatabaseCase,WorkbenchCase


class AllocationTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)

    def test_day_rollover_legacy_collision_capacity_and_rollback(self):
        before=datetime(2027,1,8,15,59,59,tzinfo=timezone.utc)
        after=datetime(2027,1,8,16,0,tzinfo=timezone.utc)
        with closing(connect(self.database)) as db:
            db.execute("begin immediate")
            db.execute("insert into material(id) values('MAT-202701080021'),('MAT-2027010800AZ')")
            self.assertEqual(next_material_number(db,before),"MAT-202701080022")
            db.commit()
            db.execute("begin immediate")
            self.assertEqual(next_material_number(db,after),"MAT-202701090001")
            db.rollback()
            db.execute("begin immediate")
            self.assertEqual(next_material_number(db,after),"MAT-202701090001")
            db.execute("update material_daily_counter set last_number=9998 where business_day='20270109'")
            self.assertEqual(next_material_number(db,after),"MAT-202701099999")
            with self.assertRaisesRegex(Problem,"9999"):
                next_material_number(db,after)
            db.commit()

    def test_concurrent_allocations_are_global_and_unique(self):
        instant=datetime(2027,1,8,12,tzinfo=timezone.utc)
        barrier=Barrier(6)
        def save(i):
            with closing(connect(self.database)) as db:
                barrier.wait(timeout=15)
                # Independent connections exercise the counter's own row lock.
                cur=next_material_number(db,instant)
                db.execute("insert into material(id,supplier) values(?,?)",(cur,str(i%2)))
                db.commit()
                return cur
        with ThreadPoolExecutor(max_workers=6) as workers:
            found=list(workers.map(save,range(6)))
        self.assertEqual(sorted(found),[f"MAT-20270108{i:04d}" for i in range(1,7)])


class MaterialEntryTests(WorkbenchCase):
    def test_new_edit_delete_resave_and_employee_share_the_sequence(self):
        def create(who,key,**fields):
            return self.act("material_packet",{"request_id":key,"material":"","components":[],"reports":[],
                "name":"合成材料","model":"M1","class":"塑胶","maker":"合成厂家",**fields},who)
        first=create("vendor","one")
        second=create("other","two")
        self.assertEqual(first,create("vendor","one"))
        self.assertEqual(create("vendor","edit",material=first["material"])["material"],first["material"])
        self.act("delete_material",{"material":first["material"],"revision":1},"vendor")
        third=create("review","three",supplier="合成供应商 B")
        self.assertEqual([int(r["material"][-4:]) for r in (first,second,third)],[1,2,3])
        reserved=third["material"][:-4]+"0111"
        self.act("material",{"material":reserved,"supplier":"合成供应商 B","name":"n","model":"m","class":"塑胶","maker":"f"},"other",400)
