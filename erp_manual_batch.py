"""Reviewer-only manual issue batches. A preview never creates a task."""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO

from flask import g, jsonify, request, send_file
from itsdangerous import BadData, URLSafeTimedSerializer
from openpyxl import load_workbook
from openpyxl.comments import Comment

from core import Problem, audit, business_mail_contacts_for, js, one, pending_source_task, production_source_sql, require, task_new
from display_labels import display_label
from erp_account_dispatch import READY
from erp_catalog import business_supplier_filter
from erp_record_details import reference_key
from mineral_excel import _workbook, export_rows, read_mineral_upload
from portal import manual_issue

COLUMNS = (("item","物料编码"),("supplier","供应商编码"),("brand","品牌"),("mpn","厂家型号"),("reason","补发原因"))
LIMIT = 100


def _template():
    # Reuse the standard header, but format both the columns and editable
    # cells so spreadsheet clients preserve leading zeros on entry.
    book=load_workbook(BytesIO(export_rows("批量补发",COLUMNS,[])))
    sheet=book.active
    for col in "ABCD":
        sheet.column_dimensions[col].number_format="@"
        sheet[col+"1"].comment=Comment("请以文本格式填写原始值，保留开头的 0。","GPM")
        for line in range(2,LIMIT+2):
            sheet[col+str(line)].number_format="@"
    out=BytesIO()
    book.save(out)
    book.close()
    out.seek(0)
    return out


def parse(data):
    entries = []
    with _workbook(data, formulas=True) as wb:
        require(len(wb.worksheets)==1,"请使用单工作表的批量补发模板")
        sheet=wb.worksheets[0]
        sheet.reset_dimensions()
        lines=sheet.iter_rows(max_row=LIMIT+2,max_col=len(COLUMNS)+1)
        header=next(lines,())
        require([c.value for c in header]==[v for k,v in COLUMNS]+[None],"请按批量补发模板填写五列表头")
        for index,line in enumerate(lines,2):
            if not any(c.value is not None for c in line):
                continue
            require(index<=LIMIT+1 and line[-1].value is None,"每次最多 100 行，请按模板的五列分批导入")
            require(all(c.data_type not in ("f","e") for c in line),"第 %d 行含公式或错误值，请粘贴为值"%index)
            values,numeric={},[]
            for (key,label),cell in zip(COLUMNS,line):
                value=cell.value
                if key!="reason" and value is not None and not isinstance(value,str):
                    # A displayed 012345 may be stored as 12345. Never guess
                    # the intended recipient or model from the underlying number.
                    require(cell.data_type=="n" and type(value) in (int,float) and
                            0<=value<10**15 and value==int(value) and cell.number_format in ("General","0","@"),
                            f"第 {index} 行{label}可能失真，请按文本格式重新填写原始值，保留前导零")
                    value=int(value)
                    numeric.append(key)
                values[key]="" if value is None else str(value).strip()
            require(all(len(v)<=1000 for v in values.values()),f"第 {index} 行内容过长")
            entries.append(dict(values,line=index,numeric=numeric))
        # A value far below the visible range must not be silently omitted.
        require(not any(any(c.value is not None for c in row) for row in
                        sheet.iter_rows(min_row=LIMIT+2,max_col=5)), "每次最多 100 行，请分批导入")
    require(entries,"请先填写批量补发明细")
    return entries


def _check_numeric_sources(db,entries):
    # General-format integers can also lose leading zeros on paste. Check
    # the directory once per column, including at confirmation after a sync.
    padded=set()
    for key,table in (("supplier","supplier_master"),("item","item")):
        codes={e[key].lstrip("0") for e in entries if key in e["numeric"]}
        if codes:
            marks=",".join("?" for _ in codes)
            sql=f"select code from {table} where code like ? and code<>'0' and ltrim(code,'0') in ({marks})"
            padded.update((key,row["code"].lstrip("0")) for row in db.execute(sql,("0%",*codes)))
    for e in entries:
        for key,label in COLUMNS[:-1]:
            if key not in e["numeric"]:
                continue
            code=e.get("entered",{}).get(key,e[key]).lstrip("0")
            ambiguous=(key,code) in padded
            if key in ("brand","mpn"):
                values=(display_label(r[key]) or "" for r in db.execute(
                    f"select {key} from relation where item=? and supplier=?",(e["item"],e["supplier"])))
                ambiguous=any(v.startswith("0") and v!="0" and v.lstrip("0")==code for v in values)
            require(not ambiguous,f"第 {e['line']} 行{label}存在前导零歧义，请核对原始值并按文本格式重新填写")


