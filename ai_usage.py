"""Read measured provider usage. Missing vendor counters remain unknown."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import json
import re
import time
import unicodedata

from core import one, require, rows
from paging import log_page
from reports import ROHS_KEYS, rohs_not_detected


COUNTERS=("request_bytes","response_bytes","input_tokens","output_tokens","total_tokens",
          "cache_hit_tokens","cache_miss_tokens","reasoning_tokens")


def _rohs_value(key,value):
    if rohs_not_detected(key,value):
        return "ND"
    if value=="NA":
        return "NA"
    try:
        numeric=Decimal(str(value))
    except InvalidOperation:
        return None
    return numeric if numeric.is_finite() and numeric>=0 else None


def record_rohs_submission(db,material,revision,report):
    from portal import material_submission_id
    from supplier_interpretation import read_saved
    summary=read_saved(db,report["id"])
    if not summary or summary.get("origin_evidence_id")!=report["id"] or summary.get("kind")!="TEST" or not report["sha"] or summary.get("source_sha")!=report["sha"]:
        return
    sample=(one(db,"select sample from evidence_sample where evidence_id=?",report["id"]) or {}).get("sample","")
    if (summary.get("sample")!=sample or (not sample and any(summary.get("available_samples",[]))) or
            material_submission_id(db,material,revision) is not None):
        return
    fields=summary.get("fields",{})
    lab=str((fields.get("issuer") or {}).get("value") or "")
    issuer_group="SGS" if re.search(r"\bSGS\b|通标",lab,re.I) else "CTI" if re.search(r"\bCTI\b|华测",lab,re.I) else "OTHER"
    blocked={r.get("key") for r in summary.get("preliminary",{}).get("reasons",[])
             if r.get("reason") in ("unverified_bound","detection_limit","loq_above_limit")}
    entered=json.loads(report["values_json"] or "{}")
    epoch=int(time.time())
    for key in ROHS_KEYS:
        found=[r for r in summary.get("readings",[]) if r.get("key")==key and (r.get("sample") or "")==sample]
        if len(found)!=1 or key in blocked or key not in entered:
            continue
        row=found[0]
        if row.get("read_source")!="MODEL" or row.get("issue") or not row.get("page"):
            continue
        unit=unicodedata.normalize("NFKC",str(row.get("unit") or "")).replace(" ","").lower()
        area=key=="Cr6+" and unit in ("μg/cm2","ug/cm2","μg/cm^2","ug/cm^2")
        if not area and unit not in ("ppm","mg/kg"):
            continue
        value=_rohs_value(key,row.get("value"))
        if value is None:
            continue
        actual=entered[key]
        entered_area=isinstance(actual,str) and actual.endswith(" µg/cm²")
        if entered_area:
            actual=actual.removesuffix(" µg/cm²").strip()
        matched=int(area==entered_area and value==_rohs_value(key,actual))
        db.execute("""insert into ai_rohs_submission_stat(occurred_epoch,issuer_group,substance,compared,matched) values(?,?,?,1,?)
                      on conflict(occurred_epoch,issuer_group,substance) do update set compared=ai_rohs_submission_stat.compared+1,
                      matched=ai_rohs_submission_stat.matched+excluded.matched""",(epoch,issuer_group,key,matched))


def usage_dashboard(db, period, before=None, page=None, through=None):
    days={"24h":1,"7d":7,"30d":30}
    require(period in days,"请选择近 24 小时、7 天或 30 天")
    require(before is None or before.isascii() and before.isdigit() and len(before)<=19 and
            0<int(before)<2**63,"调用记录翻页位置无效")
    since=int(time.time())-days[period]*86400
    source="ai_provider_call c left join ai_call_usage u on u.call_id=c.id"
    base=" from "+source+" where c.occurred_epoch>=?"
    totals=("count(*) as calls, count(u.total_tokens) as with_usage, count(u.request_bytes) as with_request_bytes, "
            "count(u.response_bytes) as with_response_bytes, "
            "count(case when c.outcome='SUCCESS' then 1 end) as successes, "
            "avg(c.duration_ms) as avg_ms, max(c.duration_ms) as max_ms, "+
            ",".join("sum(u."+key+") as "+key for key in COUNTERS))
    def normalized(records):
        for row in records:
            for key in COUNTERS:
                if row[key] is not None:
                    row[key]=int(row[key])
            for key in ("avg_ms","max_ms"):
                if row[key] is not None:
                    row[key]=round(float(row[key]),1)
        return records
    overview=normalized(rows(db,"select "+totals+base,since))[0]
    features=normalized(rows(db,"select coalesce(u.feature,'legacy') as feature,c.model,"+totals+base+
                             " group by coalesce(u.feature,'legacy'),c.model order by count(*) desc",since))
    day_expr="((c.occurred_epoch+28800)/86400)"
    daily=normalized(rows(db,"select "+day_expr+" as day_n,"+totals+base+" group by "+day_expr+" order by day_n desc",since))
    for row in daily:
        row["day"]=(date(1970,1,1)+timedelta(days=int(row.pop("day_n")))).isoformat()
    local=rows(db,"""select feature,mode,count(*) as uses from ai_local_use where occurred_epoch>=?
                     group by feature,mode order by feature,mode""",since)
    columns="""c.id,c.occurred_at,c.model,c.outcome,c.http_status,c.duration_ms,c.request_id,u.feature,u.served_model,
        (select r.actor from request_log r where r.request_id=c.request_id) as actor,"""+",".join("u."+k for k in COUNTERS)
    params=[since]
    clauses=["c.occurred_epoch>=?"]
    if before is not None:
        clauses.append("c.id<?")
        params.append(int(before))
    recent,paging=log_page(db,columns,source,"c.id",clauses,params,20,page,through,before)
    agreement=rows(db,"""select issuer_group,substance,sum(compared) compared,sum(matched) matched from ai_rohs_submission_stat
                         where occurred_epoch>=? group by issuer_group,substance order by issuer_group,substance""",since)
    return dict(period=period,totals=overview,features=features,daily=daily,local=local,recent=recent[:20],
                rohs_agreement=agreement,next_before=recent[19]["id"] if len(recent)>20 else None,**paging)
