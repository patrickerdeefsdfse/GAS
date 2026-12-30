import io
import json
import secrets
from contextlib import closing
from datetime import datetime, timezone
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import load_workbook

from app import account, app_for
from core import connect
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


class SupplierExportTests(DatabaseCase):
    route="/api/admin/suppliers.xlsx"

    def setUp(self):
        super().setUp()
        with patch.dict("os.environ",{"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            self.app=app_for(self.database)
        self.app.config["TESTING"]=True
        self.client=self.app.test_client()
        with closing(connect(self.database)) as db, db:
            for user,role in (("review","reviewer"),("reader","reader"),("machine","integration")):
                account(db,user,secrets.token_urlsafe(24),role)
            for index in range(5):
                code=str(index).zfill(5)
                db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values (?,?,?,?,?,?)",
                           (code,"=2+2" if index==0 else "Factory "+code,"+street","ERP","2026-12-11T18:06:25Z",int(index!=4)))
                if index!=2:
                    db.execute("insert into account(name,role,supplier,salt,digest,enabled) values(?,'supplier',?,?,?,?)",
                               (code,code,b"salt",b"NEVER_EXPORT",int(index!=3)))
                db.execute("insert into contact(supplier,name,email,job) values (?,?,?,?)",
                           (code,"@Alice","hidden@example.invalid","Quality"))
            db.execute("insert into supplier_recovery_mailbox values ('00000','recovery@example.invalid')")
            db.execute("insert into supplier_contact_check values ('00000','2026-12-12')")
            now=datetime.now(timezone.utc).isoformat(timespec="seconds")
            db.execute("insert into supplier_login_device values('d','00000',?,'192.0.2.1','EXCLUDED_AGENT')",(now,))
            db.execute("insert into audit(created,actor,action,detail) values(?, '00000','submit','{}')",(now,))
        sign_in_fixture(self.client,self.database,"review")

    def download(self,**filters):
        response=self.client.post(self.route,json=filters,headers=HEADERS)
        self.assertEqual(response.status_code,200,response.get_json(silent=True))
        self.assertIn("spreadsheetml.sheet",response.content_type)
        self.assertIn("attachment",response.headers["Content-Disposition"])
        self.assertIn("no-store",response.headers["Cache-Control"])
        data=response.data
        response.close()
        with ZipFile(io.BytesIO(data)) as files:
            text=b"".join(files.read(name) for name in files.namelist())
            for forbidden in (b"example.invalid",b"192.0.2.1",b"EXCLUDED_AGENT",b"NEVER_EXPORT",b"<f>"):
                self.assertNotIn(forbidden,text)
        sheet=load_workbook(io.BytesIO(data))["供应商管理"]
        self.assertEqual(int(response.headers["X-Supplier-Count"]),sheet.max_row-1)
        self.assertEqual(sheet.freeze_panes,"C2")
        self.assertEqual(sheet.auto_filter.ref,"A1:L"+str(sheet.max_row))
        return sheet

    def test_recent_inspections_without_master_are_read_only_and_outside_export(self):
        from mineral_iqc import _today
        route="/api/admin/supplier-gaps"
        with closing(connect(self.database)) as db,db:
            day=_today().isoformat()
            for code in ("530014","530020","319999","009999","930011","902762"):
                db.execute("""insert into mineral_iqc_unmatched(day,supplier,supplier_name,factory,reason,synced_at)
                              values(?,?,?,?,?,?)""",(day,code,"送检企业"+code,"工厂","供应商无唯一匹配",day))
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('530020','停用','','ERP','',0)")
        response=self.client.get(route).get_json()
        self.assertEqual([r["code"] for r in response["rows"]],["009999","319999","530014","902762","930011"])
        self.assertEqual(self.client.get(route,query_string={"q":"送检企业5300"}).get_json()["total"],1)
        with closing(connect(self.database)) as db,db:
            self.assertIsNone(db.execute("select code from supplier_master where code='530014'").fetchone())
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('530014','送检企业530014','','ERP','',1)")
        self.assertEqual(self.client.get(route,query_string={"q":"530014"}).get_json()["total"],0)
        sign_in_fixture(self.client,self.database,"reader")
        self.assertEqual(self.client.get(route).status_code,403)

    def test_columns_dates_and_formulas(self):
        sheet=self.download(activity="all",directory="1")
        self.assertEqual(list(sheet.values)[0],("供应商编码","供应商名称","活跃状态","最近登录","最近业务操作","地址",
                                                "来源","同步时间","供应商状态","联系人","账号状态","联系方式确认日期"))
        self.assertEqual([cell.value for cell in sheet[2]][:3],["00000","=2+2","近 30 天活跃"])
        self.assertEqual([cell.value for cell in sheet[2]][5:],
                         ["+street","ERP","26-12-12 02:06","有效","@Alice","已启用","26-12-12"])
        self.assertTrue(all(cell.data_type=="s" for cell in sheet[2]))
        self.assertRegex(sheet["D2"].value,r"^\d\d-\d\d-\d\d \d\d:\d\d$")
        self.assertEqual(sheet["D2"].value,sheet["E2"].value)
        self.assertEqual(sheet["D3"].value,"从未登录")
        self.assertEqual(sheet["K4"].value,"未创建")
        self.assertEqual(sheet["K5"].value,"已停用")
        self.assertEqual(sheet["I6"].value,"停用")

    def test_exact_current_catalog_filters_all_pages_and_contact_batches(self):
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into supplier_master(code,name,address,source,synced_at,active) values (?,?,'Home','ERP','',1)",
                           [(f"Q{i:04}","Factory 100%_") for i in range(403)])
            db.executemany("insert into contact(supplier,name,email,job) values (?,'Alice','hidden@example.invalid','Quality')",
                           [(f"Q{i:04}",) for i in range(403)])
        for filters in [dict(q="Factory",contact="quality",active="1",account="enabled",activity="pending_activation",
                             columns=json.dumps({"name":"Factory","code":"000","contact_names":"Alice"})),
                        dict(q="100%_",contact="hidden@",active="1",account="missing",activity="all",
                             columns=json.dumps({"address":"Home","source":"ERP","code":"Q"})),
                        dict(q="missing",activity="zombie")]:
            catalog=[]
            for page in range(1,6):
                result=self.client.get("/api/catalog/suppliers",query_string={**filters,"page":page,"limit":100,"directory":"1"}).json
                catalog.extend(s["code"] for s in result["rows"])
                if len(catalog)>=result["total"]:
                    break
            rows=list(self.download(**filters,directory="1").values)[1:]
            self.assertEqual([r[0] for r in rows],catalog)
            if filters["q"]=="100%_":
                self.assertEqual((len(rows),rows[-1][9]),(403,"Alice"))
            if filters["q"]=="Factory":
                self.assertEqual(catalog,["00001"])

    def test_login_and_activity_filters_export_same_codes_as_directory(self):
        with closing(connect(self.database)) as db, db:
            db.execute("update supplier_login_device set at_time='2026-10-01T16:00:00+00:00' where name='00000'")
        for filters,want in [
                (dict(login="range",login_from="2026-10-02",login_to="2026-10-02",active="1"),["00000"]),
                (dict(login="range",login_to="2026-10-01"),[]),
                (dict(login="never",activity="disabled",active="1"),["00003"]),
                (dict(login="never",activity="missing",active="1"),["00002"]),
                (dict(login="never",activity="awaiting_activation",active="0"),["00004"]),
                (dict(login="seen",activity="enabled"),["00000"])]:
            with self.subTest(filters=filters):
                query=dict(directory="management",**filters)
                result=self.client.get("/api/catalog/suppliers",query_string=query).json
                self.assertEqual([r["code"] for r in result["rows"]],want)
                self.assertEqual([r[0] for r in list(self.download(**query).values)[1:]],want)

    def test_reference_filter_redacts_contact_from_export(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('0012','关联厂','','ERP','',1)")
            db.execute("insert into supplier_reference_contact(supplier,supplier_name,name,email,batch) values('0012','关联厂','旧联系人','history@example.invalid','trial')")
        for query in ({"contact":"HISTORY@"},{"contact_state":"reference"}):
            result=list(self.download(**query).values)
            self.assertEqual(len(result),2)
            self.assertEqual(result[1][9],"旧系统待核实")
            self.assertNotIn("旧联系人",str(result))

    def test_management_scope_filters_before_paging_totals_contacts_and_export(self):
        with closing(connect(self.database)) as db,db:
            db.execute("update supplier_master set name='张三' where substr(code,1,2)='00'")
            for code in ("319999","900001","902762","9027620","531111","531112","QA-TEST"):
                db.execute("insert into supplier_master(code,name,source,active,address,synced_at) values (?,?,'ERP',?,'','')",
                           (code,"示例厂 "+code,int(code!="531112")))
                db.execute("insert into account(name,role,supplier,salt,digest,enabled) values(?,'supplier',?,?,?,?)",
                           (code,code,b"salt",b"NEVER_EXPORT",int(code!="QA-TEST")))
                db.execute("insert into contact(supplier,name,email,job) values(?,'示例联系人','hidden@example.invalid','Quality')",(code,))
        def catalog(kind="suppliers",**filters):
            result=self.client.get("/api/catalog/"+kind,query_string=filters)
            self.assertEqual(result.status_code,200)
            return result.json
        selection={"directory":"management","activity":"all"}
        first=catalog(**selection,limit=2)
        self.assertEqual(first["total"],12)
        self.assertEqual(first["activity_summary"]["enabled"],9)
        self.assertEqual(first["activity_summary"]["pending_activation"],8)
        expected=["00000","00001","00002","00003","00004","319999","531111","531112",
                  "900001","902762","9027620","QA-TEST"]
        pages=[catalog(**selection,limit=2,page=page,activity_summary="0") for page in range(2,7)]
        self.assertEqual([r["code"] for p in [first,*pages] for r in p["rows"]],expected)
        self.assertEqual(first["rows"][0]["contact_names"],"@Alice")
        self.assertEqual([r["code"] for r in catalog(**selection,active="0")["rows"]],["00004","531112"])
        self.assertEqual([r[0] for r in list(self.download(**selection,active="0").values)[1:]],["00004","531112"])
        self.assertEqual([r[0] for r in list(self.download(**selection).values)[1:]],expected)
        self.assertEqual(catalog(**selection,q="319999")["total"],1)
        self.assertEqual([r["code"] for r in catalog(**selection,account="disabled")["rows"]],["00003","QA-TEST"])
        self.assertEqual(catalog(**selection,columns=json.dumps({"code":"902762"}))["total"],2)
        self.assertEqual(catalog("directory-contacts",directory="management")["total"],12)
        self.assertEqual(catalog("directory-contacts",directory="management",supplier="00000")["total"],1)
        self.assertEqual(catalog("directory-contacts",supplier="00000")["total"],1)
        self.assertEqual(catalog(target_q="319999",active=1)["total"],1)
        self.assertEqual(catalog(q="531112")["total"],1)
        self.assertEqual(catalog()["total"],12)

    def test_business_roster_from_all_masters_matches_contacts_export_and_survey(self):
        fixtures = [
            ("00121","林明"),("00122","周小明（深圳）"),("00123","张三12345"),
            ("00124","华兴电子"),("00125","新明科技有限公司"),("00126","Factory"),
            ("319001","间采公司"),("900002","费用公司"),("902762","蓝色河谷"),
            ("530014","新同步厂商"),("530020","无送检资料"),("530021","停用厂商"),
            ("QA-INTERNAL","内部测试厂商")]
        with closing(connect(self.database)) as db,db:
            for code,name in fixtures:
                source="内部测试" if code.startswith("QA-") else "ERP"
                db.execute("insert into supplier_master(code,name,source,active,address,synced_at) values (?,?,?,?,'','')",
                           (code,name,source,int(code!="530021")))
                db.execute("insert into contact(supplier,name,email,job) values(?,?,?,'质量')",
                           (code,name,code+"@example.invalid"))
            db.execute("insert into supplier_directory_review values(?,?,?,?)",
                       ("530020","无送检资料","old","近两年无送检记录"))
        codes={c for c,_ in fixtures}
        want=codes-{"QA-INTERNAL"}
        def get(kind,**query):
            return self.client.get("/api/catalog/"+kind,query_string=query).get_json()
        for kind,field in (("suppliers","code"),("directory-contacts","supplier")):
            visible=get(kind,directory="management",limit=100)["rows"]
            self.assertEqual({v[field] for v in visible}&codes,want)
        self.assertEqual(set(get("active-supplier-codes")["codes"])&codes,want-{"530021"})
        self.assertEqual({r[0] for r in list(self.download().values)[1:]}&codes,want)
        self.assertEqual(get("active-supplier-codes",target_q="QA-IN")["total"],0)
        self.assertEqual(get("active-supplier-codes",target_q="qa-internal")["codes"],["QA-INTERNAL"])
        self.assertEqual(get("directory-contacts",directory="management",target_q="QA-INTERNAL")["total"],1)
        self.assertEqual(get("suppliers",directory="management",q="QA-INTERNAL")["total"],1)
        self.assertEqual({r[0] for r in list(self.download(directory="1").values)[1:]}&codes,want)
        for code in ("530021","QA-INTERNAL"):
            result=self.client.post("/api/admin/survey",headers=HEADERS,json={
                "title":"名录复核","prompt":"测试","due":"2099-01-01","suppliers":["530014",code]})
            self.assertEqual(result.status_code,400)
            self.assertIn("名录",result.json["error"])
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select count(*) from survey_batch").fetchone()[0],0)
            self.assertEqual(db.execute("select count(*) from supplier_master").fetchone()[0],len(fixtures)+5)

    def test_inactive_listing_cannot_create_accounts_or_send_invitations(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('912345','停用公司','','ERP','',0)")
        for code in ("00004","912345"):
            response=self.client.post("/api/admin/supplier_account",headers=HEADERS,json={
                "supplier":code,"enabled":True,"recovery_email":"blocked@example.invalid","email_activation":True})
            self.assertEqual(response.status_code,400)
            self.assertIn("停用",response.json["error"])
            self.assertEqual(self.client.post("/api/admin/supplier-invite",headers=HEADERS,
                                             json={"supplier":code}).status_code,400)
        with closing(connect(self.database)) as db:
            self.assertIsNone(db.execute("select name from account where supplier='912345'").fetchone())
            self.assertIsNone(db.execute("select supplier from supplier_recovery_mailbox where supplier in ('912345','00004')").fetchone())

    def test_role_validation_and_invalid_filter_fail_closed(self):
        for name in ("reader","machine","00000"):
            client=self.app.test_client()
            sign_in_fixture(client,self.database,name)
            self.assertEqual(client.post(self.route,json={},headers=HEADERS).status_code,403)
        self.assertEqual(self.client.post(self.route,json={}).status_code,403)
        for bad in ({"active":"garbage"},{"activity":"wrong"},{"columns":'{"password":"x"}'},
                    {"extra":"1"},{"q":[]},{"columns":{}},{"account":"bad"},{"login":"never","login_to":"2026-10-01"}):
            self.assertEqual(self.client.post(self.route,json=bad,headers=HEADERS).status_code,400)
