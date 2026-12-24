"""Mineral resource imports and retired templates preserve supplier data isolation."""
from io import BytesIO
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from unittest.mock import patch

from flask import Flask, abort, g, jsonify, request
from openpyxl import Workbook,load_workbook

from core import Problem,one
from database import connect,initialize
from mineral_resources import (read_mineral_upload, register_mineral_resources, resource_visible_to_supplier,
                               resources_for_task)
from test_workflows import DatabaseCase, HEADERS, pdf_fixture, sign_in_fixture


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
        def selected(codes,*,include_contacts=True):
            return [{"code":c,"name":"厂商 "+c,"factories":["测试原厂"],
                     **({"emails":[]} if include_contacts else {})} for c in codes]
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

    def seed_iqc(self):
        day=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        with self.db:
            for code in ("000123","B"):
                self.db.execute("insert into mineral_iqc_candidate values(?,?,?,'IQC 工厂','code','sync')",
                                (day,code,"厂商 "+code))

    def test_template_preview_mixed_rows_identical_codes_and_no_dispatch(self):
        self.seed_iqc()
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
        self.assertEqual(data["items"][0]["factories"],[])
        self.assertEqual(data["items"][0]["iqc_factories"],["IQC 工厂"])
        self.assertEqual(self.db.execute("select count(*) from mineral_task").fetchone()[0],0)
        self.assertEqual(self.db.execute("select count(*) from notice").fetchone()[0],0)
        for target,method in (("/api/minerals/supplier-template.xlsx","get"),("/api/minerals/suppliers/preview","post")):
            self.assertEqual(getattr(self.client,method)(target,headers={"X-Role":"supplier"}).status_code,403)

    def test_excel_uses_iqc_window_without_leaking_other_company_contacts(self):
        today=datetime.now(ZoneInfo("Asia/Shanghai")).date()
        with self.db:
            for age,code,name,factory in [(364,"UNKNOWN","未登记公司","甲"),(365,"UNKNOWN","旧公司","乙"),
                                           (0,"B","重名甲","丙"),(0,"B","重名乙","丁")]:
                self.db.execute("insert into mineral_iqc_unmatched values(?,?,?,?,'missing','sync')",
                                ((today-timedelta(days=age)).isoformat(),code,name,factory))
        result=self.client.post("/api/minerals/suppliers/preview",data={"file":(BytesIO(self.workbook()),"名单.xlsx")})
        self.assertEqual(result.status_code,200,result.json)
        ambiguous,unknown=result.json["items"]
        self.assertEqual(ambiguous["iqc_factories"],[])
        self.assertEqual({v["name"]:v["factories"] for v in ambiguous["conflicts"]},{"重名甲":["丙"],"重名乙":["丁"]})
        self.assertEqual((unknown["code"],unknown["name"],unknown["iqc_factories"]),("UNKNOWN","未登记公司",["甲"]))
        for row in (ambiguous,unknown):
            self.assertTrue(row["pending"])
            self.assertNotIn("emails",row)
        self.assertIn("MES",result.json["issues"][0]["reason"])

    def test_receipts_without_manufacturers_and_disabled_suppliers_remain_visible(self):
        import mineral_iqc as iqc
        day=iqc._today()
        raw=dict(source="query_iqc",structuredContent=[
            {"供应商代码":code,"供应商名称":"厂商 "+code,"厂家":factory,"送检时间":str(day)}
            for code,factory in (("000123",None),("B","未获取"),("C","厂丙"),("UNKNOWN","—"),("QA-1","厂丁"))])
        for _ in range(2):
            iqc.synchronize(self.db,day,raw,preview=False)
        self.assertEqual(one(self.db,"select count(*) n from mineral_iqc_unmatched")["n"],4)
        self.assertEqual(one(self.db,"select count(*) n from mineral_iqc_candidate")["n"],0)
        response=self.client.post("/api/minerals/suppliers/preview",data={"file":(BytesIO(self.workbook()),"名单.xlsx")})
        self.assertEqual(response.status_code,200,response.json)
        items={row["code"]:row for row in response.json["items"]}
        self.assertEqual(set(items),{"000123","B","C","UNKNOWN"})
        for code in ("000123","B"):
            self.assertFalse(items[code]["pending"])
            self.assertEqual(items[code]["iqc_factories"],[])
        for code in ("C","UNKNOWN"):
            self.assertTrue(items[code]["pending"])
            self.assertNotIn("emails",items[code])
        self.assertEqual(items["C"]["iqc_factories"],["厂丙"])
        self.assertEqual(items["UNKNOWN"]["iqc_factories"],[])
        self.assertEqual(one(self.db,"select count(*) n from notice")["n"],0)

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
            self.assertEqual(error.json["upload_format"],"unknown")
            tsd=upload(b"%TSD-Header-###%private-content",ext)
            self.assertEqual(tsd.status_code,422)
            self.assertEqual(tsd.json["code"],"company_encrypted_upload")
            self.assertEqual(tsd.json["upload_format"],"tsd")
            self.assertIn("公司加密",tsd.json["error"])
            self.assertNotIn("private-content",tsd.json["error"])
        for ext in ("旧版.xls","带密码.xlsx"):
            ole=upload(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",ext)
            self.assertEqual(ole.status_code,400)
            self.assertIn("打开密码",ole.json["error"])
            self.assertNotIn("code",ole.json)
        with patch("mineral_excel.MAX_BYTES",100):
            self.assertEqual(upload(data,size=2).status_code,400)
        self.assertEqual(upload(b"PK\x03\x04not-a-workbook").status_code,400)

    def test_manual_preview_preserves_codes_and_does_not_read_contacts_or_issue(self):
        client=self.resource_client()
        path="/api/minerals/suppliers/preview"
        payload={"codes":" 000123 \r\n\nB\n000123\nC\n123\n"}
        sign_in_fixture(client,self.database,"B")
        self.assertEqual(client.post(path,headers=HEADERS,json=payload).status_code,403)
        sign_in_fixture(client,self.database,"uploader")
        self.assertEqual(client.post(path,json=payload).status_code,403)
        with patch("mineral_survey.business_mail_contacts_for",side_effect=AssertionError("contact lookup")) as contacts:
            response=client.post(path,headers=HEADERS,json=payload)
            self.assertEqual(response.status_code,200,response.json)
            contacts.assert_not_called()
        result=response.json
        self.assertEqual([r["code"] for r in result["items"]],["000123","B"])
        self.assertFalse(result["iqc"]["ready"])
        for item in result["items"]:
            self.assertEqual(set(item),{"code","name","factories","erp_factories","iqc_factories","pending"})
            self.assertEqual(item["iqc_factories"],[])
        self.assertEqual((result["total_rows"],result["valid_count"],result["duplicate_count"],result["invalid_count"]),
                         (5,2,1,2))
        self.assertEqual([(r["row"],r["code"]) for r in result["issues"]],[(4,"000123"),(5,"C"),(6,"123")])
        self.assertEqual(self.db.execute("select count(*) from mineral_task").fetchone()[0],0)
        self.assertEqual(self.db.execute("select count(*) from notice").fetchone()[0],0)

    def test_iqc_is_manual_candidate_only_in_search_reverse_and_preview(self):
        import mineral_iqc as iqc
        day=iqc._today()
        iqc.synchronize(self.db,day,{"structuredContent":{"rows":[
            dict(vendor_code="厂商 000123",manuf_name="原厂 32",create_time=day.isoformat())]}},preview=False)
        client=self.resource_client()
        sign_in_fixture(client,self.database,"uploader")
        base="/api/minerals/suppliers"
        with patch("mineral_iqc.fetch",side_effect=AssertionError("no online requests")):
            for response in (client.get(base,query_string={"q":"000123"}),
                             client.get(base,query_string={"q":"原厂 32","by":"factory"}),
                             client.post(base+"/preview",json={"codes":"000123"},headers=HEADERS)):
                self.assertEqual(response.status_code,200)
                self.assertTrue(response.json["iqc"]["ready"])
                item,=response.json["items"]
                self.assertEqual(item["code"],"000123")
                self.assertEqual(item["iqc_factories"],["原厂 32"])
                self.assertEqual(item["factories"],[])
                self.assertEqual(item["erp_factories"],[])
        self.assertEqual(one(self.db,"select count(*) n from mineral_task")["n"],0)
        self.assertEqual(one(self.db,"select count(*) n from notice")["n"],0)

    def test_manual_preview_limits_input_even_for_repeated_codes(self):
        path="/api/minerals/suppliers/preview"
        for payload in ({},{"codes":123},{"codes":["001"]},{"codes":"  \n"},{"codes":"A\tB"},
                        {"codes":"B","other":"x"},{"codes":"B\n"*2001}):
            self.assertEqual(self.client.post(path,json=payload).status_code,400)
        result=self.client.post(path,json={"codes":"B\n"*2000})
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json["valid_count"],1)
        self.assertEqual(result.json["duplicate_count"],1999)

    def test_new_mineral_targets_use_business_directory_without_changing_receipts(self):
        client=self.resource_client()
        sign_in_fixture(client,self.database,"uploader")
        today=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
        codes={"310001":"间采公司","900001":"费用公司","000009":"王小明",
               "902762":"蓝色河谷","530014":"正式厂商","QA-SAMPLE":"测试厂商"}
        with self.db:
            for code,name in codes.items():
                self.db.execute("insert into supplier_master(code,name,source,address,synced_at,active) values(?,?,?,'','',1)",
                                (code,name,"内部测试" if code.startswith("QA-") else "ERP"))
                self.db.execute("insert into mineral_iqc_candidate values(?,?,?,'共同原厂','code','sync')",
                                (today,code,name))
            self.db.execute("""insert into supplier_directory_review(supplier,supplier_name,reason,batch)
                            values('530014','正式厂商','近两年无送检记录','history')""")
        base="/api/minerals/suppliers"
        def search(q,by="supplier"):
            result=client.get(base,query_string={"q":q,"by":by})
            self.assertEqual(result.status_code,200,result.json)
            return {r["code"] for r in result.json["items"]}
        for code in ("310001","900001","000009","C"):
            self.assertEqual(search(code),set())
        self.assertEqual(search("共同原厂","factory"),{"530014","902762"})
        self.assertEqual(search("QA-SAMPLE"),{"QA-SAMPLE"})
        self.assertEqual(search("qa-sample"),{"QA-SAMPLE"})
        self.assertNotIn("QA-SAMPLE",search(""))
        result=client.post(base+"/preview",json={"codes":"\n".join(codes)},headers=HEADERS)
        self.assertEqual(result.status_code,200,result.json)
        self.assertEqual([r["code"] for r in result.json["items"]],["902762","530014"])
        self.assertEqual([r["code"] for r in result.json["issues"]],["310001","900001","000009","QA-SAMPLE"])
        qa=client.post(base+"/preview",json={"codes":"QA-SAMPLE"},headers=HEADERS)
        self.assertEqual([r["code"] for r in qa.json["items"]],["QA-SAMPLE"])
        workbook=Workbook()
        workbook.active.append(["供应商编码"])
        for code in list(codes)[:-1]:
            workbook.active.append([code])
        stream=BytesIO()
        workbook.save(stream)
        workbook.close()
        stream.seek(0)
        result=client.post(base+"/preview",headers=HEADERS,data={"file":(stream,"调查.xlsx")})
        self.assertEqual(result.status_code,200,result.json)
        self.assertEqual([r["code"] for r in result.json["items"]],["902762","530014"])
        self.assertEqual(result.json["invalid_count"],3)
        # Re-evaluate all recipients at issuance. A changed supplier must not
        # create even a partial batch. Existing IQC observations are untouched.
        with self.db:
            self.db.execute("update supplier_master set active=0 where code='530014'")
        for code in ("530014","310001","900001","000009","QA-SAMPLE"):
            result=client.post("/api/minerals/tasks",headers=HEADERS,json={"title":"调查",
                "suppliers":[{"code":c,"factories":["共同原厂"]} for c in ("902762",code)]})
            self.assertEqual(result.status_code,400,result.json)
        self.assertEqual(one(self.db,"select count(*) n from mineral_task")["n"],0)
        self.assertEqual(one(self.db,"select count(*) n from mineral_iqc_candidate")["n"],len(codes))

    def test_binary_gateway_preserves_preview_and_never_bypasses_validation(self):
        self.seed_iqc()
        path="/api/minerals/suppliers/preview"
        content=self.workbook()
        query={"filename":"甲 乙 + 供应商.xlsx","size":len(content)+1024}
        def raw(data=content,query=query,role="reviewer"):
            return self.client.post(path,query_string=query,data=data,content_type="application/octet-stream",
                                    headers={"X-Role":role})
        opaque=self.client.post(path,query_string=query,data={"file":(BytesIO(b"opaque"),query["filename"])})
        self.assertEqual(opaque.status_code,400)
        self.assertEqual(opaque.json["code"],"mineral_unreadable_upload")
        self.assertEqual(raw().json["valid_count"],2)
        self.assertEqual(raw(role="supplier").status_code,403)
        self.assertEqual(raw(query={"filename":"a.xlsx"}).status_code,400)
        self.assertEqual(raw(query={**query,"size":"abc"}).status_code,400)
        self.assertEqual(raw(query={**query,"filename":"../a.xlsx"}).status_code,400)
        self.assertEqual(raw(b"not XLSX").json["code"],"mineral_unreadable_upload")
        malformed=raw(b"PK\x03\x04bad zip")
        self.assertEqual(malformed.status_code,400)
        self.assertNotIn("code",malformed.json)
        self.assertEqual(self.db.execute("select count(*) from mineral_task").fetchone()[0],0)

    def resource_client(self):
        from app import account,app_for
        with patch.dict("os.environ",{"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            app=app_for(self.database)
        with self.db:
            account(self.db,"uploader","synthetic-secret-001","reviewer")
            account(self.db,"B","synthetic-secret-002","supplier","B")
        return app.test_client()

    def reference_bytes(self):
        wb=Workbook()
        wb.active.append(["CID","RMAP Status"])
        wb.active.append(["CID000123","Conformant"])
        content=BytesIO()
        wb.save(content)
        wb.close()
        return content.getvalue()

    def test_binary_gateway_resource_publication_authorization_and_idempotency(self):
        client=self.resource_client()
        content=self.reference_bytes()
        path="/api/minerals/resources"
        query={"filename":"冶炼厂名单.xlsx","size":str(len(content)+512),"kind":"RMAP","version":"V-测试"}
        def raw(headers=HEADERS,params=query,body=content,target=path):
            return client.post(target,headers=headers,query_string=params,data=body,content_type="application/octet-stream")
        sign_in_fixture(client,self.database,"B")
        self.assertEqual(raw().status_code,403)
        sign_in_fixture(client,self.database,"uploader")
        self.assertEqual(raw(headers={}).status_code,403)
        self.assertEqual(raw(target="/api/minerals/tasks").status_code,403)
        self.assertEqual(raw(params={**query,"version":""}).status_code,400)
        self.assertEqual(raw(body=b"encrypted").json["code"],"mineral_unreadable_upload")
        self.assertEqual(self.db.execute("select count(*) from mineral_file").fetchone()[0],0)
        result=raw()
        self.assertEqual(result.status_code,200,result.json)
        self.assertEqual(raw().status_code,400)
        files=list(self.db.execute("select filename,version,evaluated from mineral_file"))
        self.assertEqual(len(files),1)
        self.assertEqual(files[0]["filename"],query["filename"])
        self.assertEqual(files[0]["version"],query["version"])
        self.assertIn("CID000123",files[0]["evaluated"])

    def test_resource_metadata_is_unique_in_form_or_query_and_never_combined(self):
        client=self.resource_client()
        path="/api/minerals/resources"
        content=self.reference_bytes()
        file_info={"filename":"测试 + 名单.xlsx","size":len(content)+512}
        metadata={"kind":"RMAP","version":"V-测试 + 1"}
        def upload(params,form=None):
            return client.post(path,headers=HEADERS,query_string={**file_info,**params},
                               data={**(form or {}),"file":(BytesIO(content),file_info["filename"])})
        sign_in_fixture(client,self.database,"B")
        self.assertEqual(upload(metadata).status_code,403)
        sign_in_fixture(client,self.database,"uploader")
        for params,form in (
            (metadata,metadata), (metadata,{"kind":"CMRT"}), ({"kind":"RMAP"},{"version":"V1"}),
            ({**metadata,"version":["V1","V2"]},{}), ({},{**metadata,"kind":["RMAP","RMAP"]}),
        ):
            with self.subTest(params=params,form=form):
                failure=upload(params,form)
                self.assertEqual(failure.status_code,400)
                self.assertIn("唯一",failure.json["error"])
                self.assertNotIn("code",failure.json)
        self.assertEqual(self.db.execute("select count(*) from mineral_file").fetchone()[0],0)
        self.assertEqual(upload({},{"kind":"RMAP","version":"legacy"}).status_code,200)
        response=upload(metadata)
        self.assertEqual(response.status_code,200,response.json)
        self.assertEqual(upload(metadata).status_code,400)
        records=self.db.execute("select kind,version,active from mineral_file order by active")
        self.assertEqual([(r["kind"],r["version"],r["active"]) for r in records],
                         [("RMAP","legacy",0),("RMAP",metadata["version"],1)])

    def test_rejects_templates_and_reference_lists_misfiled_as_guides(self):
        from test_mineral_excel import report
        client=self.resource_client()
        sign_in_fixture(client,self.database,"uploader")
        for data in [report("CMRT",[]),report("EMRT",[]),self.reference_bytes()]:
            response=client.post("/api/minerals/resources",headers=HEADERS,
                        data={"kind":"GUIDE","version":"1","file":(BytesIO(data),"guide.xlsx")})
            self.assertEqual(response.status_code,400,response.data)
            self.assertRegex(response.json["error"],"CMRT|RMAP")
        self.assertFalse(self.db.execute("select 1 from mineral_file").fetchone())

    def test_gateway_guide_pdf_is_verified_and_limited_to_guide(self):
        client=self.resource_client()
        sign_in_fixture(client,self.database,"uploader")
        path="/api/minerals/resources"
        original=pdf_fixture("GUIDE")
        file_info={"filename":"指南.pdf","size":len(original)+512}
        def raw(body,kind="GUIDE"):
            return client.post(path,headers=HEADERS,content_type="application/octet-stream",data=body,
                               query_string={**file_info,"kind":kind,"version":"1"})
        tsd=raw(b"%TSD-Header-###%company-encrypted")
        self.assertEqual(tsd.status_code,422)
        self.assertEqual(tsd.json["upload_format"],"tsd")
        self.assertEqual(tsd.json["code"],"company_encrypted_upload")
        fake=raw(b"%PDF-not-a-pdf")
        self.assertEqual(fake.status_code,400)
        self.assertNotIn("code",fake.json)
        for kind in ("CMRT","EMRT","RMAP"):
            self.assertEqual(raw(original,kind).status_code,400)
        preview=client.post("/api/minerals/suppliers/preview",headers=HEADERS,data=original,
                            content_type="application/octet-stream",query_string=file_info)
        self.assertEqual(preview.status_code,400)
        self.assertEqual(self.db.execute("select count(*) from mineral_file").fetchone()[0],0)
        result=raw(original)
        self.assertEqual(result.status_code,200,result.json)
        stored=one(self.db,"select data from mineral_blob b join mineral_file f on b.sha=f.sha where f.kind='GUIDE'")
        self.assertEqual(bytes(stored["data"]),original)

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
        self.assertEqual(self.client.post(base+"new/retire").status_code,200)
        for _ in range(2):
            self.assertEqual(self.client.post(base+"old/retire").get_json(),{"ok":True})
        self.assertEqual(one(self.db,"select active from mineral_file where id='old'")["active"],-1)
        self.assertEqual(self.db.execute("select count(*) from audit where action='移除矿产调查旧版资料'").fetchone()[0],2)
        self.assertEqual(self.db.execute("select count(*) from mineral_blob").fetchone()[0],2)
        self.assertTrue(resource_visible_to_supplier(self.db,"old","000123"))
        self.assertFalse(resource_visible_to_supplier(self.db,"old","B"))
        self.assertTrue(resource_visible_to_supplier(self.db,"new","B"))
        with self.db:
            self.db.execute("""insert into mineral_task(id,supplier,title,year,requirements,due,created,creator,updated)
                           values('T3','C','合成',2030,'','2030-12-31','2030-01-10','tester','2030-01-10')""")
        self.assertFalse(resource_visible_to_supplier(self.db,"new","C"))
        self.assertEqual(resources_for_task(self.db,one(self.db,"select * from mineral_task where id='T3'")),[])
        for ident,expected in (("T1","old"),("T2","new")):
            doc=resources_for_task(self.db,one(self.db,"select * from mineral_task where id=?",ident))[0]
            self.assertEqual(doc["id"],expected)
            self.assertEqual(set(doc),{"id","kind","version","sha","filename"})
        with self.db:
            self.db.execute("""insert into mineral_event(id,task,at,actor,action,note)
                values('record','T1','2026-02-10','tester','下载整套调查资料','CMRT new')""")
        self.assertEqual(resources_for_task(self.db,one(self.db,"select * from mineral_task where id='T1'"))[0]["id"],"new")
        self.assertTrue(resource_visible_to_supplier(self.db,"new","000123"))
        self.assertFalse(resource_visible_to_supplier(self.db,"old","000123"))

    def test_removed_current_template_never_falls_back_and_gap_waits_for_first_new_release(self):
        def publish(ident,day):
            with self.db:
                self.db.execute("update mineral_file set active=0 where task is null and kind='EMRT' and active=1")
                self.db.execute("insert into mineral_blob(sha,data) values(?,?)",(ident,ident.encode()))
                self.db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active)
                        values(?,null,'','EMRT',?,'报告.xlsx',?,?,1)""",(ident,ident,ident,day))
        def package(ident):
            task=one(self.db,"select * from mineral_task where id=?",ident)
            return [doc["id"] for doc in resources_for_task(self.db,task)]
        publish("V1","2026-01-01")
        publish("V2","2026-02-01")
        self.assertEqual(self.client.post("/api/minerals/resources/V2/retire").status_code,200)
        with self.db:
            self.db.execute("update mineral_file set retired_at='2026-03-01' where id='V2'")
            for ident,owner,day in (("T1","000123","2026-01-20"),("T2","B","2026-02-20"),("gap","C","2026-03-01")):
                self.db.execute("""insert into mineral_task(id,supplier,title,year,requirements,due,created,creator,updated)
                          values(?,?,'合成',2026,'','2026-12-31',?,'tester',?)""",(ident,owner,day,day))
        self.assertEqual(package("T1"),["V1"])
        self.assertEqual(package("T2"),["V2"])
        self.assertEqual(package("gap"),[])
        for prior in ("V1","V2"):
            self.assertFalse(resource_visible_to_supplier(self.db,prior,"C"))
        publish("V3","2026-04-01")
        self.assertEqual(package("gap"),["V3"])
        publish("V4","2026-05-01")
        self.assertEqual(package("gap"),["V3"])
        self.assertTrue(resource_visible_to_supplier(self.db,"V3","C"))
        self.assertFalse(resource_visible_to_supplier(self.db,"V3","B"))
        self.assertEqual(package("T2"),["V2"])
