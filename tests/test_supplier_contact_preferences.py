"""Contact preferences work with old address books and already queued mail."""
from contextlib import closing
from datetime import datetime,timezone
from unittest.mock import Mock

from communications import SUPPLIER_ROLES
from core import connect,one,rows,task_new
from notification_worker import run_once
from test_workflows import SUPPLIER,WorkbenchCase


class SupplierContactPreferenceTests(WorkbenchCase):
    endpoint="/api/supplier/contact-preference"
    person={"name":"合成联系人","email":"team@example.test","phone":"13800000001"}

    def ordinary(self, **changes):
        self.act("contact",{**self.person,"supplier":SUPPLIER,"job":"采购",**changes},"vendor")
        return self.get("/api/overview",user="vendor").json["contacts"][0]

    def role(self,role,**changes):
        self.post("/api/supplier/role-contact",{"role":role,**self.person,**changes},"vendor")

    def test_shared_team_mailbox_keeps_people_and_notifies_once(self):
        from core import notify
        first=self.ordinary(remark="保留",mail_enabled=False)
        payload={**self.person,"supplier":SUPPLIER,"job":"环保","name":"另一联系人","mail_enabled":True}
        self.act("contact",{**payload,"email":"another@example.test"},"vendor")
        contacts=self.get("/api/overview",user="vendor").json["contacts"]
        second=next(c["id"] for c in contacts if c["id"]!=first["id"])
        self.act("contact",{**payload,"id":second},"vendor")
        self.act("contact",{**payload,"id":second,"remark":"已核实"},"vendor")
        duplicate=self.act("contact",{**payload,"email":" TEAM@example.test "},"vendor",400)
        self.assertIn("完全相同",duplicate["error"])
        self.act("contact",{**payload,"id":first["id"]},"vendor",400)
        self.act("contact",{**payload,"id":second},"other",400)
        self.act("contact",{**payload,"name":"第三人"},"vendor")
        self.role("环保负责人")
        with closing(connect(self.database)) as db,db:
            notify(db,"任务下发","shared",SUPPLIER)
            self.assertEqual(one(db,"select count(*) n from notice where ref='shared'")["n"],1)
            self.assertEqual(one(db,"select count(*) n from contact where supplier=?",SUPPLIER)["n"],3)
            self.assertEqual(one(db,"select mail_enabled,remark from contact_preference where contact_id=?",
                                 first["id"]),dict(mail_enabled=0,remark="保留"))

    def test_migration_preserves_existing_ids_and_preferences(self):
        from database import initialize, postgres
        first=self.ordinary(remark="保留",mail_enabled=False)
        with closing(connect(self.database)) as db,db:
            db.execute("delete from workbench_migration where name='contact_person_mailbox_v1'")
            db.execute("drop index contact_person_mailbox")
            if postgres(self.database):
                db.execute("alter table contact add constraint contact_supplier_email_key unique(supplier,email)")
            else:
                db.execute("create unique index contact_supplier_email_key on contact(supplier,email)")
        initialize(self.database)
        initialize(self.database)
        with closing(connect(self.database)) as db,db:
            self.assertEqual(one(db,"select mail_enabled,remark from contact_preference where contact_id=?",
                                 first["id"]),dict(mail_enabled=0,remark="保留"))
        self.ordinary(name="同部门同事")

    def test_supplier_phone_and_mail_formats_for_both_contact_endpoints(self):
        for phone in ("138 0000 0001","0755-12345678 转 123","010-12345678-123","（021）12345678",
                      "+86 755 12345678 ext. 789","0086-13800000001","+1 (415) 555-0139","555-0139"):
            with self.subTest(phone=phone):
                self.role("环保负责人",phone=phone,email="qa.team+vendor@lab.example.test")
        entry=self.ordinary(phone="+44 20 7946 0123 x31")
        for change in ({"phone":"123"},{"phone":"12345678901"},{"phone":"abc555-1234"},
                       {"phone":"1380000000"},{"phone":"0700-abcde"},{"phone":"13800000000#abc"},
                       {"email":"qa..team@example.test"},{"email":"qa@-example.com"},
                       {"email":"qa@example"},{"email":"qa@ex.123"},{"email":"a@b.com;x@y.com"}):
            with self.subTest(field=change):
                self.post("/api/supplier/role-contact",{**self.person,"role":"环保负责人",**change},"vendor",400)
                self.act("contact",{**entry,**change},"vendor",400)
        saved=self.get("/api/overview",user="vendor").json
        self.assertEqual(saved["contacts"][0]["phone"],entry["phone"])
        self.assertEqual(saved["role_contacts"][0]["email"],"qa.team+vendor@lab.example.test")

    def test_bad_legacy_number_requires_correction_before_confirming(self):
        for role in SUPPLIER_ROLES:
            self.role(role)
        with closing(connect(self.database)) as db,db:
            db.execute("update supplier_role_contact set phone='123' where supplier=? and role='业务负责人'",(SUPPLIER,))
        overview=self.get("/api/overview",user="vendor").json
        self.assertEqual(overview["contact_confirmation"]["missing_roles"],["业务负责人"])
        self.assertEqual(len(overview["role_contacts"]),3)
        self.post("/api/supplier/contact-confirmation",{},"vendor",400)
        self.role("业务负责人",phone="0755-12345678 分机 126")
        self.assertFalse(self.post("/api/supplier/contact-confirmation",{},"vendor").json["due"])

    def test_old_contacts_default_separate_edit_and_bound_supplier(self):
        ordinary=self.ordinary()
        self.assertEqual((ordinary["gender"],ordinary["remark"],ordinary["mail_enabled"]),("","",True))
        for role in SUPPLIER_ROLES:
            self.role(role)
        known=self.get("/api/overview",user="vendor").json["role_contacts"]
        self.assertEqual({r["role"]:r["mail_enabled"] for r in known},
                         {"环保负责人":True,"业务负责人":False,"公司负责人":False})
        self.ordinary(id=ordinary["id"],remark="旧件复核",gender="女",mail_enabled=False)
        self.role("公司负责人",gender="男",remark="负责工厂",mail_enabled=True)
        self.role("公司负责人",name="新姓名")
        self.post(self.endpoint,{"id":ordinary["id"],"mail_enabled":True},"vendor")
        self.post(self.endpoint,{"role":"公司负责人","mail_enabled":False},"vendor")
        current=self.get("/api/overview",user="vendor").json
        entry=current["contacts"][0]
        lead=next(r for r in current["role_contacts"] if r["role"]=="公司负责人")
        self.assertEqual((entry["gender"],entry["remark"],entry["mail_enabled"]),("女","旧件复核",True))
        self.assertEqual((lead["name"],lead["gender"],lead["remark"],lead["mail_enabled"]),("新姓名","男","负责工厂",False))
        self.post(self.endpoint,{"id":entry["id"],"mail_enabled":False},"other",400)
        self.post(self.endpoint,{"id":entry["id"],"mail_enabled":False},"review",403)
        self.post(self.endpoint,{"role":"业务负责人","mail_enabled":"false"},"vendor",400)
        self.post(self.endpoint,{"role":"业务负责人","mail_enabled":False,"remark":"另改内容"},"vendor",400)
        self.post("/api/supplier/role-contact",{"role":"环保负责人",**self.person,"remark":"a"*501},"vendor",400)
        self.act("remove_contact",{"id":entry["id"],"supplier":SUPPLIER},"vendor")
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from contact_preference")["n"],0)

    def test_pending_notices_respect_role_switches_and_deduplicate(self):
        ordinary=self.ordinary()
        self.role("环保负责人",email="TEAM@example.test")
        self.role("业务负责人",email="orders@example.test")
        self.role("公司负责人",email="director@example.test")
        with closing(connect(self.database)) as db,db:
            db.execute("insert into item values('QA-MAIL','合成')")
            task_new(db,"QA-MAIL",SUPPLIER,"首次认证","",{})
            self.assertEqual(len(rows(db,"select * from notice where kind='任务下发'")),1)
        self.post(self.endpoint,{"id":ordinary["id"],"mail_enabled":False},"vendor")
        self.post(self.endpoint,{"role":"业务负责人","mail_enabled":True},"vendor")
        send=Mock()
        with closing(connect(self.database)) as db:
            run_once(db,send)
            run_once(db,send)
        self.assertCountEqual([call.args[0]["recipient"].lower() for call in send.call_args_list],
                              ["orders@example.test","team@example.test"])
        self.post(self.endpoint,{"role":"业务负责人","mail_enabled":False},"vendor")
        self.post(self.endpoint,{"role":"环保负责人","mail_enabled":False},"vendor")
        with closing(connect(self.database)) as db,db:
            key=task_new(db,"QA-MAIL",SUPPLIER,"首次认证","",{})
            row=one(db,"select recipient,status from notice where kind='任务下发' and ref=?",str(key))
            self.assertEqual(row,{"recipient":"","status":"已关闭邮件推送"})
        send.reset_mock()
        with closing(connect(self.database)) as db:
            run_once(db,send)
            send.assert_not_called()
        self.post(self.endpoint,{"role":"公司负责人","mail_enabled":True},"vendor")
        with closing(connect(self.database)) as db:
            run_once(db,send)
            run_once(db,send)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0]["recipient"],"director@example.test")

    def test_first_login_policy_tracks_account_when_supplier_code_is_different(self):
        with closing(connect(self.database)) as db,db:
            db.execute("""insert into supplier_password_policy(name,changed_at,first_contacts) values(?,?,1)
                on conflict(name) do update set first_contacts=1""",
                       ("vendor",int(datetime.now(timezone.utc).timestamp())))
        self.assertTrue(self.get("/api/overview",user="vendor").json["contact_confirmation"]["first_required"])
        self.post("/api/supplier/contact-confirmation",{},"vendor",400)
        for role in SUPPLIER_ROLES:
            self.role(role)
        self.assertFalse(self.post("/api/supplier/contact-confirmation",{},"vendor").json["first_required"])
