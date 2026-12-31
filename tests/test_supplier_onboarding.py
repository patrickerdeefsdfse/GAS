from contextlib import closing
import secrets
from unittest.mock import patch

from app import account, app_for
from core import business_mail_contacts, connect, one, Problem
from supplier_onboarding import directory, prepare, store_initial
from test_workflows import DatabaseCase, sign_in_fixture


def record(i):
    return dict(code=f"01{i:04d}", name=f"示例公司{i}", row=i+2, person="甲；乙",
                phone="", email=f"for{i}@example.test；team@example.test")


class OnboardingTests(DatabaseCase):
    route="/api/admin/supplier-onboarding"

    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            self.app=app_for(self.database)
        self.app.config["TESTING"]=True
        self.db=connect(self.database)
        self.addCleanup(self.db.close)
        with self.db as db:
            for role in ("reviewer","reader","integration","supplier"):
                account(db,role,secrets.token_urlsafe(24),role,"010001" if role=="supplier" else "")
            for i in range(22):
                db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                              values (?,?,'','ERP','',?)""",
                           (record(i)["code"], "更名" if i==3 else record(i)["name"],int(i!=2)))
            db.execute("insert into gate(supplier,frozen) values ('010004',1)")
            db.execute("insert into contact(supplier,name,email) values ('010001','既有','old@example.test')")
            self.values=prepare(db, [record(i) for i in range(23)],"a"*64)
            self.assertEqual(store_initial(db,self.values,"测试"),23)

    def test_match_page_and_current_status(self):
        with self.db as db:
            summary=directory(db,{})
            self.assertEqual(summary["counts"],dict(matched=19,inactive=1,frozen=1,mismatch=1,missing=1,
                                                     attention=23,email=23))
            self.assertEqual(len(summary["rows"]),20)
            self.assertEqual(len(directory(db,{"page":"2"})["rows"]),3)
            self.assertEqual(directory(db,{"q":"010003"})["rows"][0]["state"],"名称不符")
            self.assertEqual(directory(db,{"state":"missing"})["rows"][0]["source_row"],24)
            self.assertEqual(directory(db,{"q":"%"})["total"],0)
            self.assertIn("邮箱归属待核",summary["rows"][0]["review"])
            self.assertEqual(summary["rows"][0]["people"],"甲；乙")
            db.execute("update supplier_master set active=0 where code='010001'")
            self.assertEqual(directory(db,{"state":"inactive"})["total"],2)
            for args in ({"page":"-1"},{"state":"?"}):
                with self.assertRaises(Problem):
                    directory(db,args)

    def test_supplement_is_visible_without_activating_any_account_or_recipient(self):
        with self.db as db:
            db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                          values('010022','示例公司22','','业务补录','',1)""")
            item,=directory(db,{"q":"010022"})["rows"]
            self.assertEqual((item["state"],item["account_state"]),("已匹配","未创建"))
            self.assertFalse(business_mail_contacts(db,"010022"))
            db.execute("update supplier_master set active=0 where code='010022'")
            self.assertEqual(directory(db,{"q":"010022"})["rows"][0]["state"],"厂商已停用")
            db.execute("update supplier_master set active=1,source='EIP' where code='010022'")
            self.assertEqual(directory(db,{"q":"010022"})["rows"][0]["state"],"缺厂商主档")
            self.assertEqual(one(db,"select count(*) n from notice")["n"],0)

    def test_never_invites_or_changes_contact(self):
        with self.db as db:
            self.assertEqual(store_initial(db,self.values,"测试"),0)
            with self.assertRaises(Problem):
                store_initial(db,self.values[:-1],"测试")
            with self.assertRaises(Problem):
                prepare(db,[record(0),record(0)],"a"*64)
            self.assertEqual(business_mail_contacts(db,"010001"),[dict(email="old@example.test",enabled=1)])
            self.assertFalse(business_mail_contacts(db,"010002"))
            for tbl,n in (("notice",0),("supplier_recovery_mailbox",0),("contact",1),("account",4),("task",0)):
                self.assertEqual(one(db,"select count(*) n from "+tbl)["n"],n)

    def test_restricted_read(self):
        for role in ("reviewer","reader","integration","supplier"):
            client=self.app.test_client()
            sign_in_fixture(client,self.database,role)
            response=client.get(self.route+"?q=010002")
            if role=="reviewer":
                self.assertEqual(response.status_code,200)
                self.assertIn("no-store",response.headers.get("Cache-Control",""))
                self.assertEqual(response.get_json()["rows"][0]["emails"],record(2)["email"])
            else:
                self.assertIn(response.status_code,(401,403))
                self.assertNotIn(b"@example.test",response.data)
