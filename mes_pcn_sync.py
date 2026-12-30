"""Refresh MES PCNs and open eligible employee assessments; never issue supplier tasks here."""
import hashlib
import http.client
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import connect, one, require, rows
from history import utc_now
from mes_pcn_trigger import (APPROVAL_FIELDS, CLOSED_STATUSES, SHANGHAI, SUPPLIER_FIELDS, eligibility, is_closed,
                             historical_approval, open_assessments, select_source, sources_for, workflow)


FROM_DATE = "2026-10-01"
_HOST = "api.megmeet.com"
_QUERY_FILE = Path("/etc/env-workbench-secrets/mes-pcn-sql-id")
_PAGE_SIZE = 50
_BUDGET = 12 * 60
_MAX_PAGES = 1000
_MAX_PAGE_BYTES = 8 * 1024 * 1024
_MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
_FIELDS = ("code", "item", "applied_at", "supplier_name", "model", "category", "impact", "details")
_SOURCE = ("PCN编码", "物料编码", "申请日期", "供应商名称", "厂家型号", "分类代码", "变更申请的潜在影响")
_EVIDENCE = "变更相关佐证资料"
_DETAILS = ("变更申请描述(详述变更前差别)", "变更申请描述(详述变更后差别)", _EVIDENCE)


class SyncError(ValueError):
    """Only these curated error messages may appear in the workbench."""


class _TemporaryFailure(SyncError):
    """A read-only request can be retried without publishing a partial snapshot."""


class _TotalChanged(SyncError):
    """Different pages in a single read advertised different record counts."""


def fingerprint(content):
    detail=json.loads(content[-1])
    # MES sends its attachment inventory as semicolon-separated file descriptors.
    # Compare all descriptors with multiplicity, retaining the original evidence verbatim.
    entries=detail[_EVIDENCE].split(";")
    if len(entries)>1 and all("," in e and ":" in e and "/" in e for e in entries):
        detail[_EVIDENCE]=";".join(sorted(entries))
    payload=json.dumps([*content[:-1],detail],ensure_ascii=False,sort_keys=True,separators=(",",":"))
    return "v2:"+hashlib.sha256(payload.encode()).hexdigest()


def query_path():
    try:
        query_id = _QUERY_FILE.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        raise SyncError("尚未配置 MES 的 PCN 查询标识。") from None
    if not re.fullmatch(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}",query_id):
        raise SyncError("MES 的 PCN 查询标识格式无效。")
    return "/api/MesApi/ApiFromObjectValue?sqlid=" + query_id


