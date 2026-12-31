"""Online preview is never a success until the exact submitted file is compared."""
import importlib.util
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import issuer_preview as ip
from test_workflows import WorkbenchCase

URL="https://mycti.cti-cert.com/H5/reportQuery.html?reportno=TEST1234&randomno=DEMO7"


SGS="https://rohs.sgsonline.com.cn/CheckReport.aspx?key="+"a"*64


class TransportTests(unittest.TestCase):
    def test_broker_stays_on_qr_origin_and_rejects_downloads(self):
        host="https://"+urlsplit(URL).hostname
        def allowed(url,method="GET"):
            return ip._allowed(URL,dict(url=url,method=method,type="document"))
        self.assertTrue(allowed(URL))
        self.assertTrue(allowed(host+"/report/preview.html"))
        for url in (host+"/Download.pdf",host+"/%2Ffoo",host+"/../other",URL+"x",
                    host+".example.com/preview",host+"@localhost/test","file:///tmp/s",
                    "http://mycti.cti-cert.com/test",host+"/x\n"):
            self.assertFalse(allowed(url),url)
        self.assertFalse(allowed(URL,"POST"))
        with self.assertRaises(ValueError):
            ip.preview("https://example.com/")

    def test_qr_goes_straight_to_preview_once_for_all_three_supported_routes(self):
        from report_issuer import _lookup
        for url,name in [(URL,"华测"),(SGS,"SGS"),
                         ("https://eecloud.sgs.com/QRreport.aspx?c=CN&g=12345678-1234-1234-1234-123456789012","SGS")]:
            with patch("report_issuer.issuer_links",return_value=[url]), \
                    patch.object(ip,"available",return_value=True), \
                    patch.object(ip,"check",return_value=("MANUAL",ip.MANUAL["blocked_content"],None)) as view, \
                    patch("issuer_transport.retrieve") as fetch:
                status,note,issuer,digest,proof=_lookup(b"test")
                self.assertEqual((status,issuer,proof),("MANUAL",name,None))
                self.assertEqual(len(digest),64)
                self.assertNotIn(url,note)
                view.assert_called_once_with(url,b"test")
                fetch.assert_not_called()
        with patch("report_issuer.issuer_links",return_value=[SGS]), \
                patch.object(ip,"available",return_value=False),patch("issuer_transport.retrieve") as fetch:
            self.assertEqual(_lookup(b"pdf")[0],"UNAVAILABLE")
            fetch.assert_not_called()

    def test_distinguishes_qr_page_and_content_gate_without_retry(self):
        # Simulated in memory. No issuer access or real QR key.
        from io import BytesIO
        from unittest.mock import Mock
        import json
        def simulate(url, replies):
            sock=Mock()
            lines=[]
            responses=[]
            for i,(code,body,disposition) in enumerate(replies):
                req=dict(url=url if not i else "https://"+urlsplit(url).hostname+"/report/view",
                         method="GET",headers={},type="xhr" if i else "document",preview=bool(i or url==SGS))
                lines.append(json.dumps(req).encode()+b"\n")
                res=Mock(status=code,length=None)
                res.__enter__=Mock(return_value=res)
                res.__exit__=Mock(return_value=False)
                res.read1.side_effect=[body,b""]
                res.getheader.side_effect=lambda field,default="",d=disposition: d if field=="Content-Disposition" else default
                res.getheaders.return_value=[]
                responses.append(res)
            sock.makefile.return_value=BytesIO(b"".join(lines))
            with patch.object(ip,"_address",return_value="192.0.2.1"):
                view=ip._View(url)
            conn=view.conn=Mock()
            conn.getresponse.side_effect=responses
            result=view.run(sock)
            self.assertEqual(conn.request.call_count,len(replies))
            return result
        ok=(200,b"<html>Report Query</html>","")
        firewall=(200,"<title>网站防火墙</title>".encode(),"")
        denied=(403,b"","")
        file=(200,b"%PDF-1.7\nreport\n%%EOF","")
        for url,replies,detail in (
                (URL,[firewall],"access_page"),(URL,[denied],"blocked_entry"),
                (SGS,[ok,denied],"blocked_content"),(URL,[ok,firewall],"access_content"),
                (URL,[ok,(200,file[1],"attachment; filename=report.pdf")],"attachment"),
                (SGS,[(302,b"","")],"entry_redirect")):
            self.assertEqual(simulate(url,replies),("MANUAL",ip.MANUAL[detail],None))
        self.assertEqual(simulate(SGS,[file])[0],"PREVIEW_PDF")

    def test_gate_and_metadata_never_invoke_compare(self):
        for result in ("pending","gate","no_preview","no_pages","number"):
            with patch.object(ip,"preview",return_value=("MANUAL",ip.MANUAL[result],None)), \
                    patch("report_comparison._run_worker") as parse:
                self.assertEqual(ip.check(URL,b"ignored")[0],"MANUAL")
                parse.assert_not_called()

    def test_same_file_different_filing_must_recheck_number_and_stamp_date(self):
        proof=dict(number="TEST1234",verdict="stamp",dates=["2026-12-30"])
        def bound(number,issued):
            with patch("core.one",return_value=dict(number=number,issued=issued)):
                return ip.bind(None,1,"a"*64,"PREVIEW_MATCH","",proof)[0]
        self.assertEqual(bound("TEST1234","2026-12-30"),"PREVIEW_MATCH")
        self.assertEqual(bound("TEST1234","2026-12-29"),"MANUAL")
        self.assertEqual(bound("TEST12345","2026-12-30"),"MANUAL")

    @unittest.skipUnless(importlib.util.find_spec("pymupdf"),"PDF support required")
    def test_visible_pages_require_both_text_and_rendered_page_equality(self):
        import pymupdf
        from report_comparison import _run_worker
        with pymupdf.open() as doc:
            doc.new_page(width=400,height=500).insert_text((22,40),"Report No. TEST1234 Sample QA")
            pdf=doc.tobytes()
        pages=_run_worker("visible",pdf,dimensions=[[800,1000]])["prints"]
        with patch.object(ip,"preview",return_value=("PREVIEW_PAGES","",pages)):
            self.assertEqual(ip.check(URL,pdf)[0],"PREVIEW_MATCH")
            pages[0][1]="a"*64
            self.assertEqual(ip.check(URL,pdf)[0],"MANUAL")
            pages.append(pages[0])
            self.assertEqual(ip.check(URL,pdf)[0],"MANUAL")

    @unittest.skipUnless(importlib.util.find_spec("pymupdf"),"PDF support required")
    def test_whole_preview_matches_but_a_missing_page_or_changed_reading_cannot(self):
        import pymupdf
        def sample(number="TEST1234",pages=2,value="17"):
            with pymupdf.open() as doc:
                doc.new_page().insert_text((22,40),f"Report No. {number}  Sample name: LAB 2026-12-30")
                if pages>1:
                    doc.new_page().insert_text((22,40),f"Test Results: Pb {value} mg/kg   PASS")
                return doc.tobytes()
        original=sample()
        with patch.object(ip,"preview",return_value=("PREVIEW_PDF","",original)):
            status,msg,data=ip.check(URL,original)
            self.assertEqual((status,data["number"]),("PREVIEW_MATCH","TEST1234"))
            self.assertIn("2 页",msg)
            self.assertEqual(ip.check(URL,sample(value="18"))[0],"PREVIEW_DIFFERENT")
            self.assertEqual(ip.check(URL,sample(pages=1))[0],"MANUAL")
            self.assertEqual(ip.check(URL.replace("TEST1234","TEST12345"),original)[0],"MANUAL")


class PreviewStateTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.setup_material()
        self.rid=self.upload("TEST","TEST1234",{"Pb":17})
        self.path=f"/api/evidence/{self.rid}/authenticity"
        self.sha=self.get(self.path).json["report"]["sha"]

    def scan(self,status):
        with patch("report_issuer.issuer_links",return_value=[URL]), \
                patch("issuer_preview.available",return_value=True), \
                patch("issuer_preview.check",return_value=(status,"已核对",
                      dict(number="TEST1234",verdict="match" if status=="PREVIEW_MATCH" else "difference"))):
            return self.post(self.path+"/automatic",dict(sha=self.sha,version=0)).json

    def test_no_copy_or_qr_secret_in_success(self):
        result=self.scan("PREVIEW_MATCH")
        self.assertEqual(result["verification_result"]["status"],"PREVIEW_MATCH")
        self.assertIsNone(result["comparison"])
        self.assertNotIn("DEMO7",str(result))

    def test_preview_difference_blocks_and_does_not_claim_byte_identity(self):
        result=self.scan("PREVIEW_DIFFERENT")
        self.assertEqual(result["verification_result"]["status"],"DIFFERENT")
        self.assertTrue(result["verification_result"]["blocking"])
