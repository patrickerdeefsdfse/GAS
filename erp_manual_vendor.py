"""Employee-directed certification. An explicit recipient does not create an ERP source."""
from hashlib import sha256

from flask import g, jsonify, request
from itsdangerous import BadData, URLSafeTimedSerializer

from core import (Problem, audit, business_mail_contacts, js, one, pending_source_task,
                  require, rows, string, task_new)
from display_labels import display_label, display_model
from erp_account_dispatch import READY
from erp_catalog import business_supplier_filter, survey_targets
from erp_manual_batch import LIMIT
from erp_item_profile import describe_relations
from erp_legacy_source import (MANUFACTURER_LABEL, MODEL_LABEL, _pending_stops,
                               catalog_rows, labeled)
from mes_vendor_scope import formal_vendor
from portal import manual_issue
import product_bom


def search(db, query):
    term = string(query, "q")
    match, args = survey_targets({"target_q": term}, "s")
    records = rows(db, f"""select code,name from supplier_master s where
        {business_supplier_filter('s', db)} and {match}
        order by case when lower(code)=lower(?) then 0 else 1 end,code""", *args, term)
    vendors = [r for r in records if formal_vendor(r["code"], r["name"])]
    return dict(rows=vendors[:30], total=len(vendors))


def _choices(db, item, supplier, shared):
    # Never offer another item's manufacturer, or the other suppliers' task records.
    sources = rows(db, """select item,supplier,mpn,brand,active,exempt from relation
        where item=? and supplier=? order by brand,mpn""", item, supplier)
    if sources:
        describe_relations(db, sources)
        choices = []
        for r in sources:
            if not r["active"] or not r["mpn"] or not r["brand"]:
                continue
            pending = pending_source_task(db, (item, supplier, r["mpn"], r["brand"]))
            blocked = "免认证" if r["exempt"] else "已有在办流程" if pending else ""
            choices.append(dict(brand=r["brand"], mpn=r["mpn"], blocked=blocked,
                label=" · ".join(filter(None, (r["source_brand"], r["model_name"], blocked)))))
        require(choices, "这家厂商与该料号的供货关系已停用或不完整，请先核实，不能直接补发。")
        return True, choices

    require(not one(db, """select 1 from task where item=? and supplier=? and state in ('OPEN','REVIEW')
        and kind<>'环保调查'""", item, supplier), "该料号和厂商已有在办流程，请到流程查询核对。")
    # Unlinked recipients in the same confirmation share the item and transaction.
    if "stops" not in shared:
        shared["stops"] = {key[:2] for key in _pending_stops(db)}
    require((item, supplier) not in shared["stops"],
            "该料号与厂商有待核对的停用记录，不能补发。")
    if "models" not in shared:
        shared["models"] = catalog_rows(db, "manufacturers", [("item", item)])
    models = shared["models"]
    choices = []
    for model in models:
        if model.get("active") is not True:
            continue
        code = model.get("manufacturer_code") or ""
        mid = model.get("model_id") or ""
        name = model.get("model_name") or ""
        brand = model.get("brand") or ""
        title = brand or model.get("manufacturer_name") or code
        if not title:
            continue
        # Match the native identity if ERP later supplies this link, so the
        # usual open-task check also catches the manually requested task.
        mpn = name or model.get("model_code", "")
        if mid and not brand:
            mpn = labeled("", name+" · "+MODEL_LABEL+mid) if name else labeled(MODEL_LABEL,mid)
        choices.append(dict(brand=brand or labeled(MANUFACTURER_LABEL, code) if code else title,
                            mpn=mpn, blocked="", label=" · ".join(filter(None, (
                                title, display_model(name, model.get("model_code"), mid))))))
    require(not models or choices, "该料号没有启用且可识别的厂家型号，请先核对。")
    return False, sorted(choices, key=lambda row: (row["label"], row["brand"], row["mpn"]))


def _snapshot(db, item, supplier, shared=None):
    supplier_row = one(db, f"""select s.name, case when {READY.replace('t.supplier','s.code')}
        then 1 else 0 end ready from supplier_master s
        where s.code=? and {business_supplier_filter('s',db)}""", supplier)
    require(supplier_row and formal_vendor(supplier, supplier_row["name"]), "请从启用的正式厂商中选择。")
    require(not item.upper().startswith("QA-") and not one(db,
        "select 1 from qa_fixture_source where item=? and supplier=?", item, supplier),
        "测试料号不能通过此入口向正式厂商下发。")
    master = one(db, "select description from item where code=?", item)
    description = master["description"] if master else product_bom.bom_description(db, item)
    require(master or description, "没有找到该料号或有效产品 BOM，请先核对完整编码。")
    linked, choices = _choices(db, item, supplier, shared if shared is not None else {})
    disabled = ""
    emails = sorted(r["email"] for r in business_mail_contacts(db, supplier) if r["enabled"])
    if one(db, "select 1 from gate where supplier=? and frozen=1", supplier):
        disabled = "供应商已冻结，不能补发。"
    elif not supplier_row["ready"]:
        disabled = "供应商账号未启用或未激活，请先核实账号。"
    elif not emails:
        disabled = "没有可用收件邮箱，请核对通知名单或登记邮箱。"
    previous = one(db, "select max(id) latest from task where item=? and supplier=?", item, supplier)["latest"]
    state = dict(item=item, description=description, bom_only=not master, supplier=supplier,
                 name=supplier_row["name"], linked=linked, choices=choices, disabled=disabled)
    digest = sha256(js([state, emails, previous]).encode()).hexdigest()
    return state, digest


