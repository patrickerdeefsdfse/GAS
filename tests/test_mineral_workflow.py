"""Supplier investigation acceptance tests using synthetic ERP masters and isolated files."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import io
from threading import Barrier
from unittest.mock import patch
from openpyxl import load_workbook

from app import account, app_for
from core import connect, one
from test_workflows import DatabaseCase, HEADERS, sign_in_fixture


class MineralWorkflowTests(DatabaseCase):
    base = "/api/minerals"

    def setUp(self):
        super().setUp()
        with patch.dict("os.environ", {"ENV_AUTH_MODE": "local", "ENV_HTTPS": "0"}):
            self.app = app_for(self.database)
        with closing(connect(self.database)) as db, db:
            for code in ("T-MIN-A", "T-MIN-B"):
                db.execute("insert into supplier_master(code,name,source,address,synced_at) values(?,?,'ERP','','')",
                           (code, code))
            for user, role in (("min-review","reviewer"),("min-read","reader"),("T-MIN-A","supplier"),("T-MIN-B","supplier")):
                account(db, user, "SYNTHETIC-passphrase-67",role,user if role=="supplier" else "")
        self.clients = {}
        for name in ("min-review","min-read","T-MIN-A","T-MIN-B"):
            c = self.clients[name] = self.app.test_client()
            sign_in_fixture(c,self.database,name)
        # Workbook structure and scanner behavior have their own parser tests.
        for fn, cb in {
            "read_mineral_upload": lambda file,**kw: (file.filename,file.read()),
            "parse_reference":lambda data:[{"cid":"CID000001","status":data.decode()}],
            "parse_report":lambda data,kind:[{"cid":"CID000001","status":"","metal":"Gold","name":"Lab","country":"CN"}],
        }.items():
            mock=patch("mineral_survey."+fn,side_effect=cb)
            mock.start()
            self.addCleanup(mock.stop)

    def post(self,path,data,*,actor="min-review",form=False,code=200):
        kwargs={"data":data,"content_type":"multipart/form-data"} if form else {"json":data}
        response=self.clients[actor].post(self.base+path,headers=HEADERS,**kwargs)
        self.assertEqual(code,response.status_code,response.data[:450])
        return response.get_json()

    def get(self,path,actor="min-review",code=200):
        res=self.clients[actor].get(self.base+path)
        self.assertEqual(code,res.status_code,res.data[:250])
        return res

    def report(self,path,kind,data=b"content",name="sheet.xlsx",factory="M"):
        return self.post(path+"/upload",{"kind":kind,"factory":factory,"file":(io.BytesIO(data),name)},
                         actor="T-MIN-A",form=True)

    def reference(self,version,status):
        return self.post("/resources",{"kind":"RMAP","version":version,"file":(io.BytesIO(status.encode()),"list.xlsx")},form=True)

    def issue(self):
        request={"title":"测试年度调查","year":2027,"suppliers":[{"code":"T-MIN-A","factories":["M"]}]}
        self.post("/tasks",request,actor="min-read",code=403)
        ident=self.post("/tasks",request)["ids"][0]
        # Historical multi-manufacturer investigations remain editable as issued.
        with closing(connect(self.database)) as db, db:
            db.execute("delete from mineral_issue_member where task=?",(ident,))
            db.execute("insert into mineral_factory(task,name) values(?,?)",(ident,"N"))
        return "/tasks/"+ident

    def test_manufacturer_rows_and_atomic_bulk_submission(self):
        def issue(code,names):
            return self.post("/tasks",{"title":"年度调查","suppliers":[{"code":code,"factories":names}]})
        self.post("/tasks",{"title":"年度调查","suppliers":[{"code":"T-MIN-A"}]},code=400)
        batch=issue("T-MIN-A",["Factory A","Factory B","factory a"])
        self.assertEqual(batch["count"],2)
        a,b=batch["ids"]
        self.assertTrue(batch["batch_id"])
        self.assertEqual({r["batch_id"] for r in self.get("/tasks").get_json()["items"]},{batch["batch_id"]})
        self.assertEqual(self.get("/tasks?q=factory%20a").get_json()["items"][0]["factories"],["Factory A"])
        self.assertEqual(self.get("/suppliers?by=factory&q=factory%20b").get_json()["items"][0]["factories"],["Factory A","Factory B"])
        self.assertEqual(self.get("/suppliers?by=factory&q=%25").get_json()["items"],[])
        self.get("/suppliers?by=factory&q=Factory",actor="T-MIN-A",code=403)
        foreign=issue("T-MIN-B",["Other"])["ids"][0]
        def unavailable(ident,name):
            self.post("/tasks/"+ident+"/unavailable",{"factory":name,"reason":"联系不上"},actor="T-MIN-A",form=True)
        def submit(ids,code=200):
            return self.post("/tasks/batch-submit",{"ids":ids},actor="T-MIN-A",code=code)
        unavailable(a,"Factory A")
        mine=self.get("/tasks",actor="T-MIN-A").get_json()["items"]
        self.assertEqual({r["id"]:r["can_submit"] for r in mine},{a:True,b:False})
        submit([a,b],400)
        submit([a,foreign],404)
        submit([a,a],400)
        self.assertEqual(self.get("/tasks/"+a).get_json()["state"],"OPEN")
        c=issue("T-MIN-A",["Factory C"])["ids"][0]
        unavailable(c,"Factory C")
        self.assertEqual(submit([a,c])["count"],2)
        submit([a,c],400)
        self.assertEqual(self.get("/tasks/"+b).get_json()["state"],"OPEN")

    def test_recent_history_and_exact_erp_source_are_separate(self):
        from datetime import datetime,timedelta,timezone
        from erp_record_details import store_reference
        old=(datetime.now(timezone.utc)-timedelta(days=370)).isoformat()
        ident=self.issue().split("/")[-1]
        with closing(connect(self.database)) as db, db:
            db.execute("update mineral_task set created=? where id=?",(old,ident))
            db.execute("insert into item(code,description) values('T-MIN-P','Demo')")
            db.execute("insert into relation(item,supplier,mpn,brand,active,exempt) values('T-MIN-P','T-MIN-A','model','brand',1,'')")
            source={"item":"T-MIN-P","supplier":"T-MIN-A","mpn":"model","brand":"brand","active":True,
                    "details":{"manufacturer_code":"MC","model_code":"123","model_id":"ID1"}}
            maker={"item":"T-MIN-P","manufacturer_code":"MC","model_code":"123","manufacturer_name":"Actual Factory","active":True,"model_id":"ID1"}
            store_reference(db,"sources",["T-MIN-P","T-MIN-A","model","brand"],source)
            store_reference(db,"manufacturers",["T-MIN-P","MC","123"],maker)
        result=self.get("/suppliers?by=factory&q=actual").get_json()["items"]
        self.assertEqual([(r["code"],r["factories"],r["erp_factories"]) for r in result],[("T-MIN-A",[],["Actual Factory"])])
        self.assertEqual(self.get("/suppliers?by=factory&q=model").get_json()["items"],[])
        with closing(connect(self.database)) as db, db:
            store_reference(db,"manufacturers",["T-MIN-P","MC","123"],{**maker,"model_id":"different"})
        self.assertEqual(self.get("/suppliers?by=factory&q=actual").get_json()["items"],[])

    def test_returned_task_requires_changed_response_or_note_and_records_batch_note(self):
        s="T-MIN-A"
        ids=self.post("/tasks",{"title":"复核","suppliers":[{"code":s,"factories":["A","B","C"]}]})["ids"]
        paths=["/tasks/"+ident for ident in ids]
        def unavailable(i, note="", proof=None):
            data={"factory":"ABC"[i],"reason":"联系不上","note":note}
            if proof:data["file"]=(io.BytesIO(proof),"proof.pdf")
            return self.post(paths[i]+"/unavailable",data,actor=s,form=True)
        def batch(selected,code=200,note=""):
            return self.post("/tasks/batch-submit",{"ids":selected,"note":note},actor=s,code=code)
        unavailable(0,proof=b"first");unavailable(1);unavailable(2)
        batch(ids[:2])
        for path in paths[:2]:self.post(path+"/decision",{"action":"return","note":"请核对最新联络记录"})
        self.assertEqual(self.post(paths[0]+"/decision",{"action":"submit","note":"   "},actor=s,code=400)["error"].split(" 的资料")[0],"A")
        self.get(paths[0],actor="T-MIN-B",code=404)
        self.post(paths[0]+"/decision",{"action":"submit","note":"改了"},actor="T-MIN-B",code=404)
        self.assertTrue(unavailable(0,proof=b"first")["unchanged"])
        self.assertTrue(unavailable(0)["unchanged"])
        unavailable(0,"联系记录待核实")
        self.assertTrue(self.get(paths[0],actor=s).json["can_submit"])
        unavailable(0,"")
        self.assertTrue(self.get(paths[0],actor=s).json["can_submit_with_note"])
        batch(ids,400)
        self.assertEqual(self.get(paths[2]).json["state"],"OPEN")
        unavailable(0,proof=b"new evidence")
        self.assertTrue(self.get(paths[0],actor=s).json["can_submit"])
        note="已电话复核，原厂将于周五回复。"
        batch(ids,200,note)
        self.assertEqual({r["id"]:r["correction_note"] for r in self.get("/tasks").json["items"]},
                         {ids[0]:note,ids[1]:note,ids[2]:None})
        for i in (0,1):
            detail=self.get(paths[i],actor=s).json
            self.assertTrue(any(e["action"]=="整改资料复验后送审" and e["note"]==note for e in detail["history"]))
            self.assertFalse(any("指纹" in e["action"] for e in detail["history"]))
        workbook=load_workbook(io.BytesIO(self.get("/export.xlsx").data),read_only=True)
        try:
            values=list(workbook.active.values)
            self.assertIn("最近整改说明",values[0])
            self.assertEqual(sum(dict(zip(values[0],r)).get("最近整改说明")==note for r in values[1:]),2)
        finally:
            workbook.close()
        self.post(paths[0]+"/decision",{"action":"return","note":"请说明时间"})
        self.assertTrue(self.get(paths[0]).json["needs_correction_note"])
        self.post(paths[0]+"/decision",{"action":"submit","note":"今天已重查"},actor=s)

    def test_retire_via_authenticated_app_preserves_pinned_download(self):
        old=self.reference("Q1","Conformant")["id"]
        path=self.issue()
        new=self.reference("Q2","Active")["id"]
        self.post("/resources/"+old+"/retire",{},actor="min-read",code=403)
        self.post("/resources/"+new+"/retire",{},code=409)
        for _ in range(2):self.post("/resources/"+old+"/retire",{})
        self.assertEqual(self.get("/files/"+old,actor="T-MIN-A").data,b"Conformant")
        self.get("/files/"+old,actor="T-MIN-B",code=404)
        self.assertTrue(self.get(path+"/resources.zip",actor="T-MIN-A").data.startswith(b"PK"))

    def test_legacy_return_and_concurrent_retry_are_scoped_to_one_round(self):
        s="T-MIN-A"
        path=self.issue()
        ident=path.split("/")[-1]
        for name in ("M","N"):
            self.post(path+"/unavailable",{"reason":"联系不上","factory":name},actor=s,form=True)
        self.post(path+"/decision",{"action":"submit"},actor=s)
        self.post(path+"/decision",{"action":"return","note":"补充来源"},actor="min-review")
        with closing(connect(self.database)) as db,db:
            db.execute("delete from mineral_event where task=? and action='退回资料指纹'",(ident,))
        self.post(path+"/decision",{"action":"submit"},actor=s,code=400)
        self.post(path+"/unavailable",{"factory":"M","reason":"联系不上","note":"现已再次核实"},actor=s,form=True)
        self.assertTrue(self.get(path,actor=s).json["can_submit"])
        clients=[self.app.test_client(),self.app.test_client()]
        for client in clients:sign_in_fixture(client,self.database,s)
        barrier=Barrier(2)
        def submit(client):
            barrier.wait(8)
            return client.post(self.base+path+"/decision",headers=HEADERS,json={"action":"submit"}).status_code
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(submit,clients)),[200,400])
        detail=self.get(path).json
        self.assertEqual(sum(e["action"]=="整改资料复验后送审" for e in detail["history"]),1)

    def test_supplier_isolation_and_versioned_review(self):
        path=self.issue()
        supplier_view=self.get(path,actor="T-MIN-A").get_json()
        self.assertNotIn("creator",supplier_view)
        self.assertIsNone(supplier_view["history"][0]["actor"])
        staff_view=self.get(path).get_json()
        self.assertEqual(staff_view["history"][0]["actor"],staff_view["creator"])
        self.get(path,actor="T-MIN-B",code=404)
        self.assertEqual(self.get("/tasks",actor="T-MIN-B").get_json()["total"],0)
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A",code=400)
        self.reference("Q1","Conformant")
        first=self.report(path,"CMRT")
        alt=self.report(path,"CMRT",b"corrected","revised.xlsx")
        self.assertNotEqual(first["id"],alt["id"])
        self.get("/files/"+first["id"],actor="T-MIN-B",code=404)
        self.assertEqual(self.get("/files/"+alt["id"],actor="T-MIN-A").data,b"corrected")
        self.report(path,"EMRT")
        self.post(path+"/unavailable",{"factory":"N","reason":"联系不上"},actor="T-MIN-A",form=True)
        task=self.get(path,actor="T-MIN-A").get_json()
        self.assertTrue(task["can_submit"])
        self.assertEqual(task["factories"][0]["archive"][0]["id"],first["id"])
        self.assertEqual(next(r for r in task["factories"][0]["reports"] if r["kind"]=="EMRT")["rows"][0]["verdict"],"not_applicable")
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A")
        self.post(path+"/decision",{"action":"return","note":"请补件"})
        same=self.report(path,"CMRT",b"corrected","revised.xlsx")
        self.assertTrue(same["duplicate"])
        self.assertFalse(self.get(path).json["can_submit"])
        self.report(path,"CMRT",b"new revision","after-review.xlsx")
        self.assertEqual(self.get(path).get_json()["state"],"REMEDIATION")
        self.assertTrue(self.get(path).json["can_submit"])
        self.report(path,"EMRT",b"second revision","after-review-emrt.xlsx")
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A")
        self.assertEqual(self.get(path).get_json()["state"],"SUBMITTED")
        self.post(path+"/decision",{"action":"approve"})
        self.assertEqual(self.get(path).get_json()["state"],"COMPLETE")
        impact=self.reference("Q2","Non-Conformant")["impact"]
        self.assertEqual(impact, {"reports":1,"suppliers":1,"factories":1})
        self.assertEqual(self.get(path).get_json()["state"],"REMEDIATION")
        self.post(path+"/unavailable",{"factory":"M","reason":"联系不上"},actor="T-MIN-A",form=True,code=400)
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A",code=400)
        self.post(path+"/dispute",{"note":"厂商名称有变","file":(io.BytesIO(b"proof"),"support.pdf")},
                  actor="T-MIN-A",form=True)
        self.post(path+"/decision",{"action":"accept_dispute","note":"已核实证明"})
        self.post(path+"/decision",{"action":"submit"},actor="T-MIN-A")
        self.post(path+"/decision",{"action":"approve"})
        self.assertEqual(self.get(path).get_json()["state"],"COMPLETE")
        self.assertEqual(self.get("/export.xlsx?mode=detail").data[:2],b"PK")
        self.get("/export.xlsx",actor="T-MIN-A",code=403)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) n from task")["n"],0)
            self.assertEqual(one(db,"select count(*) n from material")["n"],0)

    def test_batch_atomicity_and_reference_access(self):
        self.post("/tasks",{"title":"批量","suppliers":[{"code":"T-MIN-A"},{"code":"missing"}]},code=400)
        self.assertEqual(self.get("/tasks").get_json()["total"],0)
        path=self.issue()
        old=self.reference("Q1","Conformant")["id"]
        new=self.reference("Q2","Non-Conformant")["id"]
        self.assertEqual(self.get("/files/"+new,actor="T-MIN-A").data,b"Non-Conformant")
        self.assertEqual(self.get("/files/"+old,actor="T-MIN-A").data,b"Conformant")
        self.get("/files/"+old,actor="T-MIN-B",code=404)
        self.assertEqual(self.get(path+"/resources.zip",actor="T-MIN-A").data[:2],b"PK")
        self.get(path+"/resources.zip",actor="T-MIN-B",code=404)
        history=self.get(path).get_json()["history"]
        self.assertTrue(any(r["action"]=="下载整套调查资料" for r in history))

    def test_unavailable_archives_pending_upload_and_download_keeps_progress_date(self):
        path=self.issue()
        self.report(path,"CMRT")
        self.post(path+"/unavailable",{"factory":"M","reason":"联系不上"},actor="T-MIN-A",form=True)
        self.post(path+"/unavailable",{"factory":"N","reason":"联系不上"},actor="T-MIN-A",form=True)
        task=self.get(path).get_json()
        self.assertTrue(task["can_submit"])
        factory=next(f for f in task["factories"] if f["name"]=="M")
        self.assertFalse(factory["reports"])
        url="/files/"+factory["archive"][0]["id"]
        self.assertEqual(self.clients["T-MIN-A"].head(self.base+url).status_code,200)
        self.assertEqual(len(self.get(path).get_json()["history"]),len(task["history"]))
        self.get(url,actor="T-MIN-A")
        refreshed=self.get(path).get_json()
        self.assertEqual(refreshed["updated"],task["updated"])
        self.assertEqual(len(refreshed["history"]),len(task["history"])+1)
        self.assertEqual(self.get("/suppliers?q=%25").get_json()["items"],[])
        self.assertEqual(self.get("/tasks?q=_").get_json()["total"],0)
