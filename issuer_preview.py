"""Broker between an offline, disposable browser and a pinned issuer origin.

The viewer has no access to the supplier original, intranet or the database.
Only requests made during normal viewing are relayed, never a Download action.
"""
import base64
from contextlib import closing
import os
import http.client
import json
import re
import socket
import ssl
import time
from urllib.parse import parse_qs, urlsplit

from files import MAX_REPORT_BYTES, report_pdf_signature
from issuer_transport import _address, approved_url

SOCKET = "/run/env-issuer-viewer.sock"
MAX_TRANSFER = 36 * 1024 * 1024
MANUAL = {
    "gate": "机构要求人工验证或登录，请在官网完成核验。",
    "no_preview": "未找到唯一的「报告预览 / Preview」入口，请人工核实。",
    "pending": "机构未显示报告已完成，请核对出具状态。",
    "number": "机构页面的报告编号缺失或与二维码不符，请人工核实。",
    "no_pages": "已打开机构页面，未能完整读取预览内容，请人工核实。",
    "incomplete": "在线预览未完成，请到机构官网核实。",
}
RETRY = ("UNAVAILABLE", "机构在线预览暂不可用，请稍后重试。", None)


def available():
    return not os.environ.get("ENV_TEST_DATABASE_URL") and os.path.exists(SOCKET)


def _allowed(url, request):
    """Only the original QR page and public resources on its exact host."""
    target = request.get("url", "")
    if not approved_url(url) or not re.fullmatch(r"[!-~]{1,2048}", target) or "\\" in target:
        return False
    dest = urlsplit(target)
    if dest.scheme != "https" or dest.netloc != urlsplit(url).netloc or dest.fragment:
        return False
    if target == url:
        return request.get("method") == "GET"
    if (not dest.path.startswith("/") or "//" in dest.path or ".." in dest.path or
            re.search(r"%2e|%2f|%5c|download|logout|login|captcha|reportQuery\.html|CheckReport\.aspx",dest.path,re.I)):
        return False
    return (request.get("method") == "GET" and request.get("type") in
            ("script","stylesheet","image","font","document","xhr","fetch","other"))


class _View:
    def __init__(self, url):
        self.url = url
        self.host = urlsplit(url).hostname
        self.address = _address(self.host)
        self.context = ssl.create_default_context()
        self.remaining = MAX_TRANSFER
        self.pdf = None
        self.conn = None
        self.deadline = time.monotonic()+35
        self.gate = False

    def timeout(self):
        remaining = self.deadline-time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        return min(remaining, 9)

    def close(self):
        if self.conn:
            self.conn.close()

    def send(self, req):
        if not _allowed(self.url,req) or self.gate:
            return {}
        dest = urlsplit(req["url"])
        headers = {"Accept-Encoding":"identity"}
        for k,v in req["headers"].items():
            if k in ("accept","cookie","user-agent","content-type","x-requested-with","referer",
                      "accept-language","sec-fetch-dest","sec-fetch-site","sec-fetch-mode") and re.fullmatch(r"[ -~]{1,4096}",v):
                if k!="referer" or v.startswith("https://"+self.host+"/"):
                    headers[k] = v
        for attempt in range(2):
            if not self.conn or not self.conn.sock:
                self.conn = http.client.HTTPSConnection(self.host,timeout=self.timeout(),context=self.context)
                raw = socket.create_connection((self.address,443), timeout=self.timeout())
                self.conn.sock = self.context.wrap_socket(raw, server_hostname=self.host)
            try:
                self.conn.sock.settimeout(self.timeout())
                self.conn.request("GET",dest.path+("?"+dest.query if dest.query else ""),headers=headers)
                res = self.conn.getresponse()
                break
            except (http.client.RemoteDisconnected,BrokenPipeError):
                self.close()
                if attempt:
                    raise
        with res:
            if res.status in (401,403,429):
                self.gate = True
                return dict(gate=True)
            if res.status>=500 and req["type"] in ("document","xhr","fetch"):
                raise OSError("issuer temporarily unavailable")
            if res.status != 200 or "attachment" in res.getheader("Content-Disposition","").lower():
                self.close()
                return {}
            size = min(MAX_REPORT_BYTES,self.remaining)
            if (res.length or 0)>size or res.getheader("Content-Encoding","identity")!="identity":
                self.close()
                return {}
            parts=bytearray()
            while len(parts)<=size and res.length!=0:
                if self.conn.sock:
                    self.conn.sock.settimeout(self.timeout())
                else:
                    self.timeout()
                chunk=res.read1(min(size+1-len(parts),64*1024))
                if not chunk:
                    break
                parts.extend(chunk)
            data=bytes(parts)
            self.remaining -= len(data)
            if len(data)>size or res.length:
                raise ValueError()
            response_headers = {k.lower():v for k,v in res.getheaders() if k.lower() in
                ("content-type","set-cookie","content-security-policy","x-frame-options","x-content-type-options")}
            if req["type"]=="document" and re.search("应用防火墙|网站防火墙",data[:65536].decode("utf8","ignore")):
                self.gate = True
                return dict(gate=True)
            pdf = report_pdf_signature(data)
            if pdf:
                if (not req.get("preview") or req["type"] not in ("document","xhr","fetch")
                        or b"%%EOF" not in data[-4096:] or self.pdf and data!=self.pdf):
                    raise ValueError()
                self.pdf = data
            return dict(status=200,headers=response_headers,data=base64.b64encode(data).decode("ascii"),pdf=pdf)

    def run(self, sock):
        sock.sendall(json.dumps(dict(url=self.url)).encode()+b"\n")
        with sock.makefile("rb") as stream:
            for i in range(128):
                sock.settimeout(min(18,max(.01,self.deadline-time.monotonic())))
                line=stream.readline(16384)
                if not line or not line.endswith(b"\n"):
                    return RETRY
                req=json.loads(line)
                result=req.get("result")
                if result:
                    if result=="pdf" and self.pdf and not self.gate:
                        return "PREVIEW_PDF","已读取机构在线预览，已与供应商报告比对。",self.pdf
                    if result=="pages" and not self.gate and not self.pdf:
                        pages=req.get("prints")
                        if (isinstance(pages,list) and 1<=len(pages)<=40 and all(
                                isinstance(p,list) and len(p)==4 and all(re.fullmatch("[a-f0-9]{64}",v) for v in p[:2])
                                and all(type(v) is int and 620<=v<=2500 for v in p[2:]) for p in pages)):
                            return "PREVIEW_PAGES","已读取在线预览页面。",pages
                    if result=="incomplete":
                        return RETRY
                    return "MANUAL",MANUAL.get(result,MANUAL["incomplete"]),None
                if i==0 and req.get("url")!=self.url:
                    raise ValueError()
                response=self.send(req)
                if self.gate:
                    return "MANUAL",MANUAL["gate"],None
                sock.settimeout(self.timeout())
                sock.sendall(json.dumps(response).encode()+b"\n")
        return RETRY


