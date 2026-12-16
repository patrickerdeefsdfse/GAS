from contextlib import closing
from datetime import date, datetime, timezone
from unittest.mock import patch
from core import connect, rows
from notification_worker import notice_owners, source
from test_workflows import SUPPLIER, WorkbenchCase


class AnnouncementMailTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        with closing(connect(self.database)) as db, db:
            db.execute("""insert into supplier_master(code,name,address,source,synced_at)
                       values(?,?,'','fixture','') on conflict(code) do nothing""", (SUPPLIER,SUPPLIER))
            db.execute("insert into contact(supplier,email) values(?,?)",(SUPPLIER,"test@example.invalid"))
            db.execute("insert into supplier_role_contact values(?, '环保负责人','manager',?, '')",
                       (SUPPLIER,"TEST@example.invalid"))

    def publish(self, **options):
        fields=dict(title="合成公告",content="合成内容",published=True)
        return self.post("/api/admin/announcement", {**fields, **options}).json["id"]

    def test_publication_snapshot_and_read(self):
        self.publish()
        ident=self.publish(email_suppliers=True)
        self.publish(id=ident,email_suppliers=True)
        with closing(connect(self.database)) as db:
            queued=rows(db,"select * from notice where kind='新公告'")
            self.assertEqual(len(queued),1)
            note=queued[0]
            self.assertEqual(note["ref"],f"{ident}@{SUPPLIER}")
            self.assertEqual(source(db,note,date.today())[0],SUPPLIER)
            notice_owners(db,queued)
            self.assertEqual(note["supplier"],SUPPLIER)
        public=next(a for a in self.get("/api/overview",user="vendor").json["announcements"] if a["id"]==ident)
        self.post("/api/announcements/read",{"id":ident,"revision":public["updated_at"]},"vendor")
        with closing(connect(self.database)) as db:
            self.assertIsNone(source(db,note,date.today()))

    def test_unpublish_disable_and_expire(self):
        ident=self.publish(email_suppliers=True)
        with closing(connect(self.database)) as db,db:
            note=rows(db,"select * from notice where kind='新公告'")[0]
            db.execute("update account set enabled=0 where supplier=?",(SUPPLIER,))
            self.assertIsNone(source(db,note,date.today()))
            db.execute("update account set enabled=1 where supplier=?",(SUPPLIER,))
            db.execute("update announcement set published_at='2020-01-01T00:00:00+00:00' where id=?",(ident,))
            self.assertIsNone(source(db,note,date.today()))
        # An expired item cannot be restored even before the next timer tick.
        for state in (False,True):
            self.post("/api/admin/announcement",dict(id=ident,title="过期",content="过期",published=state),status=400)
        from communications import expire_announcements
        with closing(connect(self.database)) as db,db:
            expire_announcements(db,datetime.now(timezone.utc))
            self.assertEqual(rows(db,"select status from notice where kind='新公告'"),[dict(status="已失效")])
        self.assertEqual(self.get("/api/admin/announcement-archive").json["rows"][0]["reason"],"到期")

    def test_withdraw_and_republish_only_queues_a_fresh_mail_by_explicit_choice(self):
        ident=self.publish(email_suppliers=True)
        def current():
            return self.get("/api/overview",user="vendor").json["announcements"][0]
        stamp=current()["updated_at"]
        with patch("portal.utc_now",return_value=stamp):
            self.publish(id=ident,published=False)
            self.publish(id=ident)
            self.assertNotEqual(stamp,current()["updated_at"])
            with closing(connect(self.database)) as db:
                before=rows(db,"select * from notice where kind='新公告'")
                self.assertEqual([r["status"] for r in before],["已失效"])
                self.assertIsNone(source(db,before[0],date.today()))
            self.publish(id=ident,email_suppliers=True)
            self.publish(id=ident,published=False)
            self.publish(id=ident,email_suppliers=True)
        with closing(connect(self.database)) as db:
            queued=rows(db,"select * from notice where kind='新公告' order by id")
            self.assertEqual([r["status"] for r in queued],["已失效","待投递"])
            previous,fresh=queued
            self.assertNotEqual(previous["ref"],fresh["ref"])
            self.assertIsNone(source(db,previous,date.today()))
            self.assertEqual(source(db,fresh,date.today())[0],SUPPLIER)
            notice_owners(db,queued)
            self.assertEqual([r["supplier"] for r in queued],[SUPPLIER,SUPPLIER])
        self.post("/api/announcements/read",{"id":ident,"revision":stamp},"vendor",409)
        self.post("/api/admin/announcement",dict(id=ident,title="旧窗口",content="测试",published=True,revision=stamp),status=400)
        self.post("/api/announcements/read",{"id":ident,"revision":current()["updated_at"]},"vendor")
        with closing(connect(self.database)) as db:
            self.assertIsNone(source(db,fresh,date.today()))
        self.publish(id=ident,published=False)
        with closing(connect(self.database)) as db:
            self.assertTrue(all(r["status"]=="已失效" for r in rows(db,"select status from notice where kind='新公告'")))
        history=self.get("/api/admin/announcement-archive").json
        self.assertEqual(history["total"],4)
        self.assertEqual(sum(v["read_count"] for v in history["rows"]),1)
