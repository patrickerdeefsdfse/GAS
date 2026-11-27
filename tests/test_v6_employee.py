import io
from contextlib import closing
from datetime import date
from openpyxl import load_workbook

from core import connect
from test_workflows import WorkbenchCase,ITEM,RELATION


class EmployeeImprovementsTest(WorkbenchCase):
    def test_pcn_reassessment_requires_current_sources_and_customers(self):
        self.make_order()
        form=dict(kind="原材料变更",item=ITEM,reason="测试影响范围复核",effective=date.today().isoformat(),customer_plan="评估后登记")
        ident=self.post("/api/pcn/create",form,"vendor").get_json()["id"]
        read_impact=lambda:self.get("/api/pcn/"+ident+"/impact").get_json()
        previous=read_impact()
        args=dict(id=ident,note="重新核对客户及有效供货来源",customers=["手工增加的客户"])
        self.post("/api/pcn/assess",{**args,"expected_scope":previous})
        self.act("relation",{**RELATION,"active":True,"mpn":"NEW-MPN"},"erp")
        current=read_impact()
        self.assertNotEqual(current["sources"],previous["sources"])
        self.post("/api/pcn/assess",{**args,"expected_scope":previous},status=400)
        self.post("/api/pcn/issue",{"id":ident},status=400)
        self.post("/api/pcn/assess",{**args,"expected_scope":current})
        record=self.get("/api/pcn").get_json()["records"][0]
        self.assertEqual(record["assessment"]["added_customers"],args["customers"])
        self.post("/api/pcn/issue",{"id":ident})
        self.assertEqual(len(self.get("/api/pcn").get_json()["records"][0]["tasks"]),2)

    def test_pcn_impact_task_and_notification_closure(self):
        self.make_order()
        form=dict(kind="原材料变更",item=ITEM,reason="测试原材料变更",effective=date.today().isoformat(),customer_plan="须通知项目客户")
        self.post("/api/pcn/create",form,"other",400)
        ident=self.post("/api/pcn/create",form,"vendor").get_json()["id"]
        self.assertEqual(self.get("/api/pcn",user="other").get_json()["records"],[])
        self.get("/api/pcn/"+ident+"/impact",user="vendor",status=403)
        self.assertEqual(self.get("/api/pcn/"+ident+"/impact").get_json()["items"],[ITEM])
        args={"id":ident}
        self.post("/api/pcn/issue",args,status=400)
        self.post("/api/pcn/assess",{**args,"note":"核实所有关联来源","customers":["合成客户"]})
        self.post("/api/pcn/issue",args)
        self.post("/api/pcn/issue",args,status=400)
        rec=self.get("/api/pcn").get_json()["records"][0]
        self.assertEqual(len(rec["tasks"]),1)
        self.post("/api/pcn/close",args,status=400)
        with closing(connect(self.database)) as db,db:
            db.execute("update task set state='CLOSED' where id=?",(rec["tasks"][0],))
        self.post("/api/pcn/close",args,status=400)
        self.post("/api/pcn/notify",{**args,"customer":"合成客户","reference":"合成通知编号"})
        self.post("/api/pcn/close",args)
        self.assertEqual(self.get("/api/pcn").get_json()["records"][0]["state"],"已关闭")

    def test_three_presets_trial_and_publish_stale_fields(self):
        presets=self.get("/api/templates/presets").get_json()["presets"]
        self.assertEqual(len(presets),3)
        self.get("/api/templates/presets",user="vendor",status=403)
        for key,preset in presets.items():
            form=dict(preset=key,version="V1",customer="测试-"+key,mapping=preset["mapping"],surveys=preset["surveys"])
            self.act("template",form,status=400)
            self.post("/api/templates/trial",{**form,"mapping":{"料号":"item"}},status=400)
            preview=self.post("/api/templates/trial",form).get_json()
            self.assertEqual(preview["coverage"],100)
            file=self.get("/api/templates/trial-file",{"customer":form["customer"],"version":"V1"})
            book=load_workbook(io.BytesIO(file.data),read_only=True)
            self.assertEqual(list(next(book.active.values)),preview["columns"])
            book.close()
            self.act("template",{**form,"mapping":{**form["mapping"],"额外字段":"project"}},status=400)
            self.act("template",form)
            self.act("template",form,status=400)

    def test_audit_shanghai_midnight_search_actor_and_export(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into employee_display(account_name,display_name) values(?,?)",("review","审核甲"))
            db.execute("insert into audit(created,actor,action,detail) values(?,?,?,?)",("2026-11-22 16:15:00+00","review","approve","{}"))
        params={"actor":"审核甲","action":"审核通过","start":"2026-11-23","end":"2026-11-23"}
        record=self.get("/api/audit-register",params).get_json()["records"][0]
        self.assertEqual((record["created"],record["actor"],record["action"]),("2026-11-23 00:15","审核甲（review）","审核通过"))
        file=self.get("/api/audit-register",{**params,"export":"1"})
        book=load_workbook(io.BytesIO(file.data),read_only=True)
        self.assertEqual(list(book.active.values)[1][-2:],("审核甲（review）","审核通过"))
        book.close()
        self.get("/api/audit-register",params,"vendor",403)

    def test_account_maintenance_audits_use_searchable_chinese_labels(self):
        actions={"add-user":"创建账号","enable":"启用账号","set-password":"重置账号密码"}
        with closing(connect(self.database)) as db,db:
            for key in actions:
                db.execute("insert into audit(actor,action,detail) values(?,?,?)",("服务器账号管理",key,"{}"))
        for label in actions.values():
            records=self.get("/api/audit-register",{"actor":"服务器账号管理","action":label}).get_json()["records"]
            self.assertEqual([record["action"] for record in records],[label])
