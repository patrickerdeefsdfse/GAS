"""EW / DSH stdio adapter. All business reads use the same authenticated workbench API."""
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

TOOLS={
    "env_item_lookup":("查看料号的均质材料、重量和子部件汇总","item",{"item":"料号"}),
    "env_material_archive":("查看材料来源、关联料号和各版报告","material",{"material":"均质材料编码"}),
    "env_cas_impact":("按 CAS 号或同义词查询材料、料号、BOM 和项目","cas",{"q":"CAS 号或同义词"}),
    "env_item_judge":("按已批准的公司及客户版本逐料试算，含证据与缺口","judge",{"item":"料号","customer":"客户名称，基线填公司"}),
}


class Client:
    def __init__(self):
        self.base=os.environ.get("ENV_WORKBENCH_URL","http://127.0.0.1:8765").rstrip("/")
        target=urllib.parse.urlparse(self.base)
        if target.scheme!="https" and not (target.scheme=="http" and target.hostname in ("127.0.0.1","localhost","::1")):
            raise ValueError("远程接口须使用 HTTPS")
        self.opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def read(self,route,params):
        url=self.base+"/api/"+route+"?"+urllib.parse.urlencode(params)
        try:
            with self.opener.open(url,timeout=12) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code!=401:
                raise
        body=json.dumps({"name":os.environ["ENV_WORKBENCH_USER"],"password":os.environ["ENV_WORKBENCH_PASSWORD"]}).encode()
        req=urllib.request.Request(self.base+"/api/login",body,{"Content-Type":"application/json","X-Workbench":"1"})
        with self.opener.open(req,timeout=12) as r:
            json.load(r)
        with self.opener.open(url,timeout=12) as r:
            return json.load(r)


def handle(req,client):
    method=req.get("method")
    if "id" not in req:
        return None
    base={"jsonrpc":"2.0","id":req["id"]}
    p=req.get("params",{})
    if method=="initialize":
        supported=("2024-11-05","2025-03-26","2025-06-18")
        v=p.get("protocolVersion")
        result={"protocolVersion":v if v in supported else supported[0],"capabilities":{"tools":{}},"serverInfo":{"name":"env-workbench","version":"0.1.0"}}
    elif method=="ping":
        result={}
    elif method=="tools/list":
        result={"tools":[dict(name=n,description=info[0],inputSchema={"type":"object","additionalProperties":False,
              "properties":{k:{"type":"string","description":v} for k,v in info[2].items()},"required":list(info[2])}) for n,info in TOOLS.items()]}
    elif method=="tools/call":
        spec=TOOLS.get(p.get("name"))
        args=p.get("arguments",{})
        if not spec or not isinstance(args,dict) or set(args)!=set(spec[2]) or not all(isinstance(v,str) and v.strip() for v in args.values()):
            return {**base,"error":{"code":-32602,"message":"工具名或参数无效"}}
        try:
            result={"content":[{"type":"text","text":json.dumps(client.read(spec[1],args),ensure_ascii=False)}],"isError":False}
        except (OSError,KeyError,ValueError):
            result={"content":[{"type":"text","text":"业务接口调用失败，请检查账号、服务连接和输入。"}],"isError":True}
    else:
        return {**base,"error":{"code":-32601,"message":"未知方法"}}
    return {**base,"result":result}


if __name__=="__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    client=Client()
    for line in sys.stdin:
        try:
            req=json.loads(line)
            if not isinstance(req,dict):
                raise ValueError()
            response=handle(req,client)
        except (ValueError,AttributeError,TypeError):
            response={"jsonrpc":"2.0","id":None,"error":{"code":-32700,"message":"无效 JSON-RPC 请求"}}
        if response is not None:
            print(json.dumps(response,ensure_ascii=False),flush=True)
