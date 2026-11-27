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
