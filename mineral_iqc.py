"""Read a single Beijing day of IQC records into the survey picker, never the BOM.

Only the standalone command can contact MES. The web app reads its local cache.
Pass --inspect to inspect field names, --preview to match, --apply to publish.
"""
import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from zoneinfo import ZoneInfo

from core import connect, one, rows


_HOST = "platformai.megmeet.com"
_PATH = "/v1/mcp-skill-plugin-market/mes/query-iqc-abnormality/mcp"
_TOOL = "query_iqc_abnormality_improvement_record"
_VERSION = "2025-03-26"
_KEY = Path("/etc/env-workbench-secrets/iqc-mcp-key")
_LIMIT = 4 * 1024 * 1024
_MAX_RECORDS = 10000
_FORMAT = "IQC 响应格式未确认，请先检查字段与完整性。"
_INCOMPLETE = "IQC 数据可能被截断或包含其他日期，未更新候选。"


class IQCError(ValueError):
    """Only local, fixed messages may reach command output."""


def _check(condition, message=_FORMAT):
    if not condition:
        raise IQCError(message)


def _today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


def _day(day):
    today = _today()
    _check(type(day) is date and today-timedelta(days=364) <= day <= today,
           "请输入近 365 天内的单个北京时间日期。")


def iqc_status(db):
    today = _today()
    row = one(db, """select max(synced_at) stamp,count(distinct day) days
                   from mineral_iqc_candidate where day between ? and ?""",
              (today-timedelta(days=364)).isoformat(),today.isoformat())
    if not row["stamp"]:
        return dict(ready=False,updated_at="",
                    message="IQC 暂无已核对的近一年原厂数据，请使用调查记录、ERP 候选或手工补充。")
    return dict(ready=True,updated_at=row["stamp"],
                message=f"IQC 原厂候选来自近一年内 {row['days']} 天的异常记录，仅供核对，不代表全部供货原厂。")


def _secret():
    try:
        fd = os.open(_KEY,os.O_RDONLY | getattr(os,"O_NOFOLLOW",0) | getattr(os,"O_NONBLOCK",0))
        with os.fdopen(fd,"rb") as stream:
            info = os.fstat(fd)
            _check(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o027,"请检查 IQC 密钥文件权限。")
            key = stream.read(4097).strip()
    except OSError:
        raise IQCError("未配置可用的 IQC 接口凭据。") from None
    _check(re.fullmatch(rb"[!-~]{1,4096}",key),"IQC 接口凭据格式不正确。")
    return key.decode("ascii")


def _unique(pairs):
    obj = dict(pairs)
    _check(len(obj)==len(pairs))
    return obj


def _json(text):
    try:
        return json.loads(text,object_pairs_hook=_unique)
    except (json.JSONDecodeError,UnicodeError,RecursionError):
        raise IQCError(_FORMAT) from None


def _response(res):
    # A Streamable HTTP server may keep the SSE stream open after the RPC.
    kind = res.getheader("Content-Type","").split(";")[0].strip().lower()
    if kind=="application/json":
        data = res.read(_LIMIT+1)
        _check(len(data)<=_LIMIT,_INCOMPLETE)
        return _json(data)
    _check(kind=="text/event-stream")
    budget, deadline, data = _LIMIT,time.monotonic()+30,[]
    while budget>0 and time.monotonic()<deadline:
        line = res.readline(budget+1)
        budget -= len(line)
        _check(budget>=0,_INCOMPLETE)
        if not line.strip() and data:
            obj = _json(b"\n".join(data))
            if isinstance(obj,dict) and "id" in obj:
                return obj
            data.clear()
        if not line:
            break
        if line.startswith(b"data:"):
            data.append(line[5:].strip())
    raise IQCError(_INCOMPLETE)


