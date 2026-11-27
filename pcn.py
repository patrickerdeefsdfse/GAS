"""Product change notices and the certification tasks opened for affected supply sources."""
import json
from uuid import uuid4

from flask import g, jsonify, request

from core import COMPANY, audit, day, js, one, require, rows, string, task_new
from history import utc_now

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
    return dict(items=items, sources=sources, projects=[dict(project=p, bom=b) for p,b in sorted(projects)],
                customers=sorted(customers))


def apply_pcn(db, user, data, operation):
    is_supplier = user["role"] == "supplier"
    require(user["role"] == "reviewer" or is_supplier and operation == "create", "当前角色无法办理此 PCN")
    actor = user["name"]
    if operation == "create":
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
        ident = "PCN-" + uuid4().hex[:14].upper()
        db.execute("""insert into product_change_notice
            (id,kind,item,material,supplier,effective,reason,customer_plan,state,actor,updated)
            values(?,?,?,?,?,?,?,?,?,?,?)""",
            (ident,kind,item,material,supplier,date,reason,string(data,"customer_plan"),"待评估",actor,utc_now()))
    else:
        ident = string(data,"id")
        rec = one(db,"select * from product_change_notice where id=?",ident)
        require(rec,"PCN 不存在")
        state = rec["state"]
        if operation == "assess":
            require(state in ("待评估","待重认证"),"此 PCN 已进入重认证或已关闭")
            report = impact(db, rec)
            if "expected_scope" in data:
                require(data["expected_scope"] == report,"影响范围已有变化，请重新核对后保存评估")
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
            require(all(report[k]==v for k,v in impact(db,rec).items()),"影响范围已有变化，请重新评估后下发")
            ids = [task_new(db,source["item"],source["supplier"],"变更重认证",ident+" "+rec["reason"],source)
                   for source in report["sources"]]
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


def register_pcn(app, employee):
    @app.get("/api/pcn")
    def list_pcn():
        supplier = g.user["role"] == "supplier"
        if not employee() and not supplier:
            return jsonify(error="需要员工或供应商身份"),403
        sql = "select * from product_change_notice"
        result = rows(g.db,sql+(" where supplier=?" if supplier else "")+" order by updated desc,id",
                      *([g.user["supplier"]] if supplier else []))
        for r in result:
            if supplier:
                for key in ("assessment","notifications","tasks","customer_plan"):
                    r.pop(key,None)
            else:
                for key in ("assessment","notifications","tasks"):
                    r[key] = json.loads(r[key])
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
