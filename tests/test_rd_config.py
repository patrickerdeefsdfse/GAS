"""Staff routing edits, bulk import and safe ERP lookups on SQLite and PostgreSQL."""
from contextlib import closing
from io import BytesIO
from unittest.mock import patch

from app import app_for, account
from core import connect, one
from erp_record_details import store_reference
from mineral_excel import export_rows
from rd_config import read_assignment_file, reviewers_for_items
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


class ConfigTests(DatabaseCase):
    path = "/api/admin/rd-config"

    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            self.app = app_for(self.database)
        with closing(connect(self.database)) as db,db:
            for code,name in [("M00001","测试甲"),("M00002","测试乙")]:
                account(db,"iam:"+code,"synthetic-demo-access","reviewer")
                db.execute("insert into iam_directory_account(account_no,display_name,status) values(?,?,1)",(code,name))
            account(db,"DUMMY","synthetic-demo-access","supplier","DUMMY")
        self.client = self.app.test_client()
        sign_in_fixture(self.client,self.database,"iam:M00001")
        self.data = self.client.get(self.path).get_json()

    def edit(self,action,expected=200,**kw):
        response = self.client.post(self.path,headers=HEADERS,json={"revision":self.data["revision"],"action":action,**kw})
        self.assertEqual(response.status_code,expected,response.data[:300])
        if expected==200:
            self.data = response.get_json()

    def upload(self,body,apply=False,expected=200):
        response = self.client.post(self.path+"/import",headers=HEADERS,content_type="multipart/form-data",
                  data={"file":(BytesIO(body),"rules.xlsx"),"revision":self.data["revision"],"apply":str(int(apply))})
        self.assertEqual(response.status_code,expected,response.data[:300])
        if apply and expected==200:
            self.data = response.json
        return response.json

    def test_members_edit_handover_and_concurrent_revision(self):
        version = self.data["revision"]
        self.edit("save_owner",employee="M00001",display_name="测试甲")
        self.edit("save_owner",employee="M00002",display_name="测试乙")
        self.edit("save_owner",400,employee="M00001",display_name="错误")
        self.edit("save_category",code="0123",category="部件",owner="M00001")
        self.edit("save_category",400,code="0123",category="部件",owner="M00002")
        row = self.data["categories"][0]
        self.edit("delete_category",400,id=row["id"],revision=version)
        self.edit("save_category",id=row["id"],code="0002",category="电机",owner="M00002")
        self.edit("save_category",code="0002",category="配件",owner="")
        self.edit("assign",ids=[r["id"] for r in self.data["categories"]],owner="M00001")
        self.edit("delete_owner",employee="M00001",transfer_to="M00002")
        self.assertEqual([r["owner"] for r in self.data["categories"]],["M00002"]*2)
        self.edit("delete_owner",employee="M00002",transfer_to="")
        self.assertEqual([r["owner"] for r in self.data["categories"]],["",""])
        self.edit("delete_category",id=row["id"])
        self.assertEqual(len(self.data["categories"]),1)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from account where enabled=1")["n"],3)
            self.assertTrue(one(db,"select 1 from audit where action='维护研发配置表'"))

    def test_preview_and_reimport_protect_leading_zeroes(self):
        cols = list(zip("abcdefgh",["分类名称[ptname]","分类代码[partidshow]","模型","类型","成本","采购","姓名","工号"]))
        one_row = dict(a="电机",b="0123",g="测试甲",h="M00001")
        other = dict(a="涂料",b=19999,g="测试乙",h="M00002")
        def sheet(*records):
            return export_rows("配置表",cols,records)
        self.upload(sheet(one_row,dict(other,g="错误")),True,400)
        self.upload(sheet(one_row,one_row),True,400)
        result = self.upload(sheet(one_row,other))
        self.assertEqual(result,dict(added=2,updated=0,unchanged=0,owners_added=2))
        self.assertFalse(self.client.get(self.path).json["categories"])
        self.upload(sheet(one_row,other),True)
        self.upload(sheet(dict(one_row,h="M00002",g="测试乙")),True)
        download = self.client.get(self.path+"/export.xlsx")
        entries,people = read_assignment_file(download.data)
        self.assertEqual(entries,{("0123","电机"):"M00002",("19999","涂料"):"M00002"})
        self.assertEqual(people,{"M00002":"测试乙"})
        self.assertEqual(self.upload(download.data)["unchanged"],2)

    def test_match_exact_erp_first_ambiguous_unknown_and_inactive(self):
        self.edit("save_owner",employee="M00001",display_name="测试甲")
        self.edit("save_owner",employee="M00002",display_name="测试乙")
        for code,category,owner in [("2607","电容","M00001"),("2607","开关","M00002"),
                                    ("19999","其他","M00001"),("1999","其他乙","M00002"),("0123","电机","M00001")]:
            self.edit("save_category",code=code,category=category,owner=owner)
        with closing(connect(self.database)) as db,db:
            for item,code,name in [("R012343","2607开关","开关"),("R012344","2607","未知"),("R012345","8888","其他")]:
                store_reference(db,"items",item,dict(item=item,details=dict(category_code=code,category_name=name)))
            assigned = reviewers_for_items(db,["R012343","R012344","R012345","R199994","R260700","R012346","ABC","QA-012346"])
            self.assertEqual(assigned,{"R012343":"iam:M00002","R012344":None,"R012345":None,"R199994":"iam:M00001",
                                      "R260700":None,"R012346":"iam:M00001","ABC":None,"QA-012346":None})
        result = self.client.get(self.path+"/match?item=R012343").json
        self.assertTrue(result["assigned"])
        self.assertEqual((result["code"],result["display_name"]),("2607","测试乙"))
        with closing(connect(self.database)) as db,db:
            db.execute("update iam_directory_account set status=0 where account_no='M00002'")
        self.assertFalse(self.client.get(self.path+"/match?item=R012343").json["assigned"])

    def test_suppliers_have_no_access(self):
        vendor = self.app.test_client()
        sign_in_fixture(vendor,self.database,"DUMMY")
        for suffix in ["","/match?item=R012343","/export.xlsx"]:
            self.assertEqual(vendor.get(self.path+suffix).status_code,403)
        self.assertEqual(vendor.post(self.path,json={},headers=HEADERS).status_code,403)
        self.assertEqual(vendor.post(self.path+"/import",headers=HEADERS,
                         data={"file":(BytesIO(b"x"),"invalid.xlsx")}).status_code,403)