def _record(state, data, reason, *, exact=False):
    item, supplier = state["item"], state["supplier"]
    require(not state["disabled"], state["disabled"])
    options = state["choices"]
    if options:
        index = data.get("index")
        require(type(index) is int and 0 <= index < len(options), "请选择当前物料的厂家型号。")
        selected = options[index]
        require(not selected["blocked"], selected["blocked"])
        brand, mpn = selected["brand"], selected["mpn"]
        if exact:
            require((data.get("brand"),data.get("mpn")) == (brand,mpn),
                    "厂家及型号与所选来源不符，请重新核对。")
    else:
        require("index" not in data, "当前料号没有该厂家型号。")
        brand, mpn = (string(data, k) if data.get(k) else "" for k in ("brand","mpn"))
        require(all(display_label(v)==v and v.isprintable() for v in (brand,mpn)) and (brand or not mpn),
                "请核对厂家名称及型号，请勿填写系统内部编号。")
    return dict(item=item, supplier=supplier, brand=brand, mpn=mpn, reason=reason)


def _issue(db, actor, state, record):
    item, supplier = state["item"], state["supplier"]
    if state["linked"]:
        result = manual_issue(db,record,actor)
        require(not result["existing"], "该来源已有在办流程，请刷新。")
        task = result["task_id"]
    else:
        if state["bom_only"]:
            require(product_bom.ensure_bom_item(db,item), "产品 BOM 已发生变化，请重新核对。")
        task = task_new(db,item,supplier,"首次认证",record["reason"],record)
        db.execute("update task set issue_source='manual' where id=?", (task,))
    audit(db,actor,"按厂商代码确认补发",dict(record,task_id=task,company=state["name"],
          existing_relation=state["linked"],bom_only=state["bom_only"]))
    number = one(db,"select flow_no from task_flow_number where task_id=?",task)
    return dict(task_id=task,flow_no=number["flow_no"],existing=False)


def _verify(db, signer, actor, item, data, shared):
    token = data.get("token")
    require(isinstance(token,str) and token, "请重新核实所选厂商。")
    try:
        owner,code,supplier,digest = signer.loads(token,max_age=900)
    except BadData as exc:
        raise Problem("确认已过期，请重新选择厂商。") from exc
    require(owner==actor and (code,supplier)==(item,data.get("supplier")),
            "料号、厂商或操作人已改变，请重新查询。")
    state, current = _snapshot(db,item,supplier,shared)
    require(current==digest,"收件人、供货来源或流程已变化，请重新查询后再下发。")
    return state


def _selection(db, signer, actor, data):
    item, reason = string(data,"item"), string(data,"reason")
    recipients = data.get("recipients")
    require(isinstance(recipients,list) and 1<=len(recipients)<=LIMIT,
            f"请为同一料号选择 1 至 {LIMIT} 家厂商。")
    shared, seen, checked = {}, set(), []
    # Resolve every signed preview before creating the first task. In particular,
    # creating a BOM-only item must not invalidate the next recipient's preview.
    for row in recipients:
        require(isinstance(row,dict), "请核对接收厂商。")
        supplier = string(row,"supplier")
        require(supplier not in seen,"厂商 "+supplier+" 重复，请为每家厂商选择一个来源。")
        seen.add(supplier)
        try:
            state = _verify(db,signer,actor,item,row,shared)
            require(row.get("linked") is state["linked"],"供货关系与已核对的来源不符。")
            require(state["linked"] or row.get("verified_supplier") is True,
                    "请确认未登记供货关系的厂商确实供应此物料。")
            checked.append((state,_record(state,row,reason,exact=True)))
        except Problem as exc:
            raise Problem(f"厂商 {supplier} · {exc} 本次未下发。") from exc
    # app.py holds a single write transaction for this request. A late failure
    # rolls back the tasks, notices, BOM item and audit entries together.
    results = [dict(supplier=record["supplier"],**_issue(db,actor,state,record))
               for state,record in checked]
    return dict(created=len(results),tasks=results)


def register(app,employee):
    signer = URLSafeTimedSerializer(app.secret_key, salt="manual-vendor-certification-v1")

    @app.post("/api/certifications/vendor/selection", defaults={"selection": True})
    @app.route("/api/certifications/vendor", methods=["GET","POST"])
    def vendor_certification(selection=False):
        if not employee() or g.user["role"]!="reviewer" or g.user["supplier"]:
            return jsonify(error="仅限内部审核人员补发"),403
        actor = g.user["name"]
        if request.method=="GET":
            if "q" in request.args:
                return jsonify(search(g.db,request.args))
            item, supplier = (string(request.args,k) for k in ("item","supplier"))
            state, digest = _snapshot(g.db,item,supplier)
            token = signer.dumps([actor,item,supplier,digest]) if not state["disabled"] else ""
            return jsonify(**state,token=token)
        data = request.get_json()
        require(isinstance(data,dict) and data.get("confirm") is True,"请核对并确认实际接收厂商。")
        if selection:
            return jsonify(_selection(g.db,signer,actor,data))
        state = _verify(g.db,signer,actor,string(data,"item"),data,{})
        return jsonify(_issue(g.db,actor,state,_record(state,data,string(data,"reason"))))
