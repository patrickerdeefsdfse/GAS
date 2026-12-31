"""Employee audit register with the same filters and labels for screen and export."""
import io
from datetime import date, datetime, timedelta, timezone
from flask import g, jsonify, request, send_file

from core import day, require
from database import Postgres
from delivery import spreadsheet
from monitoring import audit_time
from paging import log_page

LOCAL = timezone(timedelta(hours=8))
ACTIONS = {
    "batch_link":"批量关联均质材料","a17_review":"补录 A17 条款复核","material_packet":"保存均质材料申报",
    "task_submit":"提交认证审核","task_edit":"撤回并编辑认证","task_material_weights":"修改使用重量","task_material_detach":"移除任务材料关联",
    "approve":"审核通过","reject":"驳回","submit":"提交审核","receive":"签收任务","close":"认证结案",
    "item":"维护物料","bom":"维护 BOM","bom_source":"选择 BOM 供货来源","relation":"维护供货关系","order":"接收订单",
    "material":"保存均质材料","composition":"保存材料成分","evidence":"保存报告","surveys":"维护符合性调查",
    "link":"关联均质材料","confirm_link":"确认材料关联","revise":"发起变更重认证","change":"接收变更",
    "contact":"保存联系人","remove_contact":"移除联系人","supplier_sync":"同步供应商","evaluate":"逐料判定",
    "standard":"发布受控标准","template":"发布客户模板","sla":"配置办理期限","survey_type":"维护调查项目",
    "remind":"生成到期提醒","exception":"限期放行","freeze":"设置供应商冻结状态","gate_check":"检查采购动作",
    "delete_material":"删除均质草稿","chemical":"新增 CAS 条目","preview":"预览材料判定","login":"登录","logout":"退出登录",
    "configure-supplier-portal":"配置供应商入口","disable":"停用账号","enable":"启用账号",
    "set-password":"重置账号密码","add-user":"创建账号"
}


def actor_label(account, name):
    code = (account or "").removeprefix("iam:")
    return f"{name}（{code}）" if name and name != code else code


def read_register(db, args, export=False):
    clauses, params = [], []
    raw = args.get("before","")
    if raw and not export:
        require(raw.isdecimal() and len(raw)<=18 and int(raw)>0,"翻页位置无效")
        clauses.append("a.id<?")
        params.append(int(raw))
    actor, action = (args.get(k,"").strip() for k in ("actor","action"))
    require(max(len(actor),len(action))<=200,"查询内容过长")
    def pattern(term):
        return "%" + term.lower().replace("!","!!").replace("%","!%").replace("_","!_") + "%"
    if actor:
        clauses.append("(lower(a.actor) like ? escape '!' or lower(e.display_name) like ? escape '!')")
        params.extend([pattern(actor)]*2)
    if action:
        matches = [key for key,label in ACTIONS.items() if action.lower() in label.lower()]
        extra = " or a.action in ("+",".join("?" for _ in matches)+")" if matches else ""
        clauses.append("(lower(a.action) like ? escape '!'"+extra+")")
        params.extend([pattern(action),*matches])
    start,end=args.get("start"),args.get("end")
    require(not start or not end or start<=end,"结束日期早于开始日期")
    for value, after in ((start,False),(end,True)):
        if value:
            boundary = datetime.combine(date.fromisoformat(day(value)),datetime.min.time(),tzinfo=LOCAL)+timedelta(days=int(after))
            expr = ("cast(a.created as timestamptz)" if isinstance(db,Postgres) else
                    "julianday(case when substr(a.created,-3,1) in ('+','-') then a.created||':00' else a.created end)")
            rhs = "cast(? as timestamptz)" if isinstance(db,Postgres) else "julianday(?)"
            clauses.append(expr + ("<" if after else ">=") + rhs)
            params.append(boundary.isoformat())
    limit=10000 if export else 50
    result,paging=log_page(db,"a.id,a.created,a.actor,a.action,e.display_name",
                "audit a left join employee_display e on e.account_name=a.actor","a.id",clauses,params,limit,
                None if export else args.get("page"),None if export else args.get("through"),raw)
    if export:
        require(len(result)<=limit,"符合条件的记录超过一万条，请缩小时间范围后导出")
    for r in result:
        ts=audit_time(r["created"])
        r["created"]=datetime.fromisoformat(ts.replace("Z","+00:00")).astimezone(LOCAL).strftime("%Y-%m-%d %H:%M") if ts else "时间待核实"
        r["actor"]=actor_label(r["actor"],r.pop("display_name"))
        r["action"]=ACTIONS.get(r["action"],r["action"])
    return result[:limit],result[limit-1]["id"] if len(result)>limit else None,paging


def register_audits(app,employee):
    @app.get("/api/audit-register")
    def audit_register():
        if not employee():
            return jsonify(error="仅员工可查看操作记录"),403
        export=request.args.get("export")=="1"
        records,before,paging=read_register(g.db,request.args,export)
        if export:
            file=spreadsheet(["记录编号","操作时间（北京时间）","操作人","动作"],
                             ([r[k] for k in ("id","created","actor","action")] for r in records))
            return send_file(io.BytesIO(file),as_attachment=True,download_name="操作记录.xlsx")
        return jsonify(records=records,next_before=before,**paging)
