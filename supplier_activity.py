"""Employee-only supplier engagement from successful logins and audited business operations."""
import ipaddress
import re
import time
from datetime import date, datetime, timezone

from core import one, require, rows
from database import Postgres
from monitoring import audit_time


# Supplier business operations only. Never render free text from audit.detail.
BUSINESS = {
    "receive":"签收任务", "batch_receive":"批量签收任务", "material":"填写均质材料", "material_packet":"保存均质材料申报",
    "composition":"填写材料成分", "evidence":"填写检测报告", "submit":"提交均质材料审核",
    "delete_material":"删除均质草稿", "revise":"更新材料版本", "link":"关联均质材料",
    "batch_link":"批量关联均质材料", "task_submit":"提交物料认证", "task_edit":"修改认证资料",
    "task_material_weights":"修改使用重量","task_material_detach":"移除材料关联", "contact":"维护联系人", "remove_contact":"移除联系人",
    **{k:k for k in ("提交调查反馈","提交认证审核","修正草稿报告信息","修正草稿 RoHS 结果","更新报告补充件",
                       "撤回材料审核","撤回认证审核","撤回调查审核","维护供应商负责人","确认供应商联系方式","PCN 申请")},
}
INVITE = "发送供应商密码设置链接"
ACTIVATED = ("供应商邮箱激活","供应商找回密码")
FILTERS = {"all":"1=1","enabled":"status not in ('missing','disabled')",
           "pending_activation":"status in ('pending_activation','activated_no_login')",
           **{k:"status='"+k+"'" for k in ("active_30d","inactive_30d","zombie")}}
# Keep the five overview counters distinct from exact labels in the column menu.
SUMMARY_KEYS = tuple(k for k in FILTERS if k!="all")
FILTERS.update(missing="status='missing'",disabled="status='disabled'",
               awaiting_activation="status='pending_activation'",activated_no_login="status='activated_no_login'")


def literals(labels):
    return ",".join("'"+label.replace("'","''")+"'" for label in labels)


def epoch(db,column):
    if isinstance(db,Postgres):
        return (f"case when pg_input_is_valid({column},'timestamptz') "
                f"then floor(extract(epoch from {column}::timestamptz))::bigint end")
    return f"unixepoch({column})"


def iso(second):
    return datetime.fromtimestamp(second,timezone.utc).isoformat(timespec="seconds") if second is not None else None


def login_window(login,start,end):
    """Filter the most recent successful login across aliases by China calendar day."""
    require(login in ("","seen","never","range"),"最近登录筛选无效")
    require((login=="range")==bool(start or end),"请为最近登录日期区间选择起止日期中的至少一项")
    if login!="range":
        return {"":"","seen":"where login is not null","never":"where login is null"}[login],()
    clauses,params=[],[]
    for stamp,is_end in ((start,False),(end,True)):
        if not stamp:
            continue
        try:
            day=date.fromisoformat(stamp)
        except (ValueError,TypeError):
            day=None
        require(day and day.isoformat()==stamp,"最近登录日期无效")
        # Use an exclusive next-midnight upper bound, also for a single day.
        params.append(((day-date(1970,1,1)).days+int(is_end))*86400-8*3600)
        clauses.append("login<?" if is_end else "login>=?")
    require(not start or not end or start<=end,"最近登录开始日期不能晚于结束日期")
    return "where "+" and ".join(clauses),params


