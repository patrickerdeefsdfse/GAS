"""Durable two-step batches. Only the submitting employee can inspect or authorize a batch."""
from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import re
import secrets
import time

from flask import Response, g, jsonify, request, session

from core import audit, js, one, require, rows
from database import connect
from upload_gateway import TSD, TSD_MESSAGE

KINDS = ("onboarding", "certification")
STATES = ("ready", "skipped", "queued", "processing", "success", "failed", "uncertain")
LABELS = dict(zip(STATES, ("可执行", "已跳过", "待执行", "投递中", "成功", "失败", "发送结果待核实")))
PAGE_SIZE = 50
PREVIEW_AGE = 24 * 3600
MAX_FILE = 20 * 1024 * 1024


def now():
    return int(time.time())


def local(at):
    return datetime.fromtimestamp(at, timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


def authorized(db, actor, version, kind):
    """Background work must stop if the employee loses their grant or their account changes."""
    from iam_auth import active_employee
    from portal import employee_administrator
    if actor.startswith("iam:") and kind == "certification":
        a = one(db, "select role,supplier from account where name=? and enabled=1", actor)
    else:
        a = one(db, "select role,supplier from account where name=? and credential_version=? and enabled=1",
                actor, version)
    if not a or a["supplier"]:
        return False
    if actor.startswith("iam:"):
        return bool(a["role"] in ("reader", "reviewer") and active_employee(db, actor, include_legacy=True)
                    and (kind != "onboarding" or employee_administrator(db, actor)))
    return a["role"] == "reviewer"


def counts_of(job):
    counts = dict.fromkeys(STATES, 0)
    counts.update(json.loads(job["counts"]))
    return counts


def public_job(job):
    return dict(id=job["id"], status=job["status"], kind=job["kind"], title=job["title"],
                revision=job["revision"], created=local(job["created"]), updated=local(job["updated"]),
                error=job["error"], message=job["message"], total=job["total"], can_manage=True,
                counts=counts_of(job), summary=json.loads(job["summary"]))


def visible_state(job):
    # Preview rows are immutable at confirmation. No rewrite of 100,000 entries under a global lock.
    return {"preview": "ready", "cancelled": "skipped"}.get(job["status"], "queued")


def public_item(row, waiting):
    entry = json.loads(row["details"])
    info = {k: entry.get(k) or "" for k in ("supplier","name","item","brand","mpn","action")}
    state = row["state"]
    reason = row["reason"]
    if state == "ready":
        state = waiting
        if state == "skipped":
            reason = "批次已取消，未执行"
    info.update(reactivate_emails=entry.get("reactivate_emails",[]), shared_emails=entry.get("shared_emails",[]), source_pending=bool(entry.get("source_pending")),
                line=row["line"], state=state, reason=reason, result="" if row["state"]=="ready" else row["result"],
                email=entry.get("activation_email") or "", activation_emails=entry.get("activation_emails",[]),
                emails=entry.get("business_emails") or [])
    if info["action"] in ("activate","contacts","skip"):
        info["action"] = {"activate":"开通并发送激活邮件","contacts":"补充业务邮箱","skip":"跳过"}[info["action"]]
    return info


def requested_input(kind):
    if kind == "onboarding":
        require(request.is_json, "请选择通知名单")
        data = request.get_json()
        require(isinstance(data,dict),"请核对名单参数")
        multiple = data.get("multiple", True)
        codes = data.get("codes")
        require(multiple is True and isinstance(codes, list) and len(codes) <= 10000
                and all(isinstance(c,str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}",c) for c in codes),
                "请核对供应商编码，留空表示全名单")
        codes = list(dict.fromkeys(codes))
        title = "通知名单 · " + (f"指定 {len(codes)} 家" if codes else "全部供应商")
        return title, dict(codes=codes, multiple=multiple), None
    require(request.mimetype=="multipart/form-data" and len(request.files.getlist("file"))==1,
            "请上传一份物料清单")
    file = request.files["file"]
    name = (file.filename or "").replace("\\","/").split("/")[-1]
    require(name.lower().endswith(".xlsx") and name.isprintable() and len(name)<=255, "请上传 XLSX 文件")
    content = file.read(MAX_FILE+1)
    require(0<len(content)<=MAX_FILE, "文件不能为空或超过 20 MB")
    require(not content.startswith(TSD), TSD_MESSAGE)
    require(content.startswith(b"PK\x03\x04"), "请检查文件是否为可打开的 XLSX 工作簿")
    reason = request.form.get("reason","").strip()
    require(len(reason)<=500, "共用补发原因不能超过 500 字")
    on_activation = request.form.get("on_activation","0")
    require(on_activation in ("0","1"), "请核实激活后下发选项")
    return name, dict(reason=reason,on_activation=on_activation=="1"), content


def schedule(db, kind, user, inputs):
    title, options, content = inputs
    actor = user["name"]
    require(authorized(db,actor,user["credential_version"],kind), "请重新登录并核对权限")
    waiting = one(db, """select count(*) n from bulk_job where actor=? and kind=?
                         and status='preparing'""", actor, kind)
    require(not waiting["n"], "已有清单正在预检，请查看已有批次")
    ident = secrets.token_hex(16)
    created = now()
    db.execute("""insert into bulk_job(id,kind,actor,actor_version,title,status,created,updated,message)
                  values(?,?,?,?,?,'preparing',?,?,?)""",
               (ident,kind,actor,user["credential_version"],title,created,created,"正在准备预检，尚未执行"))
    db.execute("insert into bulk_input(job,options,workbook) values(?,?,?)",(ident,js(options),content))
    audit(db,actor,"提交批量预检",dict(batch=ident,kind=kind))
    return one(db,"select * from bulk_job where id=?",ident)


def control(db, job, action, data):
    if action != "cancel":
        require(authorized(db,job["actor"],job["actor_version"],job["kind"]),"权限已变化，请重新预检")
    require(isinstance(data,dict) and data.get("confirm") is True and type(data.get("revision")) is int
            and data["revision"] == job["revision"], "批次状态已变化，请刷新并重新确认")
    stamp, ident, current = now(), job["id"], job["status"]
    c = counts_of(job)
    if action in ("confirm","retry") and json.loads(job["summary"]).get("attention"):
        require(data.get("shared") is True,"请先确认待核实的邮箱归属和收件设置")
        if json.loads(job["summary"]).get("reactivate"):
            require(data.get("reactivate") is True,"请确认激活后启用名单内历史默认关闭的邮箱")
    if action == "confirm":
        require(current=="preview" and c["ready"], "请先预检并确认可执行记录")
        require(stamp-job["updated"] <= PREVIEW_AGE, "预检已超过24小时，请重新预检")
        c["queued"],c["ready"] = c["ready"],0
        status, message = "running","已确认，后台将分批执行"
    elif action == "pause":
        require(current=="running", "仅运行中的批次可暂停")
        status, message = "paused","已暂停，正在投递的邮件仍会完成"
    elif action == "resume":
        require(current=="paused", "仅已暂停的批次可继续")
        status, message = "running","已恢复执行"
    elif action == "cancel":
        require(current in ("preparing","preview","running","paused"),"当前批次不能取消")
        c["skipped"] += c["ready"]+c["queued"]
        c["ready"] = c["queued"] = 0
        status, message = "cancelled","已取消未执行的记录，已完成的操作和正在投递的邮件保留"
        db.execute("delete from bulk_input where job=?",(ident,))
    elif action == "retry":
        require(current in ("done","running","paused") and c["failed"], "没有可安全重试的失败记录")
        failed = rows(db, "select line,details from bulk_entry where job=? and state='failed' order by line", ident)
        require(len(failed)==c["failed"],"重试清单已变化，请刷新")
        restored = []
        for entry_row in failed:
            entry = json.loads(entry_row["details"])
            gate = (entry["supplier"] if job["kind"]=="certification"
                    and (entry.get("plan") or {}).get("after_activation") else "")
            restored.append((gate, ident, entry_row["line"]))
        db.executemany("""update bulk_entry set state='ready',reason='待重新核对',result=?
                          where job=? and line=? and state='failed'""", restored)
        n = len(restored)
        c["queued"] += n
        c["failed"] = 0
        status = "paused" if current == "paused" else "running"
        message = f"已安排重试 {n} 条失败记录"
    else:
        require(False, "请选择批次操作")
    if status == "running" and job["kind"]=="onboarding" and json.loads(job["summary"]).get("activate"):
        from supplier_access import verification_mail_configured
        require(verification_mail_configured(), "未配置账号激活邮件通道，请联系管理员")
    changed = db.execute("""update bulk_job set status=?,message=?,revision=revision+1,updated=?,counts=?,
                            available=0 where id=? and revision=?""",(status,message,stamp,js(c),ident,job["revision"]))
    require(changed.rowcount==1,"批次状态已更改，请刷新")
    audit(db,job["actor"],"批量处理操作",dict(batch=ident,kind=job["kind"],action=action,counts=c))
    return one(db,"select * from bulk_job where id=?",ident)


def filters(job):
    q = request.args.get("q","").strip().casefold()
    state = request.args.get("state","")
    require(len(q)<=120 and state in ("",*STATES), "请检查查询条件")
    where = "job=?"
    args = [job["id"]]
    waiting = visible_state(job)
    if state:
        choices = [s for s in STATES if s not in ("ready","queued") and s==state]
        if state==waiting:
            choices.append("ready")
        if not choices:
            where += " and 1=0"
        else:
            where += " and state in ("+",".join("?" for _ in choices)+")"
            args.extend(choices)
    if q:
        where += " and (search_key like ? escape '!' or lower(reason) like ? escape '!' or lower(result) like ? escape '!')"
        args.extend(["%"+q.replace("!","!!").replace("%","!%").replace("_","!_")+"%"]*3)
    return where,args,state,q


def _csv_line(values):
    output = StringIO(newline="")
    def safe(value):
        cell = str(value).replace("\x00","")
        return "'"+cell if cell.lstrip().startswith(("=","-","+","@","＝","＋","－","＠")) else cell
    csv.writer(output).writerow([safe(v) for v in values])
    return output.getvalue()


def export(path, job, where, args):
    header = ["原表行号","供应商编码","供应商名称","操作","物料编码","品牌","厂家型号",
              "激活邮箱","业务收件邮箱","状态","说明","执行结果"]
    with closing(connect(path)) as db:
        db.execute("begin")
        current = one(db,"select * from bulk_job where id=? and actor=?",job["id"],job["actor"])
        if not current or current["revision"]!=job["revision"]:
            yield "\ufeff批次状态已变化，请重新导出\r\n"
            return
        yield "\ufeff"+_csv_line(header)
        waiting = visible_state(current)
        after = 0
        while True:
            page = rows(db,f"select * from bulk_entry where {where} and line>? order by line limit 1000",
                        *args,after)
            if not page:
                break
            for row in page:
                part = public_item(row, waiting)
                yield _csv_line([part["line"],part["supplier"],part["name"],part["action"],part["item"],
                                 part["brand"],part["mpn"],"；".join(part["activation_emails"]),"；".join(part["emails"]),
                                 LABELS[part["state"]],part["reason"],part["result"]])
            after = page[-1]["line"]


def register(app, path, reviewer, admin):
    def allowed(kind):
        return (kind in KINDS and not g.erp_scope and (admin() if kind=="onboarding" else reviewer()))

    @app.get("/api/bulk/<kind>")
    def bulk_list(kind):
        if not allowed(kind):
            return jsonify(error="无权访问该批次"),403
        jobs = rows(g.db,"""select * from bulk_job where actor=? and kind=?
                             order by case when status in ('running','paused','preparing') then 0 else 1 end,
                                      created desc,id desc limit 20""",g.user["name"],kind)
        return jsonify(jobs=[public_job(r) for r in jobs])

    @app.post("/api/bulk/<kind>/preview")
    def bulk_preview(kind):
        if not allowed(kind):
            return jsonify(error="无权创建该批次"),403
        inputs = requested_input(kind)
        g.db.rollback()
        g.db.execute("begin immediate")
        if not allowed(kind):
            return jsonify(error="无权创建该批次"),403
        return jsonify(job=public_job(schedule(g.db,kind,dict(g.user,credential_version=session.get("credential_version",1)),inputs)))

    @app.route("/api/bulk/<kind>/<ident>", defaults={"action":None}, methods=["GET"])
    @app.get("/api/bulk/<kind>/<ident>/export.csv",defaults={"action":"export"})
    @app.post("/api/bulk/<kind>/<ident>/<action>")
    def bulk_detail(kind, ident, action):
        if not allowed(kind):
            return jsonify(error="无权访问该批次"),403
        job = one(g.db,"select * from bulk_job where id=? and kind=? and actor=?",ident,kind,g.user["name"])
        if not job:
            return jsonify(error="未找到该批次"),404
        if request.method=="POST":
            return jsonify(job=public_job(control(g.db,job,action,request.get_json())))
        where,args,state,q = filters(job)
        if action=="export":
            return Response(export(path,job,where,args),mimetype="text/csv",
                            headers={"Content-Disposition":f'attachment; filename="gpm-{kind}-{ident}.csv"'})
        raw = request.args.get("page","1")
        require(re.fullmatch(r"[1-9][0-9]{0,6}",raw),"请核对页码")
        total = (one(g.db,f"select count(*) n from bulk_entry where {where}",*args)["n"] if q
                 else counts_of(job)[state] if state else job["total"])
        pages = max(1,(total+PAGE_SIZE-1)//PAGE_SIZE)
        page = min(int(raw),pages)
        result = rows(g.db,f"select * from bulk_entry where {where} order by line limit ? offset ?",
                      *args,PAGE_SIZE,(page-1)*PAGE_SIZE)
        return jsonify(job=public_job(job), items=[public_item(r,visible_state(job)) for r in result],
                       page=page, pages=pages, total=total)
