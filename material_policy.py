"""Supplier report form policy and the reviewer-maintained exemption catalogue."""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from flask import g, jsonify, request

from a18_policy import CONTROLLED_VERSIONS
from core import COMPANY, audit, js, material_key, one, require, rows, standards_for, string
from reports import ROHS_KEYS, test_key


MATERIAL_CLASSES = ("金属","玻璃","陶瓷","塑胶","橡胶","油漆油墨","纸类","木材","表面金属镀层","胶水","胶粘剂","其他",
                    "玻璃陶瓷","塑胶/油墨等")
ROHS_DESCRIPTION_LIMIT = 4000


def required_results(category):
    return ROHS_KEYS[:4] if material_key(category) in ("metal","glass","ceramic","glass-ceramic","玻璃陶瓷") else ROHS_KEYS


def save_other_remark(db, material, revision, value, required=False):
    if value is None:
        current=one(db,"select remark from draft_other_detail where material=? and revision=?",material,revision)
        require(not required or current and current["remark"],"选择其他（Other）时请填写成分备注")
        return
    require(isinstance(value,str) and len(value)<=500 and (not value.strip() or value.strip().isprintable()),
            "成分备注最多 500 字，请填写可见文字")
    cleaned=value.strip()
    require(not required or cleaned,"选择其他（Other）时请填写成分备注")
    if cleaned:
        db.execute("""insert into draft_other_detail(material,revision,remark) values(?,?,?)
                      on conflict(material,revision) do update set remark=excluded.remark""",(material,revision,cleaned))
    else:
        db.execute("delete from draft_other_detail where material=? and revision=?",(material,revision))


def replace_other_components(db, material, revision, entries, require_notes):
    """Maintain the slash CAS total for assessment and its independently declared lines for reporting."""
    if not entries:
        db.execute("delete from composition where material=? and revision=? and cas='/'",(material,revision))
        save_other_remark(db,material,revision,"")
        return
    saved=[]
    for index,entry in enumerate(entries,1):
        name=entry.get("name","")
        require(isinstance(name,str) and len(name)<=180 and (not name or name.isprintable()),"成分名称最多 180 字，请填写可见文字")
        remark=entry.get("remark")
        if remark is None:
            prior=one(db,"select remark from draft_other_detail where material=? and revision=?",material,revision) if len(entries)==1 else None
            remark=prior["remark"] if prior else ""
        require(isinstance(remark,str) and len(remark)<=500 and (not remark or remark.isprintable()),
                "成分备注最多 500 字，请填写可见文字")
        require(not (require_notes or "remark" in entry) or remark.strip(),"选择其他（Other）时请填写成分备注")
        saved.append((material,revision,index,name.strip(),entry["ppm"],remark.strip()))
    total=sum(Decimal(str(line[4])) for line in saved)
    require(total<=1_000_000,"成分总量超过 100%")
    db.execute("""insert into composition(material,revision,cas,ppm) values(?,?,'/',?)
                  on conflict(material,revision,cas) do update set ppm=excluded.ppm""",(material,revision,float(total)))
    db.execute("delete from composition_other_line where material=? and revision=?",(material,revision))
    if len(saved)>1 or saved[0][3]:
        db.executemany("insert into composition_other_line(material,revision,line_no,name,ppm,remark) values(?,?,?,?,?,?)",saved)
    save_other_remark(db,material,revision,saved[0][5])


def composition_total(db, mid, revision):
    parts = db.execute("""select coalesce(line.ppm,c.ppm) as ppm from composition c
                          left join composition_other_line line on line.material=c.material and line.revision=c.revision and line.cas=c.cas
                          where c.material=? and c.revision=?""",(mid,revision))
    return sum((Decimal(str(row["ppm"])) for row in parts), Decimal(0))


def check_composition_total(db, mid, revision):
    total = composition_total(db,mid,revision)
    require(total == 1_000_000, f"提交审核时材料成分必须合计 100%，当前为 {total / 10000:f}%")


