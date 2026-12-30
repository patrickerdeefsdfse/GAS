"""Single-recipient employee certification, using only temporary workbench data."""
from contextlib import closing
from unittest.mock import patch

from core import connect, js, one
from test_workflows import CAS, ITEM, MATERIAL, RELATION, SUPPLIER, WorkbenchCase


URL = "/api/certifications/vendor"
TARGET = dict(item=ITEM, supplier=SUPPLIER)


class ManualVendorTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        with closing(connect(self.database)) as db, db:
            db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                values(?,'合成公司','','ERP','',1)""", (SUPPLIER,))
            db.execute("insert into contact(supplier,name,email) values(?,'甲','qa@example.com')", (SUPPLIER,))
            db.execute("insert into supplier_login_device values('test','vendor','','','') on conflict do nothing")
            db.execute("insert into item(code,description) values(?,'样本'),('OTHER','其他物料')", (ITEM,))
            db.execute("insert into relation values('OTHER',?,'不能沿用','无关厂家',1,'')", (SUPPLIER,))

    def preview(self):
        return self.get(URL, TARGET).json

    @staticmethod
    def confirm(preview, **extra):
        return {**TARGET, "token":preview["token"], "confirm":True, "reason":"已核实供货", **extra}

    def test_search_entire_formal_directory_preserving_codes(self):
        with closing(connect(self.database)) as db, db:
            db.executemany("""insert into supplier_master(code,name,address,source,synced_at,active)
                values(?,?,'',?,'',?)""", [
                ('530224','目标厂商','ERP',1), ('0530224','目标厂商二','ERP',1),
                ('310224','目标厂商三','ERP',1), ('902762','目标厂商四','ERP',1),
                ('930224','目标厂商五','ERP',1), ('540224','目标厂商六','ERP',0),
                ('QA-530224','目标厂商七','内部测试',1)])
        def codes(q):
            return [r["code"] for r in self.get(URL, {"q":q}).json["rows"]]
        self.assertEqual(codes("530224"), ["530224","0530224"])
        self.assertEqual(codes("目标厂商"), ["0530224","530224","902762"])
        self.assertEqual(codes("%"), [])
        self.get(URL, {"q":"530"}, "vendor", 403)
        self.get(URL, TARGET, "other", 403)
        self.get(URL, dict(TARGET,supplier="310224"), status=400)
        self.get(URL, dict(TARGET,item="QA-TEST"), status=400)

    def test_unlinked_vendor_can_complete_task_without_creating_an_automatic_relation(self):
        preview = self.preview()
        self.assertFalse(preview["linked"])
        self.assertEqual(preview["choices"], [])
        payload = self.confirm(preview, brand="指定厂家", mpn="M-1")
        for patch_data in (dict(supplier="other"),dict(item="OTHER"),dict(confirm=False),
                           dict(reason="   "),dict(token="invalid")):
            self.post(URL, {**payload,**patch_data}, status=400)
        self.post(URL, payload, "vendor", 403)
        response = self.post(URL, payload).json
        self.assertTrue(response["flow_no"].startswith("PN-"))
        task = response["task_id"]
        self.post(URL, payload, status=400)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select brand,mpn,issue_source from task where id=?",task),
                             dict(brand="指定厂家",mpn="M-1",issue_source="manual"))
            self.assertEqual(one(db,"select count(*) n from task")["n"], 1)
            self.assertTrue(one(db,"select 1 from audit where actor='review' and action='按厂商代码确认补发'"))
            self.assertIsNone(one(db,"select 1 from relation where item=?",ITEM))
        self.act("receive", {"task":task}, "other", 400)
        self.act("receive", {"task":task}, "vendor")
        self.act("chemical", {"cas":CAS,"name":"测试铅","aliases":["Lead"]})
        self.act("material", {"material":MATERIAL,"name":"合成材料","class":"metal",
                              "model":"TEST-ALLOY","maker":"合成厂家","supplier":SUPPLIER}, "vendor")
        self.publish()
        self.act("link", self.link(), "vendor")
        self.standard()
        self.post("/api/learning/attend", {}, "vendor")
        self.post("/api/learning/quiz", {"answers":[0,1,2]}, "vendor")
        self.upload_test_weight(task)
        self.act("task_submit", {"task_id":task,"response":"已核实"}, "vendor")
        self.confirm_task_materials(task)
        self.act("close", {"task":task})
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select state from task where id=?",task)["state"],"CLOSED")
            self.assertIsNone(one(db,"select 1 from relation where item=?",ITEM))

    def test_bom_only_no_manufacturer_is_created_only_on_confirmation(self):
        product = dict(status=1,description="示例产品",bom_id="example")
        with patch("product_bom.supplement", return_value=product):
            preview = self.get(URL, dict(TARGET,item="R07051077")).json
            self.assertTrue(preview["bom_only"])
            with closing(connect(self.database)) as db:
                self.assertIsNone(one(db,"select 1 from item where code='R07051077'"))
            self.post(URL, self.confirm(preview,item="R07051077"))
        with closing(connect(self.database)) as db:
            self.assertTrue(one(db,"select 1 from bom_item_basic where code='R07051077'"))
            self.assertTrue(one(db,"select 1 from task where item='R07051077' and mpn='' and brand=''"))

    def test_linked_source_exemption_and_stops_cannot_be_bypassed(self):
        stale = self.preview()
        self.act("relation", {**RELATION,"active":True}, "erp")
        self.post(URL, self.confirm(stale), status=400)
        preview = self.preview()
        self.assertTrue(preview["linked"])
        self.assertIn(RELATION["mpn"], preview["choices"][0]["label"])
        self.post(URL, self.confirm(preview), status=400)
        with closing(connect(self.database)) as db, db:
            db.execute("update relation set exempt='免认证' where item=?", (ITEM,))
        self.post(URL, self.confirm(self.preview(),index=0), status=400)
        with closing(connect(self.database)) as db, db:
            db.execute("update relation set active=0 where item=?", (ITEM,))
        self.get(URL, TARGET, status=400)
        with closing(connect(self.database)) as db, db:
            db.execute("update relation set active=1,exempt='' where item=?", (ITEM,))
        self.post(URL, self.confirm(self.preview(),index=0))
        self.post(URL, self.confirm(self.preview(),index=0), status=400)

    def test_recipient_and_gate_rechecked_before_dispatch(self):
        original = self.preview()
        with closing(connect(self.database)) as db, db:
            db.execute("update contact set email='other@example.com'")
        self.post(URL, self.confirm(original), status=400)
        changed = self.preview()
        with closing(connect(self.database)) as db, db:
            db.execute("insert into gate(supplier,frozen) values(?,1)", (SUPPLIER,))
        self.assertIn("冻结", self.preview()["disabled"])
        self.post(URL, self.confirm(changed), status=400)
        with closing(connect(self.database)) as db, db:
            db.execute("update gate set frozen=0")
            db.execute("update account set enabled=0 where name='vendor'")
        self.assertFalse(self.preview()["token"])

    def test_manufacturer_must_belong_to_the_material(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into erp_reference(kind,record_key,payload,updated_at) values('manufacturers','1',?,'')",
                       (js(dict(item=ITEM,active=True,manufacturer_code="M",model_id="12",
                           brand="甲",model_name="型号A")),))
        preview = self.preview()
        self.assertEqual(preview["choices"][0]["label"], "甲 · 型号A")
        self.post(URL, self.confirm(preview,brand="伪造"), status=400)
        self.post(URL, self.confirm(preview,index=0))
        with closing(connect(self.database)) as db:
            self.assertTrue(one(db, "select 1 from task where brand='甲' and mpn='型号A'"))
