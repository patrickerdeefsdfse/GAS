"""Exercise the real mineral upload/parse/submit path with isolated supplier accounts."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from app import account, app_for
from core import connect, one
from test_mineral_excel import empty_declaration, report, table
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


class MineralDeclarationTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_AUTH_MODE":"local","ENV_HTTPS":"0"}):
            app=app_for(self.database)
        self.review,self.supplier=app.test_client(),app.test_client()
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_master(code,name,source,address,synced_at) values('QA-NEW','QA NEW','ERP','','')")
            account(db,"QA-NEW","test-only-supplier","supplier","QA-NEW")
            account(db,"review","test-only-reviewer","reviewer")
        sign_in_fixture(self.supplier,self.database,"QA-NEW")
        sign_in_fixture(self.review,self.database,"review")
        result=self.review.post("/api/minerals/tasks",headers=HEADERS,json={
            "title":"QA","suppliers":[{"code":"QA-NEW","factories":["QA-Factory"]}]})
        self.path="/api/minerals/tasks/"+result.json["ids"][0]

    def upload(self,kind,data,filename,replace_id="",status=200):
        res=self.supplier.post(self.path+"/upload",headers=HEADERS,data={
            "kind":kind,"factory":"QA-Factory","replace_id":replace_id,
            "file":(BytesIO(data),filename),"mode":"append"})
        self.assertEqual(res.status_code,status,res.json)
        return res.json

    def submit(self,status=200):
        res=self.supplier.post(self.path+"/decision",headers=HEADERS,json={"action":"submit"})
        self.assertEqual(res.status_code,status,res.json)
        return res.json

    def publish_list(self):
        data=table("RMAP",[["CID","RMAP Status"],["CID000001","Conformant"]])
        res=self.review.post("/api/minerals/resources",headers=HEADERS,
            data={"kind":"RMAP","version":"QA1","file":(BytesIO(data),"list.xlsx")})
        self.assertEqual(res.status_code,200,res.json)

    def test_complete_empty_declaration_no_reference_is_submittable_without_auto_approval(self):
        for kind in ("CMRT","EMRT"):
            file=self.upload(kind,empty_declaration(kind),kind+".xlsx")
            self.assertTrue(file["not_applicable"])
            self.assertFalse(file["needs_plan"])
            self.assertEqual(file["smelter_count"],0)
        self.assertTrue(self.supplier.get("/api/minerals/tasks").json["items"][0]["can_submit"])
        self.assertTrue(self.supplier.get(self.path).json["can_submit"])
        self.assertFalse(self.submit()["approved"])
        self.publish_list()
        detail=self.review.get(self.path).json
        self.assertEqual(detail["state"],"SUBMITTED")
        for row in detail["factories"][0]["reports"]:
            self.assertEqual(row["rows"],[])
            self.assertTrue(row["not_applicable"])
        self.assertEqual(self.review.post(self.path+"/decision",headers=HEADERS,
                                         json={"action":"approve"}).json["state"],"COMPLETE")

    def test_replace_only_named_report_rollback_parse_errors_and_recheck_cids(self):
        self.publish_list()
        self.upload("EMRT",report("EMRT",[["CID000008","Copper","QA"]]),"other.xlsx")
        keep=self.upload("CMRT",report("CMRT",[["CID000001","Gold","QA"]]),"keep.xlsx")
        legacy=(Path(__file__).parent/"fixtures"/"synthetic-mineral.xls").read_bytes()
        old=self.upload("CMRT",legacy,"report.xls")
        self.assertEqual(old["unlisted_cids"],["CID000013"])
        self.upload("CMRT",b"invalid","bad.xlsx",old["id"],400)
        problem=self.submit(400)["error"]
        self.assertIn("report.xls",problem)
        self.assertIn("CID000013",problem)
        revised=self.upload("CMRT",report("CMRT",[["CID000003","Gold","QA"]]),"new.xlsx",old["id"])
        self.assertEqual(revised["unlisted_cids"],["CID000003"])
        self.assertNotIn("CID000013",self.submit(400)["error"])
        self.upload("CMRT",legacy,"stale.xls",old["id"],400)
        inactive=self.supplier.get("/api/minerals/files/"+old["id"])
        self.assertEqual(inactive.status_code,404)
        detail=self.supplier.get(self.path).json
        reports={r["id"]:r for r in detail["factories"][0]["reports"]}
        self.assertIn(keep["id"],reports)
        self.assertNotIn(old["id"],reports)
        plan={"file_id":revised["id"],"unlisted_scope":reports[revised["id"]]["unlisted_scope"],
              "plan_due":"2099-01-01","plan":"采购将停止使用该来源并在完成更换后提交更新的报告。"}
        saved=self.supplier.post(self.path+"/removal-plan",headers=HEADERS,json=plan)
        self.assertEqual(saved.status_code,200,saved.json)
        self.assertTrue(self.supplier.get(self.path).json["can_submit"])
        self.assertFalse(self.submit()["approved"])
        self.assertEqual(self.review.post(self.path+"/decision",headers=HEADERS,
                                         json={"action":"approve"}).json["state"],"REMEDIATION")
        cleared=self.upload("CMRT",empty_declaration("CMRT"),"clear.xlsx",revised["id"])
        self.assertEqual(cleared["unlisted_cids"],[])
        self.assertTrue(self.supplier.get(self.path).json["can_submit"])
        self.assertFalse(self.submit()["approved"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select submitted from mineral_file where id=?",revised["id"])["submitted"],0)
            self.assertEqual(one(db,"select submitted from mineral_file where id=?",cleared["id"])["submitted"],1)
