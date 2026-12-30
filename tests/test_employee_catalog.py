"""Employee ERP directories retain full reach without serializing them on the homepage."""
import json
import secrets
from contextlib import closing
from unittest.mock import patch

from app import account, app_for
from core import connect
from test_workflows import DatabaseCase, sign_in_fixture


class EmployeeCatalogTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            self.app = app_for(self.database)
        self.client = self.app.test_client()
        with closing(connect(self.database)) as db, db:
            secret = secrets.token_urlsafe(22)
            for name,role,supplier in (("review","reviewer",""),("vendor","supplier","QA-S"),("machine","integration","")):
                account(db,name,secret,role,supplier)
            for i in range(42):
                db.execute("insert into item(code,description) values (?,?)",
                           (f"CAT-{i:03}", "报告含 100%_值" if i==41 else "合成物料"))
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('QA-S','测试厂','','ERP','',1)")
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('OLD','停用厂','','ERP','',0)")
            db.execute("insert into relation values('CAT-041','QA-S','ONE','',1,'')")
            db.execute("insert into relation values('CAT-041','OLD','TWO','',1,'')")
            db.execute("insert into relation values('CAT-041','NEW','THREE','',1,'')")
            for item in ("CAT-041","CAT-040"):
                db.execute("insert into bom values('PROJECT','BOM',?)",(item,))
        sign_in_fixture(self.client,self.database,"review")

    def test_page_search_scope_and_eligibility(self):
        slim=self.client.get("/api/overview?slim=1").get_json()
        self.assertTrue(slim["catalog_available"]["relations"])
        self.assertTrue(all(slim[k]==[] for k in ("items","boms","relations","suppliers")))
        self.assertEqual(len(self.client.get("/api/overview").json["items"]),42)
        get=lambda kind,**params: self.client.get("/api/catalog/"+kind,query_string=params)
        self.assertEqual(get("items",page=3).json["rows"][1]["code"],"CAT-041")
        self.assertEqual(get("items",q="%_").json["total"],1)
        self.assertEqual(get("items",q="cat-041").json["rows"][0]["code"],"CAT-041")
        self.assertEqual(get("boms").json,{"rows":[{"project":"PROJECT","bom":"BOM"}],"total":1})
        self.assertEqual(get("relations",scope="demo").json["total"],1)
        self.assertEqual(get("relations",scope="formal").json["total"],2)
        self.assertEqual({r["supplier"] for r in get("relations",item="CAT-041",eligible=1).json["rows"]},{"QA-S","NEW"})
        self.assertEqual(get("active-supplier-codes").json["codes"],["QA-S"])
        self.assertEqual(get("suppliers",account="missing",active="1").json["rows"][0]["code"],"QA-S")
        with closing(connect(self.database)) as db,db:
            db.execute("insert into contact(supplier,name,email,job) values('QA-S','测试联系人','contact@example.invalid','品质')")
        self.assertEqual(get("suppliers",contact="品质").json["total"],1)
        self.assertEqual(get("suppliers",contact="品质",directory="1").json["rows"][0]["contact_names"],"测试联系人")
        self.assertEqual(get("contacts",supplier="QA-S",q="品质").json["total"],1)
        self.assertEqual(get("contacts",supplier="QA-S",q="另一个人").json["rows"],[])
        self.assertEqual(self.client.get("/api/overview?slim=1").json["contacts"],[])
        self.assertTrue(self.client.get("/api/overview").json["contacts"])
        self.assertEqual(get("suppliers",contact="另一个名字").json["rows"],[])
        self.assertEqual(get("items",limit=101).status_code,400)
        self.assertEqual(get("items",page="x").status_code,400)

    def test_reference_contact_is_management_only_never_a_recipient(self):
        with closing(connect(self.database)) as db,db:
            account(db,"read",secrets.token_urlsafe(24),"reader","")
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('0012','关联厂','','ERP','',1)")
            db.execute("insert into supplier_reference_contact(supplier,supplier_name,name,email,batch) values('0012','关联厂','旧联系人','history@example.invalid','trial')")
        endpoint="/api/catalog/"
        def get(kind,**params):
            return self.client.get(endpoint+kind,query_string=params).json
        self.assertEqual(get("contacts",supplier="0012")["total"],0)
        self.assertEqual(get("role-contacts",supplier="0012")["total"],0)
        self.assertNotIn("history@example.invalid",self.client.get("/api/overview").text)
        self.assertEqual(get("suppliers",contact_state="missing")["total"],2)
        for filters in ({"contact":"HISTORY@"},{"contact_state":"reference"},
                        {"columns":json.dumps({"contact_names":"旧联系人"})}):
            data=get("suppliers",directory="1",**filters)
            self.assertEqual(data["total"],1)
            self.assertEqual(data["rows"][0]["contact_names"],"旧联系人（旧系统待核实）")
            self.assertNotIn("history@example.invalid",str(data))
        entry,=get("directory-contacts",supplier="0012",q="旧系统待核实")["rows"]
        self.assertIsNone(entry["id"])
        self.assertEqual((entry["supplier_name"],entry["email"],entry["phone"]),("关联厂","history@example.invalid",""))
        for user in ("read","vendor","machine"):
            client=self.app.test_client()
            sign_in_fixture(client,self.database,user)
            for kind in ("directory-contacts","suppliers?contact=HISTORY@"):
                result=client.get(endpoint+kind)
                if user=="read":
                    self.assertEqual(result.json["total"],0)
                else:
                    self.assertEqual(result.status_code,403)
        for change in ("update supplier_master set name='同号新厂' where code='0012'",
                       "update supplier_master set active=0 where code='0012'",
                       "insert into supplier_recovery_mailbox values('OLD','HISTORY@example.invalid')",
                       "insert into contact(supplier,email) values('OLD','history@example.invalid')"):
            with closing(connect(self.database)) as db,db:
                db.execute(change)
            self.assertEqual(get("suppliers",contact_state="reference")["total"],0)
            self.assertEqual(get("directory-contacts",supplier="0012")["total"],0)
            with closing(connect(self.database)) as db,db:
                db.execute("update supplier_master set name='关联厂',active=1 where code='0012'")
                db.execute("delete from supplier_recovery_mailbox where supplier='OLD'")
                db.execute("delete from contact where supplier='OLD'")
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_role_contact values('0012','环保负责人','已登记','lead@example.invalid','000')")
        self.assertEqual(get("suppliers",contact_state="registered",directory="1")["rows"][0]["contact_names"],"已登记")
        self.assertEqual(get("directory-contacts",supplier="0012")["rows"][0]["origin"],"供应商负责人")
        self.assertEqual(get("suppliers",contact_state="reference")["total"],0)
        self.assertEqual(get("directory-contacts",q="HISTORY@")["total"],0)

    def test_isp_reference_missing_name_or_email_and_no_login_use(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('0023','测厂','','ERP','',1)")
            db.execute("insert into supplier_reference_contact values('0023','测厂','','','trial','13800000000','ISP')")
            db.execute("insert into supplier_reference_contact values('0023','测厂','','isp@example.invalid','trial','','ISP')")
        endpoint="/api/catalog/"
        get=lambda k,**kw:self.client.get(endpoint+k,query_string=kw).json
        self.assertEqual(get('directory-contacts',supplier='0023')['total'],2)
        for filters in (dict(contact='1380000'),dict(columns=json.dumps(dict(contact_names='ISP'))),dict(contact='ISP@')):
            page=get('suppliers',directory=1,**filters)
            self.assertEqual(page['total'],1)
            self.assertEqual(page['rows'][0]['contact_names'],'ISP待核实')
        self.assertEqual(get("contacts",supplier="0023")["total"],0)
        with closing(connect(self.database)) as db,db:
            db.execute("insert into contact(supplier,name,email,phone) values('OTHER','测试','other@example.invalid','13800000000')")
        self.assertEqual(get('directory-contacts',supplier='0023')['total'],1)

    def test_directory_supplier_search_keeps_scope_pagination_and_add_target_separate(self):
        with closing(connect(self.database)) as db,db:
            account(db,"read",secrets.token_urlsafe(24),"reader","")
            companies=[(f"051{i:03}",f"示例Alpha%_厂{i}") for i in range(22)]
            companies+=[("051022","示例Alpha%_厂待核实"),("051023","示例Alpha%_厂未登记"),
                        ("311111","示例Alpha%_厂间采"),("911111","示例Alpha%_厂费用"),("001111","王小明")]
            db.executemany("insert into supplier_master(code,name,address,source,synced_at,active) values(?,?,'','ERP','',1)",companies)
            db.executemany("insert into contact(supplier,name,email,job) values(?,?,?,'质量')",
                           [(code,"示例联系人"+code,code+"@example.invalid") for code,_ in companies if code not in ("051022","051023")])
            db.execute("insert into supplier_reference_contact(supplier,supplier_name,name,email,batch) values('051022','示例Alpha%_厂待核实','参考','ref@example.invalid','trial')")
        endpoint="/api/catalog/directory-contacts"
        def get(term,client=self.client,**filters):
            return client.get(endpoint,query_string=dict(directory="management",target_q=term,**filters))
        result=get(" alpha%_ ",page=2).json
        self.assertEqual(result["total"],25)
        self.assertEqual([r["supplier"] for r in result["rows"]],["051020","051021","051022","311111","911111"])
        self.assertTrue(result["more_supplier_choices"])
        self.assertEqual(len(result["supplier_choices"]),10)
        self.assertEqual(get("05102",q="021@example").json["total"],1)
        self.assertEqual(len(get("05102",q="021@example").json["supplier_choices"]),4)
        self.assertEqual(get("05102",supplier="051020",q="质量").json["total"],1)
        self.assertEqual(get("05102",columns=json.dumps({"name":"示例"})).json["total"],2)
        missing=get("未登记").json
        self.assertEqual(missing["total"],0)
        self.assertEqual(missing["supplier_choices"],[dict(code="051023",name="示例Alpha%_厂未登记")])
        for term,code in (("停用厂","OLD"),("间采","311111"),("费用","911111"),("王小明","001111")):
            self.assertEqual([r["code"] for r in get(term).json["supplier_choices"]],[code])
        for term in ("示例联系人","alpha%ZZ"):
            self.assertEqual(get(term).json["supplier_choices"],[])
        self.assertEqual(get("示例",scope="demo").json["supplier_choices"],[])
        self.assertEqual(get("示例",scope="demo").json["total"],0)
        self.assertEqual(get("x"*201).status_code,400)
        self.assertEqual(self.client.get(endpoint+"?directory=management&target_q=a&target_q=b").status_code,400)
        for user in ("read","vendor","machine"):
            client=self.app.test_client()
            sign_in_fixture(client,self.database,user)
            response=get("051022",client)
            if user=="read":
                self.assertEqual(response.json["total"],0)
                self.assertNotIn("ref@example.invalid",response.text)
            else:
                self.assertEqual(response.status_code,403)

    def test_survey_selection_matches_visible_code_and_name_only(self):
        with closing(connect(self.database)) as db, db:
            for i in range(23):
                db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values (?,?,?,'ERP','',1)",
                           (f"X-{i:03}","元件%_厂","测试厂"))
        url="/api/catalog/active-supplier-codes"
        for term,expected in (("ERP",0),("测试厂",1),("x-00",10),(" %_ ",23),("停用厂",0)):
            bulk=self.client.get(url,query_string={"target_q":term}).get_json()
            records=[]
            for page in [1,2]:
                data=self.client.get("/api/catalog/suppliers",query_string={"target_q":term,"active":1,"page":page}).get_json()
                self.assertEqual(data["total"],expected)
                records.extend(row["code"] for row in data["rows"])
            self.assertEqual(bulk,{"codes":sorted(records),"target_q":term,"total":expected})
        self.assertEqual(self.client.get(url).json["total"],24)
        for term in (" ", "a"*201):
            self.assertEqual(self.client.get(url,query_string={"target_q":term}).status_code,400)
        self.assertEqual(self.client.get(url+"?target_q=X&target_q=Y").status_code,400)

    def test_notice_deliveries_load_on_demand_and_iam_defaults_to_slim(self):
        endpoint="/api/admin/notice-deliveries"
        with closing(connect(self.database)) as db, db:
            for name in ("iam:catalog-admin","iam:catalog-staff"):
                account(db,name,secrets.token_urlsafe(22),"reviewer")
            db.execute("insert into employee_administrator(account_name) values(?)",("iam:catalog-admin",))
            db.executemany("insert into notice(kind,ref,recipient,status) values(?,?,?,?)",
                           [("新公告",str(i)+"@QA-S","qa@example.invalid","待重试") for i in range(1,203)])
            db.execute("""insert into notice_delivery(notice_id,attempts,last_error)
                          select id,2,'邮件通道异常' from notice where ref='202@QA-S'""")
        full=self.client.get("/api/overview").json
        self.assertEqual(len(full["items"]),42)
        self.assertEqual(len(full["notices"]),200)
        self.assertEqual(full["notices"][0]["supplier"],"QA-S")
        self.assertEqual(full["notices"][0]["attempts"],2)
        self.assertEqual(self.client.get(endpoint).json["notices"],full["notices"])
        admin,staff=self.app.test_client(),self.app.test_client()
        sign_in_fixture(admin,self.database,"iam:catalog-admin")
        sign_in_fixture(staff,self.database,"iam:catalog-staff")
        with patch("notification_worker.notice_owners",side_effect=AssertionError("overview loaded delivery records")):
            self.assertEqual(self.client.get("/api/overview?slim=1").json["notices"],[])
            self.assertEqual(staff.get("/api/overview?slim=0").json["notices"],[])
            self.app.config["AUTH_MODE"]="iam_supplier"
            default=admin.get("/api/overview").json
            for field in ("items","relations","suppliers","boms","notices"):
                self.assertEqual(default[field],[])
            self.assertTrue(default["catalog_available"]["relations"])
        self.assertEqual(staff.get(endpoint).status_code,403)
        self.assertEqual(staff.get("/api/overview?slim=0").json["notices"],[])
        self.assertEqual(admin.get(endpoint).json["notices"],full["notices"])
        for query in ("slim=0", "slim=false", "slim=0&slim=1"):
            minimal = admin.get("/api/overview?" + query).json
            for field in ("items","relations","suppliers","boms","notices"):
                self.assertEqual(minimal[field],[])
        self.app.config["AUTH_MODE"]="local"
        self.assertEqual(self.client.get("/api/overview?slim=0").json["notices"],full["notices"])

    def test_integration_cannot_identify_supplier_reports(self):
        client=self.app.test_client()
        sign_in_fixture(client,self.database,"machine")
        response=client.post("/api/report-identity/1",json={},headers={"X-Workbench":"1"})
        self.assertEqual(response.status_code,403)
        self.assertTrue(response.json["error"])

    def test_supplier_and_machine_cannot_read_staff_catalogs(self):
        for name in ("vendor","machine"):
            client=self.app.test_client()
            sign_in_fixture(client,self.database,name)
            self.assertEqual(client.get("/api/admin/notice-deliveries").status_code,403)
            for kind in ("items","suppliers","active-supplier-codes","contacts","role-contacts"):
                self.assertEqual(client.get("/api/catalog/"+kind).status_code,403)
            if name=="vendor":
                result=client.get("/api/overview?slim=1").json
                self.assertEqual([s["code"] for s in result["suppliers"]],["QA-S"])
                self.assertNotIn("catalog_available",result)
                self.assertNotIn("notices",result)

    def test_employee_supplier_names_are_exact_and_business_rows_are_scoped(self):
        endpoint="/api/catalog/supplier-names"
        def lookup(client,codes):
            return client.post(endpoint,json={"codes":codes},headers={"X-Workbench":"1"})
        self.assertEqual(lookup(self.client,["OLD","QA-S","QA-S","QA","%","NEW"]).json,
                         {"names":{"QA-S":"测试厂","OLD":"停用厂"}})
        self.assertEqual(lookup(self.client,[]).json,{"names":{}})
        for invalid in (["QA-S"]*101,"QA-S",["QA-S",None],["QA\x00S"]):
            self.assertEqual(lookup(self.client,invalid).status_code,400)
        with closing(connect(self.database)) as db,db:
            db.execute("insert into material(id,name,class,model,maker,supplier,state) values('M1','演练','金属','A1','原厂','QA-S','DRAFT')")
            db.execute("insert into task(item,supplier,kind,reason) values('CAT-041','QA-S','环保调查','合成')")
        overview=self.client.get("/api/overview?slim=1").json
        self.assertEqual(overview["suppliers"],[])
        self.assertEqual(overview["materials"][0]["supplier_name"],"测试厂")
        self.assertEqual(self.client.get("/api/material?material=M1").json["material"]["supplier_name"],"测试厂")
        task=overview["tasks"][0]
        self.assertEqual(task["supplier_name"],"测试厂")
        self.assertEqual(self.client.get("/api/tasks/"+str(task["id"])).json["task"]["supplier_name"],"测试厂")
        for name in ("vendor","machine"):
            client=self.app.test_client()
            sign_in_fixture(client,self.database,name)
            self.assertEqual(lookup(client,["OLD"]).status_code,403)
            if name=="vendor":
                self.assertNotIn("supplier_name",client.get("/api/material?material=M1").json["material"])

    def test_column_search_matches_before_pagination_and_combines_filters(self):
        def get(kind,columns,**options):
            return self.client.get("/api/catalog/"+kind,query_string={"columns":json.dumps(columns),**options})
        matches=get("items",{"code":"CAT-0","description":"100%_"},limit=1).json
        self.assertEqual((matches["total"],matches["rows"][0]["code"]),(1,"CAT-041"))
        self.assertEqual(get("items",{"description":"合成物料"},page=2,limit=1).json["total"],41)
        for key in ("supplier","supplier_name"):
            result=get("relations",{key:"测试","mpn":"on"},item="CAT-041",eligible=1).json
            self.assertEqual([(r["supplier"],r["supplier_name"]) for r in result["rows"]],[("QA-S","测试厂")])
        self.assertIsNone(get("relations",{"supplier":"NEW"}).json["rows"][0]["supplier_name"])
        self.assertEqual(get("relations",{"supplier":"OLD"},q="停用",eligible=1,item="CAT-041").json["total"],0)
        with closing(connect(self.database)) as db,db:
            db.execute("insert into contact(supplier,name,email,job) values('QA-S','李某','staff@example.invalid','品质')")
            db.execute("insert into supplier_role_contact(supplier,name,role,email,phone) values('OLD','陈某','采购','other@example.invalid','000')")
            db.execute("update supplier_master set synced_at='2026-12-13T16:25:00+00:00' where code='QA-S'")
        self.assertEqual(get("contacts",{"supplier":"测试厂","name":"李","email":"@example"}).json["total"],1)
        self.assertEqual(get("role-contacts",{"supplier":"停用厂","role":"采购"}).json["total"],1)
        self.assertEqual(get("suppliers",{"contact_names":"陈","active":"0"}).json["rows"][0]["code"],"OLD")
        self.assertEqual(get("suppliers",{"synced_at":"26-12-14 00:25","active":"1"}).json["total"],1)
        self.assertEqual(get("suppliers",{"synced_at":"26-12-13"}).json["total"],0)
        for bad in (["code"],{"code":["CAT"]},{"not_a_column":"x"},{"code":"Z"*201},{"code":"bad\x00val"}):
            self.assertEqual(get("items",bad).status_code,400)
