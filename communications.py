"""Supplier-facing contact directory and downloadable announcement attachments."""
import base64
import binascii
from calendar import monthrange
from datetime import datetime, timezone
import hashlib
import io
import re
import unicodedata

from flask import g, jsonify, request, send_file

from core import Problem, audit, one, require, rows
from zoneinfo import ZoneInfo


SUPPLIER_ROLES = ("环保负责人", "业务负责人", "公司负责人")
MAX_ATTACHMENT_BYTES = 24 * 1024 * 1024
SHANGHAI = ZoneInfo("Asia/Shanghai")


def announcement_months(db):
    entry = one(db, "select months from announcement_retention where id=1")
    return entry["months"] if entry else 6


def announcement_deadline(published_at, months):
    if not published_at:
        return None
    published = datetime.fromisoformat(published_at).astimezone(SHANGHAI)
    year, month = divmod(published.year * 12 + published.month - 1 + months, 12)
    return published.replace(year=year, month=month + 1, day=min(published.day, monthrange(year, month + 1)[1]))


def queue_new_announcement(db, ident):
    # Snapshot enabled business recipients at publication. Contacts can opt out before delivery.
    db.execute("""insert into notice(kind,ref,recipient,status)
        select '新公告',cast(? as text)||'@'||c.supplier,min(c.email),'待投递' from (
          select c.supplier,c.email from contact c left join contact_preference p on p.contact_id=c.id
          where coalesce(p.mail_enabled,1)=1
          union all
          select c.supplier,c.email from supplier_role_contact c left join supplier_role_contact_preference p
          on p.supplier=c.supplier and p.role=c.role
          where coalesce(p.mail_enabled,case when c.role='环保负责人' then 1 else 0 end)=1
        ) c join supplier_master s on s.code=c.supplier and s.active=1
        where nullif(trim(c.email),'') is not null and exists(
          select 1 from account a where a.supplier=c.supplier and a.role='supplier' and a.enabled=1)
        group by c.supplier,lower(c.email)
        on conflict(kind,ref,recipient) do nothing""", (ident,))


def save_announcement_retention(db, data, actor):
    months = data.get("months")
    require(type(months) is int and 1 <= months <= 36, "公告保留期须为 1 至 36 个月")
    db.execute("""insert into announcement_retention(id,months) values(1,?)
                  on conflict(id) do update set months=excluded.months""", (months,))
    audit(db, actor, "设置公告保留期", {"months": months})
    return {"months": months}


def expire_announcements(db, now):
    months = announcement_months(db)
    candidates = rows(db, """select id,published_at from announcement
                              where published_at is not null order by published_at,id limit 100""")
    expired = [(note["id"],) for note in candidates if announcement_deadline(note["published_at"], months) <= now]
    if expired:
        db.executemany("delete from announcement where id=?", expired)


