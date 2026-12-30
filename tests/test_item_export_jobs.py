"""Offline dossier job and streamed OOXML regression tests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
import time
from unittest.mock import patch

from openpyxl import load_workbook

from app import account, app_for
from core import Problem, connect
from employee_downloads import _root
from erp_legacy_bom import PROJECT
import item_export_jobs as jobs
from test_workflows import WorkbenchCase, sign_in_fixture


class ItemExportJobTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        with closing(connect(self.database)) as db,db:
            self.root = _root(db)
            db.executemany("insert into item values(?,?)",[("PRD","=测试"),
                           ("SUB","主板"),("CHILD","电阻"),("NONE","无供货")])
            db.executemany("insert into bom values(?,?,?)",[(PROJECT,"PRD","SUB"), (PROJECT,"SUB","CHILD")])

    def start(self,item="PRD",user="review",expected=202,**kwargs):
        query = dict(export="dossier",download="files",scope="formal",**kwargs)
        if item:
            query["item"]=item
        response=self.clients[user].get("/api/item",query_string=query,headers={"Prefer":"respond-async"})
        self.assertEqual(response.status_code,expected,response.json)
        return response.json

    def status(self,job,status=200,user="review"):
        return self.get("/api/item-exports/"+job,user=user,status=status).json

    def finish(self,job):
        for _ in range(200):
            result=self.clients["review"].get("/api/item-exports/"+job)
            if result.status_code!=202:
                self.assertEqual(result.status_code,200,result.json)
                return result.json
            time.sleep(.05)
        self.fail("Export worker did not finish")

    def test_async_merged_headers_literal_labels_and_empty_product(self):
        self.start(user="vendor",expected=403)
        self.start(item="unknown",expected=404)
        for item in ("PRD","NONE"):
            result=self.finish(self.start(item)["job"])
            self.assertEqual(len(result["files"]),1)
            entry=result["files"][0]
            self.assertEqual(entry["name"], item+"-物料明细.xlsx")
            self.get(entry["url"],user="vendor",status=403)
            with self.get(entry["url"]) as response:
                self.assertEqual(response.content_length,entry["size"])
                wb=load_workbook(BytesIO(response.data))
            self.addCleanup(wb.close)
            self.assertIn("H1:Q1",str(wb["物料明细"].merged_cells))
            self.assertEqual(wb["物料明细"].freeze_panes,"C3")
            if item=="PRD":
                sheet=wb["BOM清单"]
                self.assertEqual(sheet["E2"].data_type,"s")
                self.assertEqual([sheet.row_dimensions[i].outlineLevel for i in range(2,5)],[0,1,2])
                self.assertEqual([row[3] for row in list(sheet.values)[1:]],["PRD","SUB","CHILD"])
            else:
                self.assertEqual(wb.active.title,"料号清单")
                self.assertGreater(result["warnings"],0)

    def test_shared_status_dedup_capacity_recovery_and_ownership(self):
        with closing(connect(self.database)) as db,db:
            account(db,"colleague","test-private-pass-2026","reviewer")
        self.clients["other_employee"]=self.app.test_client()
        sign_in_fixture(self.clients["other_employee"],self.database,"colleague")
        with patch.object(jobs._POOL,"submit") as submit, patch.object(jobs,"MAX_PENDING",1):
            job=self.start()["job"]
            self.assertEqual(job,self.start()["job"])
            self.assertEqual(submit.call_count,1)
            self.start("NONE",expected=429)
            self.status(job,403,"vendor")
            self.status(job,404,"other_employee")
            self.assertEqual(self.status(job,202)["state"],"queued")
            with patch.object(jobs,"STALE",-1):
                self.assertIn("超时",self.status(job,409)["error"])
            self.assertNotEqual(job,self.start()["job"])
            self.status(job,409)
            fn,*args=submit.call_args.args
            fn(*args)
            ready=args[0].name
        # A different web application sharing the export directory sees the
        # same completion and only the authorized employee can retrieve it.
        client=app_for(self.database).test_client()
        sign_in_fixture(client,self.database,"review")
        result=client.get("/api/item-exports/"+ready)
        self.assertEqual(result.status_code,200)
        url=result.json["files"][0]["url"]
        self.status(ready,404,"other_employee")
        self.get(url,user="other_employee",status=404)
        with closing(connect(self.database)) as db,db:
            db.execute("update account set credential_version=credential_version+1 where name='review'")
        sign_in_fixture(self.clients["review"],self.database,"review")
        self.status(ready,404)
        self.get(url,status=404)

    def test_failed_generation_drops_partial_files_and_can_retry(self):
        def fail_after_writing(*args,**kwargs):
            kwargs["files"].writestr("part.xlsx",b"partial")
            raise Problem("模拟存储失败")
        with patch.object(jobs._POOL,"submit") as submit:
            job=self.start(item="",project=PROJECT,bom="PRD")["job"]
            fn,*args=submit.call_args.args
            with patch.object(jobs,"dossier_package",fail_after_writing):
                fn(*args)
            self.assertEqual(self.status(job,409)["error"],"模拟存储失败")
            self.assertFalse(any(p.is_dir() for p in self.root.iterdir()))
        result=self.finish(self.start(item="",project=PROJECT,bom="PRD")["job"])
        self.assertEqual(len(result["files"]),1)

    def test_worker_rechecks_revoked_employee_before_loading(self):
        with patch.object(jobs._POOL,"submit") as submit:
            job=self.start()["job"]
            fn,*args=submit.call_args.args
        with closing(connect(self.database)) as db,db:
            db.execute("update account set enabled=0 where name='review'")
        with patch.object(jobs,"dossier_package") as generate:
            fn(*args)
            generate.assert_not_called()
        self.status(job,401)
        self.assertFalse(self.root.exists())

    def test_shared_subassemblies_spill_and_keep_every_occurrence(self):
        with closing(connect(self.database)) as db,db:
            parents = ["NONE"]
            for level in range(1,11):
                codes = [f"S{level}A", f"S{level}B"]
                db.executemany("insert into item values(?,?)",[(c,c) for c in codes])
                db.executemany("insert into bom values(?,?,?)",
                               [(PROJECT,p,c) for p in parents for c in codes])
                parents = codes
        # 21 unique parts, but each path must be shown independently.
        with patch.object(jobs._POOL,"submit") as submit:
            job=self.start("NONE")["job"]
            fn,*args=submit.call_args.args
            fn(*args)
        entry,=self.status(job)["files"]
        with self.get(entry["url"]) as response:
            book=load_workbook(BytesIO(response.data),read_only=True)
        self.addCleanup(book.close)
        levels=[row[15] for row in book["BOM清单"].iter_rows(min_row=2,values_only=True)]
        self.assertEqual(len(levels),2047)
        self.assertEqual(levels.count(10),1024)
        self.assertEqual(sum(1 for _ in book["物料明细"].iter_rows(min_row=3)),2047)

    def test_shared_running_limit_blocks_next_until_release(self):
        with patch.object(jobs._POOL,"submit") as submit:
            self.start()
            self.start("NONE")
            first,second=[call.args[1] for call in submit.call_args_list]
        with patch.object(jobs,"MAX_RUNNING",1),ThreadPoolExecutor(1) as workers:
            self.assertTrue(jobs._claim(first))
            try:
                claim=workers.submit(jobs._claim,second)
                time.sleep(.12)
                self.assertFalse(claim.done())
            finally:
                jobs._update(first,state="failed")
            self.assertTrue(claim.result(timeout=6))
            jobs._update(second,state="failed")
