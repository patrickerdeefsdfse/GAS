"""Mineral resource imports and retired templates preserve supplier data isolation."""
from io import BytesIO
from unittest.mock import patch

from flask import Flask, abort, g, jsonify, request
from openpyxl import Workbook,load_workbook

from core import Problem,one
from database import connect,initialize
from mineral_resources import (read_mineral_upload, register_mineral_resources, resource_visible_to_supplier,
                               resources_for_task)
from test_workflows import DatabaseCase


class MineralResourcesTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=connect(self.database)
        self.addCleanup(self.db.close)
        with self.db:
            for code,active in (("000123",1),("B",1),("C",0)):
                self.db.execute("insert into supplier_master(code,name,source,address,synced_at,active) values(?,?,'ERP','','',?)",
                                (code,"厂商 "+code,active))
        app=Flask(__name__)
        app.testing=True
        @app.before_request
        def login():
            g.db=self.db
            g.user={"name":request.headers.get("X-User","review"),"role":request.headers.get("X-Role","reviewer")}
        @app.after_request
        def commit(result):
            self.db.commit() if result.status_code<400 else self.db.rollback()
            return result
        @app.errorhandler(Problem)
        def failed(exc):
            return jsonify(error=str(exc)),400
        def staff(write=False):
            if g.user["role"]!="reviewer":abort(403)
        def selected(codes):
            return [{"code":c,"name":"厂商 "+c,"emails":[],"factories":["测试原厂"]} for c in codes]
        register_mineral_resources(app,staff,selected,lambda:None)
        @app.post("/proof")
        def proof():
            name,data=read_mineral_upload(request.files.get("file"),allow_pdf=True)
            return jsonify(filename=name,actual_size=len(data))
        self.client=app.test_client()

    def workbook(self):
        b=Workbook()
        s=b.active;s.title="供应商"
        for row in (("供应商编码","说明"),(123,None),("B",None),("000123",None),("C",None),("UNKNOWN",None),
                    ("=1+1",None),(None,"缺编号")):
            s.append(row)
        s["A2"].number_format="000000"
        stream=BytesIO();b.save(stream);b.close()
        return stream.getvalue()

    def test_template_preview_mixed_rows_identical_codes_and_no_dispatch(self):
        res=self.client.get("/api/minerals/supplier-template.xlsx")
        self.assertEqual(res.status_code,200)
        wb=load_workbook(BytesIO(res.data))
        self.assertEqual(wb.active["A1"].value,"供应商编码")
        self.assertEqual(wb.active.column_dimensions["A"].number_format,"@")
        wb.active["A2"]="000123"
        filled=BytesIO()
        wb.save(filled)
        wb.close()
        filled.seek(0)
        actual_template=self.client.post("/api/minerals/suppliers/preview",data={"file":(filled,"名单.xlsx")})
        self.assertEqual(actual_template.status_code,200,actual_template.get_json())
        self.assertEqual(actual_template.get_json()["items"][0]["code"],"000123")
        content=self.workbook()
        result=self.client.post("/api/minerals/suppliers/preview",query_string={"filename":"调查.xlsx","size":len(content)+512},
                                data={"file":(BytesIO(content),"调查.xlsx")})
        self.assertEqual(result.status_code,200,result.get_json())
        data=result.get_json()
        self.assertEqual([d["code"] for d in data["items"]],["000123","B"])
        self.assertEqual([d["row"] for d in data["issues"]],[4,5,6,7,8])
        self.assertEqual((data["valid_count"],data["duplicate_count"],data["invalid_count"],data["total_rows"]),(2,1,4,7))
        self.assertTrue(data["items"][0]["factories"])
        self.assertEqual(self.db.execute("select count(*) from mineral_task").fetchone()[0],0)
        self.assertEqual(self.db.execute("select count(*) from notice").fetchone()[0],0)
        for target,method in (("/api/minerals/supplier-template.xlsx","get"),("/api/minerals/suppliers/preview","post")):
            self.assertEqual(getattr(self.client,method)(target,headers={"X-Role":"supplier"}).status_code,403)

    def test_gateway_size_is_advisory_and_body_is_verified(self):
        data=self.workbook()
        def upload(blob,name="表.xlsx",original=None,**extra):
            query={"filename":original or name,"size":len(blob)+10000,**extra}
            return self.client.post("/proof",query_string=query,data={"file":(BytesIO(blob),name)})
        self.assertEqual(upload(data).get_json()["actual_size"],len(data))
        self.assertEqual(upload(data,size="bad").status_code,400)
        self.assertEqual(upload(data,original="不同.xlsx").status_code,400)
        for ext in ("表.xlsx","表.pdf"):
            error=upload(b"opaque-company-content",ext)
            self.assertEqual(error.status_code,400)
            self.assertIn("网关解密",error.get_json()["error"])
        with patch("mineral_excel.MAX_BYTES",100):
            self.assertEqual(upload(data,size=2).status_code,400)
        self.assertEqual(upload(b"PK\x03\x04not-a-workbook").status_code,400)

    def test_retire_is_idempotent_and_pinned_historical_attachments_remain_visible(self):
        with self.db:
            for ident,day,active in (("old","2026-01-01",0),("new","2026-02-01",1)):
                self.db.execute("insert into mineral_blob(sha,data) values(?,?)",(ident,ident.encode()))
                self.db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active)
                    values(?,null,'','CMRT',?,'报告.xlsx',?,?,?)""",(ident,ident,ident,day,active))
            for ident,owner,date in (("T1","000123","2026-01-10"),("T2","B","2026-03-01")):
                self.db.execute("""insert into mineral_task(id,supplier,title,year,requirements,due,created,creator,updated)
                              values(?,?,'合成',2026,'','2026-12-31',?,'tester',?)""",(ident,owner,date,date))
        base="/api/minerals/resources/"
        self.assertEqual(self.client.post(base+"old/retire",headers={"X-Role":"supplier"}).status_code,403)
        self.assertEqual(self.client.post(base+"new/retire").status_code,409)
        for _ in range(2):
            self.assertEqual(self.client.post(base+"old/retire").get_json(),{"ok":True})
        self.assertEqual(one(self.db,"select active from mineral_file where id='old'")["active"],-1)
        self.assertEqual(self.db.execute("select count(*) from audit where action='移除矿产调查旧版资料'").fetchone()[0],1)
        self.assertEqual(self.db.execute("select count(*) from mineral_blob").fetchone()[0],2)
        self.assertTrue(resource_visible_to_supplier(self.db,"old","000123"))
        self.assertFalse(resource_visible_to_supplier(self.db,"old","B"))
        self.assertTrue(resource_visible_to_supplier(self.db,"new","B"))
        for ident,expected in (("T1","old"),("T2","new")):
            doc=resources_for_task(self.db,one(self.db,"select * from mineral_task where id=?",ident))[0]
            self.assertEqual(doc["id"],expected)
            self.assertEqual(set(doc),{"id","kind","version","sha","filename"})
        with self.db:
            self.db.execute("""insert into mineral_event(id,task,at,actor,action,note)
                values('record','T1','2026-02-10','tester','下载整套调查资料','CMRT new')""")
        self.assertEqual(resources_for_task(self.db,one(self.db,"select * from mineral_task where id='T1'"))[0]["id"],"new")
