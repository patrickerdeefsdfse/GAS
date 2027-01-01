"""Conflict-minerals supplier list preview, gateway uploads, and versioned reference documents."""
import io
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from functools import partial
import re
from zipfile import BadZipFile

from flask import abort, g, has_request_context, jsonify, request, send_file
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException
from werkzeug.datastructures import FileStorage

from upload_gateway import TSD, TSD_MESSAGE
from core import Problem, audit, one, require, rows
from erp_catalog import business_supplier_filter
from mineral_excel import MAX_BYTES, MAX_ROWS, _table, read_mineral_upload as validate_upload
from mineral_iqc import NO_FACTORY, iqc_status


class GatewayContentError(Problem):
    """File rejected before any parsing or storage."""

    def __init__(self, message, *, upload_format="unknown"):
        super().__init__(message)
        self.upload_format = upload_format


def _check_upload_header(name, header, *, allow_pdf, allow_xls=False):
    if not header:
        return  # The regular size check handles empty files.
    name = name.lower()
    pdf = allow_pdf and name.endswith(".pdf")
    if not (pdf or name.endswith((".xlsx", ".xls"))):
        return
    if header.startswith(TSD):
        raise GatewayContentError(TSD_MESSAGE, upload_format="tsd")
    if header.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        if allow_xls and name.endswith(".xls"):
            return  # The isolated BIFF reader validates the OLE contents before storage.
        # Old XLS and password-protected Office documents share an OLE container.
        raise Problem("检测到旧版 XLS 或设置了打开密码的 Office 文件。请使用获准的、不含打开密码的标准 XLSX 文件。")
    if pdf and not header.lstrip().startswith(b"%PDF-"):
        raise GatewayContentError("服务器收到的文件无法识别为 PDF。请核对文件格式；如为公司加密文件，请联系管理员检查网关解密策略。")
    if name.endswith(".xlsx") and not header.startswith(b"PK\x03\x04"):
        raise GatewayContentError("服务器收到的文件无法识别为 XLSX。请核对文件格式；如为公司加密文件，请联系管理员检查网关解密策略。")


def read_mineral_upload(file_storage, *, allow_pdf=False, report=False):
    binary=has_request_context() and request.mimetype=="application/octet-stream"
    allow_xls=report and has_request_context() and request.endpoint=="mineral_upload"
    if binary:
        require(request.endpoint in ("mineral_suppliers_preview","mineral_resource_upload") and
                file_storage is None, "该入口不接受单文件上传")
        name=request.args.get("filename","")
        require(name.lower().endswith(".xlsx") or (allow_pdf and name.lower().endswith(".pdf")),
                "请选择 XLSX 或 PDF 文件" if allow_pdf else "请选择 XLSX 文件")
        require(request.content_length is None or request.content_length<=MAX_BYTES,"文件不能超过 20 MB")
        data=request.stream.read(MAX_BYTES+1)
        require(0<len(data)<=MAX_BYTES,"单个文件须有内容且不超过 20 MB")
        file_storage=FileStorage(stream=io.BytesIO(data),filename=name)
    if file_storage is not None and has_request_context():
        if not binary:
            require(len(request.files)==1 and len(request.files.getlist("file"))==1,"请每次上传一个文件")
        name = file_storage.filename or ""
        if "filename" in request.args or "size" in request.args:
            names, sizes = request.args.getlist("filename"), request.args.getlist("size")
            require(len(names)==1 and names[0]==name,"上传地址与所选文件名称不一致，请重新选择")
            require(len(sizes)==1 and re.fullmatch(r"[1-9][0-9]{0,15}",sizes[0]),"上传地址的文件大小无效")
        # The gateway can return fewer or more bytes than the browser supplied. validate_upload
        # enforces the limit and validates the full post-gateway XLSX/PDF before it is used.
        stream=file_storage.stream
        header=stream.read(1024)
        stream.seek(0)
        _check_upload_header(name, header, allow_pdf=allow_pdf,allow_xls=allow_xls)
    return validate_upload(file_storage,allow_pdf=allow_pdf,report=report,allow_xls=allow_xls)


def supplier_template():
    book=Workbook()
    sheet=book.active
    sheet.title="供应商名单"
    sheet.column_dimensions["A"].width=31
    sheet.column_dimensions["A"].number_format="@"
    sheet["A1"]="供应商编码"
    sheet["A1"].font=Font(bold=True,color="FFFFFF")
    sheet["A1"].fill=PatternFill("solid",fgColor="315B4C")
    sheet["A1"].comment=Comment("从第 2 行起，每行填写一个 MES 近一年有来料检验记录的供应商编码。请使用文本格式，保留编码开头的 0。","GPM")
    sheet["A2"].number_format="@"
    sheet.freeze_panes="A2"
    out=io.BytesIO()
    book.save(out)
    book.close()
    out.seek(0)
    return out


