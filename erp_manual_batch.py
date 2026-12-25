"""Reviewer-only manual issue batches. A preview never creates a task."""
from io import BytesIO

from flask import g, jsonify, request, send_file
from itsdangerous import BadData, URLSafeTimedSerializer

from core import Problem, business_mail_contacts_for, one, pending_source_task, production_source_sql, require, rows
from erp_account_dispatch import READY
from erp_catalog import business_supplier_filter
from mineral_excel import _workbook, export_rows, read_mineral_upload
from portal import manual_issue

COLUMNS = (("item","物料编码"),("supplier","供应商编码"),("brand","品牌"),("mpn","厂家型号"),("reason","补发原因"))
LIMIT = 100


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
            values={k:str(c.value).strip() if c.value is not None else "" for (k,_),c in zip(COLUMNS,line)}
            require(all(len(v)<=1000 for v in values.values()),f"第 {index} 行内容过长")
            entries.append(dict(values,line=index))
        # A value far below the visible range must not be silently omitted.
        require(not any(any(c.value is not None for c in row) for row in
                        sheet.iter_rows(min_row=LIMIT+2,max_col=5)), "每次最多 100 行，请分批导入")
    require(entries,"请先填写批量补发明细")
    return entries


def check(db,entry):
    item,supplier,brand,mpn,reason=(entry[k] for k,_ in COLUMNS)
    if not item or not supplier or not reason:
        return "请填写物料编码、供应商编码和补发原因"
    result=rows(db,f"""select r.brand,r.mpn,r.exempt,m.name,
        case when {READY.replace("t.supplier","r.supplier")} then 1 else 0 end usable
        from relation r join supplier_master m on m.code=r.supplier
        where r.item=? and r.supplier=? and r.active=1 and {business_supplier_filter("m",db)}
        and {production_source_sql('r')} and (?='' or r.brand=?) and (?='' or r.mpn=?) limit 2""",
        item,supplier,brand,brand,mpn,mpn)
    if not result:
        return "未匹配到正式启用的供货关系，请核对料号、分销商 CODE、品牌和型号"
    if len(result)>1:
        return "有多个供货来源，请补全品牌和厂家型号"
    source=result[0]
    entry.update(brand=source["brand"],mpn=source["mpn"],name=source["name"])
    if not source["brand"] or not source["mpn"]:
        return "供货关系缺少品牌或厂家型号"
    if source["exempt"]:
        return "该来源免认证"
    existing=pending_source_task(db,(item,supplier,source["mpn"],source["brand"]))
    if existing:
        return "已有在办流程，暂存或办理中"
    # Include the latest task in the signed snapshot. A fast closure or a retry
    # from another tab must not make the original confirmation reusable.
    entry["previous"]=one(db,"""select max(id) latest from task where item=? and supplier=?
                       and mpn=? and brand=?""",item,supplier,source["mpn"],source["brand"])["latest"]
    if not source["usable"]:
        return "供应商账号未启用或未激活"
    if one(db,"select 1 from gate where supplier=? and frozen=1",supplier):
        return "供应商已冻结"
    emails=business_mail_contacts_for(db,[supplier]).get(supplier,())
    if not any(r["enabled"] for r in emails):
        return "没有启用的业务收件邮箱"
    return ""


def preview(db,entries):
    items, seen = [], set()
    for line in entries:
        entry=dict(line)
        error=check(db,entry)
        key=tuple(entry[k] for k in ("item","supplier","mpn","brand"))
        if not error and key in seen:
            error="表内供货来源重复"
        if not error:
            seen.add(key)
        items.append(dict(entry,error=error))
    return items


def register(app,employee):
    sign=URLSafeTimedSerializer(app.secret_key,salt="manual-certification-preview-v1")

    @app.route("/api/certifications/batch/<mode>",methods=["GET","POST"])
    def certification_batch(mode):
        if not employee() or g.user["role"]!="reviewer":
            return jsonify(error="仅限内部审核人员批量补发"),403
        actor=g.user["name"]
        if request.method=="GET":
            require(mode=="template.xlsx","请选择补发模板")
            return send_file(BytesIO(export_rows("批量补发",COLUMNS,[])),download_name="批量补发物料环保认证.xlsx",
                as_attachment=True,mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        if mode=="preview":
            require(len(request.files.getlist("file"))==1,"请选择一份工作簿")
            _,data=read_mineral_upload(request.files.get("file"))
            items=preview(g.db,parse(data))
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
        require(preview(g.db,accepted)==accepted,"供货关系、账号或流程已变化，本批未下发，请重新预览")
        ids=[]
        for item in accepted:
            result=manual_issue(g.db,item,actor)
            require(not result["existing"],"已有在办流程，本批未下发，请重新预览")
            ids.append(result["task_id"])
        return jsonify(created=len(ids),tasks=ids)
