"""Read-only, on-demand employee panels. Keep the large datasets out of /overview."""
from collections import defaultdict
from datetime import date, datetime, timedelta
from flask import g, jsonify, request

from core import active_reports_due, one, production_source_sql, require, rows
from operations_check import BEIJING, current
from reports import effective_expiry


def suppliers(db,today):
    # A supplier's open work is different from a file awaiting our review. Include
    # only the first archived decision per task, never count resubmissions twice.
    start = today-timedelta(days=89)
    def utc(day):
        return (datetime.combine(day,datetime.min.time())-timedelta(hours=8)).isoformat()
    stats=rows(db,f"""with first_result as (
         select f.supplier,f.ref,f.action from flow_review_archive f
         where f.subject='task' and f.action in ('approve','reject') and f.captured_at>=? and f.captured_at<?
           and not exists(select 1 from flow_review_archive h where h.subject=f.subject and h.ref=f.ref
                     and h.supplier=f.supplier and h.action in ('approve','reject') and h.id<f.id))
       select t.supplier as code,coalesce(s.name,'') as company,
          count(case when t.state='OPEN' then 1 end) as waiting,
          count(case when t.state='OPEN' and trim(t.due)<>'' and t.due<? then 1 end) as overdue,
          count(case when t.state='REVIEW' then 1 end) as reviewing,
          count(r.ref) as decided, count(case when r.action='approve' then 1 end) as passed,
          count(case when r.action='reject' then 1 end) as returned
       from task t left join first_result r on r.ref=cast(t.id as text) and r.supplier=t.supplier
       left join supplier_master s on t.supplier=s.code
       where t.kind<>'环保调查' and {production_source_sql('t')} and upper(substr(t.supplier,1,3))<>'QA-'
         and (t.state in ('OPEN','REVIEW') or r.ref is not null)
       group by t.supplier,s.name order by overdue desc,returned desc,waiting desc,t.supplier""",
       utc(start),utc(today+timedelta(days=1)),today.isoformat())
    for r in stats:
        for key,part,base in (("late_rate","overdue","waiting"),("pass_rate","passed","decided"),("return_rate","returned","decided")):
            r[key]=f"{r[part]*100/r[base]:.1f}%" if r[base] else "—"
    return dict(start=start.isoformat(),count=len(stats),waiting=sum(r["waiting"] for r in stats),
                overdue=sum(r["overdue"] for r in stats),returned=sum(r["returned"] for r in stats),rows=stats)


def expiry(db,today):
    # Reuse the reminder policy's live revision and effective expiry, even when
    # an update draft exists. Bound the drill-down independently of totals.
    days=((0,30,"0–30 天"),(31,60,"31–60 天"),(61,90,"61–90 天"),(91,180,"91–180 天"))
    buckets=[dict(label=label,rohs=0,msds=0,total=0) for label in ["已过期",*(d[2] for d in days)]]
    found=active_reports_due(db,today.isoformat(),(today+timedelta(days=180)).isoformat())
    details=[]
    for report in found:
        if report["kind"] not in ("MSDS","ROHS","TEST"):
            continue
        try:
            diff=(date.fromisoformat(report["expires"])-today).days
        except (TypeError,ValueError):
            continue
        pos=0 if diff<0 else next(i for i,(_,end,_) in enumerate(days,1) if diff<=end)
        group=buckets[pos]
        field="msds" if report["kind"]=="MSDS" else "rohs"
        group[field]+=1
        group["total"]+=1
        details.append(dict(mid=report["material"],version=report["revision"],vendor_code=report["supplier"],
                            report_kind="MSDS" if field=="msds" else "RoHS",expires_on=report["expires"],
                            days_left=diff,window=group["label"]))
    details.sort(key=lambda d:(d["days_left"],d["mid"],d["report_kind"]))
    return dict(buckets=buckets, count=len(details),rows=details)