def _supplier_row(result, seen, line, code, *, sheet="", reason=""):
    require(len(result)<2000,"每次最多预览 2000 行供应商编码")
    if code and (len(code)>100 or not code.isprintable()):
        reason="供应商编码无效"
    if not reason:
        if code in seen:
            reason="重复编码，已合并"
        seen.add(code)
    result.append({"row":line,"sheet":sheet,"code":code[:100],"reason":reason})


def manual_supplier_rows(payload):
    require(isinstance(payload,dict) and set(payload)=={"codes"} and isinstance(payload["codes"],str),
            "请按行输入供应商编码")
    text=payload["codes"]
    require(len(text)<=204000,"每次最多预览 2000 行，每个供应商编码最多 100 字")
    lines=re.split(r"\r\n?|\n",text.rstrip("\r\n"))
    require(len(lines)<=2000,"每次最多预览 2000 行供应商编码")
    result=[]
    seen=set()
    for line,raw in enumerate(lines,1):
        code=raw.strip()
        if not code:
            continue
        require(not re.search(r"[\t@,，;；]",raw),"每行仅填写一个供应商编码，请勿粘贴联系人或其他列")
        _supplier_row(result,seen,line,code)
    require(result,"请先输入供应商编码")
    return result


def supplier_rows(data):
    # read_mineral_upload already examined the workbook ZIP, including expanded size and XML.
    try:
        book=load_workbook(io.BytesIO(data),read_only=True,data_only=False,keep_links=False)
    except (BadZipFile,InvalidFileException,KeyError,ValueError,OSError) as exc:
        raise Problem("工作簿内容损坏，请重新保存为 XLSX 后上传") from exc
    found=False
    result=[]
    seen=set()
    try:
        for sheet in book.worksheets:
            if sheet.sheet_state!="visible":
                continue
            fields, content=_table(sheet,(("supplier",),),cell_objects=True)
            if not fields:
                continue
            found=True
            for line,values in content:
                require(line<=MAX_ROWS,"供应商清单超出可解析行数")
                cell=values[fields["supplier"][0]]
                value=cell.value
                if value is None or isinstance(value,str) and not value.strip():
                    if not any(c.value is not None and str(c.value).strip() for c in values):
                        continue
                    reason,code="未填写供应商编码",""
                else:
                    reason,code="",str(value).strip()
                    if cell.data_type=="n" and type(value) in (int,float) and 0<=value<10**15 and value==int(value):
                        code=str(int(value))
                        if re.fullmatch(r"0{1,100}",cell.number_format or ""):
                            code=code.zfill(len(cell.number_format))
                    elif cell.data_type!="s" or not isinstance(value,str):
                        reason="请将编码以文本格式填写，避免公式、小数或数字精度丢失"
                _supplier_row(result,seen,line,code,sheet=sheet.title,reason=reason)
    finally:
        book.close()
    require(found,"未找到“供应商编码”表头，请使用供应商名单模板")
    require(result,"供应商名单为空，请从第 2 行起填写编码")
    return result


def iqc_recipients(db,codes,today):
    """Use IQC as the source. Resolve a delivery identity separately from eligibility."""
    found={}
    for start in range(0,len(codes),300):
        part=codes[start:start+300]
        marks=",".join("?" for _ in part)
        params=[(today-timedelta(days=364)).isoformat(),today.isoformat(),*part]
        records=rows(db,f"""with candidates as (
             select supplier,supplier_name,factory,matched_by from mineral_iqc_candidate
             where day between ? and ? and supplier in ({marks})
             union all
             select supplier,supplier_name,factory,
                    case when factory='' and reason=? then 'code' else 'unmatched' end
               from mineral_iqc_unmatched
             where day between ? and ? and supplier in ({marks}))
             select distinct i.supplier,i.supplier_name,i.factory,
                case when s.code is not null and (i.matched_by='code' or
                 (i.matched_by='name' and i.supplier_name not in (
                   select trim(name) from supplier_master where source='ERP'
                   group by trim(name) having count(*)>1))) then 1 else 0 end deliverable
             from candidates i left join supplier_master s on s.code=i.supplier
               and {business_supplier_filter("s",db)} and trim(s.name)=i.supplier_name and s.source='ERP'
             order by i.supplier,i.supplier_name,i.factory""",*params,NO_FACTORY,*params)
        for r in records:
            company=found.setdefault(r["supplier"],{}).setdefault(r["supplier_name"],{})
            name=r["factory"]
            company[name]=bool(r["deliverable"]) or company.get(name,False)
    result={}
    for code,companies in found.items():
        # A code reused by two companies is not a license to combine their factories.
        if len(companies)>1:
            result[code]=dict(code=code,name="同一编码对应多个 MES 名称",pending="请核对供应商编码和名称",
                              iqc_factories=[],conflicts=[dict(name=k,factories=[f for f in v if f]) for k,v in companies.items()])
            continue
        name,factories=next(iter(companies.items()))
        # A blank factory records receipt only. It can never be selected or
        # issued as a factory, even when the supplier identity is confirmed.
        result[code]=dict(code=code,name=name,iqc_factories=[f for f in factories if f],
                          pending="" if all(factories.values()) else "待核实收件账号，暂不可下发")
    return result