def limit_policy(db, category, application=None):
    rules, versions, _ = standards_for(db, COMPANY)
    limits = {}
    version = versions.get(COMPANY)
    policy = {"version": version, "limits": limits}
    if version in CONTROLLED_VERSIONS:
        return {"version":None,"limits":{}}
    scopes = {"*", material_key(category)}
    for _, _, _, rule in rules:
        if rule["path"] != "test" or rule["op"] not in ("<","<="):
            continue
        limit = {"op":rule["op"], "ppm":rule["ppm"]}
        if material_key(rule["scope"]) not in scopes:
            continue
        if len(rule["substances"]) != 1:
            continue
        key = test_key(rule["substances"][0])
        if key not in ROHS_KEYS:
            continue
        prior = limits.get(key)
        if not prior or (limit["ppm"],limit["op"]) < (prior["ppm"],prior["op"]):
            limits[key] = limit
    return policy


def save_policy(db, evidence_id, category, values, claimed):
    snapshot = limit_policy(db,category)
    db.execute("insert into evidence_rohs_limits(evidence_id,limits_json) values(?,?)", (evidence_id, js(snapshot)))
    save_exemptions(db,evidence_id,values,claimed,category)


def selectable_clause(db, substance, code, category):
    clause=one(db,"select * from rohs_exemption_clause where substance=? and code=?",substance,code)
    require(clause and clause["active"],substance+" "+code+"：所选豁免条款未启用")
    scope=one(db,"select * from rohs_clause_scope where substance=? and code=?",substance,code)
    status=clause_status(clause,category,scope)
    require(not status["reason"],substance+" "+code+"："+status["reason"])
    return clause,status


def save_exemptions(db, evidence_id, values, claimed, category, previous=None):
    require(isinstance(claimed,dict) and all(k in ROHS_KEYS and isinstance(v,str) and len(v)<=120 for k,v in claimed.items()),
            "豁免条款格式无效")
    resolved = []
    for key, code in claimed.items():
        require(key in values and code.strip(), "请核对豁免条款对应的检测项目")
        clause,_=selectable_clause(db,key,code,category)
        old=(previous or {}).get(key)
        description=old["description"] if old and old["code"]==code else clause["description"]
        resolved.append((evidence_id,key,code,description))
    if previous is not None:
        for key,old in previous.items():
            if claimed.get(key)!=old["code"]:
                db.execute("delete from rohs_claim_review where evidence_id=? and substance=?",(evidence_id,key))
        db.execute("delete from evidence_exemption where evidence_id=?", (evidence_id,))
    if resolved:
        db.executemany("insert into evidence_exemption(evidence_id,substance,code,description) values(?,?,?,?)",resolved)


def template_token(config):
    fields=("substance","code","rationale","customer","customer_acceptance","basis_sha","basis_filename","expires")
    return hashlib.sha256(js([config[field] for field in fields]).encode("utf-8")).hexdigest()


def accepted_snapshot(claim,category):
    return bool(claim and claim.get("approved_by") and claim.get("customer_acceptance")=="接受"
                and claim.get("material_class")==category and claim.get("rationale")
                and (not claim.get("expires") or claim["expires"]>=policy_today()))


def describe_review_choice(db,eid,key,claim,category,*,recorded=False):
    code=claim["code"]
    frozen=accepted_snapshot(claim,category)
    configured=one(db,"select * from rohs_clause_review_config where substance=? and code=?",key,code)
    if recorded and configured and claim.get("customer") and configured["customer"] and configured["customer"]!=claim["customer"]:
        # A later policy for another customer does not amend this customer's signed record.
        configured=None
    clause=one(db,"select * from rohs_exemption_clause where substance=? and code=?",key,code)
    scope=one(db,"select * from rohs_clause_scope where substance=? and code=?",key,code)
    status=clause_status(clause,category,scope) if clause else {"reason":"条款已移除","expires":""}
    config=configured or (claim if frozen else {})
    rationale=config.get("rationale") or (clause or claim)["description"]
    fields=("basis_sha","basis_filename","rationale","customer","expires","customer_acceptance")
    values={k:config.get(k) or "" for k in fields}
    values["rationale"]=rationale
    if configured and (not frozen or any(values[k]!=(claim.get(k) or "") for k in fields if k!="customer_acceptance")):
        claim["review_config"]={**configured,"basis_token":template_token(configured)}
    reason=status["reason"]
    if not reason:
        if values["expires"] and values["expires"]<policy_today():
            reason="豁免依据已到期，请先更新员工配置"
        elif values["customer_acceptance"]=="不接受":
            reason="配置记录为客户不接受，无法确认接受"
    decision=claim.get("customer_acceptance") if claim.get("approved_by") else None
    token=hashlib.sha256(js([eid,key,code,category,clause and clause["description"],claim.get("approved_by"),[claim.get(k) for k in fields],
                             [values[k] for k in fields],status["expires"],reason]).encode()).hexdigest()
    claim["review_action"]=dict(decision=decision,customer=values["customer"],rationale=rationale,
                                basis_expires=values["expires"],clause_expires=status["expires"],
                                can_accept=not reason,accept_reason=f"{key} {code} {reason}" if reason else "",
                                claim_token=token)
    return values