def preview(url):
    if not approved_url(url):
        raise ValueError("非已核实的报告查询地址")
    try:
        with closing(socket.socket(socket.AF_UNIX)) as sock:
            sock.settimeout(3)
            sock.connect(SOCKET)
            with closing(_View(url)) as view:
                return view.run(sock)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, http.client.HTTPException):
        return RETRY


def check(url, submitted):
    """Discard the transient browser payload. Keep only a bounded outcome."""
    from report_comparison import ComparisonUnavailable, _run_worker
    status, message, content = preview(url)
    if status not in ("PREVIEW_PDF","PREVIEW_PAGES") or not content:
        return status,message,None
    try:
        if status=="PREVIEW_PAGES":
            result=_run_worker("visible",submitted,dimensions=[p[2:] for p in content])
            prints=result.pop("prints",[])
            if not prints or len(prints)!=len(content):
                return "MANUAL",MANUAL["no_pages"],None
            if prints!=content:
                identical=all(a[0]==b[0] for a,b in zip(prints,content))
                note="各页文字一致，画面或印章待核实。" if identical else "页面文字或顺序未能完全对应。"
                return "MANUAL",f"已核对 {len(content)} 页在线预览。"+note,None
        else:
            result=_run_worker("online",submitted,content)
    except ComparisonUnavailable:
        return RETRY
    except ValueError:
        return "MANUAL",MANUAL["incomplete"],None
    if not result.get("number"):
        return "MANUAL",MANUAL["no_pages"],None
    if approved_url(url)=="华测":
        number=parse_qs(urlsplit(url).query)["reportno"][0]
        if number.casefold()!=result["number"].casefold():
            return "MANUAL",MANUAL["number"],None
    if result["verdict"] in ("difference","review"):
        pages="、".join(map(str,result["changed"]))
        if result["verdict"]=="review":
            return "MANUAL",f"第 {pages} 页版式、印章或页数不同，请人工核实。",None
        return "PREVIEW_DIFFERENT",f"在线预览与提交件第 {pages} 页文字及画面有差异，请核对原文和版本。",result
    if result["verdict"] not in ("match","stamp"):
        return "MANUAL",MANUAL["no_pages"],None
    stamp="，仅增加可辨认的印章" if result["verdict"]=="stamp" else ""
    return "PREVIEW_MATCH",f"机构在线预览共 {result['pages']} 页，逐页比对一致{stamp}。",result


def bind(db, ident, sha, status, message, proof):
    """One upload may be reused in multiple filings with different metadata."""
    from core import one
    if status not in ("PREVIEW_MATCH","PREVIEW_DIFFERENT"):
        return status,message
    row=one(db,"select number,issued from evidence where id=? and sha=?",ident,sha)
    if (not isinstance(proof,dict) or not row or not proof.get("number") or
            (row["number"] or "").strip().casefold()!=proof["number"].casefold()):
        return "MANUAL",MANUAL["number"]
    if proof.get("verdict")=="stamp" and row["issued"] not in proof.get("dates",[]):
        return "MANUAL","加盖章报告的签发日期尚未核实，请人工比对。"
    if proof.get("verdict") not in (("match","stamp") if status=="PREVIEW_MATCH" else ("difference",)):
        return "MANUAL",MANUAL["incomplete"]
    return status,message
