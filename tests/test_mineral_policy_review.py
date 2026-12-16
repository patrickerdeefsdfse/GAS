"""A mapping edit must not silently accept a newly unlisted smelter."""
from contextlib import closing
from unittest.mock import patch

from app import account, app_for
from core import connect, js, one
from mineral_survey import DEFAULT_MAP, _eval, _plan_scope
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


class MineralPolicyReviewTests(DatabaseCase):
    plan = "采购团队将替换未收录冶炼厂，完成来源核查后提交更新的调查表。"
    base = "/api/minerals"

    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            self.app = app_for(self.database)
        self.staff,self.vendor = self.app.test_client(),self.app.test_client()
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_master(code,name,source,address,synced_at) values('QA-A','QA','ERP','','')")
            for user,role,supplier in (("review","reviewer",""),("QA-A","supplier","QA-A")):
                account(db,user,"SYNTHETIC-passphrase-67",role,supplier)
            db.execute("insert into mineral_blob(sha,data) values('fixture',?)",(b"fixture",))
            ref=js([dict(cid="CID000001",status="Conformant")])
            db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,evaluated)
                          values('rmap',null,'','RMAP','v1','list.xlsx','fixture','2026-01-01',1,?)""",(ref,))
        sign_in_fixture(self.staff,self.database,"review")
        sign_in_fixture(self.vendor,self.database,"QA-A")

    def task(self,ident,day,*,plan=False):
        date="2026-01-"+day
        declared=[dict(cid="CID000001",name="QA-one",metal="Gold",status="",country="CN")]
        if plan:
            declared.append(dict(declared[0],cid="CID000002",name="QA-two"))
        with closing(connect(self.database)) as db,db:
            db.execute("""insert into mineral_task(id,supplier,title,year,requirements,due,state,created,creator,updated)
                values(?,'QA-A','QA',2026,'','2099-01-01','COMPLETE',?,'review',?)""",(ident,date,date))
            db.execute("insert into mineral_factory(task,name) values(?,'QA-factory')",(ident,))
            for kind in ("CMRT","EMRT"):
                entries=_eval(declared,kind,{"CID000001":"Conformant"},"v1",DEFAULT_MAP)
                scope=_plan_scope(entries)
                text=self.plan if scope else ""
                due="2099-01-01" if scope else ""
                db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,
                    submitted,evaluated,list_version,removal_plan,submitted_plan,plan_due,submitted_due,plan_scope)
                    values(?,?,'QA-factory',?,'1','sheet.xlsx','fixture',?,1,1,?,'v1',?,?,?,?,?)""",
                    (ident+kind,ident,kind,date,js(entries),text,text,due,due,scope))
        return self.base+"/tasks/"+ident

    def change(self):
        policy={"mapping":{**DEFAULT_MAP,"Conformant":"unlisted"},"exception_enabled":False}
        result=self.staff.post(self.base+"/policy",headers=HEADERS,json=policy)
        self.assertEqual(result.status_code,200,result.data)
        return result.json["impact"]

    def test_only_latest_closed_task_needs_manual_review_and_no_mail_until_return(self):
        earlier=self.task("old","01")
        path=self.task("new","02")
        self.assertEqual(self.change()["reports"],1)
        self.assertEqual(self.change()["reports"],0)
        old=self.staff.get(earlier).json
        self.assertEqual(old["state"],"COMPLETE")
        self.assertFalse(old["needs_plan"])
        task=self.staff.get(path).json
        self.assertEqual(task["state"],"SUBMITTED")
        self.assertTrue(task["needs_plan"])
        action=path+"/decision"
        refused=self.staff.post(action,headers=HEADERS,json={"action":"approve"})
        self.assertEqual(refused.status_code,400)
        self.assertIn("移除计划",refused.json["error"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from notice")["n"],0)
        self.assertEqual(self.staff.post(action,headers=HEADERS,json={"action":"return","note":"补交计划"}).status_code,200)
        self.assertEqual(self.vendor.post(action,headers=HEADERS,json={"action":"submit"}).status_code,400)
        cmrt=next(r for r in self.vendor.get(path).json["factories"][0]["reports"] if r["kind"]=="CMRT")
        saved=self.vendor.post(path+"/removal-plan",headers=HEADERS,json={
            "file_id":cmrt["id"],"unlisted_scope":cmrt["unlisted_scope"],"plan":self.plan,"plan_due":"2099-01-01"})
        self.assertEqual(saved.status_code,200,saved.data)
        self.assertEqual(self.vendor.post(action,headers=HEADERS,json={"action":"submit"}).status_code,200)
        self.assertEqual(self.staff.post(action,headers=HEADERS,json={"action":"approve"}).status_code,200)

    def test_scope_change_keeps_old_plan_visible_but_not_valid_for_new_cid(self):
        path=self.task("planned","02",plan=True)
        self.assertFalse(self.staff.get(path).json["needs_plan"])
        self.change()
        task=self.staff.get(path).json
        self.assertEqual(task["state"],"SUBMITTED")
        cmrt=next(r for r in task["factories"][0]["reports"] if r["kind"]=="CMRT")
        self.assertTrue(cmrt["needs_plan"])
        self.assertEqual(cmrt["removal_plan"],self.plan)
        self.assertEqual(cmrt["plan_due"],"2099-01-01")
        self.assertNotIn("plan_scope",cmrt)
