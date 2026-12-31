from contextlib import closing
from datetime import date
from io import BytesIO
from openpyxl import load_workbook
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
        return self.upload_file(BytesIO(export_rows("模板",COLUMNS,entries)),status)

    def upload_file(self,upload,status=200):
        response=self.clients["review"].post(BASE+"preview",data={"file":(upload,"测试.xlsx")},headers=HEADERS)
        self.assertEqual(response.status_code,status,response.json)
        return response.json

    def test_template_keeps_codes_as_text_and_rejects_lossy_numbers(self):
        book=load_workbook(BytesIO(self.get(BASE+"template.xlsx").data))
        sheet=book.active
        for col in "ABCD":
            self.assertEqual(sheet.column_dimensions[col].number_format,"@")
            self.assertEqual(sheet[col+"2"].number_format,"@")
            self.assertEqual(sheet[col+"101"].number_format,"@")
        sheet["A2"],sheet["B2"],sheet["E2"]=ITEM,12345,"补发"
        sheet["B2"].number_format="000000"
        stream=BytesIO()
        book.save(stream)
        book.close()
        stream.seek(0)
        error=self.upload_file(stream,400)["error"]
        self.assertIn("第 2 行供应商编码",error)
        self.assertIn("文本",error)
        for value in (True,-1,1.25,1234567890123456,date(2026,12,25)):
            with self.subTest(value=value):
                self.assertIn("文本",self.upload([dict(ENTRY,supplier=value)],400)["error"])

    def test_padded_supplier_code_ambiguity_rechecked_at_confirmation(self):
        def distributor(code,account):
            with closing(connect(self.database)) as db,db:
                db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values(?,?,'','ERP','',1)",
                           (code,"公司"+code))
                db.execute("insert into contact(supplier,name,email) values(?,'乙',?)",(code,code+"@example.com"))
                db.execute("insert into relation values(?,?,?,?,1,'')",(ITEM,code,RELATION["mpn"],RELATION["brand"]))
                db.execute("update account set supplier=? where name=?",(code,account))
                db.execute("insert into supplier_login_device values(?,?,'','','')",(code,account))
        distributor("12345","vendor")
        number=dict(ENTRY,supplier=12345)
        original=self.upload([number])
        self.assertTrue(original["token"])
        self.assertEqual(original["items"][0]["supplier"],"12345")
        # A sync adds the zero-prefixed supplier after preview.
        distributor("012345","other")
        result=self.post(BASE+"confirm",dict(token=original["token"],confirm=True),status=400)
        self.assertIn("前导零",result.json["error"])
        self.assertIn("文本",self.upload([number],400)["error"])
        codes=["012345","12345"]
        precise=self.upload([dict(ENTRY,supplier=code) for code in codes])
        self.assertEqual([item["supplier"] for item in precise["items"]],codes)
        self.assertEqual([item["error"] for item in precise["items"]],["",""])
        self.post(BASE+"confirm",dict(token=self.upload([dict(ENTRY,supplier="012345")])["token"],confirm=True))
        with closing(connect(self.database)) as db:
            self.assertEqual([r["supplier"] for r in db.execute("select supplier from task")],["012345"])

    def test_padded_item_and_model_cannot_silently_change_source(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into item(code,description) values('00123','样本')")
            db.execute("insert into relation values(?,?,'0123','042',1,'')",(ITEM,SUPPLIER))
        for field,value in (("item",123),("mpn",123),("brand",42)):
            with self.subTest(field=field):
                self.assertIn("文本",self.upload([dict(ENTRY,**{field:value})],400)["error"])
        self.assertTrue(self.upload([dict(ENTRY,brand="042",mpn="0123")])["token"])

    def test_distributor_with_two_real_brands_can_be_selected_in_preview(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into relation values(?,?,?, ?,1,'')",(ITEM,SUPPLIER,"RM12FTN0","TA-I"))
        line=dict(ENTRY,brand="分销商名",mpn="/")
        before=self.upload([line])
        self.assertFalse(before["token"])
        opts=before["items"][0]["options"]
        self.assertEqual(len(opts),2)
        choice=next(o["key"] for o in opts if o["label"]=="TA-I · RM12FTN0")
        def select(key):
            data={"file":(BytesIO(export_rows("模板",COLUMNS,[line])),"测试.xlsx"),"source-2":key}
            return self.clients["review"].post(BASE+"preview",data=data,headers=HEADERS).json
        self.assertFalse(select("a"*64)["token"])
        reviewed=select(choice)
        self.assertEqual(reviewed["items"][0]["brand"],"TA-I")
        self.assertTrue(reviewed["token"])
        with closing(connect(self.database)) as db,db:
            self.assertEqual(one(db,"select count(*) n from task")["n"],0)
            db.execute("update relation set active=0 where mpn='RM12FTN0'")
        self.post(BASE+"confirm",dict(token=reviewed["token"],confirm=True),status=400)
        self.assertFalse(select(choice)["token"])
        with closing(connect(self.database)) as db,db:
            db.execute("update relation set active=1 where mpn='RM12FTN0'")
        self.post(BASE+"confirm",dict(token=select(choice)["token"],confirm=True))
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select mpn from task")["mpn"],"RM12FTN0")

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

    def test_visible_brand_and_model_must_still_identify_one_exact_source(self):
        brand="旧 ERP 厂家编码 · 国巨"
        model="AC0805FR-0725K5L · 旧 ERP 型号 ID · "
        def add(number):
            with closing(connect(self.database)) as db,db:
                db.execute("insert into relation values(?,?,?,?,1,'')",(ITEM,SUPPLIER,model+number,brand))
        add("10226650")
        request=dict(ENTRY,brand="国巨",mpn="AC0805FR-0725K5L")
        batch=self.upload([request])
        self.assertTrue(batch["token"])
        self.assertEqual(batch["items"][0]["mpn"],model+"10226650")
        self.assertFalse(self.upload([dict(request,mpn="10226650")])["token"])
        add("10226651")
        self.assertFalse(self.upload([request])["token"])
        self.post(BASE+"confirm",dict(token=batch["token"],confirm=True),status=400)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from task")["n"],0)

    def test_slash_prefers_unnamed_model_and_rechecks_unique_source_at_confirmation(self):
        request=dict(ENTRY,brand=RELATION["brand"],mpn="/")
        unique=self.upload([request])
        self.assertTrue(unique["token"])
        self.assertIn("唯一来源",unique["items"][0]["source_note"])
        prefix="旧 ERP 型号 ID · "
        def add(number):
            with closing(connect(self.database)) as db,db:
                db.execute("insert into relation values(?,?,?,?,1,'')",
                           (ITEM,SUPPLIER,prefix+number,request["brand"]))
        add("1234")
        self.post(BASE+"confirm",dict(token=unique["token"],confirm=True),status=400)
        batch=self.upload([request])
        self.assertTrue(batch["token"])
        self.assertEqual(batch["items"][0]["mpn"],prefix+"1234")
        self.assertEqual(batch["items"][0]["entered"]["mpn"],"/")
        add("5678")
        self.assertIn("多个",self.upload([request])["items"][0]["error"])
        self.post(BASE+"confirm",dict(token=batch["token"],confirm=True),status=400)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from task")["n"],0)

    def test_distributor_code_handles_spelling_changes_without_merging_sources(self):
        stored="MEE20＼ WP95＼ 113uh · 旧 ERP 型号 ID · 8211305"
        brand="浙江＼ 万阳"
        request=dict(ENTRY,brand=brand,mpn=r"MEE20\WP95\113uh")
        with closing(connect(self.database)) as db,db:
            db.execute("insert into relation values(?,?,?,?,1,'')",(ITEM,SUPPLIER,stored,brand))
        batch=self.upload([request])
        self.assertTrue(batch["token"])
        self.assertEqual(batch["items"][0]["mpn"],stored)
        self.assertFalse(self.upload([dict(request,brand=r"浙江\万阳")])["token"])
        for changed in ("MEE20/WP95/113uh",r"MEE20\WP95\113uh-T",r"MEE20\WP95\110uh",r"MEE20\WP 95\113uh"):
            self.assertFalse(self.upload([dict(request,mpn=changed)])["token"])
        with closing(connect(self.database)) as db,db:
            db.execute("insert into relation values(?,?,?,?,1,'')",(ITEM,SUPPLIER,request["mpn"],brand))
        self.assertIn("多个",self.upload([request])["items"][0]["error"])
        self.post(BASE+"confirm",dict(token=batch["token"],confirm=True),status=400)

    def test_sole_source_by_code_rechecks_variant_and_cannot_change_recipient(self):
        row=dict(ENTRY,brand="旧名称",mpn="3.0mm")
        batch=self.upload([row])
        self.assertTrue(batch["token"])
        result=batch["items"][0]
        self.assertIn("供应商编码",result["source_note"])
        self.assertEqual(result["entered"]["mpn"],"3.0mm")
        self.assertEqual(result["mpn"],"3.0mm")
        self.assertEqual(result["matched_source"]["mpn"],RELATION["mpn"])
        self.assertFalse(self.upload([dict(row,supplier="OTHER")])["token"])
        self.assertFalse(self.upload([dict(row,item="OTHER")])["token"])
        with closing(connect(self.database)) as db,db:
            db.execute("insert into relation values(?,?,?,?,1,'')",(ITEM,SUPPLIER,"m2","b"))
        self.assertFalse(self.upload([row])["token"])
        self.post(BASE+"confirm",dict(token=batch["token"],confirm=True),status=400)

    def test_use_original_when_source_has_a_different_model_and_recheck_stop(self):
        from erp_record_details import store_reference
        original=dict(ENTRY,brand="昌顺",mpn="VH-2AD 黄")
        batch=self.upload([original])
        self.assertEqual(batch["items"][0]["mpn"],original["mpn"])
        self.assertIn("按原表",batch["items"][0]["source_note"])
        with closing(connect(self.database)) as db,db:
            store_reference(db,"manufacturers",(ITEM,"昌顺","10"),
                            dict(item=ITEM,manufacturer_code="昌顺",model_name="VH-2AD 黄",active=False))
        self.post(BASE+"confirm",dict(token=batch["token"],confirm=True),status=400)
        blocked=self.upload([original,ENTRY])
        self.assertIn("停用",blocked["items"][0]["error"])
        self.assertFalse(blocked["items"][1]["error"])
        with closing(connect(self.database)) as db,db:
            store_reference(db,"manufacturers",(ITEM,"昌顺","11"),
                            dict(item=ITEM,manufacturer_code="昌顺",model_name="VH-2AD 黄",active=True))
        token=self.upload([original])["token"]
        result=self.post(BASE+"confirm",dict(token=token,confirm=True)).json
        self.assertEqual(result["created"],1)
        self.post(BASE+"confirm",dict(token=token,confirm=True),status=400)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select brand,mpn,line from task"),dict(brand="昌顺",mpn="VH-2AD 黄",line=None))
            self.assertEqual(one(db,"select mpn from relation")["mpn"],RELATION["mpn"])

    def test_multiple_suppliers_are_independent_skip_only_agent_self_brand_and_inactive_model(self):
        with closing(connect(self.database)) as db,db:
            for s,name,who,brand in (("630173","深圳市飞玥科技有限公司","vendor","国巨"),
                                     ("530224","深圳市中络电子有限公司","other","中络")):
                db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values(?,?,'','ERP','',1)",(s,name))
                db.execute("insert into contact(supplier,name,email) values(?,'甲',?)",(s,s+"@example.com"))
                db.execute("insert into relation values(?,?,'M',?,1,'')",(ITEM,s,brand))
                db.execute("update account set supplier=? where name=?",(s,who))
                db.execute("insert into supplier_login_device values(?,?,'','','')",(s,who))
            db.execute("insert into relation values(?,'630173','old','国巨',0,'')",(ITEM,))
        agent=dict(ENTRY,supplier="630173",brand="国巨",mpn="M")
        real=dict(ENTRY,supplier="530224",brand="中络",mpn="M")
        result=self.upload([dict(agent,brand="飞玥",mpn="/"),dict(agent,mpn="old"),real,agent])
        self.assertIn("代理",result["items"][0]["error"])
        self.assertIn("停用",result["items"][1]["error"])
        self.assertEqual([e["error"] for e in result["items"][2:]],["",""])
        self.assertEqual(self.post(BASE+"confirm",dict(token=result["token"],confirm=True)).json["created"],2)
        with closing(connect(self.database)) as db:
            self.assertEqual({(r["supplier"],r["brand"]) for r in db.execute("select * from task")},
                             {("530224","中络"),("630173","国巨")})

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
        import json
        url="/api/erp-console/readiness"
        with closing(connect(self.database)) as db,db:
            for supplier in (SUPPLIER,"666666"):
                db.execute("""insert into task(item,supplier,kind,mpn,brand,reason,account_hold)
                    values(?,?,'首次认证','Model','Maker','ERP 自动发起物料认证',1)""",(ITEM,supplier))
            # Old ERP records can have inferred provenance. Manual entries
            # must never affect overlap counts even with an identical reason.
            db.execute("update task set issue_source='audit' where supplier=?",(SUPPLIER,))
            for supplier,reason in ((SUPPLIER,"订单触发"),("666666","ERP 自动发起物料认证")):
                db.execute("""insert into task(item,supplier,kind,mpn,brand,reason,issue_source)
                    values(?,?,'首次认证','Manual model','Maker',?,'manual')""",(ITEM,supplier,reason))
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
