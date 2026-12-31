"""Regression coverage for the November 23 V7 workflow and account feedback."""
import os
import json
import secrets
from contextlib import closing
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from app import account, app_for
from core import connect, one, task_new
from test_workflows import DatabaseCase, HEADERS, ITEM, MATERIAL, RELATION, SUPPLIER, WorkbenchCase, sign_in_fixture


class MaterialReviewTest(WorkbenchCase):
    def test_per_material_decision_binds_review_and_certification_snapshot(self):
        task=self.setup_material()
        self.publish()
        self.act("link",self.link(),"vendor")
        self.standard()
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(task)
        self.post("/api/action/task_submit",{"task_id":task},"vendor")
        stage=self.post("/api/reviews/start",{"task_id":task}).json
        path=f"/api/tasks/{task}/material-checks"
        self.get(path,user="vendor",status=403)
        unchecked=self.get(path).json
        self.assertEqual(unchecked["verdict"],"PENDING")
        self.assertIn("逐项确认",self.act("close",{"task":task},status=400)["error"])
        card=unchecked["materials"][0]
        self.assertEqual((card["material"],card["readings"]["Pb"],len(card["readings"]),card["report_state"]),
                         (MATERIAL,300,10,"有效"))
        form={"material":MATERIAL,"expected_round":stage["round_token"],"basis":card["basis"],"decision":"需补正","note":"请核对样品"}
        self.post(path,{**form,"basis":"old"},status=400)
        self.assertEqual(self.post(path,form).json["verdict"],"PENDING")
        self.act("close",{"task":task},status=400)
        self.assertEqual(self.post(path,{**form,"decision":"确认","note":"已核对"}).json["verdict"],"PASS")
        self.act("close",{"task":task})
        self.standard(limit=10,version="NEW")
        result=self.get(path).json
        self.assertTrue(result["snapshot"])
        self.assertEqual(result["materials"][0]["manual"]["note"],"已核对")
        self.assertEqual(result["verdict"],"PASS")

    def test_snapshot_uses_only_an_unambiguous_active_erp_source(self):
        order=self.make_order()
        tasks=lambda db,ident:one(db,"select mpn,brand from task where id=?",ident)
        with closing(connect(self.database)) as db,db:
            kind=one(db,"select kind from task where id=?",order)["kind"]
            first=task_new(db,ITEM,SUPPLIER,kind,"test",{})
            original=tasks(db,first)
        self.assertEqual(original,{key:RELATION[key] for key in ("mpn","brand")})
        self.act("relation",{**RELATION,"mpn":"ANOTHER","active":True},"erp")
        with closing(connect(self.database)) as db,db:
            second=task_new(db,ITEM,SUPPLIER,kind,"test",{})
            self.assertEqual(tasks(db,first),original)
            self.assertEqual(tasks(db,second),{"mpn":None,"brand":None})
        notice=next(n for n in self.get("/api/overview").json["notices"] if str(n["ref"])==str(first))
        self.assertEqual(notice["supplier"],SUPPLIER)

    def test_closed_non_reusable_review_keeps_material_checks_and_positions(self):
        task=self.setup_material()
        self.publish()
        self.act("link",self.link(weight=4,unit="mg"),"vendor")
        self.standard()
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(task)
        self.act("task_submit",{"task_id":task},"vendor")
        self.confirm_task_materials(task)
        with closing(connect(self.database)) as db,db:
            db.execute("update task set mpn='unmatched historical MPN' where id=?",(task,))
        self.assertFalse(self.act("close",{"task":task})["reusable"])
        self.standard(limit=10,version="CHANGED")
        history=self.get(f"/api/tasks/{task}/material-checks").json
        self.assertTrue(history["snapshot"])
        self.assertEqual((history["verdict"],history["materials"][0]["manual"]["decision"]),("PASS","确认"))
        with closing(connect(self.database)) as db:
            saved=one(db,"select structure,closed_at from task_final_material_checks where task_id=?",task)
        position,=json.loads(saved["structure"])
        self.assertEqual((position["material"],position["supplier"],position["weight"],position["unit"]),
                         (MATERIAL,SUPPLIER,4,"mg"))
        self.assertTrue(saved["closed_at"].endswith("+00:00"))


