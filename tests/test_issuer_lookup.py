"""Issuer lookups use synthetic tokens and never need network access."""
import http.client
import io
import socket
import time
import unittest
from unittest.mock import Mock, patch

from engineer_report import _sgs_abbreviation
from issuer_transport import _address, _response, approved_url, retrieve
from report_comparison import ComparisonUnavailable
from test_workflows import WorkbenchCase, pdf_fixture

URL="https://rohs.sgsonline.com.cn/CheckReport.aspx?key="+"a"*64


class TransportTests(unittest.TestCase):
    def test_only_single_bound_same_site_pdf_can_follow_the_public_report_page(self):
        from issuer_transport import _OfficialLinks
        key="a"*64
        def scan(html):
            links=_OfficialLinks(URL)
            result=Mock(status=200,length=None)
            result.getheader.side_effect=lambda key,default:default
            result.read1=io.BytesIO(html.encode()).read1
            self.assertEqual(_response(result,Mock(),time.monotonic()+3,links=links)[0],"MANUAL")
            return None if links.invalid or len(links.paths)!=1 else links.paths.pop()
        link=f'<a download href="/reports/{key}.pdf">下载机构原档</a>'
        self.assertEqual(scan(link),f"/reports/{key}.pdf")
        for html in ("验证码"+link, "<form>"+link+"</form>",link.replace(key,"other"),
                     link.replace("/reports/","https://example.org/"),link+link.replace("/reports/","/other/"),
                     "<!--"+link+"-->",'<iframe src="viewer.html"></iframe>'):
            self.assertIsNone(scan(html))

    def test_limited_issuer_endpoints_and_pin(self):
        self.assertEqual(approved_url(URL),"SGS")
        self.assertEqual(approved_url("https://eecloud.sgs.com/QRreport.aspx?c=CN&g=01234567-abcd-abcd-abcd-0123456789ab"),"SGS")
        self.assertEqual(approved_url("https://mycti.cti-cert.com/H5/reportQuery.html?reportno=TEST1234&randomno=ABC123"),"华测")
        for value in [URL+"&next=a",URL+"\n",URL.replace("https:", "http:"),URL.replace(".cn/",".cn.example/"),
                      URL.replace(".cn/",".cn@localhost/"),URL+"#x",None]:
            with self.assertRaises(ValueError):
                retrieve(value)
        for ip in ["127.0.0.1","::1","169.254.0.1","10.1.0.1","::ffff:127.0.0.1","224.0.0.1"]:
            with patch("socket.getaddrinfo",return_value=[(0,0,0,0,(x,443)) for x in ("8.8.8.8",ip)]):
                with self.assertRaises(OSError):
                    _address("unused")

    def test_site_response_is_not_an_authenticity_verdict(self):
        def parse(data,status=200,length=None):
            result=Mock(status=status,length=length)
            result.getheader.side_effect=lambda key,default:default
            result.read1=io.BytesIO(data).read1
            return _response(result,Mock(),time.monotonic()+3)
        pdf=pdf_fixture("original")
        self.assertEqual(parse(pdf)[2],pdf)
        for data,status in [(pdf,302),(pdf,403),(pdf[:-50],200),(b"captcha",200),(b"viewer",200)]:
            self.assertEqual(parse(data,status)[0],"MANUAL")
        self.assertEqual(parse(pdf,200,30_000_000)[0],"MANUAL")
        self.assertEqual(parse(b"",503)[0],"UNAVAILABLE")
        with patch("issuer_transport._address",side_effect=TimeoutError()):
            self.assertEqual(retrieve(URL)[0],"UNAVAILABLE")

    def test_group_abbreviation_does_not_merge_branches(self):
        lab="SGS-CSTC Standards Technical Services Co., Ltd. Shenzhen Branch"
        self.assertTrue(_sgs_abbreviation("SGS",lab))
        self.assertTrue(_sgs_abbreviation("SGS Taiwan Ltd.","sgs"))
        self.assertFalse(_sgs_abbreviation(lab,lab.replace("Shenzhen","Shanghai")))
        self.assertFalse(_sgs_abbreviation("SGS","SGS Other Company"))

    def test_connection_close_after_last_byte_of_pdf(self):
        pdf=pdf_fixture("original")
        client,server=socket.socketpair()
        with client,server:
            conn=http.client.HTTPConnection("localhost")
            conn.sock=client
            conn.request("GET","/")
            server.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
                           +str(len(pdf)).encode()+b"\r\n\r\n"+pdf)
            with conn.getresponse() as response:
                self.assertEqual(_response(response,client,time.monotonic()+3)[2],pdf)


class IssuerTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.setup_material()
        rid=self.upload("TEST","QA-ISSUER",{"Pb":125})
        self.path=f"/api/evidence/{rid}/authenticity"
        self.body=dict(sha=self.get(self.path).get_json()["report"]["sha"],version=0)

    def test_official_same_bytes_reviewer_and_version(self):
        pdf=pdf_fixture("QA-ISSUER")
        # A historical stored original must still bind to the exact upload.
        from report_issuer import _digest
        with patch("report_issuer.issuer_links",return_value=[URL]), patch("report_issuer._lookup",
                return_value=("OFFICIAL_PDF","取得原件","SGS",_digest(URL),pdf)) as fetch:
            for role in ("vendor","erp"):
                self.post(self.path+"/automatic",self.body,user=role,status=403)
                self.get(self.path+"/official",user=role,status=403)
            self.post(self.path+"/automatic",dict(self.body,sha="0"*64),status=409)
            state=self.post(self.path+"/automatic",self.body).get_json()
            self.assertEqual(state["verification_result"]["status"],"IDENTICAL")
            self.assertTrue(state["automatic"]["can_open"])
            self.assertNotIn(URL,str(state))
            self.assertNotIn("link_digest",state["automatic"])
            self.assertEqual(self.get(self.path+"/original",{"version":1}).data,pdf)
            redirect=self.get(self.path+"/official",status=302)
            self.assertEqual(redirect.headers["Location"],URL)
            self.assertFalse(redirect.data)
            self.post(self.path+"/automatic",self.body,status=409)
            self.post(self.path+"/automatic",dict(self.body,version=1))
            fetch.assert_called_once_with(pdf)

    def test_negative_scans_do_not_render_the_pdf_twice(self):
        from report_issuer import _lookup
        for web,expected in [(True,"UNSUPPORTED"),(False,"NO_CODE")]:
            with patch("report_issuer._run_worker",return_value={"links":[],"has_web_code":web}) as worker:
                self.assertEqual(_lookup(b"pdf")[0],expected)
                worker.assert_called_once_with("issuer",b"pdf")

    def test_inconclusive_result_never_passes(self):
        with patch("report_issuer.issuer_links",return_value=[URL]), patch("issuer_preview.available",return_value=True), \
                patch("issuer_preview.check",return_value=("MANUAL","扫码页已打开，未能读取报告正文",None)):
            state=self.post(self.path+"/automatic",self.body).get_json()
        self.assertIsNone(state["comparison"])
        self.assertEqual(state["automatic"]["status"],"MANUAL")
        self.assertTrue(state["verification_result"]["can_open"])
        self.assertNotIn(URL,str(state))
        self.assertNotEqual(state["verification_result"]["status"],"IDENTICAL")
        with patch("report_issuer.issuer_links",return_value=[URL[:-1]+"b"]):
            self.get(self.path+"/official",status=400)

    def test_parser_busy_does_not_block_queue(self):
        with patch("report_issuer.issuer_links",side_effect=ComparisonUnavailable()):
            state=self.post(self.path+"/automatic",self.body).get_json()
        self.assertEqual(state["automatic"]["status"],"UNAVAILABLE")
        self.assertFalse(state["automatic"]["can_open"])
        self.assertIsNone(state["comparison"])
