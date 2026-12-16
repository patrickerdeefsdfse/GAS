"""Scoped staging and immutable attachment versions for the material form."""
import base64
import io
import re
from datetime import datetime, timezone

from flask import g, jsonify, request, send_file

from core import audit, one, require, rows, string
from files import MAX_REPORT_BYTES, decode_report_pdf, report_pdf_signature, store_file, stored_file_bytes
from reports import REPORT_KINDS, validate_pdf


def validate_pdf_name(filename):
    require(isinstance(filename,str) and 0<len(filename)<=240 and filename.isprintable()
            and filename.lower().endswith(".pdf") and "/" not in filename and "\\" not in filename,
            "请上传名称有效的 PDF 文件")


def read_multipart_report():
    """The browser describes the source file; the gateway may deliver a different length."""
    names=request.args.getlist("filename")
    require(len(names)==1,"上传地址须包含文件名")
    filename=names[0]
    validate_pdf_name(filename)
    sizes=request.args.getlist("size")
    require(len(sizes)==1 and re.fullmatch(r"[1-9][0-9]{0,15}",sizes[0]),"上传地址的文件大小无效")
    attachments=request.files.getlist("file")
    require(len(attachments)==1 and len(request.files)==1,"请每次上传一份报告原件")
    upload=attachments[0]
    # Browsers escape quotation marks in the multipart filename header.
    require(upload.filename in (filename,filename.replace('"',"%22")),"上传地址与附件文件名不一致")
    data=upload.stream.read(MAX_REPORT_BYTES+1)
    require(len(data)<=MAX_REPORT_BYTES,"服务器收到的单份 PDF 原件最大 20 MB")
    require(report_pdf_signature(data),
            "服务器收到的内容无法识别为 PDF。若是公司加密文件，请联系管理员核对安全网关的解密策略。")
    require(validate_pdf(data),"服务器收到的 PDF 无法打开，请检查文件完整性或是否需要打开密码。")
    return filename,data


def staged_pdf(db, actor, ref):
    require(isinstance(ref,dict), "请重新上传 PDF 附件")
    sha, filename = ref.get("sha"), ref.get("filename")
    require(isinstance(sha,str) and re.fullmatch("[a-f0-9]{64}",sha)
            and isinstance(filename,str) and one(db,"select 1 from material_staged_pdf where actor=? and sha=? and filename=?",
                actor,sha,filename), "暂存附件不属于当前账号，请重新上传")
    return {"sha":sha,"filename":filename}


def file_history(db, material):
    return rows(db,"""select revision,kind,slot,version,sha,filename,created from material_file_version
        where material=? order by revision desc,kind,slot,version desc""",material)


def apply_file_changes(db, material, revision, actor, changes):
    require(isinstance(changes,list) and len(changes)<=120,"单次附件变更过多")
    seen = set()
    for change in changes:
        require(isinstance(change,dict),"补充件格式无效")
        kind,slot,expected = change.get("kind"),change.get("slot"),change.get("version",0)
        require(isinstance(kind,str) and kind in REPORT_KINDS and isinstance(slot,str)
                and slot!="primary" and re.fullmatch(r"[\w-]{1,80}",slot) and type(expected) is int and expected>=0
                and (kind,slot) not in seen,"补充件位置或版本无效")
        seen.add((kind,slot))
        current = one(db,"select version,sha,filename from material_file_version where material=? and revision=? and kind=? and slot=? order by version desc limit 1",
                      material,revision,kind,slot)
        require(expected==(current or {}).get("version",0),"补充件已更新，请刷新档案后重试")
        if change.get("remove") is True:
            require(current and current["sha"],"此补充件已移除")
            sha,filename = "",current["filename"]
        else:
            file = staged_pdf(db,actor,change.get("file"))
            sha,filename=file["sha"],file["filename"]
        db.execute("insert into material_file_version values(?,?,?,?,?,?,?,?,?)",
                   (material,revision,kind,slot,expected+1,sha,filename,actor,datetime.now(timezone.utc).isoformat()))
    if changes:
        audit(db,actor,"更新报告补充件",{"material":material,"revision":revision,"count":len(changes)})


def register_intake(app, employee, authorize_account):
    def can_edit():
        require(g.user["role"]=="supplier" or (employee() and g.user["role"]=="reviewer"),"需要材料填报权限")

    @app.post("/api/material-intake/pdf")
    def stage_material_pdf():
        can_edit()
        # The immutable file can be validated and published without a database transaction.
        g.db.commit()
        if request.mimetype=="multipart/form-data":
            filename,data=read_multipart_report()
        else:
            d=request.get_json()
            filename=string(d,"filename")
            validate_pdf_name(filename)
            data=decode_report_pdf(d.get("data"))
            require(validate_pdf(data),"PDF 原件损坏、需要打开密码或无法读取，请检查后重传")
        sha=store_file(g.db,data)
        g.db.execute("begin immediate")
        rejected=authorize_account()
        if rejected is not None:
            return rejected
        can_edit()
        g.db.execute("insert into material_staged_pdf values(?,?,?) on conflict(actor,sha,filename) do nothing",
                     (g.user["name"],sha,filename))
        return jsonify(sha=sha,filename=filename)

    @app.get("/api/material-attachment")
    def read_material_attachment():
        from workflow import get_material
        require(employee() or g.user["role"]=="supplier","需要材料查看权限")
        mid=request.args.get("material","")
        get_material(g.db,mid,g.user)
        sha=request.args.get("sha","")
        rec=one(g.db,"select filename from material_file_version where material=? and sha=? limit 1",mid,sha)
        if not rec and employee():
            rec=one(g.db,"""select c.basis_filename filename from rohs_claim_review c join evidence e on e.id=c.evidence_id
                where e.material=? and c.basis_sha=? limit 1""",mid,sha)
        require(rec and sha,"附件不存在")
        return send_file(io.BytesIO(stored_file_bytes(g.db,sha)),mimetype="application/pdf",
                         download_name=rec["filename"],as_attachment=True,etag=False,max_age=0)

    @app.get("/api/material-intake/component-template")
    def component_template():
        from delivery import spreadsheet
        can_edit()
        return send_file(io.BytesIO(spreadsheet(["CAS No.","质量百分比（%）","其他成分备注","其他成分名称（选填）"],[])),
                         download_name="均质材料成分导入模板.xlsx",as_attachment=True)

    @app.post("/api/material-intake/components")
    def import_components():
        from template_preview import component_rows
        from substances import readable_labels
        can_edit()
        from upload_gateway import upload_payload
        d=upload_payload()
        entered=component_rows(d) if "data" in d else d.get("rows")
        require(isinstance(entered,list) and 0<len(entered)<=2000,"请导入 1 至 2000 行成分")
        for row in entered:
            require(isinstance(row,dict) and all(isinstance(row.get(k,""),str) and len(row.get(k,""))<=500 for k in ("cas","percent","remark"))
                    and isinstance(row.get("name",""),str) and len(row.get("name",""))<=200,
                    "成分格式无效")
        codes=sorted({r.get("cas","").strip() for r in entered})
        chemicals=[]
        for start in range(0,len(codes),400):
            batch=codes[start:start+400]
            chemicals.extend(readable_labels(r) for r in rows(g.db,"""select c.cas,c.name,l.name_zh,l.name_en
                from chemical c left join chemical_labels l on l.cas=c.cas where c.cas in ("""+",".join("?" for _ in batch)+")",*batch))
        return jsonify(rows=entered,chemicals=chemicals)