class SupplierAccountTest(DatabaseCase):
    def test_invitation_first_contacts_expiry_and_mail_health(self):
        super_secret=secrets.token_urlsafe(24)
        with patch.dict(os.environ,{"ENV_AUTH_MODE":"iam_supplier","ENV_HTTPS":"0"}):
            app=app_for(self.database)
        with closing(connect(self.database)) as db,db:
            account(db,"iam:qa",super_secret,"reviewer")
            db.execute("insert into employee_administrator(account_name) values(?)",("iam:qa",))
            account(db,"iam:qa-reviewer",super_secret,"reviewer")
            db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                          values('QA-V7','QA Vendor','','test','2026-01-01',1)""")
        admin,vendor=app.test_client(),app.test_client()
        sign_in_fixture(admin,self.database,"iam:qa")
        def send(client,path,payload,code=200):
            result=client.post(path,json=payload,headers=HEADERS)
            self.assertEqual(result.status_code,code,result.json)
            return result.json
        code="QA-V7"
        profile={"supplier":code,"enabled":True,"recovery_email":"test@example.invalid","email_activation":True}
        reviewer=app.test_client()
        sign_in_fixture(reviewer,self.database,"iam:qa-reviewer")
        send(reviewer,"/api/admin/supplier_account",profile,403)
        send(admin,"/api/admin/supplier_account",{**profile,"password":super_secret},400)
        send(admin,"/api/admin/supplier_account",profile)
        mail=[]
        with patch.dict(os.environ,{"ENV_SMTP_HOST":"test","ENV_SMTP_FROM":"sender@example.invalid"}),patch(
                "supplier_access.SmtpSender",return_value=mail.append),patch("notification_worker.SmtpSender.check") as check:
            send(reviewer,"/api/admin/mail-check",{},403)
            send(reviewer,"/api/admin/supplier-invite",{"supplier":code},403)
            check.assert_not_called()
            self.assertEqual(mail,[])
            self.assertEqual(send(admin,"/api/admin/mail-check",{}),{"ok":True})
            check.assert_called_once()
            self.assertEqual(send(admin,"/api/admin/supplier-invite",{"supplier":code}),
                             {"sent":True,"purpose":"activate","expires_in":30*86400})
        url=urlsplit(next(line for line in mail[0]["body"].splitlines() if line.startswith("https://") and "/#" in line))
        self.assertEqual((url.scheme,url.netloc,url.path,url.query),("https","gpm.megmeet.com:7442","/",""))
        link=parse_qs(url.fragment)
        fresh=secrets.token_urlsafe(24)
        verify={"name":code,"challenge":link["challenge"][0],"link_token":link["link_token"][0],"password":fresh}
        send(vendor,"/api/supplier-access/verify",verify)
        send(vendor,"/api/supplier-access/verify",verify,400)
        login={"name":code,"password":fresh,"entry":"supplier"}
        send(vendor,"/api/login",login)
        send(vendor,"/api/learning/attend",{},403)
        for role in ("环保负责人","业务负责人","公司负责人"):
            send(vendor,"/api/supplier/role-contact",dict(role=role,name="Test",email="qa@example.invalid",phone="555-1234"))
        result=send(vendor,"/api/supplier/contact-confirmation",{})
        self.assertFalse(result["first_required"])
        self.assertEqual((result["actor"],result["peer"]),(code,"127.0.0.1"))
        send(vendor,"/api/learning/attend",{})
        with closing(connect(self.database)) as db,db:
            db.execute("update supplier_password_policy set changed_at=1 where name=?",(code,))
        self.assertEqual(vendor.get("/api/overview").status_code,401)
        send(vendor,"/api/login",login,428)
        send(vendor,"/api/login",{**login,"new_password":secrets.token_urlsafe(24)})
        self.assertEqual(vendor.get("/api/overview").status_code,200)