def fetch(day):
    """Fixed TLS destination only. No redirects, environment proxies or dynamic tools."""
    _day(day)
    headers = {"X-MCP-Key":_secret(),"Content-Type":"application/json",
               "Accept":"application/json, text/event-stream"}

    def rpc(method, params, ident=None):
        request = dict(jsonrpc="2.0",method=method,params=params)
        if ident is not None:
            request["id"] = ident
        try:
            with closing(http.client.HTTPSConnection(_HOST,443,timeout=15)) as conn:
                conn.request("POST",_PATH,json.dumps(request).encode(),headers.copy())
                with conn.getresponse() as res:
                    _check(res.status not in (401,403),"IQC 接口未授权，请核对凭据及工具权限。")
                    if ident is None:
                        _check(res.status in (200,202,204))
                        return
                    _check(res.status==200,"IQC 访问失败，请核对服务状态。")
                    if method=="initialize":
                        session = res.getheader("Mcp-Session-Id")
                        if session:
                            _check(re.fullmatch(r"[!-~]{1,512}",session))
                            headers["Mcp-Session-Id"] = session
                    obj = _response(res)
        except (OSError,http.client.HTTPException):
            raise IQCError("IQC 连接未完成，请检查内网连接或证书。") from None
        _check(isinstance(obj,dict) and obj.get("jsonrpc")=="2.0" and obj.get("id")==ident)
        _check("error" not in obj and isinstance(obj.get("result"),dict)
               and not obj["result"].get("isError"),"IQC 查询未成功，请核对凭据、权限与日期。")
        return obj["result"]

    init = rpc("initialize",dict(protocolVersion=_VERSION,capabilities={},
                                 clientInfo=dict(name="GPM",version="1.0")),1)
    _check(init.get("protocolVersion")==_VERSION,"IQC 通信协议版本不匹配。")
    headers["MCP-Protocol-Version"] = _VERSION
    rpc("notifications/initialized",{})
    stamp = day.isoformat()
    return rpc("tools/call",dict(name=_TOOL,arguments=dict(create_time_start=stamp,create_time_end=stamp)),2)


# Map only known columns. In this tool vendor_code can be the supplier NAME.
_FIELDS = {
    "code": ("supplier_code","供应商编码","供应商代码","供应商编号","厂商编码","厂商代码"),
    "vendor": ("vendor_code",),
    "name": ("vendor_name","supplier_name","供应商名称","供应商全称","供应商","厂商名称"),
    "factory": ("manuf_name","manufacturer_name","原厂名称","制造商名称","生产厂家","厂家名称","原厂","厂家","制造商"),
    "created": ("create_time","created_at","创建时间","创建日期","建单时间"),
    "total": ("总条数","total","total_count","总记录数"),
}
_LABELS = {label for labels in _FIELDS.values() for label in labels}


def _table(text,depth=0):
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    _check(lines)
    if lines[0] in ("```json","```","```markdown") and lines[-1]=="```":
        lines = lines[1:-1]
        _check(lines)
    if lines[0].startswith(("[","{")):
        return _records(_json("\n".join(lines)),depth+1)
    delim = "|" if "|" in lines[0] else "\t"
    def cells(line):
        if delim=="|":
            line = line.removeprefix("|").removesuffix("|")
        return [v.strip() for v in line.split(delim)]
    keys = cells(lines[0])
    _check(len(keys)>1 and all(keys) and len(keys)==len(set(keys)))
    result = []
    for i,line in enumerate(lines[1:]):
        row = cells(line)
        _check(len(row)==len(keys),_INCOMPLETE)
        if i==0 and all(re.fullmatch(r":?-{2,}:?",v) for v in row):
            continue
        result.append(dict(zip(keys,row)))
    return result


def _total(value, length):
    _check(type(value) in (str,int) and re.fullmatch(r"[0-9]{1,8}",str(value)) and int(value)==length,
           _INCOMPLETE)


def _records(data, depth=0):
    _check(depth<=3)
    if isinstance(data,list):
        return data
    _check(isinstance(data,dict))
    for name in ("has_more","hasMore","truncated","is_truncated","next","next_page","next_cursor"):
        _check(data.get(name) in (None,False,"",0,"0"),_INCOMPLETE)
    for name in ("pages","total_pages","totalPages","page","pageNo"):
        _check(data.get(name,1) in (1,"1"),_INCOMPLETE)
    _check(not data.get("error") and data.get("success",True) is True)
    keys = [k for k in ("rows","data","list","items","records","result") if k in data]
    if not keys:
        return [data]
    _check(len(keys)==1)
    inner = data[keys[0]]
    if isinstance(inner,str):
        result = _table(inner,depth+1)
    else:
        result = _records(inner,depth+1)
    for k in (*_FIELDS["total"],"totalCount"):
        if k in data:
            _total(data[k],len(result))
    return result


def records(result):
    _check(isinstance(result,dict) and not result.get("isError"))
    if "structuredContent" in result:
        data = _records(result["structuredContent"])
    else:
        content = result.get("content")
        _check(isinstance(content,list) and len(content)==1 and isinstance(content[0],dict))
        block = content[0]
        _check(block.get("type")=="text" and isinstance(block.get("text"),str))
        data = _table(block["text"])
    _check(isinstance(data,list) and len(data)<=_MAX_RECORDS and all(isinstance(row,dict) for row in data))
    for row in data:
        for field in _FIELDS["total"]:
            if field in row:
                _total(row[field],len(data))
    return data