def attach_exemptions(db, reports, *, internal, review_evidence=None, category=None):
    by_id={r["id"]:r for r in reports if r["kind"]=="TEST"}
    keys=list(by_id)
    for start in range(0,len(keys),400):
        ids=keys[start:start+400]
        marks=",".join("?" for _ in ids)
        for row in rows(db,f"select * from evidence_exemption where evidence_id in ({marks})",*ids):
            claim={"code":row["code"]}
            if internal:
                claim["description"]=row["description"]
            by_id[row["evidence_id"]].setdefault("exemptions",{})[row["substance"]]=claim
        if internal:
            for row in rows(db,f"select * from rohs_claim_review where evidence_id in ({marks})",*ids):
                claim=by_id[row["evidence_id"]].get("exemptions",{}).get(row["substance"])
                if claim:
                    claim.update({key:value for key,value in row.items() if key not in ("evidence_id","substance")})
            if review_evidence in ids:
                for key,claim in by_id[review_evidence].get("exemptions",{}).items():
                    describe_review_choice(db,review_evidence,key,claim,category)
        for row in rows(db,f"select * from evidence_rohs_limits where evidence_id in ({marks})",*ids):
            by_id[row["evidence_id"]]["rohs_policy"]=json.loads(row["limits_json"])


def exemption_register(db,evidence_id):
    return rows(db,"""select e.substance,e.code,e.description,c.material_class,c.rationale,c.expires,c.customer,
        c.basis_sha,c.basis_filename,c.customer_acceptance,c.approved_by from evidence_exemption e
        left join rohs_claim_review c on c.evidence_id=e.evidence_id and c.substance=e.substance
        where e.evidence_id=? order by e.substance""",evidence_id)


def policy_today():
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def _catalog_scope(clause):
    # Only assign unequivocal material families from the imported source.
    # Other clauses describe an application or product and need individual review.
    from rohs_catalog import normalize_code
    code=normalize_code(clause["code"])
    if code.startswith(("6(","7(a)")) or code in ("7(b)","31","33","30"):
        categories=["金属","表面金属镀层"]
    elif code in ("5(a)","5(b)","7(c)-V","13(b)-(II)","25"):
        categories=["玻璃","玻璃陶瓷"]
    elif code in ("7(c)-II","7(c)-VI"):
        categories=["陶瓷","玻璃陶瓷"]
    elif code=="7(c)-I":
        categories=["玻璃","陶瓷","玻璃陶瓷"]
    elif code=="46":
        categories=["塑胶","塑胶/油墨等"]
    else:
        categories=[]
    return categories


def clause_status(clause,category,saved=None):
    from rohs_catalog import catalog_reference, deadline_fields

    reference=catalog_reference(clause["substance"],clause["code"])
    if not reference:
        source_text=next((line.partition("：")[2] for line in clause["description"].splitlines()
                          if line.startswith("到期／期限：") and "欧盟RoHS豁免_现行有效清单" in clause["description"]),"")
        reference=deadline_fields(source_text)
    imported="summary_zh" in reference or "欧盟RoHS豁免_现行有效清单" in clause["description"]
    categories=json.loads(saved["categories"]) if saved else _catalog_scope(clause) if imported else []
    config_expires=saved["expires"] if saved else ""
    expires=min(filter(None,(config_expires,reference["source_expires"])),default="")
    reason=""
    if not clause["active"]: reason="条款已停用"
    elif expires and expires<policy_today():
        reason=("当前未记录设备类别，已超过清单中最早的适用期限"
                if len(reference["source_dates"])>1 and expires==reference["source_expires"] else "条款已到期")
    elif categories and category and material_key(category) not in {material_key(c) for c in categories}:
        reason="仅适用于"+"、".join(categories)
    return dict(categories=categories,expires=expires,config_expires=config_expires,reason=reason,
                source_dates=reference["source_dates"],source_expires=reference["source_expires"],
                source_expiry_text=reference["source_expiry_text"])