def _model_spelling(value):
    # ERP renders a backslash as a full-width mark, sometimes padded on its
    # right. Keep other separators, whitespace, dimensions and suffixes intact.
    return value.replace("＼ ", "\\").replace("＼", "\\")


def _matches(key, entered, stored):
    if not entered or entered == stored:
        return True
    visible = display_label(stored)
    if entered == visible:
        return True
    if key != "mpn":
        return False
    # Prefer an unnamed model for "/". With no such match the separate
    # unique-distributor fallback still needs a single active source.
    if entered == "/":
        return visible == ""
    return bool(visible) and _model_spelling(entered) == _model_spelling(visible)


def excluded_brand(supplier, brand):
    # Only this distributor is excluded when listed as its own maker.
    # Genuine manufacturers routinely supply their own brands.
    return supplier=="630173" and "".join((brand or "").split()) in {
        "飞玥","飞玥科技","深圳市飞玥科技有限公司","深圳飞玥科技有限公司"}


def original_stopped(brand, mpn, models):
    from vendor_identity import model_label, spelling
    if not brand:
        return False
    matching=[m for m in models if spelling(brand) in (
        spelling(m.get("manufacturer_code")),spelling(m.get("brand")),spelling(m.get("manufacturer_name")))
        and model_label(m.get("model_name"))==model_label(mpn)]
    return bool(matching) and all(m.get("active") is False for m in matching)


def _sheet_model(db, item, supplier, entered):
    from erp_legacy_source import catalog_rows
    if excluded_brand(supplier,entered["brand"]):
        return "跳过该行，飞玥为代理商，品牌填了飞玥"
    if entered["brand"] and entered["mpn"]:
        if original_stopped(entered["brand"],entered["mpn"],catalog_rows(db,"manufacturers",[("item",item)])):
            return "跳过该行，原表厂家型号已停用"
        disabled=db.execute("select brand,mpn from relation where item=? and supplier=? and active=0",
                            (item,supplier))
        if any(all(_matches(k,v,r[k]) for k,v in entered.items()) for r in disabled):
            active=db.execute("select brand,mpn from relation where item=? and supplier=? and active=1",
                              (item,supplier))
            if not any(all(_matches(k,v,r[k]) for k,v in entered.items()) for r in active):
                return "跳过该行，原表供货关系已停用"
    return ""


def sheet_fields(entered, source):
    """Retain the entered product for a single confirmed distributor.

    A missing label or slash is not a new model. Internal source keys are
    preserved when the original already has the same visible brand and MPN.
    """
    if not entered["brand"] or not entered["mpn"] or entered["mpn"] in ("/","／"):
        return None
    if all(_matches(k,v,source[k]) for k,v in entered.items()):
        return None
    return dict(brand=entered["brand"],mpn=entered["mpn"])


def select_source(candidates, entered):
    """All candidates must already belong to the exact item and supplier CODE."""
    matches=[r for r in candidates if all(_matches(k,v,r[k]) for k,v in entered.items())]
    if len(matches)==1:
        return matches[0],""
    if len(candidates)==1:
        # Do not treat an ERP internal ID pasted into the model column as
        # a variant of a different product, or accept a partial source key.
        source=candidates[0]
        model=entered.get("mpn") or ""
        if (model and (model.isdecimal() and model!=display_label(source["mpn"]) or "旧 ERP" in model)):
            return None,"请填写厂家型号，不要填写内部编号"
        return source,"已按料号和供应商编码匹配唯一来源，请核对表中品牌和型号"
    if len(candidates)>1:
        return None,"有多个供货来源，请补全品牌和厂家型号"
    return None,"未匹配到正式启用的供货关系，请核对料号、分销商 CODE、品牌和型号"


