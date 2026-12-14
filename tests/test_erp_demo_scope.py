"""QA API accounts can only push and query ERP records in their reserved namespace."""
import secrets
from contextlib import closing
from unittest.mock import patch

from app import account, app_for
from core import connect, one
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


BASE = "/api/erp/v1"
QA_SOURCE = {"item":"QA-PART","supplier":"QA-VENDOR","mpn":"T-01","brand":"合成品牌","active":True}
QA_ORDER = {**QA_SOURCE,"event_id":"QA-EVENT","order_no":"QA-ORDER","line":"001"}


class ErpDemoScopeTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict("os.environ",{"ENV_AUTH_MODE":"iam_supplier","ENV_HTTPS":"0"}):
            self.app=app_for(self.database)
        self.password=secrets.token_urlsafe(18)
        with closing(connect(self.database)) as db, db:
            for name, role in (("erp-qa","integration"),("erp-formal","integration"),
                               ("iam:reader-demo","reader"),("iam:reviewer-demo","reviewer")):
                account(db,name,self.password,role)
            db.execute("insert into erp_account_scope(name,prefix) values(?,?)",("erp-qa","QA-"))
        self.qa=self.machine("erp-qa")
        self.formal=self.machine("erp-formal")

    def machine(self, username):
        client=self.app.test_client()
        response=client.post("/api/login",json={"name":username,"password":self.password},headers=HEADERS)
        self.assertEqual(response.status_code,200,response.get_json())
        return client

    def batch(self, client, kind, batch_id, *records, status=200):
        response=client.post(f"{BASE}/batches/{kind}",json={"batch_id":batch_id,"records":list(records)},headers=HEADERS)
        self.assertEqual(response.status_code,status,response.get_json())
        return response.get_json()["DATA"]

    def test_one_out_of_scope_key_rejects_the_entire_batch(self):
        self.batch(self.formal,"suppliers","ERP-MASTER",{"code":"VENDOR-LIVE","name":"正式供应商样例","active":True})
        self.batch(self.qa,"suppliers","QA-MIXED",{"code":"QA-NOT-WRITTEN","name":"演示厂商","active":True},
                   {"code":"VENDOR-LIVE","name":"不应覆盖","active":False},status=403)
        qa_item={"item":"QA-NOT-WRITTEN","description":"演示料号"}
        self.batch(self.qa,"items","ERP-NAMESPACE",qa_item,status=403)
        self.batch(self.qa,"items","QA-MIXED-ITEMS",qa_item,{**qa_item,"item":"LIVE-PART"},status=403)
        self.batch(self.qa,"sources","QA-MIXED-SOURCES",QA_SOURCE,{**QA_SOURCE,"supplier":"VENDOR-LIVE"},status=403)
        self.batch(self.qa,"orders","QA-MIXED-ORDERS",QA_ORDER,{**QA_ORDER,"order_no":"LIVE-ORDER"},status=403)
        demo_bom={"project":"QA-PROJECT","bom":"QA-BOM","version":"V1","source_version":1,"items":["QA-PART"]}
        self.batch(self.qa,"bom","QA-MIXED-BOM",demo_bom,{**demo_bom,"items":["QA-PART","LIVE-PART"]},status=403)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) as n from erp_batch")["n"],1)
            self.assertEqual(one(db,"select count(*) as n from task")["n"],0)
            self.assertEqual(one(db,"select count(*) as n from supplier_master")["n"],1)
            self.assertEqual(one(db,"select name from supplier_master where code=?","VENDOR-LIVE")["name"],"正式供应商样例")

    def test_qa_batch_receipt_task_and_control_remain_available(self):
        self.batch(self.formal,"items","REAL-ITEMS",{"item":"LIVE-PART","description":"正式料号样例"})
        self.batch(self.qa,"suppliers","QA-SUPPLIERS",{"code":"QA-VENDOR","name":"演示供应商","active":True})
        self.batch(self.qa,"items","QA-ITEMS",{"item":"QA-PART","description":"演示料号"})
        self.batch(self.qa,"sources","QA-SOURCES",QA_SOURCE)
        bom={"project":"QA-PROJECT","bom":"QA-BOM","version":"V1","source_version":1,"items":["QA-PART"]}
        self.assertEqual(self.batch(self.qa,"bom","QA-BOM-01",bom)["rows"][0]["status"],"APPLIED")
        receipt=self.batch(self.qa,"orders","QA-ORDERS",QA_ORDER)
        self.assertEqual(receipt["rows"][0]["status"],"OPEN")
        self.assertEqual(self.batch(self.qa,"orders","QA-ORDERS",QA_ORDER),receipt)
        self.assertEqual(self.qa.get(f"{BASE}/batches/orders?batch_id=QA-ORDERS").json["DATA"],receipt)
        source=self.qa.get(f"{BASE}/certifications?item=QA-PART&supplier=QA-VENDOR").json["DATA"]["sources"][0]
        self.assertEqual(source["task_id"],receipt["rows"][0]["task"])
        self.assertTrue(self.qa.post(f"{BASE}/control/purchase",json={"supplier":"QA-VENDOR"},headers=HEADERS).json["DATA"]["allowed"])
        self.assertEqual(self.qa.get(f"{BASE}/batches/items?batch_id=REAL-ITEMS").status_code,403)
        self.assertEqual(self.qa.get(f"{BASE}/certifications?item=LIVE-PART&supplier=QA-VENDOR").status_code,403)
        self.assertEqual(self.qa.post(f"{BASE}/control/promise",json={"supplier":"LIVE-VENDOR"},headers=HEADERS).status_code,403)
        self.assertEqual(self.qa.post("/api/control/purchase",json={"supplier":"QA-VENDOR"},headers=HEADERS).status_code,403)
        self.assertEqual(self.qa.post("/api/action/change",json={"event_id":"QA-TEST"},headers=HEADERS).status_code,403)
        self.assertEqual(self.qa.get("/api/erp-console").status_code,403)
        self.assertEqual(set(self.qa.get("/api/overview").json),{"user","today"})
        self.assertEqual(self.formal.get(f"{BASE}/batches/items?batch_id=REAL-ITEMS").status_code,200)

    def test_employee_console_lists_summary_and_lazy_receipt_details(self):
        self.batch(self.formal,"items","FORMAL-ITEM",{"item":"REAL-100","description":"正式料号样例"})
        original=self.batch(self.qa,"items","QA-ITEMS",{"item":"QA-PART","description":"演示料号"})
        for name in ("iam:reader-demo","iam:reviewer-demo"):
            employee=self.app.test_client()
            sign_in_fixture(employee,self.database,name)
            listing=employee.get("/api/erp-console").json["batches"]
            self.assertEqual([entry["demo"] for entry in listing],[True,False])
            self.assertEqual(listing[0]["counts"],{"APPLIED":1})
            self.assertNotIn("rows",listing[0])
            detail=employee.get("/api/erp-console?kind=items&batch_id=QA-ITEMS").json["batch"]
            self.assertEqual(detail["rows"],original["rows"])
            self.assertEqual(employee.get("/api/erp-console?kind=items&batch_id=missing").status_code,404)
        self.assertEqual(self.app.test_client().get("/api/erp-console").status_code,401)
