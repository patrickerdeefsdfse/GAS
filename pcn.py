"""Product change notices and the certification tasks opened for affected supply sources."""
import json
from uuid import uuid4

from flask import g, jsonify, request

from core import COMPANY, audit, day, hide_internal_actors, js, one, require, rows, string, task_new
from history import utc_now
from mes_pcn_trigger import (SUPPLIER_FIELDS, historical_approval, is_closed, mes_scope,
                             select_source, sources_for, workflow)

TYPES = ("人员变更", "设备变更", "原材料变更", "工艺变更", "其他变更")


def impact(db, record):
    if record["material"]:
        affected = rows(db, "select distinct item from link where material=? order by item", record["material"])
        items = [entry["item"] for entry in affected]
    else:
        items = [record["item"]]
    sources, projects, customers = [], set(), set()
    for item in items:
        args = [item]
        selector = ""
        if record["supplier"]:
            selector = " and r.supplier=?"
            args.append(record["supplier"])
        sources.extend(rows(db, """select r.item,r.supplier,r.brand,r.mpn from relation r
            left join supplier_master sm on sm.code=r.supplier where r.active=1 and coalesce(sm.active,1)=1
            and r.item=?""" + selector + " order by r.supplier,r.brand,r.mpn", *args))
        projects.update((r["project"], r["bom"]) for r in rows(db, "select project,bom from bom where item=?", item))
        customers.update(r["customer"] for r in rows(db, "select distinct customer from assessment where item=?", item))
        for r in rows(db, "select snapshot from task_certification where item=?", item):
            customers.add(json.loads(r["snapshot"]).get("basis", {}).get("customer"))
    if projects:
        for r in db.execute("select detail from audit where action='客户资料交付'"):
            delivery = json.loads(r["detail"])
            if (delivery.get("project"), delivery.get("bom")) in projects:
                customers.update(delivery.get("customers", []))
    customers.discard(COMPANY)
    customers.discard(None)
    report=dict(items=items, sources=sources, projects=[dict(project=p, bom=b) for p,b in sorted(projects)],
                customers=sorted(customers))
    mes=mes_scope(db,record,json.loads(record["assessment"]).get("mes_auto",False))
    if mes:
        report.update(mes)
    return report