def apply_source(entry,entered,source,note,unique):
    supplier=entry["supplier"]
    if note:
        entry["source_note"]=note
    entry["entered"]=entered
    entry.update(brand=source["brand"],mpn=source["mpn"],name=source["name"])
    if not source["brand"] or not source["mpn"]:
        return "供货关系缺少品牌或厂家型号"
    if source["exempt"]:
        return "该来源免认证"
    original=sheet_fields(entered,source) if unique else None
    if original:
        if any(not v.isprintable() or v!=display_label(v) for v in original.values()):
            return "请填写有效的原表品牌和厂家型号"
        entry["matched_source"]=dict(brand=source["brand"],mpn=source["mpn"])
        entry.update(original)
        entry["source_note"]="已按料号和供应商编码核实供货关系，本次按原表品牌和型号下发"
    if excluded_brand(supplier,display_label(entry["brand"])):
        return "跳过该行，飞玥为代理商，需填写实际品牌"
    return ""


def delivery_targets(db, suppliers):
    if not suppliers:
        return {}
    marks = ",".join("?" for _ in suppliers)
    vendors = {r["code"]: dict(r) for r in db.execute(f"""
        select m.code,m.name,case when {business_supplier_filter('m',db)} then 1 else 0 end formal,g.frozen
        from supplier_master m left join gate g on g.supplier=m.code where m.code in ({marks})""", suppliers)}
    # Snapshot account identities, not just an enabled/disabled flag. No raw
    # email addresses or account names need to appear in the batch detail.
    ready = READY.replace("t.supplier", "r.supplier and a.name=r.name")
    accounts = defaultdict(list)
    for r in db.execute(f"""select r.supplier,r.name from account r where r.role='supplier'
                            and r.enabled=1 and r.supplier in ({marks}) and {ready}""", suppliers):
        accounts[r["supplier"]].append(r["name"])
    addresses = business_mail_contacts_for(db, suppliers)
    for supplier, vendor in vendors.items():
        emails = sorted(r["email"] for r in addresses.get(supplier, ()) if r["enabled"])
        members = sorted(accounts.get(supplier, ()))
        vendor["recipient"] = sha256(js([members, emails]).encode()).hexdigest()
        vendor["usable"] = bool(members)
        vendor["mail"] = bool(emails)
    return vendors

def delivery_error(vendor):
    if vendor["frozen"]:
        return "供应商已冻结"
    if not vendor["usable"]:
        return "供应商账号未启用或未激活"
    if not vendor["mail"]:
        return "没有可用收件邮箱"
    return ""


def check(db,entry,targets=None):
    item,supplier,brand,mpn,reason=(entry[k] for k,_ in COLUMNS)
    if not item or not supplier or not reason:
        return "请填写物料编码、供应商编码和补发原因"
    # Recheck the very same input at confirmation, including ambiguous labels
    # added since preview. Keep the exact database key in the signed selection.
    entered=entry.get("entered",dict(brand=brand,mpn=mpn))
    entry.pop("matched_source",None)
    skip=_sheet_model(db,item,supplier,entered)
    if skip:
        return skip
    candidates=list(db.execute(f"""select r.brand,r.mpn,r.exempt,m.name
        from relation r join supplier_master m on m.code=r.supplier
        where r.item=? and r.supplier=? and r.active=1 and {business_supplier_filter("m",db)}
        and {production_source_sql('r')}""",(item,supplier)))
    source,note=select_source(candidates,entered)
    entry.pop("options",None)
    entry.pop("source_note",None)
    if source is None and len(candidates)>1:
        # Distinct products supplied by the same distributor need an explicit
        # selection. Don't expose an internal row ID as a manufacturer model.
        entry["name"]=candidates[0]["name"]
        by_key={reference_key((item,supplier,r["mpn"],r["brand"])):r for r in candidates}
        labels={key:" · ".join((display_label(r["brand"]) or "—",display_label(r["mpn"]) or "—"))
                for key,r in by_key.items()}
        if len(labels)==len(set(labels.values())):
            entry["options"]=[{"key":k,"label":labels[k]} for k in sorted(labels,key=labels.get)]
            source=by_key.get(entry.get("choice"))
            if source is not None:
                note="已选择该供应商的供货来源"
    if entry.get("choice") and (not source or not entry.get("options")):
        return "已选供货来源发生变化，请重新预览"
    if source is None:
        if not candidates:
            from erp_item_profile import describe_relations
            stopped=[dict(row) for row in db.execute(
                f"select * from relation r where r.item=? and r.supplier=? and active=0 and {production_source_sql('r')}",
                (item,supplier))]
            if stopped:
                describe_relations(db,stopped)
                return next((r["supply_hold"] for r in stopped if r.get("supply_hold")),"该供货关系已停用")
        return note
    error=apply_source(entry,entered,source,note,len(candidates)==1)
    if error:
        return error
    original=entry.get("matched_source")
    existing=pending_source_task(db,(item,supplier,entry["mpn"],entry["brand"]))
    if original and not existing:
        existing=pending_source_task(db,(item,supplier,source["mpn"],source["brand"]))
    if existing:
        return "已有在办流程，暂存或办理中"
    # Include the latest task in the signed snapshot. A fast closure or a retry
    # from another tab must not make the original confirmation reusable.
    entry["previous"]=one(db,"""select max(id) latest from task where item=? and supplier=?
                       and mpn=? and brand=?""",item,supplier,entry["mpn"],entry["brand"])["latest"]
    vendor=(targets if targets is not None else delivery_targets(db,[supplier])).get(supplier)
    if not vendor or not vendor["formal"]:
        return "未匹配到正式启用的供应商"
    entry["recipient"]=vendor["recipient"]
    return delivery_error(vendor)


