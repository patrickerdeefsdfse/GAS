import json
from contextlib import closing
from datetime import date, timedelta

from core import connect, rule_detail
from delivery import test_values_text as result_text
from test_workflows import CAS, ITEM, MATERIAL, ORDER, RELATION, SUPPLIER, WorkbenchCase
from a17_policy import company_standard
from reports import ROHS_KEYS


class SupplierMaterialChanges(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.task=self.setup_material()

    def material(self, code, color="", category="metal"):
        self.act("material", {"material":code,"supplier":SUPPLIER,"name":"同名均质","model":"同型号",
                              "maker":"测试","color":color,"class":category},"vendor")

    def positions(self):
        with closing(connect(self.database)) as db:
            return [tuple(row[k] for k in ("item","material","path","weight","unit","quantity"))
                    for row in db.execute("select * from link order by id")]

    def test_batch_replay_copy_and_partial_failure_are_atomic(self):
        self.material(MATERIAL,"黑色")
        self.material("M2","白色")
        entries=[{"material":mid,"path":[{"name":"芯片","qty":1}],"weight":i+1,"unit":"g"}
                 for i,mid in enumerate((MATERIAL,"M2"))]
        batch={"tasks":[self.task],"entries":entries}
        self.act("batch_link",{**batch,"entries":[entries[0],{**entries[1],"weight":0}]},"vendor",400)
        self.assertEqual(self.positions(),[])
        self.act("batch_link",batch,"other",400)
        self.act("batch_link",batch,"vendor")
        self.act("batch_link",batch,"vendor")
        initial=self.positions()
        self.assertEqual(len(initial),2)
        self.act("batch_link",{**batch,"entries":[{**entries[0],"weight":9}]},"vendor",400)
        item="同系列第二料"
        self.act("item",{"item":item,"description":"同系列料号"},"erp")
        self.act("relation",{**RELATION,"item":item,"active":True},"erp")
        task=self.act("order",{**ORDER,"item":item,"event_id":"2","order_no":"PO-2"},"erp")["task"]
        self.act("receive",{"task":task},"vendor")
        self.act("batch_link",{"tasks":[task],"source_item":ITEM},"vendor")
        self.assertEqual(self.positions()[2:],[(item,*r[1:]) for r in initial])
        third="系列第三料"
        self.act("item",{"item":third,"description":"同系列第三型号"},"erp")
        self.act("relation",{**RELATION,"item":third,"active":True},"erp")
        third_task=self.act("order",{**ORDER,"item":third,"event_id":"3","order_no":"PO-3"},"erp")["task"]
        self.act("receive",{"task":third_task},"vendor")
        result=self.act("batch_link",{"tasks":[task,third_task],"source_item":ITEM},"vendor")
        self.assertEqual(result["positions"],4)
        self.assertEqual(self.positions()[4:],[(third,*r[1:]) for r in initial])
        overview=self.get("/api/overview",user="vendor").json
        self.assertEqual({m["color"] for m in overview["materials"]},{"黑色","白色"})

    def test_copy_from_closed_task_uses_its_frozen_structure(self):
        self.publish()
        self.standard()
        source=self.link(path=[{"name":"历史部件","qty":3}],weight=4,quantity=2)
        link=self.act("link",source,"vendor")["link_id"]
        self.act("close",{"task":self.task})
        row=next(r for r in self.get("/api/overview",user="vendor").json["tasks"] if r["id"]==self.task)
        self.assertTrue(row["structure_approved_at"])
        self.act("link",{**source,"weight":24,"link_id":link})
        target="HISTORY-COPY-TEST"
        self.act("item",{"item":target,"description":"历史复制测试"},"erp")
        self.act("relation",{**RELATION,"item":target,"active":True},"erp")
        task=self.act("order",{**ORDER,"item":target,"event_id":"COPY-2","order_no":"COPY-2"},"erp")["task"]
        self.act("receive",{"task":task},"vendor")
        request={"tasks":[task],"source_task":self.task}
        self.act("batch_link",request,"other",400)
        self.act("batch_link",{**request,"source_task":task},"vendor",400)
        self.act("batch_link",request,"vendor")
        self.act("batch_link",request,"vendor")
        positions=self.positions()
        self.assertEqual(len(positions),2)
        self.assertEqual((positions[0][3],positions[1][3]),(24,4))
        self.assertEqual(json.loads(positions[1][2]),source["path"])
        self.assertEqual(positions[1][4:],("mg",2))

    def test_expiry_blocks_single_batch_and_preserves_old_links(self):
        eid=self.upload("TEST","QA-EXPIRED",{"Pb":1})
        self.act("link",self.link(),"vendor")
        with closing(connect(self.database)) as db, db:
            db.execute("update evidence set issued=?,expires=? where id=?",
                       ((date.today()-timedelta(days=300)).isoformat(),(date.today()-timedelta(days=1)).isoformat(),eid))
        before=self.positions()
        new=self.link([{"name":"新位置","qty":1}])
        self.assertIn("过期",self.act("link",new,"vendor",400)["error"])
        self.act("batch_link",{"tasks":[self.task],"entries":[new]},"vendor",400)
        self.assertEqual(self.positions(),before)
        m=self.get("/api/overview",user="vendor").json["materials"][0]
        self.assertEqual(m["report_status"],"已过期")
        self.assertEqual(m["linked_items"][0]["code"],ITEM)

    def test_area_result_keeps_unit_and_never_substitutes_for_ppm(self):
        self.material(MATERIAL,category="表面金属镀层")
        self.act("standard",company_standard())
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1000000},"vendor")
        self.upload("MSDS","MSDS")
        self.upload("TEST","QA-PLATING",{**dict.fromkeys(ROHS_KEYS,1),"Cr6+":"0.11 µg/cm²"})
        doc=self.get("/api/material",{"material":MATERIAL},"vendor").json
        test=next(r for r in doc["reports"] if r["kind"]=="TEST")
        self.assertIn("Cr6+ 0.11 µg/cm²",result_text(test))
        row=rule_detail({"path":"test","op":"<=","ppm":700,"substances":["Cr6+"]},json.loads(test["values_json"]),{})
        self.assertEqual(row["verdict"],"PENDING")
        self.act("submit",{"material":MATERIAL},"vendor")
        self.act("approve",{"material":MATERIAL})
        self.act("link",self.link(),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(self.task)
        self.act("task_submit",{"task_id":self.task},"vendor")
        round_token=self.post("/api/reviews/start",{"task_id":self.task}).json["round_token"]
        checks=self.get(f"/api/tasks/{self.task}/material-checks").json
        response=self.act("a17_review",{"task":self.task,"material":MATERIAL,"revision":1,"expected_round":round_token,
                          "basis":checks["materials"][0]["basis"],"expected_versions":checks["versions"],
                          "a17_application":"普通","a17_review_note":"测试原件第 1 页"},status=400)
        self.assertIn("0.1 µg/cm²",response["error"])
