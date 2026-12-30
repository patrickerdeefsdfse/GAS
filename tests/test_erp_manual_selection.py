"""Same-item supplier selections in temporary databases, without delivery workers."""
from contextlib import closing
from unittest.mock import patch

from core import Problem, connect, js, one, rows
from test_workflows import ITEM, SUPPLIER, WorkbenchCase

URL = "/api/certifications/vendor"
POST = URL + "/selection"
OTHER = "合成供应商 B"


class ManualSelectionTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        with closing(connect(self.database)) as db, db:
            db.execute("insert into item values(?, '样本')", (ITEM,))
            for user, code in (("vendor", SUPPLIER), ("other", OTHER)):
                db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                    values(?,?,'','ERP','',1)""", (code, code))
                db.execute("insert into contact(supplier,name,email) values(?,?,?)",
                           (code, user, user+"@example.invalid"))
                db.execute("insert into supplier_login_device values(?,?,'','','') on conflict do nothing",
                           (user,user))
            db.execute("insert into relation values(?,?,'M1','原厂1',1,'')", (ITEM,SUPPLIER))

    def recipient(self, supplier, item=ITEM):
        preview = self.get(URL, dict(item=item,supplier=supplier)).json
        row = dict(supplier=supplier,linked=preview["linked"],token=preview["token"])
        if preview["choices"]:
            chosen=preview["choices"][0]
            row.update(index=0,brand=chosen["brand"],mpn=chosen["mpn"])
        else:
            row.update(brand="已核实原厂",mpn="M2")
        if not row["linked"]:
            row["verified_supplier"]=True
        return row

    def selection(self, item=ITEM):
        return dict(item=item,reason="核实补发",confirm=True,
                    recipients=[self.recipient(code,item) for code in (SUPPLIER,OTHER)])

    def assert_unissued(self):
        with closing(connect(self.database)) as db:
            for table in ("task","task_flow_number","notice"):
                self.assertEqual(one(db,"select count(*) n from "+table)["n"],0)
            self.assertFalse(one(db,"select 1 from audit where action='按厂商代码确认补发'"))

    def test_mixed_delivery_is_per_supplier_and_does_not_create_relations(self):
        selection=self.selection()
        result=self.post(POST,selection).json
        self.assertEqual(result["created"],2)
        self.assertEqual([t["supplier"] for t in result["tasks"]],[SUPPLIER,OTHER])
        self.assertEqual(len({t["flow_no"] for t in result["tasks"]}),2)
        self.post(POST,selection,status=400)
        with closing(connect(self.database)) as db:
            tasks=rows(db,"""select t.supplier,t.brand,t.mpn,t.issue_source,n.recipient
                from task t join notice n on n.ref=cast(t.id as text) where n.kind='任务下发' order by t.id""")
            self.assertEqual(tasks,[
                dict(supplier=SUPPLIER,brand="原厂1",mpn="M1",issue_source="manual",recipient="vendor@example.invalid"),
                dict(supplier=OTHER,brand="已核实原厂",mpn="M2",issue_source="manual",recipient="other@example.invalid")])
            self.assertEqual(one(db,"select count(*) n from relation")["n"],1)
            self.assertEqual(one(db,"select count(*) n from audit where action='按厂商代码确认补发'")["n"],2)

    def test_required_confirmation_unique_codes_and_exact_current_models(self):
        data=self.selection()
        first,second=data["recipients"]
        self.post(POST,data,"vendor",403)
        for invalid in (dict(confirm=False),dict(reason="  "),dict(item="OTHER"),
                        dict(recipients=[]),dict(recipients=[first]*101),dict(recipients=[first,first]),
                        dict(recipients=[dict(first,mpn="另一型号")]),
                        dict(recipients=[dict(first,index=True)]),
                        dict(recipients=[first,dict(second,verified_supplier=False)]),
                        dict(recipients=[first,dict(second,linked=True)]),
                        dict(recipients=[first,dict(second,token=first["token"])])):
            self.post(POST,{**data,**invalid},status=400)
        self.assert_unissued()
        self.assertEqual(self.post(POST,dict(data,recipients=[first])).json["created"],1)

    def test_change_to_second_account_contact_or_relation_aborts_all(self):
        data=self.selection()
        for change,reset in (
            ("update account set enabled=0 where name='other'","update account set enabled=1 where name='other'"),
            ("insert into gate(supplier,frozen) values('合成供应商 B',1)","delete from gate"),
            ("update supplier_master set active=0 where code='合成供应商 B'","update supplier_master set active=1"),
            ("update contact set email='new@example.invalid' where name='other'",
             "update contact set email='other@example.invalid' where name='other'"),
            ("insert into relation values('TEST-P1','合成供应商 B','M2','原厂2',0,'')",
             "delete from relation where supplier='合成供应商 B'"),
        ):
            with closing(connect(self.database)) as db, db:
                db.execute(change)
            self.assertIn(OTHER,self.post(POST,data,status=400).json["error"])
            self.assert_unissued()
            with closing(connect(self.database)) as db, db:
                db.execute(reset)
        with closing(connect(self.database)) as db, db:
            db.execute("insert into relation values(?,?,'M2','原厂2',1,'豁免')",(ITEM,OTHER))
        self.post(POST,self.selection(),status=400)
        self.assert_unissued()

    def test_unlinked_vendor_uses_only_current_item_models(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into erp_reference(kind,record_key,payload,updated_at) values('manufacturers','1',?,'')",
                       (js(dict(item=ITEM,active=True,manufacturer_code="M",model_id="12",
                                brand="原厂2",model_name="型号B")),))
        data=self.selection()
        row=data["recipients"][1]
        self.assertEqual((row["brand"],row["mpn"]),("原厂2","型号B"))
        row["mpn"]="M1"
        self.post(POST,data,status=400)
        self.assert_unissued()
        self.assertEqual(self.post(POST,self.selection()).json["created"],2)

    def test_late_failure_rolls_back_first_task_and_notify(self):
        selection=self.selection()
        with patch("erp_manual_vendor.task_new",side_effect=Problem("模拟第二家办理失败")):
            self.post(POST,selection,status=400)
        self.assert_unissued()
        self.assertEqual(self.post(POST,selection).json["created"],2)

    def test_bom_only_two_unlinked_recipients_rechecked_before_inserting_item(self):
        with patch("product_bom.supplement",return_value=dict(status=1,description="示例产品",bom_id="b")):
            selection=self.selection("R07051077")
            self.assert_unissued()
            with patch("erp_manual_vendor._pending_stops",return_value={}) as lookup:
                self.assertEqual(self.post(POST,selection).json["created"],2)
                lookup.assert_called_once()
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from bom_item_basic where code='R07051077'")["n"],1)
            self.assertFalse(one(db,"select 1 from relation where item='R07051077'"))