def update_claims(db,evidence_id,material,selected,details,actor):
    from material_intake import staged_pdf
    from core import day
    require(isinstance(details,dict) and set(details)<=set(selected),"豁免申报依据与条款不对应")
    previous={r["substance"]:r for r in rows(db,"select * from rohs_claim_review where evidence_id=?",evidence_id)}
    db.execute("delete from rohs_claim_review where evidence_id=?",(evidence_id,))
    for substance,code in selected.items():
        entry=details.get(substance,{})
        require(isinstance(entry,dict),"豁免申报信息无效")
        clause=one(db,"select * from rohs_exemption_clause where substance=? and code=?",substance,code)
        require(clause,"所选豁免条款已失效")
        saved=one(db,"select * from rohs_clause_scope where substance=? and code=?",substance,code)
        status=clause_status(clause,material["class"],saved)
        require(not status["reason"],substance+" "+code+"："+status["reason"])
        rationale=string(entry,"rationale")
        require(len(rationale)<=800,"请将豁免适用说明限制在 800 字以内")
        expires=day(string(entry,"expires"))
        require(expires>=policy_today() and (not status["expires"] or expires<=status["expires"]),
                "请核对豁免依据有效期与条款期限")
        customer=string(entry,"customer")
        acceptance=entry.get("customer_acceptance")
        require(len(customer)<=200 and acceptance in ("待确认","接受","不接受"),"请填写客户及接受情况")
        basis=entry.get("basis") or {}
        require(isinstance(basis,dict),"请上传豁免依据 PDF")
        old=previous.get(substance,{})
        if not old or basis!={"sha":old["basis_sha"],"filename":old["basis_filename"]}:
            basis=staged_pdf(db,actor,basis)
        db.execute("""insert into rohs_claim_review(evidence_id,substance,material_class,basis_sha,basis_filename,rationale,
            expires,customer,customer_acceptance,approved_by) values(?,?,?,?,?,?,?,?,?,'')""",
            (evidence_id,substance,material["class"],basis["sha"],basis["filename"],rationale,expires,customer,acceptance))


def check_claims(db,evidence_id,category,approve=False,*,delivery_customer=None):
    claims=exemption_register(db,evidence_id)
    for claim in claims:
        key,code=claim["substance"],claim["code"]
        selectable_clause(db,key,code,category)
        if approve:
            require(not (claim["approved_by"] and claim["customer_acceptance"]=="不接受"),
                    f"{key} {code} 本次未采用此豁免，请核实申报或退回供应商补正")
            require(accepted_snapshot(claim,category),f"{key} {code} 请先由员工核对有效的豁免依据并确认本次适用")
            describe_review_choice(db,evidence_id,key,claim,category,recorded=True)
            action=claim["review_action"]
            require(action["can_accept"],action["accept_reason"])
            if delivery_customer is not None:
                require(claim["customer"] and claim["customer"]==delivery_customer,"豁免接受凭据与本次交付客户不一致")
                require(claim["basis_sha"] and claim["basis_filename"],f"{key} {code} 缺少本次客户交付的豁免依据文件")
                claim["expires"]=min(filter(None,(claim["expires"],action["basis_expires"],action["clause_expires"])),default="")
    return claims