def item_check(db,code,today):
    require(isinstance(code,str) and code.strip() and len(code)<=160 and code.isprintable(),"请填写完整物料编码")
    code=code.strip()
    item=one(db,"select code,description from item where code=?",code)
    if not item:
        return dict(found=False,code=code)
    sources=rows(db,"""select distinct r.supplier,coalesce(s.name,'') company from relation r
                      left join supplier_master s on s.code=r.supplier
                      where r.item=? and r.active=1 order by r.supplier""",code)
    companies={r["supplier"]:r["company"] for r in sources}
    linked=rows(db,"""select m.id mid,m.name material_name,m.supplier as vendor_code,m.state,m.revision,
                  coalesce(s.name,'') as company,count(*) positions,
                  count(case when l.valid_revision is null or l.valid_revision<>m.revision then 1 end) mismatches,
                  count(case when l.weight is null or l.weight<=0 or l.quantity is null or l.quantity<=0
                             or l.unit is null or l.unit not in ('mg','g','kg') then 1 end) weight_gaps
                  from link l join material m on l.material=m.id left join supplier_master s on s.code=m.supplier
                  where l.item=? group by m.id,m.name,m.supplier,m.state,m.revision,s.name order by m.id""",code)
    reports=defaultdict(dict)
    for e in rows(db,"""select e.material,e.kind,e.issued,e.expires,e.sha
                     from evidence e join material m on m.id=e.material and m.revision=e.revision
                     where e.kind in ('TEST','ROHS','MSDS') and
                     exists(select 1 from link l where l.material=e.material and l.item=?)
                     order by e.issued desc nulls last,e.id desc""",code):
        reports[e["material"]].setdefault("MSDS" if e["kind"]=="MSDS" else "RoHS",e)
    for r in linked:
        issues=[]
        if r["vendor_code"] not in companies:
            issues.append("无有效供货关系")
        if r["state"]!="PUBLISHED":
            issues.append("当前版未通过")
        if r["mismatches"]:
            issues.append("关联版本待确认")
        if r["weight_gaps"]:
            issues.append("用量待核对")
        for key,kind in (("rohs","RoHS"),("msds","MSDS")):
            e=reports[r["mid"]].get(kind)
            expiry_value=effective_expiry(e) if e else None
            if not e or not e["sha"]:
                issues.append("缺 "+kind+" 报告")
            elif not expiry_value or not e["issued"] or e["issued"]>today.isoformat() or expiry_value<today.isoformat():
                issues.append(kind+" 有效期待核对")
            r[key]=expiry_value or "—"
        r["issues"]="、".join(issues) or "基础资料齐备"
    covered={r["vendor_code"] for r in linked}
    missing=[dict(code=k,company=name) for k,name in companies.items() if k not in covered]
    return dict(found=True,**item,rows=linked,sources=len(companies),missing=missing,
                incomplete=sum(r["issues"]!="基础资料齐备" for r in linked))


def register(app, employee, role_admin):
    @app.get("/api/operations")
    def dashboard():
        if not employee() or g.user.get("supplier"):
            return jsonify(error="仅公司员工可以查看运营看板"),403
        now=datetime.now(BEIJING)
        section=request.args.get("section","health")
        if section=="health":
            result=dict(check=current(now))
            if role_admin() and not g.erp_scope:
                from mes_vendor_status import summary as vendor_summary
                result["mes_vendor"]=vendor_summary(g.db)
        elif section=="reviews":
            from review_insights import summary
            result=summary(g.db,now.date().isoformat())
        elif section=="review-check":
            from review_insights import check_pending
            result=check_pending(g.db,request.args.get("subject",""),request.args.get("ref",""),
                                 request.args.get("revision",""))
        elif section=="suppliers":
            result=suppliers(g.db,now.date())
        elif section=="expiry":
            result=expiry(g.db,now.date())
        elif section=="item":
            result=item_check(g.db,request.args.get("code",""),now.date())
        else:
            return jsonify(error="未知的看板栏目"),400
        if section in ("expiry","suppliers"):
            page=request.args.get("page","1")
            require(page.isascii() and page.isdigit() and 0<len(page)<=7 and int(page)>0,"页码无效")
            term=request.args.get("q","").strip().casefold()
            require(len(term)<=120,"关键词过长")
            detail=result.pop("rows")
            if term:
                detail=[r for r in detail if any(term in str(x).casefold() for x in r.values())]
            start=(int(page)-1)*25
            result.update(total=len(detail),page=int(page),rows=detail[start:start+25])
        response=jsonify(result)
        response.headers["Cache-Control"]="private, no-store"
        return response
