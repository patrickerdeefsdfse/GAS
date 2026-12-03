"""Supplier whole-report queue, retries, isolation and interrupted worker recovery."""
import base64
from contextlib import closing, nullcontext
from io import BytesIO
import json
import time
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
            self.assertEqual(visited,[2,3])
            self.assertEqual(self.post(route+"/retry",{},"vendor").json["pages_done"],2)
            with rohs_jobs.connection(store) as db:
                resumed=rohs_jobs._claim(db)
            rohs_jobs._read(self.database,store,*resumed)
            final=self.get(route,user="vendor").json
            self.assertEqual(visited,[2,3,2])
            self.assertEqual((final["state"],final["result"]["model_completed_pages"]),("done",[1,2,3]))
            self.assertEqual(self.post(self.endpoint,source,"vendor").json["vision"]["job"]["state"],"done")
            with rohs_jobs.connection(store) as db:
                self.assertIsNone(db.execute("SELECT original FROM jobs").fetchone()[0])
                db.execute("UPDATE jobs SET stamp=?",(time.time()-rohs_jobs.RETENTION-1,))
            self.get(route,user="vendor",status=404)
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
