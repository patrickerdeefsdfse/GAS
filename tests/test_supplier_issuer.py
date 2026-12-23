"""Exact upload binding, asynchronous comparisons and recovery without calling a vendor."""
from contextlib import closing
import base64
from unittest.mock import patch
from core import connect,one
from supplier_issuer import _queue,process
from test_workflows import WorkbenchCase, MATERIAL, pdf_fixture


class UploadIssuerTests(WorkbenchCase):
    url="/api/supplier/issuer-check"

    def setUp(self):
        super().setUp()
        self.setup_material()

    def start(self,number):
        pdf=pdf_fixture(number)
        ref=self.post("/api/material-intake/pdf",{"filename":"supplier.pdf",
            "data":base64.b64encode(pdf).decode("ascii")},"vendor").json
        self.assertEqual(self.post(self.url,ref,"vendor").json["status"],"QUEUED")
        return ref

    def check(self,report):
        return self.get(f"/api/evidence/{report}/authenticity").json

    @patch("supplier_issuer.PREVIEW_PER_SUPPLIER",1)
    def test_preview_capacity_does_not_block_saved_report_or_duplicate(self):
        first=self.start("WAIT")
        ref=self.post("/api/material-intake/pdf",{"filename":"supplier.pdf",
            "data":base64.b64encode(pdf_fixture("SAVED")).decode("ascii")},"vendor").json
        full=self.post(self.url,ref,"vendor",429)
        self.assertIn("Retry-After",full.headers)
        self.assertEqual(self.post(self.url,first,"vendor").json["status"],"QUEUED")
        report=self.upload("TEST","SAVED",{"Pb":123})
        with closing(connect(self.database)) as db,patch("report_issuer._lookup",
            return_value=("MANUAL","需要人工确认","华测","d"*64,None)) as fetch:
            self.assertEqual(process(db,limit=1),1)
            fetch.assert_called_once_with(pdf_fixture("SAVED"))
            self.assertEqual(one(db,"select count(*) n from supplier_issuer_job")["n"],2)
        self.assertEqual(self.post(self.url,ref,"vendor").json["status"],"COMPLETE")
        self.assertEqual(self.check(report)["automatic"]["status"],"MANUAL")

    @patch("supplier_issuer.PREVIEW_GLOBAL",2)
    def test_global_preview_capacity_ignores_completed_history(self):
        with closing(connect(self.database)) as db,db:
            self.assertTrue(_queue(db,"A","a"*64,preview=True))
            self.assertTrue(_queue(db,"B","b"*64,preview=True))
            self.assertIsNone(_queue(db,"C","c"*64,preview=True))
            db.execute("update supplier_issuer_job set state='COMPLETE' where supplier='B'")
            self.assertTrue(_queue(db,"C","c"*64,preview=True))

    def test_workers_rotate_across_invocations_and_preserve_live_leases(self):
        with closing(connect(self.database)) as db:
            with db:
                for tenant,digest in (("A","1"),("A","2"),("A","3"),("B","4"),("B","5")):
                    _queue(db,tenant,digest*64)
                    db.execute("update supplier_issuer_job set available_at=? where sha=?",
                               ("2001-01-0"+digest,digest*64))
            seen=[]
            def inspect(connection,digest):
                seen.append(digest[0])
                if digest[0]=="2":
                    with closing(connect(self.database)) as concurrent:
                        self.assertEqual(process(concurrent,limit=2),1)
                return "MANUAL","待核对","华测","d"*64,None,None
            with patch("supplier_issuer._inspect",side_effect=inspect):
                for _ in range(4):
                    self.assertEqual(process(db,limit=1),1)
            self.assertEqual(seen,list("14253"))

    def test_uploaded_first_then_attached_and_scoped(self):
        ref=self.start("UP1")
        self.post(self.url,ref,"review",403)
        self.post(self.url,ref,"other",400)
        self.get(self.url,{"sha":ref["sha"]},"other",404)
        self.post(self.url,{**ref,"sha":"a"*64},"vendor",400)
        with closing(connect(self.database)) as db, patch("report_issuer._lookup",
            return_value=("OFFICIAL_PDF","obtained","SGS","b"*64,pdf_fixture("UP1"))) as fetch:
            self.assertEqual(process(db),1)
            self.assertEqual(process(db),0)
            self.assertEqual(fetch.call_count,1)
        self.assertEqual(self.post(self.url,ref,"vendor").json["status"],"COMPLETE")
        report=self.upload("TEST","UP1",{"Pb":123})
        self.assertEqual(self.check(report)["verification_result"]["status"],"IDENTICAL")
        other=self.upload("TEST","UP2",{"Pb":123})
        self.assertEqual(self.check(other)["verification_result"]["status"],"NOT_CHECKED")
        cards=self.get("/api/material",{"material":MATERIAL}).json["reports"]
        self.assertEqual({r["id"]:r["issuer_check"]["status"] for r in cards},{report:"IDENTICAL",other:"QUEUED"})
        self.assertNotIn("issuer_check",self.get("/api/material",{"material":MATERIAL},"vendor").json["reports"][0])

    def test_background_after_save_does_not_verify_web_page(self):
        report=self.upload("TEST","UP3",{"Pb":123})
        with closing(connect(self.database)) as db,patch("report_issuer._lookup",
            return_value=("MANUAL","需要人工确认","华测","d"*64,None)):
            self.assertEqual(process(db),1)
        info=self.check(report)
        self.assertEqual(info["verification_result"]["status"],"UNVERIFIABLE")
        self.assertEqual(info["automatic"]["status"],"MANUAL")
        self.assertTrue(info["automatic"]["can_open"])
        self.assertNotIn("link_digest",info["automatic"])

    def test_new_supplemental_reports_queue_independently_but_not_msds(self):
        self.upload("MSDS","SHEET")
        halogen=self.upload("HALOGEN","HALO")
        reach=self.upload("REACH","SVHC")
        with closing(connect(self.database)) as db,patch("report_issuer._lookup",
            return_value=("MANUAL","请在机构核对","SGS","d"*64,None)):
            self.assertEqual(process(db),2)
        for ident in (reach,halogen):
            self.assertEqual(self.check(ident)["verification_result"]["status"],"UNVERIFIABLE")
        cards=self.get("/api/material",{"material":MATERIAL}).json["reports"]
        self.assertEqual({r["id"] for r in cards if r.get("issuer_check")},{halogen,reach})

    def test_retry_delay_and_concurrent_reviewer_win(self):
        report=self.upload("TEST","UP4",{"Pb":123})
        with closing(connect(self.database)) as db,patch("report_issuer._lookup",
            return_value=("UNAVAILABLE","稍后重试","","",None)):
            self.assertEqual(process(db),0)
            self.assertEqual(process(db),0)
            self.assertEqual(one(db,"select attempts from supplier_issuer_job")["attempts"],1)
            with db:
                db.execute("update supplier_issuer_job set available_at=''")
        state=self.check(report)
        with patch("report_issuer._lookup",return_value=("NO_CODE","没有二维码","","",None)):
            self.post(f"/api/evidence/{report}/authenticity/automatic",
                      {"sha":state["report"]["sha"],"version":0})
        with closing(connect(self.database)) as db,patch("report_issuer._lookup",
            return_value=("OFFICIAL_PDF","已取得","SGS","e"*64,pdf_fixture("UP4"))):
            self.assertEqual(process(db),1)
        self.assertEqual(self.check(report)["automatic"]["status"],"NO_CODE")
        self.assertIsNone(self.check(report)["comparison"])
