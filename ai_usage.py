"""Read measured provider usage. Missing vendor counters remain unknown."""
from datetime import date, timedelta
import time

from core import require, rows


COUNTERS=("request_bytes","response_bytes","input_tokens","output_tokens","total_tokens",
          "cache_hit_tokens","cache_miss_tokens","reasoning_tokens")


def usage_dashboard(db, period, before=None):
    days={"24h":1,"7d":7,"30d":30}
    require(period in days,"请选择近 24 小时、7 天或 30 天")
    require(before is None or before.isascii() and before.isdigit() and len(before)<=19 and
            0<int(before)<2**63,"调用记录翻页位置无效")
    since=int(time.time())-days[period]*86400
    base=""" from ai_provider_call c left join ai_call_usage u on u.call_id=c.id
             where c.occurred_epoch>=?"""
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
    recent_sql="select "+columns+base
    if before is not None:
        recent_sql+=" and c.id<?"
        params.append(int(before))
    recent=rows(db,recent_sql+" order by c.id desc limit 21",*params)
    return dict(period=period,totals=overview,features=features,daily=daily,local=local,recent=recent[:20],
                next_before=recent[19]["id"] if len(recent)>20 else None)