def register_rohs(app, employee):
    @app.get("/api/material-policy")
    def read_material_policy():
        require(employee() or g.user["role"]=="supplier", "需要供应商或内部员工权限")
        policy={} if request.args.get("scope")=="exemptions" else limit_policy(g.db,request.args.get("category",""))
        where="" if employee() and g.user["role"]=="reviewer" else " where active=1"
        clauses=rows(g.db,"select * from rohs_exemption_clause"+where+" order by substance,code")
        supplier=g.user["role"]=="supplier"
        if "category" in request.args or supplier:
            scopes={(r["substance"],r["code"]):r for r in rows(g.db,"select * from rohs_clause_scope")}
            for clause in clauses:
                clause.update(clause_status(clause,request.args.get("category",""),scopes.get((clause["substance"],clause["code"]))))
        if supplier:
            from rohs_catalog import identity,public_summaries
            titles=public_summaries()
            clauses=[{"code":c["code"],"substance":c["substance"],"active":c["active"],
                      "reason":"材料类别不适用" if c["reason"].startswith("仅适用于") else c["reason"],
                      "description":titles.get(identity(c["substance"],c["code"]),"")}
                     for c in clauses]
        return jsonify(**policy,clauses=clauses)

    @app.post("/api/material-policy/confirm")
    def confirm_exemption():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅内部审核员可核定豁免适用性"),403
        d=request.get_json()
        eid,key=d.get("evidence_id"),string(d,"substance")
        require(type(eid) is int,"报告编号无效")
        m=one(g.db,"""select m.* from material m join evidence e on e.material=m.id and m.revision=e.revision
                    where e.id=? and m.state='REVIEW'""",eid)
        from core import latest
        require(m and latest(g.db,m["id"],m["revision"]).get("TEST",{}).get("id")==eid,"请重新打开待审材料")
        from flow_review import check_round
        if g.user.get("require_review_token"):
            require("expected_round" in d,"请刷新材料后确认当前送审批次")
        current=check_round(g.db,m,d,g.user["name"])
        require(current.get("reviewer")==g.user["name"],"请先开始审核此份材料")
        registered=one(g.db,"select code,description from evidence_exemption where evidence_id=? and substance=?",eid,key)
        require(registered,"材料未选择此物质的豁免条款")
        code=registered["code"]
        result=d.get("acceptance")
        require(result in ("接受","不接受"),"请核对客户接受情况")
        snapshot=one(g.db,"select * from rohs_claim_review where evidence_id=? and substance=?",eid,key) or {}
        def claim_details(record):
            return {**registered,**{k:v for k,v in record.items() if k not in ("evidence_id","substance")}}
        claim=claim_details(snapshot)
        config=describe_review_choice(g.db,eid,key,claim,m["class"])
        action=claim["review_action"]
        if result=="接受":
            require(action["can_accept"],action["accept_reason"])
        values={k:config.get(k) or "" for k in ("basis_sha","basis_filename","rationale","expires","customer")}
        values.update(material_class=m["class"],customer_acceptance=result,approved_by=g.user["name"])
        from workflow import material_review_token
        if result=="接受" and values["basis_sha"]:
            from files import stored_file_bytes
            stored_file_bytes(g.db,values["basis_sha"])
        if all(snapshot.get(k)==v for k,v in values.items()):
            return jsonify(saved=True,claim=claim,review_token=material_review_token(g.db,m))
        if "claim_token" in d:
            require(d["claim_token"]==action["claim_token"],"该条款或本项审核结果已更新，请刷新材料后核对")
        elif claim.get("review_config"):
            require(d.get("basis_token")==claim["review_config"]["basis_token"],"豁免审核配置已更新，请刷新材料后核对当前依据")
        else:
            require(accepted_snapshot(snapshot,m["class"]) and not d.get("basis_token"),"请刷新材料后核对当前豁免依据")
        g.db.execute("""insert into rohs_claim_review(evidence_id,substance,material_class,basis_sha,basis_filename,
            rationale,expires,customer,customer_acceptance,approved_by) values(?,?,?,?,?,?,?,?,?,?)
            on conflict(evidence_id,substance) do update set material_class=excluded.material_class,
            basis_sha=excluded.basis_sha,basis_filename=excluded.basis_filename,rationale=excluded.rationale,
            expires=excluded.expires,customer=excluded.customer,customer_acceptance=excluded.customer_acceptance,
            approved_by=excluded.approved_by""",(eid,key,m["class"],values["basis_sha"],values["basis_filename"],
            values["rationale"],values["expires"],values["customer"],result,g.user["name"]))
        audit(g.db,g.user["name"],"审核豁免适用性",{"material":m["id"],"revision":m["revision"],"substance":key,
             "code":code,"basis_sha":values["basis_sha"],"expires":values["expires"],"customer":values["customer"],"acceptance":result})
        updated=claim_details(values)
        describe_review_choice(g.db,eid,key,updated,m["class"])
        return jsonify(saved=True,claim=updated,review_token=material_review_token(g.db,m))

    @app.get("/api/material-policy/clause-config")
    def read_clause_config():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅内部审核员可查看豁免配置"),403
        configs=rows(g.db,"select * from rohs_clause_review_config order by substance,code")
        return jsonify(configs=configs)

    @app.get("/api/material-policy/clause-basis")
    def download_clause_basis():
        from io import BytesIO
        from flask import send_file
        from files import stored_file_bytes
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅内部审核员可下载条款配置依据"),403
        rec=one(g.db,"select basis_sha,basis_filename from rohs_clause_review_config where substance=? and code=?",
                request.args.get("substance",""),request.args.get("code",""))
        if not rec or not rec["basis_sha"]:
            return jsonify(error="此条款尚无依据附件"),404
        return send_file(BytesIO(stored_file_bytes(g.db,rec["basis_sha"])),mimetype="application/pdf",
                         download_name=rec["basis_filename"],as_attachment=True,etag=False,max_age=0)

    @app.post("/api/material-policy/clause")
    def edit_rohs_clause():
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅内部审核员可维护豁免条款"),403
        d=request.get_json()
        substance,code=(string(d,k) for k in ("substance","code"))
        description=d.get("description")
        require(isinstance(description,str) and 0 < len(description.strip()) <= ROHS_DESCRIPTION_LIMIT,
                f"请填写适用条件及依据，最多 {ROHS_DESCRIPTION_LIMIT} 字")
        require(substance in ROHS_KEYS and len(code)<=120 and type(d.get("active")) is bool,"豁免项目、编号或状态无效")
        g.db.execute("""insert into rohs_exemption_clause(code,substance,description,active) values(?,?,?,?)
                      on conflict(code,substance) do update set description=excluded.description,active=excluded.active""",
                     (code,substance,description.strip(),int(d["active"])))
        if "categories" in d:
            from core import day
            from rohs_catalog import catalog_reference
            categories=d["categories"]
            require(isinstance(categories,list) and all(isinstance(c,str) and c in MATERIAL_CLASSES for c in categories),
                    "请核对适用材料类别")
            expires=day(d["expires"]) if d.get("expires") else ""
            upper=catalog_reference(substance,code).get("source_expires","")
            require(not expires or not upper or expires<=upper,"公司设定截止日期不能晚于清单适用的截止日期")
            g.db.execute("""insert into rohs_clause_scope values(?,?,?,?) on conflict(substance,code)
                do update set categories=excluded.categories,expires=excluded.expires""",(substance,code,js(categories),expires))
        if "review_config" in d:
            from core import day
            from material_intake import staged_pdf
            config=d["review_config"]
            require(isinstance(config,dict),"审核配置无效")
            rationale=config.get("rationale","")
            customer=config.get("customer","")
            acceptance=config.get("customer_acceptance","待确认")
            require(isinstance(rationale,str) and len(rationale)<=800,"适用性说明最多 800 字")
            require(isinstance(customer,str) and len(customer)<=200 and acceptance in ("待确认","接受","不接受"),
                    "请核对适用客户及接受情况")
            basis_expiry=day(config["expires"]) if config.get("expires") else ""
            previous=one(g.db,"select basis_sha,basis_filename from rohs_clause_review_config where substance=? and code=?",
                         substance,code) or {}
            basis={"sha":previous.get("basis_sha",""),"filename":previous.get("basis_filename","")}
            if "basis" in config:
                basis=staged_pdf(g.db,g.user["name"],config["basis"]) if config["basis"] is not None else {"sha":"","filename":""}
            g.db.execute("""insert into rohs_clause_review_config(substance,code,rationale,expires,customer,customer_acceptance,basis_sha,basis_filename)
                values(?,?,?,?,?,?,?,?) on conflict(substance,code) do update set rationale=excluded.rationale,
                expires=excluded.expires,customer=excluded.customer,customer_acceptance=excluded.customer_acceptance,
                basis_sha=excluded.basis_sha,basis_filename=excluded.basis_filename""",
                (substance,code,rationale.strip(),basis_expiry,customer.strip(),acceptance,basis["sha"],basis["filename"]))
        audit(g.db,g.user["name"],"维护 RoHS 豁免条款",{"item":substance,"name":code,"active":d["active"]})
        return jsonify(saved=True)
