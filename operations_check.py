"""Bounded, read-only operating checks. Only aggregate counters leave the database."""
import json
import os
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from certification_auto import approval_paused
from core import one, rows
from database import Postgres
from monitoring import backup_status

BEIJING = timezone(timedelta(hours=8))
STATUS = Path("/var/lib/env-workbench-operations/checks.json")
# Permit the configured schedule and its retry window. Keep failed results visible.
SERVICES = {
    "backup": ("数据备份",36), "certification": ("自动审核",0.25),
    "notifications": ("通知投递",1),
    "iqc": ("MES 来料",2), "mes-pcn": ("MES 变更",36),
    "erp-retry": ("ERP 重试",3), "iam-directory": ("IAM 同步",3),
}
APPROVAL_LABEL = SERVICES["certification"][0]


def _show_approval_pause(services):
    """Mark an intentional stop without concealing a failed or still running unit."""
    for job in services:
        if not isinstance(job,dict):
            continue
        if job.get("label") == APPROVAL_LABEL and job.get("status") in ("成功","超时未更新","待核实"):
            if approval_paused():
                job["status"] = "已暂停"
                return True
            break
    return False


def service_results(now):
    units = ["env-workbench-"+k+".service" for k in SERVICES]
    found = {}
    try:
        raw = subprocess.check_output(["systemctl","show","--no-pager","--property=Id,Result,ActiveState,ExecMainExitTimestamp",
                                      *units], text=True, timeout=8, env={"LANG":"C","TZ":"UTC","PATH":"/usr/bin:/bin"})
        for block in raw.strip().split("\n\n"):
            info = dict(x.split("=",1) for x in block.splitlines() if "=" in x)
            found[info.get("Id")] = info
    except (OSError,subprocess.SubprocessError):
        pass
    result = []
    for unit,(label,limit) in zip(units,SERVICES.values()):
        info = found.get(unit,{})
        try:
            stamp = datetime.strptime(info["ExecMainExitTimestamp"],"%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            stamp = None
        if info.get("ActiveState") in ("activating","active"):
            state = "执行中"
        elif info.get("ActiveState")=="failed" or info.get("Result") not in (None,"success"):
            state = "失败"
        elif not stamp:
            state = "待核实"
        elif now-stamp > timedelta(hours=limit):
            state = "超时未更新"
        else:
            state = "成功"
        result.append(dict(label=label,status=state,finished=stamp.astimezone(BEIJING).strftime("%m-%d %H:%M") if stamp else None))
    _show_approval_pause(result)
    return result


def erp_silence(receipts, now):
    # Only complete weekday time counts. No expected schedule is implied
    # for any one interface, e.g. there may be no new PCNs or orders.
    stamps=[]
    for rec in receipts:
        try:
            dt=datetime.fromisoformat(rec["latest"])
            if dt.tzinfo:
                stamps.append(dt.astimezone(BEIJING))
        except (ValueError,TypeError):
            continue
    now=now.astimezone(BEIJING)
    if not stamps or now.weekday()>=5:
        return None
    last=max(stamps)
    tick=last
    elapsed=timedelta()
    while tick<now and elapsed<timedelta(days=1):
        end=min(now,tick.replace(hour=0,minute=0,second=0,microsecond=0)+timedelta(days=1))
        if tick.weekday()<5:
            elapsed+=end-tick
        tick=end
    if elapsed>=timedelta(days=1):
        return f"ERP 已有 24 小时未收到新报文（不计周末，上次 {last:%m-%d %H:%M}），请核对推送计划"


def iqc_warning():
    from mineral_iqc import _STATE
    try:
        state=json.loads(Path(os.environ.get("ENV_MES_IQC_STATE_FILE",_STATE)).read_bytes())
        if not isinstance(state,dict):
            return
        failed=len(state.get("day_failures",{}))
        extra=state.get("adjacent_excluded",{})
        if failed:
            yield f"MES 来料有 {failed} 个日期待完整性重试"
        if extra:
            yield f"MES 来料有 {len(extra)} 天共 {sum(extra.values())} 条次日送检记录未计入当日，需核对"
    except FileNotFoundError:
        return
    except (OSError,ValueError,TypeError):
        yield "MES 来料回补进度暂不可读"


def collect(db, now, services):
    start = int(now.timestamp())-86400
    http = one(db, """select count(*) requests, count(case when status>=500 then 1 end) errors,
          count(case when duration_ms>=2000 then 1 end) slow, count(case when status=429 then 1 end) limited
          from request_log where occurred_epoch>=?""", start)
    # Only read receipt summaries, never item payloads or supplier identifiers.
    pending = "(result::jsonb->>'pending')::int" if isinstance(db,Postgres) else "json_extract(result,'$.pending')"
    receipts = rows(db, f"""select kind,max(received_at) latest,coalesce(sum({pending}),0) outstanding
                            from erp_legacy_message m where not exists (
                              select 1 from erp_legacy_message n where n.kind=m.kind
                              and n.message_id=m.message_id and n.id>m.id)
                            group by kind order by kind""")
    erp = sum(r["outstanding"] for r in receipts)
    pcn = one(db,"select status,finished_at,record_count from mes_pcn_sync_run order by started_at desc limit 1")
    notes = one(db, """select count(case when status='缺联系人' then 1 end) missing,
                        count(case when status in ('待核实','投递失败','待重试') then 1 end) delivery from notice""")
    legacy = one(db,"select count(*) n from legacy_report where original_sha is null")["n"]
    ai = one(db, """select count(*) n,count(case when outcome<>'SUCCESS' then 1 end) errors
                    from ai_provider_call where occurred_epoch>=?""",start)
    backup = backup_status()
    alerts = []
    def warn(text, page="监控日志"):
        alerts.append(dict(text=text,page=page))
    if backup["status"]!="complete":
        warn(backup["message"])
    for job in services:
        if job["label"] == APPROVAL_LABEL and job["status"] == "已暂停":
            continue
        if job["status"] not in ("成功","执行中"):
            warn(job["label"]+" · "+job["status"])
    if http["errors"]:
        warn(f"近 24 小时应用请求出现 {http['errors']} 次服务端错误")
    if ai["errors"]:
        warn(f"近 24 小时模型调用异常 {ai['errors']} 次")
    if pcn and pcn["status"] not in ("success","running"):
        warn("最近一轮 MES 变更同步未成功","变更")
    if notes["delivery"]:
        warn(f"{notes['delivery']} 条通知需要核实投递结果")
    if notes["missing"]:
        warn(f"{notes['missing']} 条通知缺少已核实联系人","供应商管理")
    if legacy:
        warn(f"{legacy} 条旧报告仍缺原件","历史报告")
    if erp:
        warn(f"ERP 回执仍有 {erp:,} 行待核对","ERP 联调")
    if gap:=erp_silence(receipts,now):
        warn(gap,"ERP 联调")
    for message in iqc_warning():
        warn(message,"冲突矿产调查")
    return dict(checked=now.astimezone(BEIJING).isoformat(timespec="seconds"),services=services,alerts=alerts,
                erp=erp,receipts=receipts,pcn=pcn,http=http,ai=ai,backup=backup["message"],legacy=legacy,**notes)


def _read():
    try:
        with STATUS.open("rb") as f:
            data=json.loads(f.read(65537))
        if (isinstance(data,dict) and isinstance(data.get("alerts"),list)
                and isinstance(data.get("daily"),list) and isinstance(data.get("services"),list)
                and datetime.fromisoformat(data["checked"]).tzinfo):
            return data
    except (OSError,ValueError,KeyError,TypeError,OverflowError):
        pass
    return None


def current(now, *, brief=False):
    data = _read()
    if not data:
        return None
    # A pause can take effect between checks. Project it on the current
    # dashboard and home count only, preserving the daily history on disk.
    if _show_approval_pause(data["services"]):
        obsolete = {APPROVAL_LABEL+" · "+status for status in ("待核实","超时未更新")}
        data["alerts"] = [r for r in data["alerts"] if not isinstance(r,dict) or r.get("text") not in obsolete]
    age = now - datetime.fromisoformat(data["checked"])
    stale = not timedelta(minutes=-5)<=age<=timedelta(minutes=25)
    if brief:
        return dict(checked=data["checked"],stale=stale,alerts=len(data["alerts"]))
    return dict(data, stale=stale)


def save(data):
    old = _read() or {}
    day = data["checked"][:10]
    first = (datetime.fromisoformat(day)-timedelta(days=29)).date().isoformat()
    history = {r["day"]:r for r in old.get("daily",[]) if isinstance(r,dict) and isinstance(r.get("day"),str) and first<=r["day"]<=day}
    history[day] = dict(day=day,erp=data["erp"],alerts=len(data["alerts"]),errors=data["http"]["errors"],
                        slow=data["http"]["slow"],requests=data["http"]["requests"])
    data = dict(data,daily=[history[k] for k in sorted(history,reverse=True)])
    with tempfile.NamedTemporaryFile("w",dir=STATUS.parent,encoding="utf-8",delete=False) as f:
        json.dump(data,f,ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,STATUS)


if __name__ == "__main__":
    import database
    from contextlib import closing
    now = datetime.now(timezone.utc)
    services = service_results(now)
    with closing(database.connect("postgresql:///envworkbench")) as db:
        db.execute("begin")
        if db.execute("show transaction_read_only").fetchone()[0] != "on":
            raise RuntimeError("Read-only connection required")
        data = collect(db,now,services)
        db.rollback()
    save(data)
    print("check completed",data["checked"],"alerts",len(data["alerts"]))