def preview(db, entries, selected_suppliers, *, iqc_only=False):
    codes=[e["code"] for e in entries if not e["reason"]]
    explicit_test = not iqc_only and len(codes)==1 and codes[0].upper().startswith("QA-")
    eligible = business_supplier_filter("x",db,include_test=explicit_test)
    masters={}
    for start in range(0,len(codes),300):
        part=codes[start:start+300]
        marks=",".join("?" for _ in part)
        masters.update((r["code"],r) for r in rows(db,f"""select x.code,x.active,
            case when {eligible} then 1 else 0 end eligible from supplier_master x where x.code in ({marks})""",*part))
    known=iqc_recipients(db,codes,datetime.now(ZoneInfo("Asia/Shanghai")).date()) if iqc_only else masters
    valid=[]
    issues=[]
    duplicates=0
    for entry in entries:
        code,reason=entry["code"],entry["reason"]
        master=masters.get(code)
        # Keep unmatched/disabled MES receipts as non-deliverable references.
        # Do not let an out-of-scope company invalidate the other rows.
        if not reason and master and master["active"] and not master["eligible"]:
            reason="测试厂商须单独输入完整 QA 编码" if code.upper().startswith("QA-") else "该厂商不在业务供应商名录中"
        elif not reason and code not in known:
            reason="MES 近一年未匹配到来料检验记录" if iqc_only else "未找到该供应商，请核对编码"
        elif not reason and not iqc_only and not master["active"]:
            reason="供应商已停用"
        if reason:
            issues.append({**entry,"reason":reason})
            duplicates+=int(reason=="重复编码，已合并")
        else:
            valid.append(code)
    if iqc_only:
        matched=[code for code in valid if not known[code]["pending"]]
        reference={s["code"]:s for s in selected_suppliers(matched)} if matched else {}
        items=[]
        for code in valid:
            item={**reference.get(code,{}),**known[code],"factories":[],"source":"IQC"}
            if not masters.get(code):
                item["pending"]="缺少 ERP 供应商主档，请先同步并启用供应商账号"
            elif not masters[code]["active"]:
                item["pending"]="供应商已停用，请先核实供应商状态"
            elif not item["pending"]:
                item["pending"]=reference[code].get("pending","")
            items.append(item)
    else:
        items=selected_suppliers(valid) if valid else []
    return {"items":items,"issues":issues,"total_rows":len(entries),
            "valid_count":len(valid),"duplicate_count":duplicates,"invalid_count":len(issues)-duplicates}


def _resource_windows(packages):
    """Match task issue times to versions without ever reverting to an older release."""
    for i,doc in enumerate(packages):
        # Retired versions still delimit the lifetime of their predecessors. In
        # the gap after a withdrawal, wait for the first subsequent publication.
        start=""
        if i and packages[i-1]["kind"]==doc["kind"]:
            start=min(packages[i-1]["retired_at"] or doc["created"],doc["created"])
        end=doc["retired_at"]
        if i+1<len(packages) and packages[i+1]["kind"]==doc["kind"]:
            next_date=packages[i+1]["created"]
            end=min(end or next_date,next_date)
        if not end and doc["active"]!=1:
            # No reliable retirement timestamp on older records. Only a recorded download can pin it.
            continue
        yield doc,start,end


def active_resources(db):
    """Current published set, independent of issue date or previous downloads."""
    return rows(db,"""select id,kind,version,filename,sha from mineral_file where task is null
                  and active=1 and kind in ('CMRT','EMRT','GUIDE','RMAP') order by created desc,id""")


def current_list_id(db):
    current=one(db,"""select id from mineral_file where task is null and kind='RMAP' and active=1
                      order by created desc,id limit 1""")
    return current["id"] if current else None