def catalog_page(db,where,params,order,number,limit,activity,now=None,*,include_summary=True,export=False,
                 login="",login_from="",login_to=""):
    require(activity in FILTERS,"供应商活跃度筛选无效")
    login_sql,login_params=login_window(login,login_from,login_to)
    now=int(time.time() if now is None else now)
    business=literals(BUSINESS)
    invite_owner=("case when pg_input_is_valid(detail,'jsonb') then detail::jsonb->>'supplier' end"
                  if isinstance(db,Postgres) else "case when json_valid(detail) then json_extract(detail,'$.supplier') end")
    # Source timestamps are written by the database in its configured time zone, and login times are UTC.
    # Indexed top-one lookups read each account's latest operation before combining legacy aliases.
    def classification(base):
        return f"""with base as ({base}),
      member_activity as materialized (select a.supplier,a.name,a.enabled,
        (select d.at_time from supplier_login_device d where d.name=a.name order by d.at_time desc limit 1) last_login,
        (select h.id from audit h where h.actor=a.name and h.action in ({business})
          order by h.created desc,h.id desc limit 1) action_id,
        exists(select 1 from audit h where h.actor=a.name and h.action in ({literals(ACTIVATED)})) activated
        from account a join base b on b.code=a.supplier where a.role='supplier'),
      member_facts as (select m.*,h.action,{epoch(db,'h.created')} as action_at
        from member_activity m left join audit h on h.id=m.action_id),
      ranked as (select m.*,row_number() over(partition by supplier
        order by action_at desc nulls last,action_id desc nulls last) rank from member_facts m),
      by_supplier as (select supplier,max(case when name=supplier then enabled end) enabled,
        max(last_login) last_login,max(case when activated then 1 else 0 end) activated,max(action_at) action_at,
        max(case when rank=1 then action end) action from ranked group by supplier),
      invitations as (select b.code supplier,max({epoch(db,'h.created')}) invite from audit h
        join base b on b.code=({invite_owner}) where h.action='{INVITE}' group by b.code),
      facts as (select b.code,s.enabled,{epoch(db,'s.last_login')} as login,s.action,s.action_at,s.activated,v.invite
        from base b left join by_supplier s on s.supplier=b.code left join invitations v on v.supplier=b.code),
      recency as (select f.*,case when login is null or action_at>login then action_at else login end as recent from facts f),
      states as (select f.*,case when enabled is null then 'missing' when enabled=0 then 'disabled'
        when recent is not null then case when recent<? then 'zombie' when recent<? then 'inactive_30d' else 'active_30d' end
        when activated=1 then 'activated_no_login' when invite<? then 'zombie' else 'pending_activation' end as status
        from recency f {login_sql})"""
    order_cols=",".join("x."+k for k in order)
    boundaries=(now-90*86400,now-30*86400,now-14*86400,*login_params)
    if export:
        # Classify the whole filtered population once, at a single instant. Do not page
        # the activity CTE repeatedly or fetch any mailbox, IP, audit detail or credential.
        sql=classification(f"select x.code from supplier_master x {where}")+f"""
          select x.code,x.name,x.address,x.source,x.synced_at,x.active,
            s.status as activity_status,s.login,s.action_at,c.confirmed_on
          from states s join supplier_master x on x.code=s.code
          left join supplier_contact_check c on c.supplier=x.code
          where {FILTERS[activity]} order by {order_cols}"""
        return db.execute(sql,(*params,*boundaries))
    pager=(limit,(number-1)*limit)
    select_rows="""select x.*,s.status as activity_status,s.login,s.invite,s.action_at,s.action
        from states s join supplier_master x on x.code=s.code"""
    if not include_summary and not login_sql and activity in ("all","enabled"):
        base=" from supplier_master x "+where
        if activity=="enabled":
            base+=(" and " if where else " where ")+"""exists(select 1 from account a where a.name=x.code
                and a.supplier=x.code and a.role='supplier' and a.enabled=1)"""
        total=one(db,"select count(*) n"+base,*params)["n"]
        limited=classification("select x.code"+base+" order by "+order_cols+" limit ? offset ?")
        records=rows(db,limited+select_rows+" order by "+order_cols,*params,*pager,*boundaries)
        counts={}
    else:
        buckets=FILTERS if include_summary else {activity:FILTERS[activity]}
        aggregates=", ".join("count(case when "+expr+" then 1 end) as count_"+key for key,expr in buckets.items())
        ctes=classification(f"select x.code from supplier_master x {where}")
        page_order=",".join("p."+k for k in order)
        sql=ctes+f""", totals as (select {aggregates} from states),
          page_rows as ({select_rows} where {FILTERS[activity]} order by {order_cols} limit ? offset ?)
          select t.*,p.* from totals t left join page_rows p on 1=1 order by {page_order}"""
        records=rows(db,sql,*params,*boundaries,*pager)
        counts={key:records[0]["count_"+key] for key in buckets}
        total=counts[activity]
    result=[]
    for r in records:
        if r["code"] is None:
            continue
        for key in counts:
            del r["count_"+key]
        r.update(last_login_at=iso(r.pop("login")),last_invite_at=iso(r.pop("invite")),
                 last_action_label=BUSINESS.get(r.pop("action")),last_action_at=iso(r.pop("action_at")))
        result.append(r)
    output={"rows":result,"total":total}
    if include_summary:
        output["activity_summary"]={k:counts[k] for k in SUMMARY_KEYS}
    return output


