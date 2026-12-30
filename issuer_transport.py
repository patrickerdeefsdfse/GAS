"""Read-only issuer queries. Only fixed report endpoints, never arbitrary QR URLs."""
import http.client
import ipaddress
import re
import socket
import ssl
import time
from contextlib import closing
from html.parser import HTMLParser
from urllib.parse import urlsplit, urljoin, parse_qs

from files import MAX_REPORT_BYTES, report_pdf_signature


ROUTES = (
    ("SGS", re.compile(r"https://rohs\.sgsonline\.com\.cn/CheckReport\.aspx\?key=[A-Za-z0-9]{64}")),
    ("SGS", re.compile(r"https://eecloud\.sgs\.com/QRreport\.aspx\?c=[A-Za-z0-9]{2}&g="
                       r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")),
    ("华测", re.compile(r"https://mycti\.cti-cert\.com/H5/reportQuery\.html\?reportno=[A-Za-z0-9-]{8,48}"
                      r"&randomno=[A-Za-z0-9]{4,32}")),
)


def approved_url(url):
    if not isinstance(url,str) or len(url)>256:
        return ""
    return next((name for name,pattern in ROUTES if pattern.fullmatch(url)),"")


def _address(host):
    # Pin the connection to the addresses checked here. Retain the original
    # host for the certificate, SNI and Host header.
    ips=[ipaddress.ip_address(row[4][0]) for row in
         socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)]
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved or
                      getattr(ip,"ipv4_mapped",None) is not None for ip in ips):
        raise OSError("unavailable")
    return str(min(ips,key=lambda ip:ip.version))


class _OfficialLinks(HTMLParser):
    """Only a public, same-site PDF explicitly bound to this verification key."""
    def __init__(self,url):
        super().__init__()
        self.url=url
        params=parse_qs(urlsplit(url).query)
        self.keys=[v[0] for k,v in params.items() if k in ("key","g","reportno","randomno")]
        self.paths=set()
        self.invalid=False

    def handle_starttag(self,tag,attrs):
        fields=dict(attrs)
        if tag in ("form","base") or (tag=="input" and fields.get("type")=="password"):
            self.invalid=True
        attr={"a":"href","embed":"src","iframe":"src","object":"data"}.get(tag)
        target=fields.get(attr) or ""
        if not attr or not re.fullmatch(r"[A-Za-z0-9./:?=_&-]{1,768}",target) or ".." in target:
            return
        link=urlsplit(urljoin(self.url,target))
        if (link.scheme!="https" or link.netloc!=urlsplit(self.url).netloc or not link.path.lower().endswith(".pdf")
                or not re.fullmatch(r"/[A-Za-z0-9._/-]+",link.path) or "//" in link.path
                or not re.fullmatch(r"[A-Za-z0-9_=&.-]*",link.query)):
            return
        tokens={link.path.rsplit("/",1)[-1][:-4],*link.path.split("/")}
        tokens.update(v for values in parse_qs(link.query).values() for v in values)
        if self.keys and all(key in tokens for key in self.keys):
            self.paths.add(link.path+("?"+link.query if link.query else ""))


def _response(res, sock, deadline, *, links=None):
    # Do not follow redirects, execute viewer scripts or submit challenges.
    if res.status in (301,302,303,307,308):
        return "MANUAL","机构需要跳转到在线阅览页，请在官网查看报告。",None
    if res.status in (401,403,429):
        return "MANUAL","机构限制自动查询，请在官网完成登录或验证。",None
    if res.status>=500:
        return "UNAVAILABLE","机构服务暂不可用，请稍后重试。",None
    if res.status!=200 or res.getheader("Content-Encoding","identity").lower()!="identity":
        return "MANUAL","机构未返回可核对的原件，请到官网核实。",None
    if res.length is not None and res.length>MAX_REPORT_BYTES:
        return "MANUAL","机构文件超出 20 MB，请人工核验。",None
    parts=bytearray()
    while len(parts)<=MAX_REPORT_BYTES:
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise TimeoutError()
        sock.settimeout(min(4,remaining))
        chunk=res.read1(min(64*1024,MAX_REPORT_BYTES+1-len(parts)))
        if not chunk:
            break
        parts.extend(chunk)
        # With "Connection: close", read1 can release the last socket reference
        # on the final byte. Do not set another timeout on the closed socket.
        if res.length==0:
            break
        if len(parts)>=(65536 if links else 1024) and not report_pdf_signature(bytes(parts[:1024])):
            break
    raw=bytes(parts)
    if len(raw)<=MAX_REPORT_BYTES and report_pdf_signature(raw):
        if res.length or b"%%EOF" not in raw[-4096:]:
            return "MANUAL","机构原件不完整，请在官网核实。",None
        return "OFFICIAL_PDF","已取得机构 PDF，并与供应商原件比对。",raw
    page=raw.decode("utf-8","ignore").lower()
    if any(marker in page for marker in ("captcha","验证码","人机验证","应用防火墙","登录")):
        return "MANUAL","机构要求登录或人工验证，请在官网继续。",None
    if links and len(raw)<=65536 and not res.length:
        try:
            links.feed(raw.decode("utf-8","strict"))
            links.close()
        except (UnicodeError,ValueError,AssertionError):
            links.invalid=True
    return "MANUAL","机构返回在线页面，未直接提供 PDF。请在官网核对并登记回执或提交原件。",None


def retrieve(url):
    if not approved_url(url):
        raise ValueError("非已核实的报告查询地址")
    destination=urlsplit(url)
    try:
        deadline=time.monotonic()+12
        address=_address(destination.hostname)
        context=ssl.create_default_context()
        def request(path,links=None):
            remaining=deadline-time.monotonic()
            if remaining<=0:
                raise TimeoutError()
            with closing(http.client.HTTPSConnection(destination.hostname,timeout=5,context=context)) as conn:
                with socket.create_connection((address,443),timeout=min(4,remaining)) as raw:
                    with context.wrap_socket(raw,server_hostname=destination.hostname) as sock:
                        conn.sock=sock
                        conn.request("GET",path,headers={"User-Agent":"GPM Report Verification",
                                                       "Accept":"application/pdf,text/html"})
                        with conn.getresponse() as response:
                            return _response(response,sock,deadline,links=links)
        links=_OfficialLinks(url)
        result=request(destination.path+"?"+destination.query,links)
        if approved_url(url)!="华测" and not links.invalid and len(links.paths)==1:
            return request(links.paths.pop())
        return result
    except ssl.SSLError:
        return "UNAVAILABLE","机构的安全连接未通过验证，请联系管理员。",None
    except (OSError,http.client.HTTPException):
        return "UNAVAILABLE","服务器未能连接检测机构。可在本机打开官网核验，或稍后重试。",None
