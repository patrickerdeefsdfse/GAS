from contextlib import closing
from io import BytesIO
from core import connect,one
from erp_manual_batch import COLUMNS
from mineral_excel import export_rows
from test_workflows import WorkbenchCase,HEADERS,ITEM,SUPPLIER,RELATION

BASE="/api/certifications/batch/"
ENTRY=dict(item=ITEM,supplier=SUPPLIER,brand="",mpn="",reason="首次补发")


class BatchTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values(?,?,'','ERP','',1)",
                       (SUPPLIER,"合成公司"))
            db.execute("insert into contact(supplier,name,email) values(?,'甲','qa@example.com')",(SUPPLIER,))
            db.execute("insert into item(code,description) values(?,'样本')",(ITEM,))
            db.execute("insert into relation values(?,?,?,?,1,'')",(ITEM,SUPPLIER,RELATION["mpn"],RELATION["brand"]))
            db.execute("insert into supplier_login_device values('test','vendor','','','') on conflict do nothing")

    def upload(self,entries,status=200):
        upload=BytesIO(export_rows("模板",COLUMNS,entries))
        response=self.clients["review"].post(BASE+"preview",data={"file":(upload,"测试.xlsx")},headers=HEADERS)
        self.assertEqual(response.status_code,status,response.json)
        return response.json

    def test_preview_duplicates_scope_and_confirm_once(self):
        self.get(BASE+"template.xlsx",user="vendor",status=403)
        self.get(BASE+"template.xlsx")
        batch=self.upload([ENTRY,ENTRY,dict(ENTRY,supplier="other")])
        self.assertEqual([bool(x["error"]) for x in batch["items"]],[False,True,True],batch["items"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from task")["n"],0)
        data=dict(token=batch["token"],confirm=True)
        self.post(BASE+"confirm",data,"other",403)
        self.post(BASE+"confirm",dict(data,token="stale"),status=400)
        self.assertEqual(self.post(BASE+"confirm",data).json["created"],1)
        self.post(BASE+"confirm",data,status=400)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from task where issue_source='manual'")["n"],1)

        with closing(connect(self.database)) as db,db:
            db.execute("update task set state='CLOSED'")
        self.post(BASE+"confirm",data,status=400)

    def test_account_and_changed_relation_are_blocked(self):
        preview=self.upload([ENTRY])
        with closing(connect(self.database)) as db,db:
            db.execute("update relation set exempt='公司免认证'")
        self.post(BASE+"confirm",dict(token=preview["token"],confirm=True),status=400)
        self.assertIn("免认证",self.upload([ENTRY])["items"][0]["error"])
        with closing(connect(self.database)) as db,db:
            db.execute("update relation set exempt=''")
            db.execute("update account set enabled=0 where name='vendor'")
        self.assertIn("账号",self.upload([ENTRY])["items"][0]["error"])
        self.upload([ENTRY]*101,400)

    def test_readiness_summary_and_independent_distributors(self):
        from history import utc_now
        from openpyxl import load_workbook
        import json
        url="/api/erp-console/readiness"
        with closing(connect(self.database)) as db,db:
            for supplier in (SUPPLIER,"666666"):
                db.execute("""insert into task(item,supplier,kind,mpn,brand,reason,account_hold)
                    values(?,?,'首次认证','Model','Maker','ERP 自动发起物料认证',1)""",(ITEM,supplier))
            db.execute("""insert into erp_legacy_message(kind,message_id,digest,raw_payload,received_at,row_count,result)
                values('syncflow','msg','hash','{}',?,3,?)""",(utc_now(),json.dumps(dict(applied=2,pending=1,failed=0))))
        self.get(url,user="vendor",status=403)
        self.get(url+".xlsx",user="vendor",status=403)
        result=self.get(url).json
        self.assertEqual(result["stats"]["shared"],1)
        self.assertEqual(result["stats"]["held"],2)
        self.assertEqual(len(result["days"]),7)
        self.assertEqual(sum(r.get("pending",0) for r in result["days"]),1)
        book=load_workbook(BytesIO(self.get(url+".xlsx").data),read_only=True)
        self.assertEqual(len(list(book.worksheets[0].values)),3)
        book.close()