def _field(row, key):
    values = []
    for label in _FIELDS[key]:
        value = row.get(label)
        if value is None:
            continue
        _check(isinstance(value,str) and len(value)<=512 and
               not re.search(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]",value))
        if value.strip():
            values.append(value.strip())
    _check(len(set(values))<=1)
    return values[0] if values else ""


def _identity(row, day):
    created = _field(row,"created")
    _check(re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?)?",created))
    try:
        dt = datetime.fromisoformat(created)
        if dt.tzinfo:
            dt = dt.astimezone(ZoneInfo("Asia/Shanghai"))
    except (ValueError,OverflowError):
        raise IQCError(_FORMAT) from None
    _check(dt.date()==day,_INCOMPLETE)
    code,name,vendor,factory = (_field(row,k) for k in ("code","name","vendor","factory"))
    if (not factory or len(factory)>180 or factory.casefold() in {
            "无","未获取","未知","不详","-","—","/","n/a","none","null","unknown","待确认","na"}
            or factory.startswith(("=","@","+","-")) or factory.upper().startswith(("QA-","TEST-"))):
        return None
    return code,name,vendor,factory


def _match(data, day, masters):
    by_code = {r["code"]:r for r in masters}
    counts = Counter(r["name"].strip() for r in masters)
    names = {r["name"].strip():r for r in masters if counts[r["name"].strip()]==1}
    matched, skipped = {},0
    for row in data:
        record = _identity(row,day)
        if not record:
            skipped += 1
            continue
        code,name,vendor,factory = record
        # Never reinterpret an unmatched explicit code as a name. Ambiguous
        # vendor_code must match an exact ERP identifier OR a unique full name.
        if vendor:
            if vendor in by_code and vendor not in counts:
                if code and code!=vendor:
                    skipped += 1
                    continue
                code = vendor
            elif vendor in counts and vendor not in by_code:
                if name and name!=vendor:
                    skipped += 1
                    continue
                name = vendor
            else:
                skipped += 1
                continue
        supplier = by_code.get(code) if code else names.get(name)
        if (not supplier or not supplier["active"] or not supplier["name"].strip()
                or (name and name!=supplier["name"].strip())
                or supplier["code"].upper().startswith(("TEST-","QA-"))):
            skipped += 1
            continue
        key = (supplier["code"],factory.casefold())
        if code or key not in matched:
            matched[key] = (supplier["code"],supplier["name"].strip(),factory,"code" if code else "name")
    return list(matched.values()),skipped


def synchronize(db,day,result,*,preview=True):
    _day(day)
    data = records(result)
    if data:
        keys = set(data[0])
        _check(any(keys.intersection(_FIELDS[n]) for n in ("code","name","vendor"))
               and all(keys.intersection(_FIELDS[n]) for n in ("factory","created")))
    with db:
        db.execute("begin" if preview else "begin immediate")
        masters = rows(db,"select code,name,active from supplier_master where source='ERP'")
        pairs, skipped = _match(data,day,masters)
        if not preview and pairs:
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            # Missing/unmatched rows must never erase a previously usable day.
            # Keep only the vendor, factory, matching basis and the day of the
            # IQC event. No defect descriptions, people or upstream blobs.
            db.executemany("""insert into mineral_iqc_candidate(day,supplier,supplier_name,factory,matched_by,synced_at)
                              values(?,?,?,?,?,?) on conflict(day,supplier,factory) do update set
                              supplier_name=excluded.supplier_name,matched_by=excluded.matched_by,
                              synced_at=excluded.synced_at""",
                           [(day.isoformat(),*pair,stamp) for pair in pairs])
    return dict(day=day.isoformat(),records=len(data),skipped=skipped,
                candidates=len(pairs),written=0 if preview else len(pairs),preview=preview)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date",required=True,type=date.fromisoformat)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect",action="store_true",help="recognized field names only")
    mode.add_argument("--preview",action="store_true",help="match against ERP, never write")
    mode.add_argument("--apply",action="store_true",help="upsert verified IQC candidates only")
    args = parser.parse_args(argv)
    try:
        _day(args.date)
        url = os.environ.get("ENV_DATABASE_URL")
        _check(args.inspect or url,"请配置当前环境的数据库。")
        result = fetch(args.date)
        if args.inspect:
            labels = {k for row in records(result) for k in row}
            # Never echo arbitrary keys, upstream errors or a sample row.
            output = dict(fields=sorted(labels.intersection(_LABELS)))
        else:
            with closing(connect(url)) as db:
                output = synchronize(db,args.date,result,preview=args.preview)
        print(json.dumps(output,ensure_ascii=False))
        return 0
    except IQCError as error:
        print(str(error),file=sys.stderr)
    except Exception:
        print("IQC 原厂候选未更新，请检查接口及本地数据库。",file=sys.stderr)
    return 1


if __name__=="__main__":
    raise SystemExit(main())
