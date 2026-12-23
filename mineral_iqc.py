"""Read Beijing days of IQC records into the survey picker, never the BOM.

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
import tempfile
import time
from zoneinfo import ZoneInfo

from core import connect, one, rows
from database import Postgres


_HOST = "platformai.megmeet.com"
_PATH = "/v1/mcp-skill-plugin-market/mes/query-iqc-abnormality/mcp"
_TOOL = "query_iqc_abnormality_improvement_record"
_VERSION = "2025-03-26"
_KEY = Path("/etc/env-workbench-secrets/iqc-mcp-key")
_LIMIT = 4 * 1024 * 1024
_MAX_RECORDS = 10000
_MES_PAGE = 50
_STATE = "/var/lib/env-workbench-iqc/checkpoint.json"
_FORMAT = "IQC 响应格式未确认，请先检查字段与完整性。"
_INCOMPLETE = "IQC 数据可能被截断或包含其他日期，未更新候选。"
_TIMEOUT = "MES 本日来料查询超时，未更新本日候选。"
_CHANGED = "ERP 供应商资料已变化，等待重新核对。"
_ERP_DELAYS = (24, 72, 168, 720)
_DAY_DELAYS = (6, 24, 72)
_ERP_PENDING = {"供应商无唯一匹配", "供应商名称不符", "供应商已停用或为测试账号"}
NO_FACTORY = "无有效厂家"


class IQCError(ValueError):
    """Only local, fixed messages may reach command output."""


class _PageError(IQCError):
    """An invalid day cannot be published. Never log the response or identifiers."""
    def __init__(self, page, reason):
        self.page = page
        super().__init__(f"MES IQC 第 {page} 页{reason}，未更新本日候选。")


class _ConnectionError(IQCError):
    """Retry the same read-only page once. Persistent failures stop the batch."""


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
    bounds = ((today-timedelta(days=364)).isoformat(),today.isoformat())
    row = one(db, """select max(synced_at) stamp,count(*) days,max(day) latest from (
                   select day,max(synced_at) synced_at from mineral_iqc_candidate
                   where day between ? and ? group by day) days_with_factories""",*bounds)
    pending = one(db, """select max(day) latest,count(distinct supplier) suppliers
                         from mineral_iqc_unmatched where day between ? and ?""",*bounds)
    latest = max(row["latest"] or "",pending["latest"] or "")
    coverage = dict(latest_receipt=latest,days_with_candidates=row["days"],
                    suppliers_to_check=pending["suppliers"])
    if not row["stamp"]:
        return dict(ready=False,updated_at="",**coverage,
                    message="MES 有来料记录，原厂或供应商信息尚待核实。" if latest else
                            "IQC 暂无已核对的近一年原厂数据，请使用调查记录、ERP 候选或手工补充。")
    return dict(ready=True,updated_at=row["stamp"],**coverage,
                message=f"IQC 原厂候选来自近一年内 {row['days']} 天的来料检验记录，仅供核对，不代表全部供货原厂。")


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


def _mes_page(path, user, day, page, *, timeout=30):
    """Use only the fixed, internal MES endpoint. No redirects or proxy discovery."""
    from mes_pcn_sync import _HOST as mes_host
    body = dict(module="query_iqc", user_code=user, page=page, page_size=_MES_PAGE, filters=[
        dict(field="receive_date", operator="between", value=[day.isoformat(), (day+timedelta(days=1)).isoformat()])])
    try:
        with closing(http.client.HTTPConnection(mes_host,9080,timeout=timeout)) as conn:
            conn.request("POST",path,json.dumps(body).encode(),{"Content-Type":"application/json"})
            with conn.getresponse() as response:
                if response.status in (502,503,504):
                    raise _ConnectionError(f"MES 来料查询第 {page} 页服务暂不可用。")
                _check(response.status==200,"MES 来料查询失败，请检查服务状态。")
                raw = response.read(_LIMIT+1)
    except (OSError,http.client.HTTPException):
        raise _ConnectionError(f"MES 来料查询第 {page} 页连接未完成。") from None
    if len(raw)>_LIMIT:
        raise _PageError(page,"响应超过大小限制")
    try:
        payload = _json(raw)
    except IQCError:
        raise _PageError(page,"响应格式异常") from None
    _check(isinstance(payload,dict) and type(payload.get("code")) is int and payload["code"]==0,
           "MES 来料查询未成功，请核对授权与接口状态。")
    # An empty day may omit ObjectData. A literal null or a missing page
    # within a non-empty day is not a confirmed empty result.
    batch = payload.get("ObjectData", [])
    if not isinstance(batch,list):
        raise _PageError(page,"记录集为空值或类型异常")
    if len(batch)>_MES_PAGE:
        raise _PageError(page,"记录数超过分页大小")
    return batch


def _mes_day(day):
    from mes_pcn_sync import query_path, SyncError
    user = os.environ.get("ENV_MES_PCN_USER_CODE","").strip()
    _check(user and user.isprintable() and len(user)<=100,"请配置已获 MES 来料查询授权的系统身份。")
    try:
        path = query_path()
    except SyncError:
        raise IQCError("请检查 MES 查询配置。") from None
    # A new day is published only after all pages reconcile. Never store or
    # print personnel, lot, inspection details, brands or the original vendor.
    data, seen, total = [], {}, None
    adjacent = 0
    deadline = time.monotonic()+720
    retried = False
    names = ("供应商代码","供应商名称","送检时间")
    for page in range(1, (_MAX_RECORDS+_MES_PAGE-1)//_MES_PAGE+1):
        if page>1:
            time.sleep(0.5)
        _check(time.monotonic()<deadline,_TIMEOUT)
        try:
            batch = _mes_page(path,user,day,page)
        except _ConnectionError:
            # One extra request per day at most. Never retry an authorization
            # failure, switch endpoints or mix pages from different date ranges.
            if retried:
                raise
            retried = True
            # Give a slow upstream query time to finish before retrying. Keep
            # both the single retry budget and the per-day deadline.
            time.sleep(5)
            remaining = deadline-time.monotonic()
            _check(remaining>0,_TIMEOUT)
            batch = _mes_page(path,user,day,page,timeout=min(60,remaining))
        _check(time.monotonic()<deadline,_TIMEOUT)
        if not batch and page==1:
            break
        if not batch:
            raise _PageError(page,"缺页，尚未取完全部记录")
        if not isinstance(batch[0],dict):
            raise _PageError(page,"首条记录格式异常")
        if total is None:
            raw_total = batch[0].get("总条数")
            if not re.fullmatch(r"[0-9]{1,8}",str(raw_total)) or int(raw_total)<1:
                raise _PageError(page,"缺少有效总条数")
            if int(raw_total)>_MAX_RECORDS:
                raise _PageError(page,"总条数超过单日上限")
            total = int(raw_total)
        expected = min(_MES_PAGE,total-len(seen))
        if len(batch)!=expected:
            raise _PageError(page,f"应有 {expected} 条，实际 {len(batch)} 条")
        for row in batch:
            if not isinstance(row,dict) or not all(k in row for k in names):
                raise _PageError(page,"所需字段不齐")
            try:
                _total(row.get("总条数"),total)
            except IQCError:
                raise _PageError(page,"总条数缺失或与首页不一致") from None
            org, number = row.get("组织"),row.get("检验编号")
            if type(org) not in (str,int,type(None)) or not isinstance(number,str) or not number.strip():
                raise _PageError(page,"组织或检验编号无效")
            identity = ("" if org is None else str(org).strip(),number.strip())
            if identity in seen:
                raise _PageError(page,f"同组织检验编号重复，首次出现在第 {seen[identity]} 页")
            seen[identity] = page
            # Some deployments include midnight of the next day in BETWEEN.
            # Count that row for pagination but publish only [day, next day).
            current = {k:row[k] for k in names}
            # MES can omit a null manufacturer. A brand or original vendor
            # is not a substitute. Keep the receipt for manual verification.
            current["厂家"] = row.get("厂家")
            try:
                stamp = _received_at(current)
            except IQCError:
                raise _PageError(page,"送检时间无效") from None
            if stamp.date()==day+timedelta(days=1):
                # MES filters receive_date but exposes 送检时间. A few records
                # cross midnight. Never attribute them to the requested day.
                if stamp.time()!=datetime.min.time():
                    adjacent += 1
                    if adjacent > 5 or adjacent*10 > total:
                        raise _PageError(page,"送检时间超出当日范围，跨日比例或条数异常")
                continue
            if stamp.date()!=day:
                raise _PageError(page,"送检时间超出当日范围")
            data.append(current)
        if len(seen)==total:
            break
    _check(len(seen)==(total or 0),_INCOMPLETE)
    if adjacent and not data:
        raise _PageError(page,"送检时间超出当日范围")
    return {"structuredContent":data,"source":"query_iqc","adjacent_excluded":adjacent}


def fetch(day):
    """Use either the explicitly authorized MES interface or the original TLS MCP."""
    _day(day)
    if os.environ.get("ENV_MES_IQC_ENABLED")=="1":
        return _mes_day(day)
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
    "created": ("create_time","created_at","创建时间","创建日期","建单时间","送检时间"),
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


def _received_at(row):
    created = _field(row,"created")
    _check(re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:\d\d)?)?",created))
    try:
        dt = datetime.fromisoformat(created)
        if dt.tzinfo:
            dt = dt.astimezone(ZoneInfo("Asia/Shanghai"))
    except (ValueError,OverflowError):
        raise IQCError(_FORMAT) from None
    return dt


def _identity(row, *, direct=False):
    code,name,vendor = (_field(row,k) for k in ("code","name","vendor"))
    try:
        factory = _field(row,"factory")
    except IQCError:
        if not direct:
            raise
        factory = ""
    if (not factory or len(factory)>180 or factory.casefold() in {
            "无","未获取","未知","不详","-","—","/","n/a","none","null","unknown","待确认","na"}
            or factory.startswith(("=","@","+","-")) or factory.upper().startswith(("QA-","TEST-"))):
        factory = ""
    return code,name,vendor,factory


def _match(data, day, masters, *, direct=False):
    by_code = {r["code"]:r for r in masters}
    counts = Counter(r["name"].strip() for r in masters)
    names = {r["name"].strip():r for r in masters if counts[r["name"].strip()]==1}
    matched, unmatched, skipped = {}, {}, Counter()
    for row in data:
        _check(_received_at(row).date()==day,_INCOMPLETE)
        try:
            code,name,vendor,factory = _identity(row,direct=direct)
        except IQCError:
            if not direct:
                raise
            skipped["供应商或厂家信息格式异常"] += 1
            continue
        if direct and (not code or not name):
            skipped["缺供应商代码或名称"] += 1
            continue
        # An explicit MES receipt is still evidence of delivery when no
        # manufacturer was supplied. Never manufacture an identity from an
        # ambiguous vendor field or put placeholders into the factory picker.
        explicit = (direct and code and name and not vendor and len(code)<=160 and len(name)<=300
                    and not code.upper().startswith(("TEST-","QA-","=","+","-","@"))
                    and not name.startswith(("=","+","-","@")))
        if not factory and not explicit:
            skipped[NO_FACTORY] += 1
            continue
        # Never reinterpret an unmatched explicit code as a name. Ambiguous
        # vendor_code must match an exact ERP identifier OR a unique full name.
        if vendor:
            if vendor in by_code and vendor not in counts:
                if code and code!=vendor:
                    skipped["供应商代码冲突"] += 1
                    continue
                code = vendor
            elif vendor in counts and vendor not in by_code:
                if name and name!=vendor:
                    skipped["供应商名称冲突"] += 1
                    continue
                name = vendor
            else:
                skipped["供应商无唯一匹配"] += 1
                continue
        supplier = by_code.get(code) if code else names.get(name)
        if supplier and (not supplier["active"] or supplier["code"].upper().startswith(("TEST-","QA-"))):
            reason = "供应商已停用或为测试账号"
        elif not supplier or not supplier["name"].strip() or (name and name!=supplier["name"].strip()):
            reason = "供应商名称不符" if supplier else "供应商无唯一匹配"
        elif not factory:
            reason = NO_FACTORY
        else:
            key = (supplier["code"],factory.casefold())
            if code or key not in matched:
                matched[key] = (supplier["code"],supplier["name"].strip(),factory,"code" if code else "name")
            continue
        skipped[reason] += 1
        if explicit:
            unmatched[(code,name,factory.casefold())] = (code,name,factory,reason)
    return list(matched.values()),list(unmatched.values()),skipped


def synchronize(db,day,result,*,preview=True):
    _day(day)
    data = records(result)
    if data:
        keys = set(data[0])
        direct = result.get("source")=="query_iqc"
        _check(any(keys.intersection(_FIELDS[n]) for n in ("code","name","vendor"))
               and keys.intersection(_FIELDS["created"]) and (direct or keys.intersection(_FIELDS["factory"])))
        with db:
            # One SELECT gives us a consistent snapshot, even if the caller
            # has already issued a read in the current PostgreSQL transaction.
            masters = rows(db,"select code,name,active from supplier_master where source='ERP'")
        # Match the snapshot without holding any transaction or global write lock.
        pairs, unmatched, skipped = _match(data,day,masters,direct=direct)
    else:
        pairs, unmatched, skipped = [],[],Counter()
    if not preview and (pairs or unmatched):
        suppliers = {code:name for code,name,_,_ in pairs}
        suppliers.update((code,name) for code,name,_,reason in unmatched if reason==NO_FACTORY)
        codes = list(suppliers)
        with db:
            if isinstance(db,Postgres):
                db.execute("set local lock_timeout='3s'")
            db.execute("begin immediate")
            # A concurrent rename/disable must not bind yesterday's inspection
            # to today's different supplier. Recheck just the matched ERP keys.
            for start in range(0,len(codes),500):
                batch = codes[start:start+500]
                marks = ",".join("?" for _ in batch)
                live = rows(db,f"""select code,name from supplier_master where source='ERP'
                                  and active=1 and code in ({marks})""",*batch)
                _check(len(live)==len(batch) and all(suppliers[r["code"]]==r["name"].strip() for r in live),_CHANGED)
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            # Missing/unmatched rows must never erase a previously usable day.
            # Keep only the vendor, factory, matching basis and the day of the
            # IQC event. No defect descriptions, people or upstream blobs.
            db.executemany("""insert into mineral_iqc_candidate(day,supplier,supplier_name,factory,matched_by,synced_at)
                              values(?,?,?,?,?,?) on conflict(day,supplier,factory) do update set
                              supplier_name=excluded.supplier_name,matched_by=excluded.matched_by,
                              synced_at=excluded.synced_at""",
                           [(day.isoformat(),*pair,stamp) for pair in pairs])
            if unmatched:
                db.executemany("""insert into mineral_iqc_unmatched(day,supplier,supplier_name,factory,reason,synced_at)
                                  values(?,?,?,?,?,?) on conflict(day,supplier,supplier_name,factory) do update set
                                  reason=excluded.reason,synced_at=excluded.synced_at""",
                               [(day.isoformat(),*pair,stamp) for pair in unmatched])
            # Resolve an unmatched candidate only when the same MES identity,
            # name and manufacturer have now passed the exact matching checks.
            if pairs and one(db,"select 1 from mineral_iqc_unmatched where day=? limit 1",day.isoformat()):
                db.executemany("""delete from mineral_iqc_unmatched
                                  where day=? and supplier=? and supplier_name=? and factory=?""",
                               [(day.isoformat(),code,name,factory) for code,name,factory,via in pairs if via=="code"])
    return dict(day=day.isoformat(),records=len(data),adjacent_excluded=result.get("adjacent_excluded",0),
                skipped=sum(skipped.values()),skip_reasons=dict(skipped),
                candidates=len(pairs),written=0 if preview else len(pairs),unmatched=len(unmatched),preview=preview)


def _reconcile_cached(db, today):
    """Recheck explicit MES receipts against updated ERP data, without re-fetching MES."""
    start = (today-timedelta(days=364)).isoformat()
    end = today.isoformat()
    # Only the direct adapter stores these code/name pairs. Never combine
    # conflicting names or rebind a historical factory to a renamed company.
    with db:
        if isinstance(db,Postgres):
            db.execute("set local lock_timeout='3s'")
        db.execute("begin immediate")
        eligible = rows(db,"""select u.day,u.supplier,u.supplier_name,u.factory,u.synced_at
            from mineral_iqc_unmatched u join supplier_master s on s.code=u.supplier
            and s.source='ERP' and s.active=1 and trim(s.name)=u.supplier_name
            where u.day between ? and ? and u.reason in (?,?,?)
            and u.supplier<>'' and u.supplier_name<>'' and upper(u.supplier) not like ?
            and upper(u.supplier) not like ?
            and not exists (select 1 from mineral_iqc_unmatched m where m.supplier=u.supplier
                and m.day between ? and ? and m.supplier_name<>u.supplier_name)
            and not exists (select 1 from mineral_iqc_candidate c where c.supplier=u.supplier
                and c.day between ? and ? and c.supplier_name<>u.supplier_name)
            order by u.day desc,u.supplier,u.factory limit 250""",
            start,end,*sorted(_ERP_PENDING),"QA-%","TEST-%",start,end,start,end)
        if not eligible:
            return 0
        matched = [(r["day"],r["supplier"],r["supplier_name"],r["factory"],r["synced_at"])
                   for r in eligible if r["factory"]]
        if matched:
            db.executemany("""insert into mineral_iqc_candidate(day,supplier,supplier_name,factory,matched_by,synced_at)
                values(?,?,?,?,'code',?) on conflict(day,supplier,factory) do update set matched_by='code'
                where mineral_iqc_candidate.supplier_name=excluded.supplier_name""",matched)
            db.executemany("""delete from mineral_iqc_unmatched where day=? and supplier=?
                and supplier_name=? and factory=?""",[r[:4] for r in matched])
        blank = [(NO_FACTORY,r["day"],r["supplier"],r["supplier_name"]) for r in eligible if not r["factory"]]
        if blank:
            db.executemany("""update mineral_iqc_unmatched set reason=? where day=? and supplier=?
                and supplier_name=? and factory=''""",blank)
    return len(eligible)


def _checkpoint(state, completed, retry, erp_retries, day_failures, network, adjacent):
    progress = dict(completed=sorted(completed),retry=retry,erp_retries=erp_retries,
                    day_failures=day_failures,connection_retry=sorted(network),unmatched_version=2,
                    adjacent_excluded=adjacent)
    with tempfile.NamedTemporaryFile(dir=state.parent,delete=False) as file:
        file.write(json.dumps(progress).encode())
        file.flush()
        os.fsync(file.fileno())
    os.replace(file.name,state)


def _backfill(url, count, *, preview):
    """Newest completed days first. Resume only after each day's database commit."""
    _check(os.environ.get("ENV_MES_IQC_ENABLED")=="1","按日回补需要启用 MES 来料查询。")
    _check(1<=count<=7,"每次只能补齐 1 至 7 个完整自然日。")
    state = Path(os.environ.get("ENV_MES_IQC_STATE_FILE",_STATE))
    today = _today()
    days = [today-timedelta(days=i) for i in range(1,365)]
    try:
        stored = _json(state.read_bytes()) if state.exists() else []
        if isinstance(stored,list):
            stored = dict(completed=stored,retry={})
        _check(isinstance(stored,dict) and isinstance(stored.get("completed"),list)
               and all(isinstance(s,str) for s in stored["completed"])
               and isinstance(stored.get("retry"),dict) and all(type(v) is int for v in stored["retry"].values()))
        window = {d.isoformat() for d in days}
        adjacent = {k:v for k,v in stored.get("adjacent_excluded",{}).items()
                    if k in window and type(v) is int and v>0}
        completed = set(stored["completed"]) & window
        retry = {k:v for k,v in stored["retry"].items() if k in window and k not in completed}
        attempts = stored.get("erp_retries",{})
        _check(isinstance(attempts,dict) and all(type(v) is int and 1<=v<=len(_ERP_DELAYS) for v in attempts.values()))
        erp_retries = {k:v for k,v in attempts.items() if k in retry}
        failures = stored.get("day_failures",{})
        _check(isinstance(failures,dict) and all(type(v) is int and 1<=v<=len(_DAY_DELAYS) for v in failures.values()))
        day_failures = {k:v for k,v in failures.items() if k in retry}
        network = stored.get("connection_retry",[])
        _check(isinstance(network,list) and all(isinstance(k,str) for k in network))
        network = set(network).intersection(retry)
        # Before v2 a day could be marked complete after discarding receipts
        # without a factory. Revisit once using the normal batch limit. Never
        # reset the backoff for failed pages or erase already cached evidence.
        if stored.get("unmatched_version") in (None,1):
            retry.update((day,0) for day in completed)
            completed.clear()
            for k in erp_retries:
                if k not in day_failures:
                    retry[k] = 0
        now = int(time.time())
        queue = [d for d in days if d.isoformat() not in completed and retry.get(d.isoformat(),0)<=now]
        # Always prioritize yesterday. Keep a slot for new days even when
        # several days of missing data need to be checked again.
        first = [queue.pop(0)] if count>1 and queue and queue[0]==days[0] else []
        fresh = [d for d in queue if d.isoformat() not in retry]
        due = sorted((d for d in queue if d.isoformat() in retry),key=lambda d:retry[d.isoformat()])
        # Migration may leave several hundred historical dates at timestamp
        # zero. Reserve one slot for due interrupted/incomplete recent days.
        recover = [d for d in due if d.isoformat() in network or d.isoformat() in day_failures]
        if recover:
            due.remove(recover[0])
            due.insert(0,recover[0])
        queue = first + fresh[:1] + due[:1] + fresh[1:] + due[1:]
        reconciled = 0
        if not preview:
            state.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            with closing(connect(url)) as db:
                reconciled = _reconcile_cached(db,today)
        results = []
        for day in queue[:count]:
            if results:
                time.sleep(1)
            key = day.isoformat()
            interrupted = False
            try:
                result = fetch(day)
                with closing(connect(url)) as db:
                    summary = synchronize(db,day,result,preview=preview)
            except IQCError as error:
                # Only day-specific integrity errors can be skipped. Never
                # fan out more calls on a connection or authorization failure.
                interrupted = isinstance(error,_ConnectionError)
                if not interrupted and not isinstance(error,_PageError) and str(error) not in {_FORMAT,_INCOMPLETE,_TIMEOUT,_CHANGED}:
                    raise
                summary = dict(day=key,error=str(error),written=0,preview=preview)
                if isinstance(error,_PageError):
                    summary["page"] = error.page
            results.append(summary)
            if not preview:
                # Explicit null, partial and malformed responses are errors.
                # Only a valid empty result at least two days old is final.
                if "error" not in summary:
                    day_failures.pop(key,None)
                    if summary.get("adjacent_excluded"):
                        adjacent[key]=summary["adjacent_excluded"]
                    else:
                        adjacent.pop(key,None)
                network.discard(key)
                if interrupted:
                    # A network outage does not mean that this day's data is invalid.
                    network.add(key)
                    delay = 1
                elif "error" in summary:
                    attempt = min(day_failures.get(key,0)+1,len(_DAY_DELAYS))
                    day_failures[key] = attempt
                    delay = _DAY_DELAYS[attempt-1]
                elif not summary["records"] and day==days[0]:
                    delay = 6
                elif _ERP_PENDING.intersection(summary["skip_reasons"]):
                    # A later ERP sync can complete even a partially matched
                    # day. Keep only dates and counters, never supplier details.
                    attempt = min(erp_retries.get(key,0)+1,len(_ERP_DELAYS))
                    erp_retries[key] = attempt
                    delay = _ERP_DELAYS[attempt-1]
                else:
                    delay = 0
                if not delay:
                    completed.add(key)
                    retry.pop(key,None)
                    erp_retries.pop(key,None)
                else:
                    retry[key] = int(time.time())+delay*3600
                    summary["retry_hours"] = delay
                _checkpoint(state,completed,retry,erp_retries,day_failures,network,adjacent)
            if interrupted:
                break
        return dict(days=results,remaining=len(days)-len(completed),pending_retry=len(retry),
                    pending_erp=len(erp_retries),pending_integrity=len(day_failures),
                    pending_connection=len(network),reconciled_from_cache=reconciled)
    except OSError:
        raise IQCError("无法读写 IQC 回补进度，请核对服务状态目录权限。") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    window = parser.add_mutually_exclusive_group(required=True)
    window.add_argument("--date",type=date.fromisoformat)
    window.add_argument("--backfill",type=int,help="read 1–7 missing complete days, most recent first")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect",action="store_true",help="recognized field names only")
    mode.add_argument("--preview",action="store_true",help="match against ERP, never write")
    mode.add_argument("--apply",action="store_true",help="upsert verified IQC candidates only")
    args = parser.parse_args(argv)
    try:
        url = os.environ.get("ENV_DATABASE_URL")
        _check(args.inspect or url,"请配置当前环境的数据库。")
        if args.backfill is not None:
            _check(not args.inspect,"检查字段请指定单个日期。")
            progress = _backfill(url,args.backfill,preview=args.preview)
            print(json.dumps(progress,ensure_ascii=False))
            return int(any("error" in day for day in progress["days"]))
        _day(args.date)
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