def apply_pcn(db, user, data, operation):
    is_supplier = user["role"] == "supplier"
    require(user["role"] == "reviewer" or is_supplier and operation == "create", "当前角色无法办理此 PCN")
    actor = user["name"]
    if operation == "create":
        mes = data.get("source_mes_code")
        if mes is not None:
            require(not is_supplier and isinstance(mes,str) and 0<len(mes)<=256, "仅审核员可从 MES 转入评估")
            item = string(data,"item")
            require(not data.get("material"),"MES 记录须关联其原始料号")
            linked = one(db,"select pcn_id from mes_pcn_link where code=? and item=?",mes,item)
            if linked:
                return {"id":linked["pcn_id"],"saved":False,"existing":True}
            source=one(db,"select supplier_name,model,changed_at,details from mes_pcn_record where code=? and item=? and is_current=1",mes,item)
            require(source,
                    "这条 MES 变更已更新，请刷新后重新核对")
            require("source_changed_at" not in data or source["changed_at"]==data["source_changed_at"],
                    "这条 MES 变更已更新，请刷新后重新核对")
            origin_flow=workflow(json.loads(source["details"]))
            require(not is_closed(origin_flow),"MES 流程已结束、已删除或结案状态待核实，不能转入评估")
            require(not historical_approval(origin_flow),"历史单不纳入环保评估，仅供查阅")
            require(one(db,"select 1 from item where code=?",item),"该料号尚未由 ERP 同步入库，暂不能转入评估")
            require(data.get("supplier"),"请核对 MES 对应的单家供应商，不能按料号向全部供应商下发")
        kind, reason, date = string(data, "kind"), string(data, "reason"), day(string(data, "effective"))
        require(all(isinstance(data.get(k,""),str) and len(data.get(k,""))<=1000 for k in ("material","item")),
                "请输入有效的料号或均质材料编码")
        material = data.get("material","").strip()
        item = data.get("item","").strip()
        require(kind in TYPES and bool(material) != bool(item), "请选择变更类型，以及一个物料或均质材料")
        supplier = user["supplier"] if is_supplier else ""
        if material:
            m = one(db,"select supplier from material where id=? and state<>'DELETED'",material)
            require(m and (not is_supplier or m["supplier"] == supplier),"找不到此均质材料")
            supplier = m["supplier"]
        else:
            require(one(db,"select code from item where code=?",item) and
                    (not is_supplier or one(db,"select 1 from relation where item=? and supplier=? and active=1",item,supplier)),
                    "找不到可办理的料号")
            if not is_supplier and data.get("supplier"):
                supplier=string(data,"supplier")
                vendor=one(db,"""select s.code,s.name from relation r join supplier_master s on s.code=r.supplier
                            where r.item=? and r.supplier=? and r.active=1 and s.active=1""",item,supplier)
                require(vendor,"该供应商没有此料号的有效供货关系，请重新核对")
                if mes is not None:
                    details=json.loads(source["details"])
                    if any(details.get(key) for key in SUPPLIER_FIELDS):
                        require(workflow(details)["supplier_code"]==supplier,"MES 供应商编码不一致，请核实")
                    require(source["supplier_name"] in (vendor["code"],vendor["name"]) or
                            not source["supplier_name"] and workflow(details)["supplier_code"]==supplier,
                            "该供应商与 MES 记录不匹配，请核对供应商及供货范围")
                    if origin_flow["flow_status"] or origin_flow["approval_at"]:
                        candidate=dict(source,**origin_flow,item=item)
                        candidate["supplier_code"]=supplier
                        _,warning=select_source(candidate,sources_for(db,[item]))
                        require(not warning,warning)
        ident = "PCN-" + uuid4().hex[:14].upper()
        origin="MES_PCN" if mes is not None else "SUPPLIER_PCN" if is_supplier else "EMPLOYEE_PCN"
        db.execute("""insert into product_change_notice
            (id,kind,item,material,supplier,effective,reason,customer_plan,state,actor,updated,assessment)
            values(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (ident,kind,item,material,supplier,date,reason,string(data,"customer_plan"),"待评估",actor,utc_now(),js(dict(source_kind=origin))))
        if mes is not None:
            db.execute("insert into mes_pcn_link(code,item,pcn_id) values(?,?,?)",(mes,item,ident))
    else:
        ident = string(data,"id")
        rec = one(db,"select * from product_change_notice where id=?",ident)
        require(rec,"PCN 不存在")
        state = rec["state"]
        if operation == "assess":
            require(state in ("待评估","待重认证"),"此 PCN 已进入重认证或已关闭")
            report = impact(db, rec)
            require(not report.get("mes_warning"),report.get("mes_warning"))
            if "expected_scope" in data or "mes_code" in report:
                require(data.get("expected_scope") == report,"影响范围已有变化，请重新核对后保存评估")
            previous=json.loads(rec["assessment"])
            report["source_kind"]="MES_PCN" if "mes_code" in report else previous.get("source_kind","UNKNOWN")
            if previous.get("mes_auto"):
                require("mes_code" in report,"原 MES 记录无法关联，请核实")
                report["mes_auto"]=True
                kind=string(data,"kind")
                require(kind in TYPES,"请选择变更类型")
                effective=day(string(data,"effective"))
                plan=string(data,"customer_plan")
                db.execute("""update product_change_notice set kind=?,effective=?,customer_plan=?,reason=? where id=?""",
                           (kind,effective,plan,"MES PCN "+report["mes_code"]+" · "+kind,ident))
            extras = data.get("customers",[])
            require(isinstance(extras,list) and len(extras)<=100 and all(isinstance(c,str) and 0<len(c.strip())<=200 for c in extras),
                    "请填写有效客户名称")
            added = sorted({c.strip() for c in extras})
            report.update(added_customers=added, confirmed_customers=sorted(set(report["customers"]) | set(added)),
                          assessment_note=string(data,"note"))
            require(report["sources"],"没有有效供货来源，请先维护供货关系后重新评估")
            db.execute("update product_change_notice set assessment=?,state='待重认证' where id=?", (js(report),ident))
        elif operation == "issue":
            require(state=="待重认证","请先完成影响评估")
            report = json.loads(rec["assessment"])
            current=impact(db,rec)
            require(not current.get("mes_warning"),current.get("mes_warning"))
            require(report.get("mes_code")==current.get("mes_code") and
                    all(report.get(k)==v for k,v in current.items()),"影响范围已有变化，请重新评估后下发")
            reason=("MES PCN "+report["mes_code"]+" · "+ident+" · "+rec["kind"]
                    if report.get("mes_code") else ident+" "+rec["reason"])
            ids = [task_new(db,source["item"],source["supplier"],"变更重认证",reason,source)
                   for source in report["sources"]]
            if report.get("source_kind") in ("MES_PCN","SUPPLIER_PCN","EMPLOYEE_PCN"):
                db.executemany("update task set issue_source=? where id=?",[(report["source_kind"],i) for i in ids])
            db.execute("update product_change_notice set tasks=?,state='重认证中' where id=?",(js(ids),ident))
        elif operation == "notify":
            require(state=="重认证中","请在影响评估与重认证下发后登记客户通知")
            customer = string(data,"customer")
            require(customer in json.loads(rec["assessment"])["confirmed_customers"],"客户不在已评估范围内")
            notifications = json.loads(rec["notifications"])
            notifications[customer] = dict(reference=string(data,"reference"),actor=actor,at=utc_now())
            db.execute("update product_change_notice set notifications=? where id=?",(js(notifications),ident))
        elif operation=="close":
            require(state=="重认证中","此 PCN 尚未进入重认证或已关闭")
            tasks = json.loads(rec["tasks"])
            require(tasks and all(one(db,"select 1 from task where id=? and state='CLOSED'",i) for i in tasks),
                    "关联重认证任务尚未全部完成")
            require(set(json.loads(rec["assessment"])["confirmed_customers"]) <= set(json.loads(rec["notifications"])),
                    "请先登记所有受影响客户的通知凭据")
            db.execute("update product_change_notice set state='已关闭' where id=?",(ident,))
        else:
            raise ValueError("未知 PCN 操作")
        db.execute("update product_change_notice set updated=? where id=?",(utc_now(),ident))
    label = {"create":"申请","assess":"影响评估","issue":"下发重认证","notify":"登记客户通知","close":"关闭"}[operation]
    audit(db,actor,"PCN "+label,{"id":ident,"operation":label,**{k:data[k] for k in ("reason","note","reference","customer") if k in data}})
    return {"id":ident,"saved":True}


def register_pcn(app, employee, path):
    @app.get("/api/mes/pcn")
    def list_mes_pcn():
        if not employee():
            return jsonify(error="仅员工可查询 MES 变更记录"), 403
        from mes_pcn_sync import read_records

        page = request.args.get("page", "1")
        require(page.isascii() and page.isdecimal() and len(page) <= 9 and int(page) > 0, "页码无效")
        query = request.args.get("query", "").strip()
        code = request.args.get("code", "").strip()
        require(len(query) <= 256 and len(code) <= 256, "查询条件过长")
        return jsonify(read_records(g.db, query=query, code=code, page=int(page),
                        environmental=request.args.get("environmental",""),erp=request.args.get("erp",""),
                        linked=request.args.get("linked",""),flow_status=request.args.get("flow_status",""),
                        open_only=request.args.get("open_only","")))

    @app.post("/api/mes/pcn/sync")
    def request_mes_sync():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅审核员可发起同步"),403
        from mes_pcn_sync import request_sync
        result = request_sync(g.db,path)
        return jsonify(result),202 if result["status"]=="running" else 200

    @app.get("/api/pcn")
    def list_pcn():
        supplier = g.user["role"] == "supplier"
        if not employee() and not supplier:
            return jsonify(error="需要员工或供应商身份"),403
        sql = """select p.*,l.code as source_mes_code,s.name as supplier_name from product_change_notice p
                 left join mes_pcn_link l on l.pcn_id=p.id left join supplier_master s on s.code=p.supplier"""
        result = rows(g.db,sql+(" where p.supplier=? and l.code is null" if supplier else "")+" order by p.updated desc,p.id",
                      *([g.user["supplier"]] if supplier else []))
        if supplier:
            hide_internal_actors(result,g.user)
        for r in result:
            if supplier:
                for key in ("assessment","notifications","tasks","customer_plan"):
                    r.pop(key,None)
            else:
                for key in ("assessment","notifications","tasks"):
                    r[key] = json.loads(r[key])
                r["source_kind"]="MES_PCN" if r["source_mes_code"] else r["assessment"].get("source_kind","UNKNOWN")
                r["mes_auto"]=bool(r["assessment"].get("mes_auto"))
        if not supplier:
            identifiers=sorted({int(i) for r in result for i in r["tasks"] if str(i).isascii() and str(i).isdigit()})
            numbers={}
            for start in range(0,len(identifiers),400):
                part=identifiers[start:start+400]
                marks=",".join("?" for _ in part)
                for row in rows(g.db,f"select task_id,flow_no from task_flow_number where task_id in ({marks})",*part):
                    numbers[str(row["task_id"])]=row["flow_no"]
            for r in result:
                r["task_numbers"]={str(i):numbers[str(i)] for i in r["tasks"] if str(i) in numbers}
        return jsonify(records=result,types=TYPES)

    @app.get("/api/pcn/<ident>/impact")
    def pcn_impact(ident):
        if not employee():
            return jsonify(error="需要员工身份"),403
        rec = one(g.db,"select * from product_change_notice where id=?",ident)
        require(rec,"PCN 不存在")
        return jsonify(impact(g.db,rec))

    @app.post("/api/pcn/<operation>")
    def change_pcn(operation):
        if not (employee() and g.user["role"]=="reviewer" or operation=="create" and g.user["role"]=="supplier"):
            return jsonify(error="无权办理此 PCN"),403
        return jsonify(apply_pcn(g.db,g.user,request.get_json(),operation))