def device_label(text):
    text=(text or "").lower()
    browser=next((label for token,label in (("edg","Edge"),("firefox","Firefox"),("chrome","Chrome"),
                 ("safari","Safari"),("trident","IE")) if token in text),"未知浏览器")
    system=next((label for token,label in (("android","Android"),("iphone","iOS"),("ipad","iPadOS"),
                ("windows","Windows"),("macintosh","macOS"),("linux","Linux")) if token in text),"")
    return " · ".join(filter(None,(browser,system)))


def event_summary(event):
    action = event["action"]
    if action in ("提交调查反馈","撤回调查审核","提交认证审核","撤回认证审核"):
        label = "环保调查" if "调查" in action else "物料认证"
        ref = event["task_ref"]
    elif action in ("修正草稿报告信息","修正草稿 RoHS 结果"):
        label, ref = "检测报告",event["report_ref"]
    else:
        if action in ("contact","remove_contact","维护供应商负责人","确认供应商联系方式"):
            return "供应商联系资料"
        if action in ("receive","task_submit","task_edit","task_material_detach","task_material_weights","link","batch_link"):
            return "认证任务"
        if action=="PCN 申请":
            return "物料变更"
        return "均质材料档案"
    return f"{label} #{ref}" if re.fullmatch(r"[1-9][0-9]{0,17}",str(ref)) else label


def detail(db,supplier):
    result=catalog_page(db,"where x.code=?",[supplier],("code",),1,1,"all",include_summary=False)
    if not result["rows"]:
        return None
    record=result["rows"][0]
    view={k:record[k] for k in ("activity_status","last_login_at","last_invite_at","last_action_at","last_action_label")}
    member="select name from account where role='supplier' and supplier=?"
    logs=rows(db,f"select at_time,peer,device from supplier_login_device where name in ({member}) order by at_time desc,id desc limit 10",supplier)
    view["logins"]=[]
    for log in logs:
        try:
            ip=str(ipaddress.ip_address(log["peer"].partition("%")[0]))
        except ValueError:
            ip=None
        view["logins"].append(dict(at=audit_time(log["at_time"]),ip=ip,device=device_label(log["device"])))
    def ref(key):
        if isinstance(db,Postgres):
            return f"case when pg_input_is_valid(detail,'jsonb') then detail::jsonb->>'{key}' end"
        return (f"case when json_valid(detail) then case when json_type(detail,'$.{key}') in ('integer','text') "
                f"then json_extract(detail,'$.{key}') end end")
    events=rows(db,f"""select action,created,{ref('task_id')} task_ref,{ref('evidence')} report_ref
        from audit where actor in ({member}) and action in ({literals(BUSINESS)})
        order by {epoch(db,'created')} desc nulls last,id desc limit 10""",supplier)
    view["actions"]=[dict(at=audit_time(e["created"]),label=BUSINESS[e["action"]],summary=event_summary(e)) for e in events]
    from supplier_access import activation_available,recovery_destination
    from notification_worker import mailbox
    never_used=record["last_login_at"] is None and record["last_action_at"] is None
    status=record["activity_status"]
    target=recovery_destination(db,supplier) if never_used and status in ("pending_activation","activated_no_login","zombie") else None
    try:
        has_mail=bool(target and mailbox(target["email"]))
    except ValueError:
        has_mail=False
    view["can_resend_activation"]=has_mail and status!="activated_no_login" and activation_available(db,supplier)
    view["can_send_recovery"]=has_mail and status=="activated_no_login" and not activation_available(db,supplier)
    return dict(supplier=supplier,**view)
