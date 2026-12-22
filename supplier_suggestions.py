"""Supplier-authored feedback. Only staff can list it or mark it as read."""
import hashlib
import io
import re
import unicodedata
import zipfile
import zlib
from datetime import datetime, timedelta, timezone

from flask import g, jsonify, request, send_file

from core import Problem, audit, one, rows, require
from erp_catalog import literal_search
from weighing_photo import FORMATS, validate_still_image


CATEGORIES = ("platform", "environment", "other")
PAGE_SIZE = 20
MAX_FILES = 5
MAX_BYTES = 10 * 1024 * 1024
MAX_TOTAL = 24 * 1024 * 1024
MIME = {**{ext: "image/"+kind.lower() for ext,kind in FORMATS.items()},
        "pdf":"application/pdf",
        "docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate_docx(raw):
    from defusedxml import ElementTree as xml
    from defusedxml.common import DefusedXmlException
    invalid = "请上传完整、未加密且不含宏或嵌入程序的 DOCX 文档"
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            parts=archive.infolist()
            require(len(parts)<=2000 and sum(part.file_size for part in parts)<=48*1024*1024,invalid)
            names=set()
            for part in parts:
                name=part.filename.casefold()
                require(not part.flag_bits&1 and part.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)
                        and name not in names and "\\" not in name and not name.startswith("/") and ".." not in name.split("/")
                        and "vbaproject" not in name and not name.startswith(("word/activex/","word/embeddings/"))
                        and not name.endswith((".exe",".dll",".bat",".cmd",".js",".vbs")),invalid)
                names.add(name)
            require(archive.getinfo("[Content_Types].xml").file_size<=512*1024 and
                    archive.getinfo("word/document.xml").file_size<=8*1024*1024,invalid)
            manifest=xml.fromstring(archive.read("[Content_Types].xml"),forbid_dtd=True)
            require(any(node.get("PartName")=="/word/document.xml" and node.get("ContentType")==MIME["docx"]+".main+xml"
                        for node in manifest),invalid)
            require(not any("macroenabled" in node.get("ContentType","").lower() for node in manifest),invalid)
            document=xml.fromstring(archive.read("word/document.xml"),forbid_dtd=True)
            require(document.tag=="{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document"
                    and document.find("{*}body") is not None and archive.testzip() is None,invalid)
    except (KeyError,ValueError,EOFError,RuntimeError,OSError,zlib.error,zipfile.BadZipFile,
            DefusedXmlException,xml.ParseError) as exc:
        raise Problem(invalid) from exc


def _files(uploads):
    """Read only native file parts. Validate actual bytes before inserting any records."""
    from reports import validate_pdf, PDFValidationUnavailable
    require(1 <= len(uploads) <= MAX_FILES, "每条建议可上传 1 至 5 份附件")
    remaining=MAX_TOTAL
    result=[]
    for position,upload in enumerate(uploads,1):
        name=(upload.filename or "").strip()
        stem,_,extension=name.rpartition(".")
        ext=extension.lower()
        require(stem.strip(". ") and len(name)<=180 and ext in MIME
                and not any(c in '<>:/\\|?*"' or unicodedata.category(c).startswith("C") for c in name),
                "请检查附件名称，仅支持 JPG、PNG、WebP、PDF、DOCX 或 XLSX")
        raw=upload.stream.read(min(MAX_BYTES,remaining)+1)
        require(0<len(raw)<=MAX_BYTES and len(raw)<=remaining,"附件不能为空，每份限 10 MB，合计限 24 MB")
        remaining-=len(raw)
        if ext in FORMATS:
            validate_still_image(raw,FORMATS[ext],"请上传格式和扩展名一致且可正常打开的图片")
        elif ext=="pdf":
            try:
                require(raw.startswith(b"%PDF-") and validate_pdf(raw),"请上传完整、可正常打开的 PDF")
            except PDFValidationUnavailable as exc:
                raise Problem("暂时无法校验 PDF，请稍后重试") from exc
        elif ext=="xlsx":
            from mineral_excel import _workbook
            try:
                with _workbook(raw) as workbook:
                    require(workbook.worksheets,"XLSX 必须包含工作表")
            except (ValueError,RuntimeError,zlib.error,EOFError) as exc:
                raise Problem("请上传完整、未加密且不含宏的 XLSX 工作簿") from exc
        else:
            _validate_docx(raw)
        result.append((position,name,MIME[ext],hashlib.sha256(raw).hexdigest(),len(raw),raw))
    return result


