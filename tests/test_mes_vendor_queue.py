"""Only the scheduled worker may update the timer state."""
from contextlib import closing
from datetime import datetime,timedelta
from test_workflows import DatabaseCase
from core import initialize,connect,one
from history import utc_now
from mes_vendor_sync import due_suppliers, run
from mes_vendor_reader import VendorReadError,VendorSnapshot


class VendorQueue(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=self.enterContext(closing(connect(self.database)))
        with self.db:
            for code,name in [('310023','间采'),('902762','蓝色河谷'),('900231','费用'),
                              ('0012','李四'),('0013','机电公司'),('530224','测试公司')]:
                self.db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                    values(?,?,'','ERP',?,1)""",(code,name,utc_now()))

    def test_queue_and_retries(self):
        db=self.db
        self.assertEqual(due_suppliers(db),['0013','530224','902762'])
        db.rollback()
        def read(code):
            return VendorSnapshot(code,0,{},"test")
        self.assertEqual(run(db,reader=read)["success"],3)
        self.assertFalse(one(db,"select * from mes_vendor_sync_state"))
        db.rollback()
        self.assertEqual(run(db,reader=read,apply=True)["success"],3)
        self.assertEqual(due_suppliers(db),[])
        self.assertEqual(len(due_suppliers(db,now=datetime.fromisoformat(utc_now())+timedelta(hours=25))),3)
        db.rollback()
        def fail(code):
            raise VendorReadError("temporary upstream failure")
        self.assertEqual(run(db,reader=fail,apply=True,requested=['530224','530224'])["failed"],1)
        previous=one(db,"select * from mes_vendor_sync_state where supplier='530224'")
        self.assertTrue(previous["success_at"])
        self.assertNotIn("upstream",previous["message"])
        self.assertFalse(due_suppliers(db))
        self.assertEqual(due_suppliers(db,now=datetime.fromisoformat(utc_now())+timedelta(minutes=61)),["530224"])
        db.rollback()
        with self.assertRaises(VendorReadError):
            run(db,reader=read,apply=True,requested=['310023'])