def preview(db,entries):
    _check_numeric_sources(db,entries)
    targets=delivery_targets(db,tuple({e["supplier"] for e in entries}))
    items, seen = [], set()
    for line in entries:
        entry=dict(line)
        error=check(db,entry,targets)
        key=tuple(entry[k] for k in ("item","supplier","mpn","brand"))
        if not error and key in seen:
            error="表内供货来源重复"
        if not error:
            seen.add(key)
        items.append(dict(entry,error=error))
    return items


def issue_checked(db,item,actor):
    """Only for server-side selections just revalidated inside the current transaction."""
    if item.get("matched_source"):
        # Only server-confirmed and freshly rechecked spreadsheet entries get
        # this path. The task must not rewrite the ERP/MES catalogue
        # or inherit the certification of the different model.
        tid=task_new(db,item["item"],item["supplier"],"首次认证",item["reason"],
                     dict(mpn=item["mpn"],brand=item["brand"]))
        db.execute("update task set issue_source='manual' where id=?", (tid,))
        audit(db,actor,"按原表型号补发认证",dict(task_id=tid,line=item["line"],
              item=item["item"],supplier=item["supplier"],entered=item["entered"],
              matched_source=item["matched_source"]))
    else:
        result=manual_issue(db,item,actor)
        require(not result["existing"],"已有在办流程，本批未下发，请重新预览")
        tid=result["task_id"]
    return tid


def register(app,employee):
    from erp_manual_vendor import register as register_vendor
    register_vendor(app,employee)
    sign=URLSafeTimedSerializer(app.secret_key,salt="manual-certification-preview-v2")

    @app.route("/api/certifications/batch/<mode>",methods=["GET","POST"])
    def certification_batch(mode):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅限内部审核人员批量补发"),403
        actor=g.user["name"]
        if request.method=="GET":
            require(mode=="template.xlsx","请选择补发模板")
            return send_file(_template(),download_name="批量补发物料环保认证.xlsx",
                as_attachment=True,mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        if mode=="preview":
            require(len(request.files.getlist("file"))==1,"请选择一份工作簿")
            _,data=read_mineral_upload(request.files.get("file"))
            entries=parse(data)
            for entry in entries:
                choice=request.form.get("source-"+str(entry["line"]))
                if choice:
                    require(len(choice)==64 and choice.isascii(),"请重新选择供货来源")
                    entry["choice"]=choice
            items=preview(g.db,entries)
            accepted=[x for x in items if not x["error"]]
            return jsonify(items=items,token=sign.dumps([actor,accepted]) if accepted else "")
        require(mode=="confirm" and request.is_json,"请先预览再确认下发")
        payload=request.get_json()
        token=payload.get("token")
        require(isinstance(token,str) and token,"请重新预览")
        try:
            owner,accepted=sign.loads(token,max_age=900)
        except BadData as exc:
            raise Problem("预览已失效，请重新导入") from exc
        require(owner==actor and accepted and payload.get("confirm") is True,"请由预览本人确认")
        require(preview(g.db,accepted)==accepted,"供货关系、账号、收件邮箱或流程已变化，本批未下发，请重新预览")
        ids=[]
        for item in accepted:
            ids.append(issue_checked(g.db,item,actor))
        return jsonify(created=len(ids),tasks=ids)