def contact_fields(data, *, phone_required=True):
    values = []
    for key, label, limit in (("name","姓名",120), ("email","邮箱",254), ("phone","电话",60)):
        value = data.get(key, "")
        if key == "phone" and not phone_required and isinstance(value,str) and not value.strip():
            values.append("")
            continue
        require(isinstance(value, str) and 0 < len(value.strip()) <= limit and value.strip().isprintable(),
                f"请填写有效的{label}")
        values.append(value.strip())
    require(re.fullmatch(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+", values[1]), "邮箱格式无效")
    return values


def save_company_contact(db, data, actor):
    operation = data.get("operation", "primary")
    require(operation in ("primary","add","update","remove"), "联系人操作无效")
    ident = None
    if operation in ("update","remove"):
        ident = data.get("id")
        require(type(ident) is int and 0 < ident < 2**63 and
                one(db,"select id from company_contact_directory where id=?",ident), "联系人不存在，请刷新")
    elif operation == "primary":
        # Older clients submit one contact without an ID. Update only the first directory entry.
        primary = one(db,"select id from company_contact_directory order by id limit 1")
        if primary:
            ident = primary["id"]
    if operation == "remove":
        db.execute("delete from company_contact_directory where id=?", (ident,))
        audit(db,actor,"移除麦米环保联系人",{"id":ident})
        return {"removed":True}
    name, email, phone = contact_fields(data, phone_required=False)
    existing = one(db,"select id from company_contact_directory where lower(email)=lower(?)",email)
    require(not existing or existing["id"]==ident, "该邮箱已登记，请编辑已有联系人")
    if ident is None:
        ident = db.execute("insert into company_contact_directory(name,email,phone) values(?,?,?)",
                           (name,email,phone)).lastrowid
    else:
        db.execute("update company_contact_directory set name=?,email=?,phone=? where id=?",
                   (name,email,phone,ident))
    audit(db,actor,"设置麦米环保联系人",{"id":ident})
    return {"saved":True,"id":ident}


def save_contact_preferences(db, data, *, supplier=None, role=None, contact_id=None):
    changed=[key for key in ("gender","remark","mail_enabled") if key in data]
    if not changed:
        return
    if role is None:
        table,columns,keys="contact_preference",("contact_id",),(contact_id,)
    else:
        table,columns,keys="supplier_role_contact_preference",("supplier","role"),(supplier,role)
    gender=data.get("gender","")
    remark=data.get("remark","")
    enabled=data.get("mail_enabled",role in (None,"环保负责人"))
    require(gender in ("","男","女"),"请核对性别")
    require(isinstance(remark,str) and len(remark)<=500 and all(c.isprintable() or c in "\r\n\t" for c in remark),
            "备注最多 500 字")
    require(type(enabled) is bool,"请核对邮件推送设置")
    primary=",".join(columns)
    fields=primary+",gender,remark,mail_enabled"
    placeholders=",".join(["?"]*(len(keys)+3))
    assignments=",".join(key+"=excluded."+key for key in changed)
    db.execute(f"""insert into {table}({fields}) values({placeholders}) on conflict({primary})
        do update set {assignments}""",
        (*keys,gender,remark.strip(),int(enabled)))


def contacts_with_preferences(db, supplier=None, *, role_contacts=False):
    scope=" where c.supplier=?" if supplier is not None else ""
    join=("supplier_role_contact c left join supplier_role_contact_preference p on c.supplier=p.supplier and c.role=p.role"
          if role_contacts else "contact c left join contact_preference p on c.id=p.contact_id")
    default="case when c.role='环保负责人' then 1 else 0 end" if role_contacts else "1"
    records=rows(db,f"""select c.*,coalesce(p.gender,'') gender,coalesce(p.remark,'') remark,
                        coalesce(p.mail_enabled,{default}) mail_enabled from {join}{scope}
                        order by c.supplier,{"c.role" if role_contacts else "c.id"}""",*([supplier] if supplier is not None else []))
    for record in records:
        record["mail_enabled"]=bool(record["mail_enabled"])
    return records


def save_supplier_contact(db, data, user):
    supplier = user["supplier"]
    require(user["role"]=="supplier" and supplier and data.get("supplier",supplier)==supplier,
            "仅可维护本厂负责人")
    role = data.get("role")
    require(role in SUPPLIER_ROLES, "请选择负责人类型")
    name, email, phone = contact_fields(data)
    previous=one(db,"select name,email,phone from supplier_role_contact where supplier=? and role=?",supplier,role)
    if not previous or (name,email,phone)!=(previous["name"],previous["email"],previous["phone"]):
        db.execute("delete from supplier_contact_check where supplier=?",(supplier,))
    db.execute("""insert into supplier_role_contact(supplier,role,name,email,phone) values(?,?,?,?,?)
                  on conflict(supplier,role) do update set name=excluded.name,email=excluded.email,phone=excluded.phone""",
               (supplier,role,name,email,phone))
    save_contact_preferences(db,data,supplier=supplier,role=role)
    audit(db,user["name"],"维护供应商负责人",{"supplier":supplier,"role":role})
    return {"saved":True}


def attachment_metadata(db, announcements):
    if not announcements:
        return
    by_id = {entry["id"]:entry for entry in announcements}
    for entry in announcements:
        entry["attachments"] = []
    for record in rows(db,"""select announcement_id,sha,filename,byte_size from announcement_attachment
                             order by announcement_id,filename,sha"""):
        announcement = by_id.get(record["announcement_id"])
        if announcement is not None:
            announcement["attachments"].append({"filename":record["filename"],"size":record["byte_size"],
                "url":f"/api/announcements/{record['announcement_id']}/files/{record['sha']}"})


def attachment_uploads(additions, subject):
    require(isinstance(additions,list), f"{subject}附件格式无效")
    total = 0
    for attachment in additions:
        require(isinstance(attachment,dict), f"{subject}附件格式无效")
        filename = attachment.get("filename")
        require(isinstance(filename,str) and 0<len(filename.strip())<=220
                and filename.strip() not in (".","..") and not any(c in "/\\" or unicodedata.category(c).startswith("C") for c in filename),
                f"{subject}附件文件名无效")
        encoded = attachment.get("data")
        require(isinstance(encoded,str) and len(encoded)<=4*((MAX_ATTACHMENT_BYTES+2)//3), f"{subject}每次上传总量限 24 MB")
        try:
            content = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise Problem("附件编码无效") from None
        total += len(content)
        require(total<=MAX_ATTACHMENT_BYTES, f"{subject}每次上传总量限 24 MB")
        yield filename.strip(), hashlib.sha256(content).hexdigest(), content


def update_attachments(db, ident, data):
    for filename, sha, content in attachment_uploads(data.get("new_attachments",[]), "公告"):
        db.execute("""insert into announcement_attachment(announcement_id,sha,filename,byte_size,content)
                      values(?,?,?,?,?) on conflict(announcement_id,sha) do nothing""",
                   (ident,sha,filename,len(content),content))
    remove=data.get("remove_attachments",[])
    require(isinstance(remove,list) and all(isinstance(key,str) and re.fullmatch(r"[0-9a-f]{64}",key) for key in remove),
            "待移除附件无效")
    for key in remove:
        db.execute("delete from announcement_attachment where announcement_id=? and sha=?", (ident,key))


def register_communications(app):
    @app.post("/api/supplier/contact-preference")
    def supplier_contact_preference():
        supplier=g.user["supplier"]
        if g.user["role"]!="supplier" or not supplier:
            return jsonify(error="仅供应商可维护本厂联系人邮件推送"),403
        data=request.get_json()
        require(set(data) in ({"role","mail_enabled"},{"id","mail_enabled"}),"请指定一位联系人和邮件推送状态")
        if "role" in data:
            role=data["role"]
            require(role in SUPPLIER_ROLES and one(g.db,"select 1 from supplier_role_contact where supplier=? and role=?",supplier,role),"负责人未登记")
            save_contact_preferences(g.db,data,supplier=supplier,role=role)
        else:
            ident=data["id"]
            require(type(ident) is int and 0<ident<2**63 and one(g.db,"select 1 from contact where supplier=? and id=?",supplier,ident),"联系人不存在")
            save_contact_preferences(g.db,data,contact_id=ident)
        audit(g.db,g.user["name"],"调整联系人邮件推送",{"supplier":supplier,**data})
        return jsonify(saved=True)

    @app.post("/api/announcements/read")
    def read_announcement():
        if g.user["role"] != "supplier" or not g.user["supplier"]:
            return jsonify(error="仅供应商可确认公告阅读状态"), 403
        data = request.get_json()
        ident, revision = data.get("id"), data.get("revision")
        require(type(ident) is int and 0 < ident < 2**63 and isinstance(revision, str) and len(revision) <= 64,
                "公告信息无效")
        note = one(g.db, "select published_at,updated_at from announcement where id=?", ident)
        deadline = note and announcement_deadline(note["published_at"], announcement_months(g.db))
        if not deadline or deadline <= datetime.now(timezone.utc):
            return jsonify(error="公告已到期或下架"), 404
        if revision != note["updated_at"]:
            return jsonify(error="公告已更新，请刷新后查看"), 409
        g.db.execute("""insert into announcement_receipt(announcement_id,account_name,revision) values(?,?,?)
                        on conflict(account_name,announcement_id) do update set revision=excluded.revision""",
                     (ident, g.user["name"], revision))
        return jsonify(read=True)

    @app.get("/api/announcements/<int:ident>/files/<digest>")
    def announcement_attachment(ident, digest):
        if g.user["role"] not in ("reviewer","reader","supplier"):
            return jsonify(error="仅公司员工和供应商可下载公告附件"),403
        note = one(g.db, "select published_at from announcement where id=?", ident)
        deadline = note and announcement_deadline(note["published_at"], announcement_months(g.db))
        available = note and (deadline > datetime.now(timezone.utc) if deadline else g.user["role"] == "reviewer")
        record = one(g.db, "select filename,content from announcement_attachment where announcement_id=? and sha=?",
                     ident, digest) if available else None
        if not record:
            return jsonify(error="公告附件不存在或未发布"),404
        response=send_file(io.BytesIO(bytes(record["content"])),mimetype="application/octet-stream",
                           as_attachment=True, download_name=record["filename"])
        return response