def register_suggestions(app, role_admin, authorize_account):
    @app.post("/api/supplier/suggestions")
    def leave_suggestion():
        user = g.user
        if user["role"] != "supplier" or not user["supplier"]:
            return jsonify(error="仅供应商可提交建议"),403
        multipart=request.mimetype=="multipart/form-data"
        if multipart:
            data=request.form
            require(set(data)=={"category","body","client_id"} and all(len(data.getlist(k))==1 for k in data),
                    "建议附件参数不完整")
        else:
            data=request.get_json()
            require("attachments" not in data and "file" not in data,"请通过附件选择框上传原件")
        category, body, token = (data.get(key) for key in ("category", "body", "client_id"))
        require(category in CATEGORIES, "请选择建议类别")
        require(isinstance(body,str) and 0 < len(body.strip()) <= 1000
                and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]",body), "请填写有效的建议内容，最多 1000 字")
        require(isinstance(token,str) and re.fullmatch("[a-f0-9]{32}",token), "请重新打开建议窗口")
        body = body.strip()
        vendor = user["supplier"]
        files=[]
        if multipart:
            g.db.commit()
            files=_files(request.files.getlist("file"))
            g.db.execute("begin immediate")
            refusal=authorize_account()
            if refusal is not None:
                return refusal
            if g.user["role"]!="supplier" or g.user["supplier"]!=vendor or g.user["name"]!=user["name"]:
                return jsonify(error="供应商账号已变更，请重新登录"),403
        prior = one(g.db,"select id,category,body from supplier_suggestion where supplier=? and client_id=?",vendor,token)
        if prior:
            saved=rows(g.db,"""select filename,sha from supplier_suggestion_attachment
                                where suggestion_id=? order by position""",prior["id"])
            if prior["category"] != category or prior["body"] != body or (
                    [(a["filename"],a["sha"]) for a in saved] != [(f[1],f[3]) for f in files]):
                return jsonify(error="本条建议已经提交，请重新打开窗口提交新建议"),409
            return jsonify(id=prior["id"])
        # The application serializes POSTs. Count accepted submissions only, after
        # resolving retries, across accounts belonging to this supplier.
        created = _now()
        now = datetime.fromisoformat(created)
        recent = rows(g.db, """select created_at from supplier_suggestion where supplier=? and created_at>?
                                order by created_at desc limit 20""",vendor,(now-timedelta(days=1)).isoformat())
        until = []
        for limit,span in ((5,timedelta(hours=1)),(20,timedelta(days=1))):
            if len(recent)>=limit:
                until.append(datetime.fromisoformat(recent[limit-1]["created_at"])+span)
        if until and max(until)>now:
            retry = int((max(until)-now).total_seconds())
            return jsonify(error="建议提交频繁，每家供应商每小时最多 5 条，24 小时内最多 20 条，请稍后再试。"),429,{"Retry-After":str(retry)}
        master = one(g.db,"select name from supplier_master where code=?",vendor)
        name = (master or {}).get("name") or vendor
        g.db.execute("""insert into supplier_suggestion(supplier,supplier_name,category,body,client_id,created_at)
                        values(?,?,?,?,?,?)""",(vendor,name,category,body,token,created))
        ident = one(g.db,"select id from supplier_suggestion where supplier=? and client_id=?",vendor,token)["id"]
        entry=dict(id=ident,supplier=vendor,category=category)
        if files:
            g.db.executemany("""insert into supplier_suggestion_attachment
                (suggestion_id,position,filename,mime,sha,byte_size,content) values(?,?,?,?,?,?,?)""",
                [(ident,*file) for file in files])
            entry["attachments"]=[file[3] for file in files]
        audit(g.db,user["name"],"提交供应商建议",entry)
        return jsonify(id=ident)

    @app.get("/api/admin/suggestions")
    def suggestion_inbox():
        if not role_admin():
            return jsonify(error="仅员工管理员可查看供应商建议"),403
        category = request.args.get("category","")
        state = request.args.get("state","")
        page = request.args.get("page","1")
        q = request.args.get("q","").strip()
        require(not category or category in CATEGORIES, "建议类别无效")
        require(state in ("","read","unread"), "阅读状态无效")
        require(re.fullmatch("[1-9][0-9]{0,7}",page) and len(q)<=100 and "\x00" not in q, "查询条件无效")
        clauses, args = [], []
        if q:
            clauses.append("""(lower(supplier) like ? escape '!' or lower(supplier_name) like ? escape '!'
                           or lower(body) like ? escape '!')""")
            args.extend([literal_search(q)]*3)
        if category:
            clauses.append("category=?")
            args.append(category)
        where = " where "+" and ".join(clauses) if clauses else ""
        stats = one(g.db,"""select count(*) as total,count(read_at) as seen from supplier_suggestion"""+where,*args)
        counts = dict(all=stats["total"],read=stats["seen"],unread=stats["total"]-stats["seen"])
        if state:
            clauses.append("read_at is null" if state=="unread" else "read_at is not null")
            where = " where "+" and ".join(clauses)
        total = counts[state or "all"]
        page = min(int(page),max(1,(total+PAGE_SIZE-1)//PAGE_SIZE))
        items = rows(g.db,"""select id,supplier,supplier_name,category,body,created_at,read_at
                from supplier_suggestion"""+where+" order by id desc limit ? offset ?",
                *args,PAGE_SIZE,(page-1)*PAGE_SIZE)
        if items:
            attachments={item["id"]:[] for item in items}
            marks=",".join("?" for _ in items)
            for file in rows(g.db,f"""select suggestion_id,position,filename,mime,byte_size as size
                              from supplier_suggestion_attachment where suggestion_id in ({marks})
                              order by suggestion_id,position""",*attachments):
                attachments[file.pop("suggestion_id")].append(file)
            for item in items:
                item["attachments"]=attachments[item["id"]]
        return jsonify(items=items,total=total,page=page,page_size=PAGE_SIZE,counts=counts)

    @app.get("/api/admin/suggestions/<int:ident>/attachments/<int:position>")
    def suggestion_attachment(ident,position):
        if not role_admin():
            return jsonify(error="仅员工管理员可查看建议附件"),403
        file=one(g.db,"""select filename,content,mime,byte_size,sha from supplier_suggestion_attachment
                 where suggestion_id=? and position=?""",ident,position) if 0<ident<2**63 and 0<position<=MAX_FILES else None
        if not file:
            return jsonify(error="未找到建议附件"),404
        raw=file["content"]
        if len(raw)!=file["byte_size"] or hashlib.sha256(raw).hexdigest()!=file["sha"]:
            return jsonify(error="建议附件与存档不一致，请联系管理员"),409
        preview=request.args.get("preview")=="1" and file["mime"] in ("image/png","image/jpeg","image/webp")
        return send_file(io.BytesIO(raw),mimetype=file["mime"],download_name=file["filename"],as_attachment=not preview)

    @app.post("/api/admin/suggestions/<int:ident>/read")
    def mark_suggestion_read(ident):
        if not role_admin():
            return jsonify(error="仅员工管理员可标记建议"),403
        if ident>2**63-1 or not one(g.db,"select id from supplier_suggestion where id=?",ident):
            return jsonify(error="未找到这条建议"),404
        changed = g.db.execute("""update supplier_suggestion set read_at=?,reader=?
                              where id=? and read_at is null""",(_now(),g.user["name"],ident))
        if changed.rowcount:
            audit(g.db,g.user["name"],"查阅供应商建议",dict(id=ident))
        return jsonify(id=ident,read=True)
