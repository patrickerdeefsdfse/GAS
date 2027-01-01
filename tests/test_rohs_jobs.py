"""Supplier whole-report queue, retries, isolation and interrupted worker recovery."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
import time
from threading import Barrier, Event
from unittest.mock import patch
from urllib.error import URLError

from pypdf import PdfWriter

import rohs_jobs
from ai_review import AIUnavailable
from core import connect
from test_workflows import WorkbenchCase


class RohsJobs(WorkbenchCase):
    endpoint="/api/supplier/report-draft"

    @staticmethod
    def pdf():
        document=PdfWriter()
        for _ in range(3):
            document.add_blank_page(width=150,height=150)
        stream=BytesIO()
        document.write(stream)
        return stream.getvalue()

    def data(self):
        return {"kind":"TEST","mode":"full","data":base64.b64encode(self.pdf()).decode()}

    def test_staged_upload_cancel_restart_and_ignore_old_worker(self):
        staged=self.post("/api/material-intake/pdf",{"filename":"test.pdf","data":self.data()["data"]},"vendor").json
        payload={"kind":"TEST","staged_pdf":staged,"mode":"full"}
        store=rohs_jobs.queue_path(self.database)
        with patch("report_vision.configured",return_value=True), patch("rohs_jobs.wake"):
            self.post(self.endpoint,payload,"other",400)
            self.post(self.endpoint,{**self.data(),"staged_pdf":staged},"vendor",400)
            draft=self.post(self.endpoint,payload,"vendor").json
            self.assertEqual(draft["source_sha"],staged["sha"])
            job=draft["vision"]["job"]
            route=self.endpoint+"/jobs/"+job["id"]
            self.post(route+"/cancel",{},"other",404)
            self.assertEqual(self.post(route+"/cancel",{},"vendor").json["state"],"cancelled")
            with rohs_jobs.connection(store) as db:
                self.assertIsNone(rohs_jobs._claim(db))
            restarted=self.post(self.endpoint,payload,"vendor").json["vision"]["job"]
            self.assertEqual(restarted["state"],"queued")
            self.assertNotEqual(job["id"],restarted["id"])
            new_route=self.endpoint+"/jobs/"+restarted["id"]
            with rohs_jobs.connection(store) as db:
                old=rohs_jobs._claim(db)
                db.execute("INSERT INTO pages VALUES(?,1,'{}',NULL,0,1)",(restarted["id"],))
            # A delayed duplicate cancel from window one must not stop window two.
            self.assertEqual(self.post(route+"/cancel",{},"vendor").json["state"],"cancelled")
            self.assertEqual(self.get(new_route,user="vendor").json["state"],"running")
            cancelled=self.post(new_route+"/cancel",{},"vendor").json
            self.assertEqual((cancelled["state"],cancelled["pages_done"],cancelled["pages_total"]),("cancelled",1,3))
            self.assertEqual(self.get(new_route,user="vendor").json,cancelled)
            self.assertNotIn("result",cancelled)
            with rohs_jobs.connection(store) as db:
                self.assertFalse(db.execute("SELECT 1 FROM jobs WHERE original IS NOT NULL OR local<>'{}'").fetchone())
                self.assertFalse(db.execute("SELECT 1 FROM pages").fetchone())
            latest=self.post(self.endpoint,payload,"vendor").json["vision"]["job"]
            with patch("report_vision.extract_vision") as provider:
                rohs_jobs._read(self.database,store,*old)
                provider.assert_not_called()
            self.assertEqual(self.get(new_route,user="vendor").json,cancelled)
            self.assertEqual(self.get(self.endpoint+"/jobs/"+latest["id"],user="vendor").json["state"],"queued")

    def test_concurrent_restart_resumes_only_one_live_reading_and_cancelled_draft_detaches(self):
        raw=self.pdf()
        digest=sha256(raw).hexdigest()
        local={"source_sha":digest,"page_count":3}
        def start(request_id):
            return rohs_jobs.start(self.database,"owner",raw,local,request_id)
        with patch("rohs_jobs.wake"):
            first=start("first")
            self.assertEqual(rohs_jobs.current(self.database,"owner",digest),first)
            self.assertIsNone(rohs_jobs.current(self.database,"other",digest))
            rohs_jobs.cancel(self.database,"owner",first["id"])
            self.assertIsNone(rohs_jobs.current(self.database,"owner",digest))
            with ThreadPoolExecutor(max_workers=4) as workers:
                replies=list(workers.map(start,["a","b","c","d"]))
            self.assertEqual(len({r["id"] for r in replies}),1)
            self.assertNotEqual(first["id"],replies[0]["id"])
            self.assertEqual(rohs_jobs.current(self.database,"owner",digest),replies[0])

    def test_budget_is_shared_across_accounts_without_exposing_their_job(self):
        def enqueue(owner,raw,tenant,count=3):
            return rohs_jobs.start(self.database,owner,raw,dict(source_sha=sha256(raw).hexdigest(),
                page_count=count),"req",tenant=tenant)
        with patch("rohs_jobs.wake"),patch("rohs_jobs.MAX_TENANT_JOBS",2):
            first=enqueue("alice",b"a","A")
            self.assertEqual(first["id"],enqueue("alice",b"a","A")["id"])
            enqueue("bob",b"b","A")
            with self.assertRaises(rohs_jobs.QueueBusy):
                enqueue("dave",b"c","A")
            other=enqueue("carol",b"d","B")
            self.assertIsNone(rohs_jobs.status(self.database,"bob",first["id"]))
            store=rohs_jobs.queue_path(self.database)
            with rohs_jobs.connection(store) as db:
                self.assertEqual(rohs_jobs._claim(db)[0]["id"],first["id"])
            with rohs_jobs.connection(store) as db:
                self.assertEqual(rohs_jobs._claim(db)[0]["id"],other["id"])
            with rohs_jobs.connection(store) as db:
                self.assertIsNone(rohs_jobs._claim(db))
            with self.assertRaises(rohs_jobs.QueueBusy):
                enqueue("alice",b"too-many","C",129)
            with patch("rohs_jobs.MAX_QUEUE_BYTES",1),self.assertRaises(rohs_jobs.QueueBusy):
                enqueue("alice",b"full","C")
            with patch("rohs_jobs.TENANT_HOURLY_PAGES",4),self.assertRaises(rohs_jobs.QueueBusy):
                enqueue("carol",b"bigger","B")

    def test_upgrade_legacy_queue_preserves_pending_read_and_cache_identity(self):
        store=rohs_jobs.queue_path(self.database)
        raw=self.pdf()
        digest=sha256(raw).hexdigest()
        key=rohs_jobs._cache_key("owner",digest)
        store.parent.mkdir(parents=True,exist_ok=True)
        with rohs_jobs.connection(store) as db:
            db.executescript("""CREATE TABLE jobs(
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, state TEXT NOT NULL, local TEXT NOT NULL,
                original BLOB, total INTEGER NOT NULL, stamp REAL NOT NULL, request_id TEXT,
                lease TEXT, lease_until REAL, result TEXT, prior_calls INTEGER NOT NULL DEFAULT 0);
                PRAGMA user_version=1;""")
            db.execute("""INSERT INTO jobs(id,owner,state,local,original,total,stamp)
                          VALUES(?,'owner','queued','{}',?,3,0)""",(key,raw))
        with ThreadPoolExecutor(max_workers=4) as workers:
            list(workers.map(rohs_jobs._create,[store]*4))
        self.assertEqual(rohs_jobs.current(self.database,"owner",digest)["id"],key)
        with rohs_jobs.connection(store) as db:
            claimed,_=rohs_jobs._claim(db)
        self.assertEqual((claimed["cache_key"],claimed["original"]),(key,raw))
        rohs_jobs.cancel(self.database,"owner",key)
        self.assertIsNone(rohs_jobs.current(self.database,"owner",digest))

    def test_slow_first_page_does_not_delay_page_three(self):
        third=Event()
        def read(raw,kind,page,*,automatic):
            if page==1 and not third.wait(6):
                raise ValueError("page three never started")
            if page==3:
                third.set()
            return {"records":[],"fields":{},"samples":[]}
        with (patch("report_vision.configured",return_value=True),patch("rohs_jobs.wake"),
              patch("report_vision.extract_vision",side_effect=read)):
            job=self.post(self.endpoint,self.data(),"vendor").json["vision"]["job"]
            store=rohs_jobs.queue_path(self.database)
            with rohs_jobs.connection(store) as db:
                claim=rohs_jobs._claim(db)
            rohs_jobs._read(self.database,store,*claim)
            route=self.endpoint+"/jobs/"+job["id"]
            final=self.post(route+"/cancel",{},"vendor").json
            self.assertEqual(final["state"],"done")
            self.assertEqual(final["result"]["model_completed_pages"],[1,2,3])

    def test_idle_maintenance_reclaims_old_empty_queue_and_preserves_pending_work(self):
        store=rohs_jobs.queue_path(self.database)
        store.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(store)) as db:
            db.execute("PRAGMA auto_vacuum=NONE")
            db.execute("CREATE TABLE legacy_marker(id INTEGER)")
        rohs_jobs._create(store)
        with rohs_jobs.connection(store) as db:
            db.execute("""INSERT INTO jobs(id,owner,state,local,original,total,stamp)
                          VALUES('synthetic','owner','queued','{}',zeroblob(2097152),1,0)""")
        rohs_jobs._maintain_idle(store)
        with rohs_jobs.connection(store) as db:
            self.assertEqual(db.execute("SELECT length(original) FROM jobs").fetchone()[0],2097152)
            db.execute("DELETE FROM jobs")
        size=store.stat().st_size
        rohs_jobs._maintain_idle(store)
        with rohs_jobs.connection(store) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0],"wal")
            self.assertEqual(db.execute("PRAGMA auto_vacuum").fetchone()[0],2)
            self.assertLess(db.execute("PRAGMA freelist_count").fetchone()[0],128)
        self.assertLess(store.stat().st_size,size)

    def test_expired_worker_can_resume_a_task_with_missing_lease_deadline(self):
        store=rohs_jobs.queue_path(self.database)
        rohs_jobs._create(store)
        with rohs_jobs.connection(store) as db:
            self.assertEqual(db.execute("PRAGMA auto_vacuum").fetchone()[0],2)
            db.execute("""INSERT INTO jobs(id,owner,state,local,total,stamp,lease)
                          VALUES('synthetic','owner','running','{}',1,0,'old')""")
        with rohs_jobs.connection(store) as db:
            job,new=rohs_jobs._claim(db)
        self.assertEqual(job["id"],"synthetic")
        self.assertFalse(rohs_jobs._renew(store,job["id"],"old"))
        self.assertTrue(rohs_jobs._renew(store,job["id"],new))

    def test_transient_retry_yields_to_a_worker_that_reclaimed_the_job(self):
        store=rohs_jobs.queue_path(self.database)
        rohs_jobs._create(store)
        with rohs_jobs.connection(store) as db:
            db.execute("""INSERT INTO jobs(id,owner,state,local,total,stamp)
                          VALUES('synthetic','owner','queued','{}',1,0)""")
        with rohs_jobs.connection(store) as db:
            claim=rohs_jobs._claim(db)
        def replacement_worker(_):
            with rohs_jobs.connection(store) as db:
                db.execute("UPDATE jobs SET lease_until=0")
            with rohs_jobs.connection(store) as db:
                self.assertIsNotNone(rohs_jobs._claim(db))
        with (patch("rohs_jobs.capture_ai_calls",return_value=nullcontext({"last_outcome":"TIMEOUT","calls":1})),
              patch("rohs_jobs.time.sleep",side_effect=replacement_worker),
              patch("report_vision.extract_vision",side_effect=AIUnavailable()) as reader):
            rohs_jobs._read(self.database,store,*claim)
        reader.assert_called_once()
        with rohs_jobs.connection(store) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM pages").fetchone()[0],0)

    def test_upload_resume_retry_without_creating_business_draft(self):
        source=self.data()
        store=rohs_jobs.queue_path(self.database)
        visited=[]
        def read(raw,kind,page,*,automatic):
            visited.append(page)
            if page==2 and visited.count(2)==1:
                raise AIUnavailable("测试服务暂忙")
            return {"records":[],"fields":{},"samples":[]}

        with (patch("report_vision.configured",return_value=True),
              patch("rohs_jobs.wake"), patch("report_vision.extract_vision",side_effect=read)):
            preview=self.post(self.endpoint,source,"vendor").json
            job=preview["vision"]["job"]
            self.assertEqual((job["state"],job["pages_total"]),("queued",3))
            route=self.endpoint+"/jobs/"+job["id"]
            self.assertEqual(self.post(self.endpoint,source,"vendor").json["vision"]["job"]["id"],job["id"])
            self.get(route,user="other",status=404)
            self.post(route+"/retry",{},"other",status=404)
            self.get(route,user="erp",status=403)
            with rohs_jobs.connection(store) as db:
                jobrow,lease=rohs_jobs._claim(db)
            with rohs_jobs.connection(store) as db:
                self.assertIsNone(rohs_jobs._claim(db))
                # Simulate a worker exit after checkpointing page one.
                db.execute("INSERT INTO pages VALUES(?,1,?,NULL,0,1)",(job["id"],'{"records":[],"fields":{},"samples":[]}'))
                db.execute("UPDATE jobs SET lease_until=?",(time.time()-10,))
            with rohs_jobs.connection(store) as db:
                resumed=rohs_jobs._claim(db)
            rohs_jobs._read(self.database,store,jobrow,lease)
            rohs_jobs._read(self.database,store,*resumed)
            result=self.get(route,user="vendor").json
            self.assertEqual((result["state"],result["failed_pages"],result["pages_done"]),("partial",[2],3))
            self.assertCountEqual(visited,[2,3])
            self.assertEqual(self.post(route+"/retry",{},"vendor").json["pages_done"],2)
            with rohs_jobs.connection(store) as db:
                resumed=rohs_jobs._claim(db)
            rohs_jobs._read(self.database,store,*resumed)
            final=self.get(route,user="vendor").json
            self.assertEqual(visited[-1],2)
            self.assertCountEqual(visited,[2,3,2])
            self.assertEqual((final["state"],final["result"]["model_completed_pages"]),("done",[1,2,3]))
            with rohs_jobs.connection(store) as db:
                self.assertIsNone(db.execute("SELECT original FROM jobs").fetchone()[0])
            # Page calls succeeded but never produced a single confirmed reading.
            self.assertEqual(self.post(self.endpoint,source,"vendor").json["vision"]["job"]["state"],"queued")
        with closing(connect(self.database)) as db:
            for table in ("material","material_staged_pdf","evidence"):
                self.assertEqual(db.execute("SELECT count(*) FROM "+table).fetchone()[0],0)

    def test_transient_network_error_retries_the_page_and_counts_every_call(self):
        message={"choices":[{"finish_reason":"stop","message":{"content":"{\"rows\":[],\"fields\":{}}"}}],
                 "usage":{"prompt_tokens":5,"completion_tokens":1,"total_tokens":6}}
        def ok():
            return nullcontext(BytesIO(json.dumps(message).encode()))
        store=rohs_jobs.queue_path(self.database)
        with (patch("rohs_jobs.wake"),patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("report_vision._render_image",return_value="data:image/png;base64,cG5n"),
              patch("ai_review.build_opener") as network):
            network.return_value.open.side_effect=[URLError("timeout"),ok(),ok(),ok()]
            draft=self.post(self.endpoint,self.data(),"vendor").json
            key=draft["vision"]["job"]["id"]
            with rohs_jobs.connection(store) as db:
                claim=rohs_jobs._claim(db)
            rohs_jobs._read(self.database,store,*claim)
            outcome=self.get(self.endpoint+"/jobs/"+key,user="vendor").json
        self.assertEqual((outcome["state"],outcome["failed_pages"],outcome["result"]["model_call_count"]),("done",[],4))
        with closing(connect(self.database)) as db:
            counts=db.execute("""SELECT count(*) AS calls, count(distinct request_id) AS requests,
                                 count(request_id) AS linked_calls FROM ai_provider_call""").fetchone()
            self.assertEqual((counts["calls"],counts["requests"],counts["linked_calls"]),(4,1,4))

    def test_disabled_model_does_not_enqueue(self):
        with patch("report_vision.configured",return_value=False):
            result=self.post(self.endpoint,self.data(),"vendor").json
        self.assertEqual(result["vision"]["block_reason"],"model_disabled")
        self.assertNotIn("job",result["vision"])

    def test_queue_busy_degrades_gracefully_with_local_draft(self):
        with (patch("report_vision.configured",return_value=True),
              patch("rohs_jobs.start",side_effect=rohs_jobs.QueueBusy("当前队列繁忙"))):
            result=self.post(self.endpoint,self.data(),"vendor").json
        self.assertTrue(result["vision"]["queue_busy"])
        self.assertIn("繁忙",result["vision"]["queue_message"])
        self.assertNotIn("job",result["vision"])
        self.assertEqual(result["page_count"],3)

    def test_parallel_pages_merge_in_document_order_and_reuse_after_job_expiry(self):
        from reports import ROHS_KEYS
        barrier=Barrier(2,timeout=6)
        def read(raw,kind,page,*,automatic):
            if page<=2:
                barrier.wait()
            return {"fields":{"number":{"value":"R-TEST","page":1}} if page==1 else {},
                    "records":[],"samples":[]}
        source=self.data()
        store=rohs_jobs.queue_path(self.database)
        with patch("rohs_jobs.wake"), patch("report_vision.configured",return_value=True):
            job=self.post(self.endpoint,source,"vendor").json["vision"]["job"]
            with rohs_jobs.connection(store) as db:
                claim=rohs_jobs._claim(db)
            local=json.loads(claim[0]["local"])
            complete={**local,"model_status":"EXTRACTED","model_failed_pages":[],
                      "fields":{k:{"value":"fixture","page":1} for k in ("number","issued","issuer")},
                      "model_completed_pages":[1,2,3],"samples":["S1"],
                      "records":[{"key":k,"value":"ND","sample":"S1","raw":"ND","unit":"ppm","page":2} for k in ROHS_KEYS]}
            def summarize(local,results,errors,**kwargs):
                self.assertEqual(list(results),[1,2,3])
                self.assertEqual(errors,{})
                return complete.copy()
            with patch("report_vision.extract_vision",side_effect=read) as reader, patch("report_vision.summarize_rohs_pages",side_effect=summarize):
                rohs_jobs._read(self.database,store,*claim)
                self.assertEqual(reader.call_count,3)
            with rohs_jobs.connection(store) as db:
                db.execute("UPDATE jobs SET stamp=0")
            job2=self.post(self.endpoint,source,"vendor").json["vision"]["job"]
            self.assertEqual(job2["state"],"done")
            self.assertTrue(job2["recognition_cached"])
            retrieved=self.get(self.endpoint+"/jobs/"+job2["id"],user="vendor").json["result"]
            self.assertEqual(retrieved["model_call_count"],0)
            self.assertEqual(retrieved["source_sha"],local["source_sha"])
            other=self.post(self.endpoint,source,"other").json["vision"]["job"]
            self.assertEqual(other["state"],"queued")
            self.assertNotEqual(job2["id"],other["id"])
            with patch("rohs_jobs.EXTRACTOR_VERSION","new-version"):
                self.assertEqual(self.post(self.endpoint,source,"vendor").json["vision"]["job"]["state"],"queued")
            with rohs_jobs.connection(store) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM recognized").fetchone()[0],1)
                db.execute("UPDATE recognized SET expires=0")
                db.execute("UPDATE jobs SET stamp=0 WHERE state='done'")
            self.assertEqual(self.post(self.endpoint,source,"vendor").json["vision"]["job"]["state"],"queued")

    def test_failed_or_incomplete_reading_only_has_short_lived_job(self):
        store=rohs_jobs.queue_path(self.database)
        rohs_jobs._create(store)
        with rohs_jobs.connection(store) as db:
            for state in ("PARTIAL","UNAVAILABLE","NO_RELIABLE_ROWS"):
                rohs_jobs._remember(db,"synthetic",{"model_status":state},"TEST")
            self.assertEqual(db.execute("SELECT count(*) FROM recognized").fetchone()[0],0)
        with self.assertRaisesRegex(ValueError,"原件已变更"):
            rohs_jobs.start(self.database,"owner",self.pdf(),{"source_sha":"wrong","page_count":3},"request")

    def test_supplement_cache_requires_complete_fields_same_kind_and_owner(self):
        from supplemental_results import KEYS
        raw=self.pdf()
        local={"source_sha":sha256(raw).hexdigest(),"vision_auto_allowed":True}
        complete={**local,"model_status":"EXTRACTED","page_count":3,"model_pages":[1,2,3],
                  "records":[{"key":k,"value":"ND"} for k in KEYS["REACH"]],
                  "fields":{k:{"value":"fixture"} for k in ("number","issued","issuer","conclusion")}}
        with patch("report_vision.extract_automatically",return_value=complete) as reader:
            def read(owner="one",kind="REACH"):
                return rohs_jobs.read_automatically(self.database,owner,raw,kind,local)
            self.assertFalse(read().get("recognition_cached"))
            self.assertTrue(read()["recognition_cached"])
            self.assertEqual(read()["model_call_count"],0)
            self.assertEqual(reader.call_count,1)
            self.assertFalse(read("two").get("recognition_cached"))
            self.assertFalse(read("one","HALOGEN").get("recognition_cached"))
            reader.return_value={**complete,"records":[]}
            self.assertFalse(read("three").get("recognition_cached"))
            self.assertFalse(read("three").get("recognition_cached"))
            self.assertEqual(reader.call_count,5)

    def test_cache_rejects_partial_sample_mixed_columns_and_unread_pages_and_has_size_limits(self):
        from reports import ROHS_KEYS
        store=rohs_jobs.queue_path(self.database)
        rohs_jobs._create(store)
        named=[{"key":key,"sample":sample,"value":"ND"} for sample in ("S1","S2") for key in ROHS_KEYS]
        result={"model_status":"EXTRACTED","page_count":2,"model_completed_pages":[1,2],"samples":["S1","S2"],
                "fields":{k:{"value":"fixture"} for k in ("number","issued","issuer")},"records":named}
        self.assertTrue(rohs_jobs.complete_reading(result,"TEST"))
        for changes in ({"records":named[:-1]}, {"records":[*named,{"key":"Pb","sample":"","value":"ND"}]},
                        {"model_completed_pages":[1]}, {"records":[*named,named[0]]}, {"model_failed_pages":[2]},
                        {"fields":{**result["fields"],"issued":{"value":""}}}):
            self.assertFalse(rohs_jobs.complete_reading({**result,**changes},"TEST"))
        with rohs_jobs.connection(store) as db, patch("rohs_jobs.CACHE_MAX_ENTRIES",2):
            for key in ("a","b","c"):
                rohs_jobs._remember(db,key,result,"TEST")
            self.assertEqual([r[0] for r in db.execute("SELECT key FROM recognized ORDER BY key")],["b","c"])
            with patch("rohs_jobs.CACHE_MAX_RESULT_BYTES",10):
                rohs_jobs._remember(db,"oversize",result,"TEST")
            self.assertFalse(db.execute("SELECT 1 FROM recognized WHERE key='oversize'").fetchone())

    def test_empty_second_printed_sample_column_requires_review(self):
        import report_vision
        raw={"test_tables":[{"headers":["Test Item","Unit","S1","S2"],"rows":[["Lead (Pb)","ppm","ND","—"]]}]}
        with patch("report_vision._render_image",return_value=b"synthetic"),patch("report_vision._credential",return_value="unused"), \
             patch("report_vision._request_json",side_effect=lambda *args,**kwargs:args[3](raw)):
            result=report_vision.extract_vision(self.pdf(),"TEST",1,automatic=True)
        self.assertEqual(result["samples"],["S1","S2"])
        self.assertEqual([(r["key"],r["sample"]) for r in result["records"]],[("Pb","S1")])
        local={"records":[],"fields":{},"samples":[],"read_status":"PAGE_IMAGES","page_count":1}
        merged=report_vision.summarize_rohs_pages(local,{1:result},{})
        self.assertEqual(merged["samples"],["S1","S2"])
        self.assertFalse(rohs_jobs.complete_reading(merged,"TEST"))

    def test_only_structurally_blank_page_skips_model(self):
        from report_vision import _render,extract_vision
        from test_workflows import pdf_fixture
        raw=self.pdf()
        self.assertTrue(_render(1,raw,"TEST").startswith(b"\x89PNG"))
        self.assertEqual(_render(1,raw,"TEST",skip_blank=True),b"EMPTY_PAGE")
        self.assertTrue(_render(1,pdf_fixture("cover issuer"),"TEST",skip_blank=True).startswith(b"\x89PNG"))
        with patch("report_vision._request_json") as model:
            self.assertTrue(extract_vision(raw,"TEST",1,automatic=True)["blank_page"])
            model.assert_not_called()