def fetch_page(page, *, approval_only=False):
    identity = os.environ.get("ENV_MES_PCN_USER_CODE", "").strip()
    if not identity:
        raise SyncError("尚未配置 MES 的 PCN 查询身份。")
    path = query_path()
    body = {"module": "query_pcn_env_impact", "user_code": identity,
            "filters": [{"field": "create_time", "operator": "between", "value": [FROM_DATE, "now"]}],
            "page": page, "page_size": _PAGE_SIZE}
    # The filtered request is for read-only reconciliation. Only the unfiltered
    # snapshot can tell us whether a PCN has disappeared from the source.
    if approval_only:
        body["filters"].append({"field":"flow_status","operator":"eq","value":"流程审批中"})
    try:
        with closing(http.client.HTTPConnection(_HOST, 9080, timeout=15)) as conn:
            conn.request("POST", path, json.dumps(body).encode(), {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if response.status in (502, 503, 504):
                    raise _TemporaryFailure(f"MES 查询返回 HTTP {response.status}。")
                if response.status != 200:
                    raise SyncError(f"MES 查询返回 HTTP {response.status}。")
                raw = response.read(_MAX_PAGE_BYTES + 1)
                if len(raw) > _MAX_PAGE_BYTES:
                    raise SyncError("MES 单页响应过大。")
        payload = json.loads(raw)
    except SyncError:
        raise
    except (OSError, http.client.HTTPException):
        raise _TemporaryFailure("连接 MES 失败或超时。") from None
    except (ValueError, RecursionError):
        raise SyncError("MES 响应不是有效的 JSON。") from None
    if not isinstance(payload, dict) or type(payload.get("code")) is not int or payload["code"] != 0:
        raise SyncError("MES 未成功执行 PCN 查询，请核对查询权限及接口状态。")
    if "ObjectData" not in payload:
        raise SyncError("MES 响应缺少 ObjectData 字段，请核对 PCN 查询接口。")
    if payload["ObjectData"] is None:
        raise _TemporaryFailure("MES 返回成功，但 PCN 数据为空值（ObjectData=null）。请联系 MES 管理员核对查询结果与权限。")
    return payload["ObjectData"]


def _row(source):
    if not isinstance(source, dict) or any(key not in source for key in (*_SOURCE, *_DETAILS, "总条数")):
        raise SyncError("MES 返回字段与 PCN 变更接口不符。")
    def field(name):
        value = source[name]
        if value is None:
            return ""
        if not isinstance(value, str) or len(value) > 131072 or "\0" in value:
            raise SyncError("MES 变更字段的格式异常。")
        return value.strip()
    code, item, applied, supplier, model, category, impact = map(field, _SOURCE)
    if not code or not item or max(len(code), len(item)) > 256:
        raise SyncError("MES 缺少有效的 PCN 编码或物料编码。")
    try:
        timestamp = datetime.fromisoformat(applied)
    except ValueError:
        raise SyncError("MES 返回的申请日期无法识别。") from None
    timestamp = timestamp.astimezone(SHANGHAI) if timestamp.tzinfo else timestamp.replace(tzinfo=SHANGHAI)
    detail = {key: field(key) for key in _DETAILS}
    # Keep missing fields distinct from facts supplied by the originating system.
    for key in ("流程状态","结案状态",*SUPPLIER_FIELDS,*APPROVAL_FIELDS):
        if key in source and (value:=field(key)):
            if len(value)>256:
                raise SyncError("MES 流程状态、审批时间或供应商编码过长。")
            detail[key]=value
    details = json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
    content = (code, item, timestamp.isoformat(), supplier, model, category, impact, details)
    try:
        encoded = json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeEncodeError:
        raise SyncError("MES 返回的文字编码异常。") from None
    total = source["总条数"]
    if isinstance(total, str) and total.isascii() and total.isdecimal() and len(total) <= 10:
        total = int(total)
    if type(total) is not int or not 1 <= total <= _PAGE_SIZE * _MAX_PAGES:
        raise SyncError("MES 返回的总条数无效或超出单次查询范围。")
    return (*content, fingerprint(content)), total, len(encoded)


def _snapshot(fetch):
    deadline = time.monotonic() + _BUDGET
    # Always restart at page one. An earlier page may have changed while offline.
    retries = iter((3, 12))
    changed_once = False
    while True:
        try:
            return _read_pages(fetch, deadline)
        except _TotalChanged:
            if changed_once:
                raise
            changed_once = True
        except _TemporaryFailure:
            delay = next(retries, None)
            if delay is None or time.monotonic() + delay >= deadline:
                raise
            time.sleep(delay)


def _read_pages(fetch, deadline):
    snapshot = {}
    expected = None
    size = 0
    for page in range(1, _MAX_PAGES + 1):
        if time.monotonic() >= deadline:
            raise SyncError("本次 MES 查询超时。")
        batch = fetch(page)
        if time.monotonic() >= deadline:
            raise SyncError("本次 MES 查询超时。")
        if not isinstance(batch, list) or len(batch) > _PAGE_SIZE:
            raise SyncError("MES 未按请求返回 PCN 分页数据。")
        if not batch:
            if page == 1:
                return snapshot
            raise SyncError("MES 的实际记录数与声明总数不符。")
        parsed = [_row(source) for source in batch]
        page_total = parsed[0][1]
        if any(total != page_total for _, total, _ in parsed):
            raise SyncError("MES 同一页数据中的总条数不一致。")
        if expected is not None and page_total != expected:
            raise _TotalChanged("读取期间 MES 的总条数发生变化。")
        expected = page_total
        for record, _, row_bytes in parsed:
            key = record[:2]
            if key in snapshot:
                raise SyncError("同一 PCN 和料号重复出现，无法确认分页完整。")
            size += row_bytes
            if size > _MAX_SNAPSHOT_BYTES:
                raise SyncError("MES 记录超过单次同步容量。")
            snapshot[key] = record
        if len(snapshot) == expected:
            return snapshot
        if len(batch) < _PAGE_SIZE or len(snapshot) > expected:
            raise SyncError("MES 的实际记录数与声明总数不符。")
    raise SyncError("MES 记录超过单次分页范围。")


def _publish(db, started, snapshot):
    run = one(db, "select * from mes_pcn_sync_run where started_at=?", started)
    if run["status"] != "running":
        return run
    existing = {(r["code"], r["item"]): r for r in rows(db, "select code,item,fingerprint,is_current from mes_pcn_record")}
    if not snapshot and any(r["is_current"] for r in existing.values()):
        raise SyncError("MES 历史范围返回空记录，请核对来源。")
    finished = utc_now()
    if any(not r["fingerprint"].startswith("v2:") for r in existing.values()):
        upgrades=[]
        for r in db.execute("select "+",".join(_FIELDS)+" from mes_pcn_record where substr(fingerprint,1,3)<>'v2:'"):
            key=r["code"],r["item"]
            signature=fingerprint([r[field] for field in _FIELDS])
            existing[key]["fingerprint"]=signature
            upgrades.append((signature,*key))
        db.executemany("update mes_pcn_record set fingerprint=? where code=? and item=?",upgrades)
    changes = [(*record, finished) for key, record in snapshot.items() if key not in existing
               or not existing[key]["is_current"] or record[-1] != existing[key]["fingerprint"]]
    removed = [(finished, *key) for key, row in existing.items() if row["is_current"] and key not in snapshot]
    db.executemany("""insert into mes_pcn_record(code,item,applied_at,supplier_name,model,category,impact,details,fingerprint,changed_at)
                  values(?,?,?,?,?,?,?,?,?,?) on conflict(code,item) do update set
                  applied_at=excluded.applied_at,supplier_name=excluded.supplier_name,model=excluded.model,
                  category=excluded.category,impact=excluded.impact,details=excluded.details,
                  fingerprint=excluded.fingerprint,is_current=1,changed_at=excluded.changed_at""", changes)
    db.executemany("update mes_pcn_record set is_current=0,changed_at=? where code=? and item=?", removed)
    opened=open_assessments(db,snapshot,finished)
    states=[workflow(json.loads(values[-2])) for values in snapshot.values()]
    active=sum(s["flow_status"]=="流程审批中" and not is_closed(s) for s in states)
    missing=sum(s["flow_status"]=="流程审批中" and not is_closed(s) and not s["approval_at"] for s in states)
    message=f"已同步 MES 变更记录。审批中 {active} 条，已结束或停用 {sum(map(is_closed,states))} 条。"
    if missing:
        message+=f"其中 {missing} 条审批中记录需核对进入审批时间。"
    if opened:
        message+=f"已转入 {opened} 条员工待评估单，尚未下发供应商。"
    db.execute("""update mes_pcn_sync_run set status='success',finished_at=?,source_count=?,record_count=?,
                  changed_count=?,message=? where started_at=?""",
               (finished, len(snapshot), len(snapshot), len(changes) + len(removed), message, started))
    return one(db, "select * from mes_pcn_sync_run where started_at=?", started)


def reserve_run(db, cooldown=0):
    started = utc_now()
    expiry = (datetime.fromisoformat(started) - timedelta(seconds=_BUDGET + 120)).isoformat()
    db.execute("""update mes_pcn_sync_run set status='failed',finished_at=?,message='同步中断，上次记录已保留。'
                  where status='running' and started_at<?""", (started, expiry))
    last=one(db,"select * from mes_pcn_sync_run order by started_at desc limit 1")
    if last and (last["status"]=="running" or
                 cooldown and datetime.fromisoformat(started)-datetime.fromisoformat(last["started_at"])<timedelta(seconds=cooldown)):
        return last,False
    db.execute("insert into mes_pcn_sync_run(started_at,status,from_date) values(?,'running',?)", (started, FROM_DATE))
    return {"status":"running","started_at":started},True


def sync(path, *, fetch=None):
    with closing(connect(path)) as db, db:
        db.execute("begin immediate")
        run, created = reserve_run(db)
    return finish_sync(path,run["started_at"],fetch) if created else run


def request_sync(db,path):
    require(os.environ.get("ENV_MES_PCN_USER_CODE","").strip(),"尚未配置 MES 同步")
    run, created = reserve_run(db,300)
    if created:
        db.commit()
        try:
            # Survives replacement of the Gunicorn worker during a graceful release.
            job=subprocess.Popen([sys.executable,"-B",str(Path(__file__).resolve()),"--reserved",run["started_at"]],
                                 env={**os.environ,"ENV_DATABASE_URL":str(path)},stdin=subprocess.DEVNULL,
                                 close_fds=True,start_new_session=True)
        except OSError:
            db.execute("update mes_pcn_sync_run set status='failed',finished_at=?,message='后台同步未启动。' where started_at=?",
                       (utc_now(),run["started_at"]))
            return {"status":"failed","message":"后台同步未启动。"}
        threading.Thread(target=job.wait,name="mes-pcn-wait",daemon=True).start()
    return {**run,"requested":created}


def finish_sync(path,started,fetch=None):
    try:
        snapshot = _snapshot(fetch or fetch_page)
        with closing(connect(path)) as db, db:
            db.execute("begin immediate")
            return _publish(db, started, snapshot)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, SyncError) else "处理 MES 数据失败。"
        with closing(connect(path)) as db, db:
            db.execute("""update mes_pcn_sync_run set status='failed',finished_at=?,message=?
                          where started_at=? and status='running'""", (utc_now(), reason + " 上次同步记录已保留。", started))
            result = one(db, "select * from mes_pcn_sync_run where started_at=?", started)
        if not isinstance(exc, SyncError):
            raise
        return result


def _detail_text(db, key):
    # Keys here are fixed program constants, never user input.
    value = (f"json_extract(m.details,'$.{key}')" if isinstance(db,sqlite3.Connection)
             else f"(m.details::jsonb ->> '{key}')")
    return f"coalesce({value},'')"


def _open_filter(db):
    # Use the same Beijing-time parser as assessment creation, including UTC
    # offsets and multiple aliases. Only send exclusions back to the page query.
    marks=",".join("?" for _ in CLOSED_STATUSES)
    sql=(f"{_detail_text(db,'流程状态')} not in ({marks}) and "
         f"{_detail_text(db,'结案状态')} in ('','未结案')")
    args=list(CLOSED_STATUSES)
    old=[(r["code"],r["item"]) for r in db.execute(
        "select code,item,details from mes_pcn_record m where is_current=1 and "+sql,tuple(args))
        if historical_approval(workflow(json.loads(r["details"])))]
    if old:
        pairs=("select json_extract(value,'$[0]'),json_extract(value,'$[1]') from json_each(?)"
               if isinstance(db,sqlite3.Connection) else
               "select value->>0,value->>1 from jsonb_array_elements(cast(? as jsonb))")
        sql+=" and (m.code,m.item) not in ("+pairs+")"
        args.append(json.dumps(old,ensure_ascii=False))
    return sql,args


def pending_environmental(db):
    eligible,args=_open_filter(db)
    return one(db,f"""select count(*) as n from mes_pcn_record m where m.is_current=1 and m.impact like ?
                  and {eligible}
                  and not exists (select 1 from mes_pcn_link l where l.code=m.code and l.item=m.item)""",
               "%环保%",*args)["n"]


def read_records(db, query="", page=1, page_size=30, code="", *, environmental="",erp="",linked="",flow_status="",open_only=""):
    require(type(page) is int and page >= 1 and type(page_size) is int and 1 <= page_size <= 100, "分页参数无效。")
    require(isinstance(query, str) and len(query) <= 256 and isinstance(code, str) and len(code) <= 256, "查询条件过长。")
    require(isinstance(flow_status,str) and len(flow_status)<=256 and "\0" not in flow_status
            and open_only in ("","yes","no"),"MES 流程状态筛选无效")
    where, args = " where m.is_current=1", []
    joins = """ from mes_pcn_record m left join item i on i.code=m.item
                left join mes_pcn_link l on l.code=m.code and l.item=m.item
                left join product_change_notice p on p.id=l.pcn_id"""
    for value,expr in ((environmental,"m.impact like ?"),(erp,"i.code is not null"),(linked,"p.id is not null")):
        require(value in ("","yes","no"),"筛选条件无效")
        if value:
            where += " and "+("" if value=="yes" else "not ")+"("+expr+")"
            if "?" in expr: args.append("%环保%")
    if code.strip():
        where += " and m.code=?"
        args.append(code.strip())
    if query.strip():
        literal = query.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_")
        columns = ["m."+col for col in ("code","item","supplier_name","model","category","impact")]
        # Search the declared supplier codes only, never the private attachment inventory.
        for key in (*SUPPLIER_FIELDS,"流程状态"):
            columns.append(_detail_text(db,key))
        where += " and (" + " or ".join(f"lower({col}) like lower(?) escape '!'" for col in columns) + ")"
        args.extend(["%" + literal + "%"] * len(columns))
    state_field=_detail_text(db,"流程状态")
    if open_only=="yes":
        eligible,extra=_open_filter(db)
        where+=" and "+eligible
        args.extend(extra)
    statuses=rows(db,f"select {state_field} as status,count(*) as count"+joins+where+
                  " group by 1 order by 2 desc,1",*args)
    if flow_status:
        where+=f" and {state_field}=?"
        args.append("" if flow_status=="__missing__" else flow_status)
    counts = one(db, "select count(*) as total,count(distinct m.code) as pcn_count" + joins + where, *args)
    page = min(page, max(1, (counts["total"] + page_size - 1) // page_size))
    records = rows(db, "select " + ",".join("m."+f for f in _FIELDS)
                   + ",m.changed_at,i.code as erp_code,p.id as internal_id,p.state as internal_state"+joins+where
                   + " order by m.applied_at desc,m.code,m.item limit ? offset ?", *args, page_size, (page-1)*page_size)
    boms,suppliers={},{}
    for record in records:
        detail=json.loads(record["details"])
        record.update(workflow(detail))
        record["is_closed"]=is_closed(record)
        record["out_of_scope"]=historical_approval(record)
        detail[_EVIDENCE]=bool(detail[_EVIDENCE])
        record["details"]=detail
    sources=sources_for(db,(r["item"] for r in records))
    if records:
        items=sorted({r["item"] for r in records})
        names=sorted({r["supplier_code"] or r["supplier_name"] for r in records if r["supplier_code"] or r["supplier_name"]})
        item_marks=",".join("?" for _ in items)
        boms={r["item"]:r for r in rows(db,f"""select item,count(*) as bom_count,count(distinct project) as project_count
                              from bom where item in ({item_marks}) group by item""",*items)}
        if names:
            marks=",".join("?" for _ in names)
            for s in rows(db,f"select name,code from supplier_master where active=1 and (name in ({marks}) or code in ({marks})) order by code",*names,*names):
                for value in {s["name"],s["code"]}:
                    suppliers.setdefault(value,[]).append(s["code"])
    for record in records:
        item=record["item"]
        record["in_erp_item"]=record.pop("erp_code") is not None
        record["bom_count"]=boms.get(item,{}).get("bom_count",0)
        record["project_count"]=boms.get(item,{}).get("project_count",0)
        vendor=record["supplier_code"]
        model=record["model"] if record["flow_status"] or record["approval_at"] else ""
        # Name-only candidates require an explicit employee selection. Never
        # fill the MES supplier_code used by eligibility or automatic linking.
        record["supplier_matches"]=[]
        conflicting=not vendor and any(record["details"].get(k) for k in SUPPLIER_FIELDS)
        for code in suppliers.get(vendor or record["supplier_name"],[]):
            if vendor and vendor!=code:
                continue
            candidate=dict(record,supplier_code=code,model=model)
            matched,_=select_source(candidate,sources)
            record["supplier_matches"].append({"code":code,"supplies_item":bool(matched) and not conflicting})
        if record["is_closed"]:
            record.update(trigger_status="CLOSED",trigger_note="MES 流程已结束、已删除或结案状态待核实，仅供查阅")
        elif record["internal_id"]:
            record.update(trigger_status="LINKED",trigger_note="已转入内部 PCN，"+record["internal_state"])
        elif record["out_of_scope"]:
            record.update(trigger_status="EXCLUDED",trigger_note="2026-12-01 前进入审批的历史单不纳入环保评估，仅供查阅")
        else:
            warning=eligibility(record,datetime.now(timezone.utc))
            if not warning:
                warning=select_source(record,sources)[1] if record["in_erp_item"] else "ERP 尚未同步该料号"
            record.update(trigger_status="WAITING" if warning else "READY",
                          trigger_note=warning or "已具备自动转入条件，待下次 MES 同步")
    last_run=one(db, "select * from mes_pcn_sync_run order by started_at desc limit 1")
    if last_run and last_run["status"]=="running" and (
            datetime.now(timezone.utc)-datetime.fromisoformat(last_run["started_at"])>timedelta(seconds=_BUDGET+120)):
        last_run={**last_run,"status":"failed","message":"上次同步中断，可重新发起。"}
    return dict(records=records, page=page, page_size=page_size, **counts,flow_status_counts=statuses,last_run=last_run,
                last_success=one(db, "select * from mes_pcn_sync_run where status='success' order by started_at desc limit 1"))


def main():
    path = os.environ.get("ENV_DATABASE_URL")
    if not path:
        print("缺少数据库配置。", file=sys.stderr)
        return 2
    try:
        if sys.argv[1:]==["--check-approval"]:
            snapshot=_snapshot(lambda page: fetch_page(page,approval_only=True))
            states=[workflow(json.loads(row[-2])) for row in snapshot.values()]
            if any(s["flow_status"]!="流程审批中" for s in states):
                raise SyncError("MES 审批中查询返回其他状态。")
            print(json.dumps(dict(approving=len(states),with_time=sum(bool(s["approval_at"]) for s in states),
                                  with_supplier_code=sum(bool(s["supplier_code"]) for s in states))))
            return 0
        if len(sys.argv)==3 and sys.argv[1]=="--reserved":
            with closing(connect(path)) as db:
                run=one(db,"select status from mes_pcn_sync_run where started_at=?",sys.argv[2])
            if not run or run["status"]!="running":return 0
            result=finish_sync(path,sys.argv[2])
        elif sys.argv[1:] in ([],["--full"]):
            result=sync(path)
        else:
            return 2
    except Exception as error:
        print("MES 同步未完成，请检查数据库和服务配置。("+type(error).__name__+")", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
