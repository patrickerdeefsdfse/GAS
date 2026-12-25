"""Staff-only, read-only receipt trends and assignment readiness."""
from collections import defaultdict, Counter
from datetime import datetime,timedelta
from io import BytesIO
import json

from flask import g, jsonify, request, send_file
from core import business_mail_contacts_for, rows, production_source_sql
from erp_account_dispatch import READY
from erp_catalog import business_supplier_filter
from erp_pending_review import ZONE, _utc
from history import audit_timestamp
from mineral_excel import export_rows


def activity(db,today):
    days=[today-timedelta(days=i) for i in range(7)]
    groups={day:Counter() for day in days}
    # The full row-level receipts for BOM and master uploads are large. Only
    # the much smaller certification responses are needed for the breakdown.
    for row in db.execute("""select received_at,kind,row_count,
        case when kind='syncflow' then result else '' end result
        from erp_legacy_message where received_at>=? and received_at<?""",
        (_utc(days[-1]),_utc(today+timedelta(days=1)))):
        date=audit_timestamp(row["received_at"]).astimezone(ZONE).date()
        if date not in groups:
            continue
        counts=groups[date]
        counts[row["kind"]]+=row["row_count"]
        if row["kind"]=="syncflow":
            result=json.loads(row["result"])
            for key in ("pending","failed","applied"):
                counts[key]+=result.get(key,0)
    return [dict(day=str(d),**groups[d]) for d in days]


def readiness(db):
    firms=rows(db,f"""select t.code,t.name,
        case when exists(select 1 from account a where a.supplier=t.code and a.role='supplier' and a.enabled=1)
            then 1 else 0 end provisioned,
        case when {READY.replace('t.supplier','t.code')} then 1 else 0 end usable
        from supplier_master t where {business_supplier_filter('t',db)} order by t.code""")
    mail={}
    for start in range(0,len(firms),300):
        mail.update(business_mail_contacts_for(db,[x["code"] for x in firms[start:start+300]]))
    tasks=rows(db,f"""select t.id,t.item,t.supplier,t.brand,t.mpn,t.account_hold
        from task t where t.state in ('OPEN','REVIEW') and t.kind='首次认证'
        and t.issue_source<>'manual'
        and t.reason in ('ERP 自动发起物料认证','订单触发') and {production_source_sql('t')}
        order by t.item,t.brand,t.mpn,t.supplier,t.id""")
    groups=defaultdict(set)
    held=Counter()
    for task in tasks:
        if task["account_hold"]:
            held[task["supplier"]]+=1
        key=tuple((task[k] or "").strip().casefold() for k in ("item","brand","mpn"))
        if all(key):
            groups[key].add(task["supplier"])
    shared={k for k,v in groups.items() if len(v)>1}
    stats=Counter(total=len(firms),held=sum(held.values()),vendors=len(held),shared=len(shared))
    for firm in firms:
        emails=mail.get(firm["code"],[])
        enabled=any(c["enabled"] for c in emails)
        stats["active" if firm["usable"] else "inactive" if firm["provisioned"] else "missing"]+=1
        stats["email" if enabled else "muted" if emails else "no_contact"]+=1
        firm.update(held=held[firm["code"]],account="已激活" if firm["usable"] else "待激活" if firm["provisioned"] else "无启用账号",
                    contact="已启用" if enabled else "关闭推送" if emails else "缺业务邮箱")
    flags=[]
    for task in tasks:
        key=tuple((task[k] or "").strip().casefold() for k in ("item","brand","mpn"))
        if task["account_hold"] or key in shared:
            flags.append(dict(task,delivery="待激活暂存" if task["account_hold"] else "在办",
                              overlap="同料同品牌同型号，多家分销商" if key in shared else ""))
    return stats,firms,flags


def register(app, employee):
    @app.get("/api/erp-console/readiness")
    @app.get("/api/erp-console/readiness.xlsx")
    def erp_readiness():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="需要内部审核权限"),403
        stats,firms,tasks=readiness(g.db)
        if request.path.endswith(".xlsx"):
            columns=[("id","任务 ID"),("item","物料编码"),("supplier","分销商 CODE"),("brand","品牌"),
                     ("mpn","厂家型号"),("delivery","办理状态"),("overlap","复核提示")]
            directory=[("code","供应商编码"),("name","供应商名称"),("account","账号"),
                       ("contact","业务邮箱"),("held","暂存任务数")]
            book=export_rows("认证复核",columns,tasks,extra=[("正式供应商",directory,firms)])
            return send_file(BytesIO(book),download_name="ERP认证与供应商办理核对.xlsx",as_attachment=True,
                             mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        return jsonify(stats=stats,days=activity(g.db,datetime.now(ZONE).date()))
