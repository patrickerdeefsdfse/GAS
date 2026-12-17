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
        self.assertEqual(first["total"],3)
        self.assertEqual(first["activity_summary"]["enabled"],2)
        self.assertEqual(first["activity_summary"]["pending_activation"],2)
        second=catalog(**selection,limit=2,page=2,activity_summary="0")
        expected=["531111","902762","QA-TEST"]
        self.assertEqual([r["code"] for r in first["rows"]+second["rows"]],expected)
        self.assertEqual(first["rows"][0]["contact_names"],"示例联系人")
        self.assertEqual([r[0] for r in list(self.download(**selection).values)[1:]],expected)
        self.assertEqual(catalog(**selection,q="319999")["total"],0)
        self.assertEqual(catalog(**selection,account="disabled")["rows"][0]["code"],"QA-TEST")
        self.assertEqual(catalog(**selection,columns=json.dumps({"code":"902762"}))["total"],1)
        self.assertEqual(catalog("directory-contacts",directory="management")["total"],3)
        self.assertEqual(catalog("directory-contacts",directory="management",supplier="00000")["total"],0)
        self.assertEqual(catalog("directory-contacts",supplier="00000")["total"],1)
        self.assertEqual(catalog(target_q="319999",active=1)["total"],1)
        self.assertEqual(catalog(q="531112")["total"],1)
        self.assertEqual(catalog()["total"],12)

    def test_role_validation_and_invalid_filter_fail_closed(self):
        for name in ("reader","machine","00000"):
            client=self.app.test_client()
            sign_in_fixture(client,self.database,name)
            self.assertEqual(client.post(self.route,json={},headers=HEADERS).status_code,403)
        self.assertEqual(self.client.post(self.route,json={}).status_code,403)
        for bad in ({"active":"garbage"},{"activity":"wrong"},{"columns":'{"password":"x"}'},
                    {"extra":"1"},{"q":[]},{"columns":{}},{"account":"bad"}):
            self.assertEqual(self.client.post(self.route,json=bad,headers=HEADERS).status_code,400)