def resources_for_task(db,task):
    """Legacy audit lookup only. Never use this as the live package manifest."""
    # Existing downloads recorded their exact kind/version list in the task history. A task
    # with no download yet receives the version at issue, or the first version published later.
    packages=rows(db,"""select id,kind,version,filename,sha,created,retired_at,active from mineral_file
                        where task is null order by kind,created,id""")
    chosen={}
    for doc,start,end in _resource_windows(packages):
        if start<=task["created"] and (not end or task["created"]<end):
            chosen[doc["kind"]]=doc
    record=one(db,"""select note from mineral_event where task=? and action='下载整套调查资料'
                      order by at desc,id desc limit 1""",task["id"])
    if record:
        keys=set(record["note"].split("、"))
        for doc in packages:
            if doc["kind"]+" "+doc["version"] in keys:
                chosen[doc["kind"]]=doc
    return [{key:doc[key] for key in ("id","kind","version","filename","sha")} for doc in chosen.values()]


def resource_visible_to_supplier(db,resource_id,supplier_code):
    resource=one(db,"select id,active,kind,version,created,retired_at from mineral_file where task is null and id=?",resource_id)
    if not resource or not supplier_code:
        return False
    if resource["active"]==1:
        return True
    # An explicit list version in one of this supplier's reports remains available for audit.
    if resource["kind"]=="RMAP" and one(db,"""select 1 from mineral_file f join mineral_task t on t.id=f.task
            where t.supplier=? and f.list_version=? limit 1""",supplier_code,resource["version"]):
        return True
    # Query only this supplier's downloads and task dates, independent of other suppliers.
    target=resource["kind"]+" "+resource["version"]
    notes=rows(db,"""select e.task,e.note from mineral_event e join mineral_task t on t.id=e.task
                     where t.supplier=? and e.action='下载整套调查资料'""",supplier_code)
    if any(target in entry["note"].split("、") for entry in notes):
        return True
    pinned={entry["task"] for entry in notes if any(
        key.startswith(resource["kind"]+" ") for key in entry["note"].split("、"))}
    packages=rows(db,"""select id,kind,created,retired_at,active from mineral_file
                        where task is null and kind=? order by created,id""",resource["kind"])
    for doc,start,end in _resource_windows(packages):
        if doc["id"]==resource_id:
            sql="select id from mineral_task where supplier=? and created>=? and created<?"
            return any(r["id"] not in pinned for r in db.execute(sql,(supplier_code,start,end)))
    return False


def register_mineral_resources(app,staff,selected_suppliers,authorize_account,*,recalculate=None):
    @app.errorhandler(GatewayContentError)
    def unreadable_mineral_upload(exc):
        if exc.upload_format=="tsd":
            return jsonify(error=str(exc),code="company_encrypted_upload",upload_format="tsd"),422
        return jsonify(error=str(exc),code="mineral_unreadable_upload",upload_format=exc.upload_format),400

    @app.get("/api/minerals/supplier-template.xlsx")
    def mineral_supplier_template():
        staff(True)
        return send_file(supplier_template(),as_attachment=True,download_name="冲突矿产调查供应商编码模板.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.post("/api/minerals/suppliers/preview")
    def mineral_suppliers_preview():
        staff(True)
        g.db.commit()
        if request.is_json:
            entries=manual_supplier_rows(request.get_json())
            select=partial(selected_suppliers,include_contacts=request.args.get("with_contacts")=="1")
        else:
            _,data=read_mineral_upload(request.files.get("file"))
            entries=supplier_rows(data)
            select=selected_suppliers
        g.db.execute("begin")
        refusal=authorize_account()
        if refusal is not None:
            return refusal
        staff(True)
        return jsonify(**preview(g.db,entries,select,iqc_only=not request.is_json),iqc=iqc_status(g.db))

    @app.post("/api/minerals/resources/<ident>/retire")
    def mineral_retire_resource(ident):
        staff(True)
        doc=one(g.db,"select kind,version,active from mineral_file where task is null and id=?",ident)
        if doc is None:
            abort(404)
        current_list=doc["kind"]=="RMAP" and ident==current_list_id(g.db)
        if current_list and (request.get_json(silent=True) or {}).get("withdraw_current") is not True:
            return jsonify(error="请确认撤回判定清单，将改用其余生效清单中最新的一份。无生效清单时暂停 CMRT 判定。"),409
        if doc["active"]>=0:
            g.db.execute("update mineral_file set active=-1,retired_at=? where task is null and id=? and active>=0",
                         (datetime.now(timezone.utc).isoformat(),ident))
            if current_list and recalculate and current_list_id(g.db):
                recalculate(g.db,new_list=True)
            audit(g.db,g.user["name"],"撤回矿产调查合规清单" if current_list else "移除矿产调查旧版资料",
                  {"id":ident,"kind":doc["kind"],"version":doc["version"]})
        return jsonify(ok=True)
