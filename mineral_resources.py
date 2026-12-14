"""Conflict-minerals supplier list preview, gateway uploads, and versioned reference documents."""
import io
import re
from zipfile import BadZipFile

from flask import abort, g, has_request_context, jsonify, request, send_file
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill
from openpyxl.utils.exceptions import InvalidFileException

from core import Problem, audit, one, require, rows
from mineral_excel import MAX_ROWS, _table, read_mineral_upload as validate_upload


def read_mineral_upload(file_storage, *, allow_pdf=False):
    if file_storage is not None and has_request_context():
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
        if name.lower().endswith(".xlsx"):
            require(header.startswith(b"PK\x03\x04"),"服务器收到的文件无法识别为 XLSX。请核对文件格式；如为公司加密文件，请联系管理员检查网关解密策略。")
        elif allow_pdf and name.lower().endswith(".pdf"):
            require(header.lstrip().startswith(b"%PDF-"),"服务器收到的文件无法识别为 PDF。请核对文件格式；如为公司加密文件，请联系管理员检查网关解密策略。")
    return validate_upload(file_storage,allow_pdf=allow_pdf)


def supplier_template():
    book=Workbook()
    sheet=book.active
    sheet.title="供应商名单"
    sheet.column_dimensions["A"].width=31
    sheet.column_dimensions["A"].number_format="@"
    sheet["A1"]="供应商编码"
    sheet["A1"].font=Font(bold=True,color="FFFFFF")
    sheet["A1"].fill=PatternFill("solid",fgColor="315B4C")
    sheet["A1"].comment=Comment("从第 2 行起，每行填写一个 ERP 供应商编码。请使用文本格式，保留编码开头的 0。","GPM")
    sheet["A2"].number_format="@"
    sheet.freeze_panes="A2"
    out=io.BytesIO()
    book.save(out)
    book.close()
    out.seek(0)
    return out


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
                    if len(code)>100 or not code.isprintable():
                        reason="供应商编码无效"
                    if not reason:
                        if code in seen:
                            reason="重复编码，已合并"
                        seen.add(code)
                result.append({"row":line,"sheet":sheet.title,"code":code[:100],"reason":reason})
                require(len(result)<=2000,"每次最多预览 2000 行供应商编码")
    finally:
        book.close()
    require(found,"未找到“供应商编码”表头，请使用供应商名单模板")
    require(result,"供应商名单为空，请从第 2 行起填写编码")
    return result


def preview(db, entries, selected_suppliers):
    codes=[e["code"] for e in entries if not e["reason"]]
    known={}
    for start in range(0,len(codes),300):
        part=codes[start:start+300]
        marks=",".join("?" for _ in part)
        known.update((r["code"],r["active"]) for r in rows(db,
            "select code,active from supplier_master where code in ("+marks+")",*part))
    valid=[]
    issues=[]
    duplicates=0
    for entry in entries:
        code,reason=entry["code"],entry["reason"]
        if not reason and code not in known:
            reason="ERP 中未找到该供应商"
        elif not reason and not known[code]:
            reason="供应商已停用"
        if reason:
            issues.append({**entry,"reason":reason})
            duplicates+=int(reason=="重复编码，已合并")
        else:
            valid.append(code)
    return {"items":selected_suppliers(valid) if valid else [],"issues":issues,"total_rows":len(entries),
            "valid_count":len(valid),"duplicate_count":duplicates,"invalid_count":len(issues)-duplicates}


def resources_for_task(db,task):
    # Existing downloads recorded their exact kind/version list in the task history. A task
    # with no download yet receives the version at issue, or the first version published later.
    packages=rows(db,"""select id,kind,version,filename,sha,created from mineral_file
                        where task is null order by kind,created,id""")
    chosen={}
    for doc in packages:
        if doc["kind"] not in chosen or doc["created"]<=task["created"]:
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
    resource=one(db,"select id,active,kind,version,created from mineral_file where task is null and id=?",resource_id)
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
    notes=rows(db,"""select e.note from mineral_event e join mineral_task t on t.id=e.task
                     where t.supplier=? and e.action='下载整套调查资料'""",supplier_code)
    if any(target in entry["note"].split("、") for entry in notes):
        return True
    earlier=one(db,"select 1 from mineral_file where task is null and kind=? and (created<? or (created=? and id<?)) limit 1",
        resource["kind"],resource["created"],resource["created"],resource_id)
    later=one(db,"""select created from mineral_file where task is null and kind=?
                      and (created>? or (created=? and id>?)) order by created,id limit 1""",
        resource["kind"],resource["created"],resource["created"],resource_id)
    clauses=["supplier=?"]
    values=[supplier_code]
    if earlier:
        clauses.append("created>=?")
        values.append(resource["created"])
    if later:
        clauses.append("created<?")
        values.append(later["created"])
    return bool(one(db,"select 1 from mineral_task where "+" and ".join(clauses)+" limit 1",*values))


def register_mineral_resources(app,staff,selected_suppliers,authorize_account):
    @app.get("/api/minerals/supplier-template.xlsx")
    def mineral_supplier_template():
        staff(True)
        return send_file(supplier_template(),as_attachment=True,download_name="冲突矿产调查供应商编码模板.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.post("/api/minerals/suppliers/preview")
    def mineral_suppliers_preview():
        staff(True)
        g.db.commit()
        _,data=read_mineral_upload(request.files.get("file"))
        entries=supplier_rows(data)
        g.db.execute("begin")
        refusal=authorize_account()
        if refusal is not None:
            return refusal
        staff(True)
        return jsonify(preview(g.db,entries,selected_suppliers))

    @app.post("/api/minerals/resources/<ident>/retire")
    def mineral_retire_resource(ident):
        staff(True)
        doc=one(g.db,"select kind,version,active from mineral_file where task is null and id=?",ident)
        if doc is None:
            abort(404)
        if doc["active"]==1:
            return jsonify(error="当前生效版本仍在使用，请先发布新版本"),409
        if doc["active"]==0:
            g.db.execute("update mineral_file set active=-1 where task is null and id=? and active=0",(ident,))
            audit(g.db,g.user["name"],"移除矿产调查旧版资料",{"id":ident,"kind":doc["kind"],"version":doc["version"]})
        return jsonify(ok=True)
