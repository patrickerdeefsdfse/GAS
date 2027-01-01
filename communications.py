"""Supplier-facing contact directory and downloadable announcement attachments."""
import base64
import binascii
from calendar import monthrange
from collections import Counter
from datetime import datetime, timezone
import hashlib
import io
import re
import unicodedata
from uuid import uuid4

from flask import g, jsonify, request, send_file

from core import Problem, audit, one, require, rows
from zoneinfo import ZoneInfo


SUPPLIER_ROLES = ("环保负责人", "业务负责人", "公司负责人")
MAX_ATTACHMENT_BYTES = 24 * 1024 * 1024
SHANGHAI = ZoneInfo("Asia/Shanghai")

# Public-facing summaries supplied by the environmental team. Detailed review
# assignments still come from rd_category. Directory order is not an identity.
_COMPONENT_TYPES = {
    "彭迪凯": "定制件、配套件、线路板、包装辅材",
    "张勤": "被动件、绝缘材料、化工辅料",
    "刘敏": "半导体、线缆连接器、低压电器",
    "皮丹": "磁性件、结构件、机加件、导热材料",
}


def company_directory(db):
    contacts = rows(db, "select id,name,email,phone from company_contact_directory order by id")
    counts = Counter(c["name"].strip() for c in contacts)
    for contact in contacts:
        name = contact["name"].strip()
        if counts[name] == 1 and name in _COMPONENT_TYPES:
            contact["component_types"] = _COMPONENT_TYPES[name]
    return contacts


def announcement_months(db):
    entry = one(db, "select months from announcement_retention where id=1")
    return entry["months"] if entry else 6


def announcement_deadline(published_at, months):
    if not published_at:
        return None
    published = datetime.fromisoformat(published_at).astimezone(SHANGHAI)
    year, month = divmod(published.year * 12 + published.month - 1 + months, 12)
    return published.replace(year=year, month=month + 1, day=min(published.day, monthrange(year, month + 1)[1]))


def announcement_mail_key(ident, withdrawals):
    # Initial publications keep the historical key. An explicit republish
    # must neither reactivate prior recipients nor reuse a delivered row.
    return f"{ident}:{withdrawals}" if withdrawals else str(ident)


def queue_new_announcement(db, ident):
    # Snapshot enabled business recipients at publication. Contacts can opt out before delivery.
    withdrawals=one(db,"select count(*) n from announcement_archive where announcement_id=? and reason='撤下'",ident)["n"]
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
        on conflict(kind,ref,recipient) do nothing""", (announcement_mail_key(ident,withdrawals),))


def save_announcement_retention(db, data, actor):
    months = data.get("months")
    require(type(months) is int and 1 <= months <= 36, "公告保留期须为 1 至 36 个月")
    # Seal anything already expired before extending the window. Also apply a
    # shortened window in this transaction, even between two worker cycles.
    now = datetime.now(timezone.utc)
    expire_announcements(db, now)
    db.execute("""insert into announcement_retention(id,months) values(1,?)
                  on conflict(id) do update set months=excluded.months""", (months,))
    expire_announcements(db, now)
    audit(db, actor, "设置公告保留期", {"months": months})
    return {"months": months}


def archive_announcement(db, ident, reason, actor, now):
    """Capture the published version before any change, in the caller's transaction."""
    key = uuid4().hex
    inserted = db.execute("""insert into announcement_archive
          (id,announcement_id,revision,title,content,author,published_at,archived_at,archived_by,reason)
          select ?,id,updated_at,title,content,author,published_at,?,?,?
          from announcement where id=? and published_at is not null""",
          (key,now.astimezone(timezone.utc).isoformat(),actor,reason,ident))
    require(inserted.rowcount==1, "公告已变化，请刷新列表")
    db.execute("""insert into announcement_archive_blob(sha,content)
        select sha,content from announcement_attachment where announcement_id=?
        on conflict(sha) do nothing""",(ident,))
    db.execute("""insert into announcement_archive_attachment(archive_id,sha,filename,byte_size)
        select ?,sha,filename,byte_size from announcement_attachment where announcement_id=?""",(key,ident))
    db.execute("""insert into announcement_archive_receipt(archive_id,account_name)
        select ?,r.account_name from announcement_receipt r join announcement a on a.id=r.announcement_id
        where a.id=? and r.revision=a.updated_at""",(key,ident))
    if reason in ("到期","撤下"):
        db.execute("""update notice set status='已失效' where kind='新公告'
                      and (ref like ? or ref like ?) and status in ('待投递','待重试')""",
                   (str(ident)+"@%",str(ident)+":%@%"))


def expire_announcements(db, now):
    months = announcement_months(db)
    candidates = rows(db, """select id,published_at from announcement
                              where published_at is not null order by published_at,id""")
    for note in candidates:
        if announcement_deadline(note["published_at"], months) <= now:
            archive_announcement(db,note["id"],"到期","system",now)
            # Keep the original and receipts. Existing download/notification
            # paths require a publication date and cannot revive this version.
            db.execute("update announcement set published_at=null where id=?", (note["id"],))


def supplier_phone_valid(phone):
    """Validate structure only. Keep the entered formatting for display and dialing."""
    phone = unicodedata.normalize("NFKC", phone).strip()
    phone = re.sub(r"[–—−]", "-", phone)
    main = re.sub(r" *(?:转(?:分机)?|分机|ext(?:ension)?\.?|x|#) *[:.]? *[0-9]{1,6}$", "", phone, flags=re.I)
    if main == phone:
        main = re.sub(r" *\([0-9]{1,6}\)$", "", main)
    # A trailing group may be an extension on an area-code landline.
    if main == phone:
        main = re.sub(r"^((?:\(?(?:\+|00)?86\)?[ -]?)?\(?0?[1-9][0-9]{1,2}\)?[ -](?:[0-9]{7,8}|[0-9]{3,4}-[0-9]{4}))-[0-9]{1,6}$", r"\1", main)
    if not re.fullmatch(r"\+?[0-9(][0-9()+ .-]*[0-9]", main):
        return False
    if "(" in main or ")" in main:
        if not re.fullmatch(r"[^()]*\(\+?[0-9]{1,5}\)[^()]+", main):
            return False
    if re.search(r"[-.] *[-.]", main):
        return False
    number = re.sub(r"[() .-]", "", main)
    if "+" in number[1:]:
        return False
    international = number.startswith(("+", "00"))
    if international:
        number = number[1:] if number[0] == "+" else number[2:]
        if not re.fullmatch(r"[1-9][0-9]{6,14}", number):
            return False
        if not number.startswith("86"):
            return len(set(number)) > 1
    china_code = number.startswith("86") and (international or len(number) > 11)
    if china_code:
        number = number[2:]
    if re.fullmatch(r"1[3-9][0-9]{9}", number):
        return True
    if not china_code and re.fullmatch(r"[48]00[0-9]{7}", number):
        return len(set(number[3:])) > 1
    if not china_code and re.fullmatch(r"[2-9][0-9]{6,7}", number):
        return len(set(number)) > 1
    if not china_code and not number.startswith("0"):
        return False
    return bool(re.fullmatch(r"0?(?:10|[2-9][0-9]{1,2})[0-9]{7,8}", number))


def supplier_email_valid(email):
    local, _, host = email.partition("@")
    if not (0 < len(local) <= 64 and all(re.fullmatch(r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+", part)
                                        for part in local.split("."))):
        return False
    labels = host.split(".")
    return (len(labels) >= 2 and all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", part)
                                    for part in labels)
            and bool(re.fullmatch(r"[a-z]{2,63}|xn--[a-z0-9-]+", labels[-1], re.I)))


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
    if phone_required:
        require(supplier_phone_valid(values[2]), "请填写有效的手机号或座机号码，国际号码请加国家区号。")
        require(supplier_email_valid(values[1]), "邮箱格式无效")
    else:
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


def register_communications(app, may_view_archive):
    @app.get("/api/admin/announcement-archive")
    def announcement_archive():
        if not may_view_archive():
            return jsonify(error="仅管理员可查阅归档公告"),403
        raw=request.args.get("page","1")
        require(re.fullmatch("[1-9][0-9]{0,7}",raw),"页码无效")
        page=int(raw)
        total=one(g.db,"select count(*) n from announcement_archive")["n"]
        entries=rows(g.db,"""select id,announcement_id,title,content,revision,published_at,
                 archived_at,reason,(select count(*) from announcement_archive_receipt r
                 where r.archive_id=a.id) read_count
                 from announcement_archive a order by archived_at desc,id desc limit 10 offset ?""",(page-1)*10)
        indexed={entry["id"]:entry for entry in entries}
        for entry in entries:
            entry["attachments"]=[]
        if indexed:
            marks=",".join("?" for _ in indexed)
            for item in rows(g.db,f"""select archive_id,sha,filename,byte_size from announcement_archive_attachment
                            where archive_id in ({marks}) order by filename,sha""",*indexed):
                key=item["archive_id"]
                indexed[key]["attachments"].append(dict(filename=item["filename"],size=item["byte_size"],
                    url=f"/api/admin/announcement-archive/{key}/files/{item['sha']}"))
        return jsonify(rows=entries,total=total,page=page)

    @app.get("/api/admin/announcement-archive/<key>/files/<digest>")
    def announcement_archive_attachment(key,digest):
        if not may_view_archive():
            return jsonify(error="仅管理员可下载归档附件"),403
        item=one(g.db,"""select f.filename,f.byte_size,b.content from announcement_archive_attachment f
            join announcement_archive_blob b on b.sha=f.sha where f.archive_id=? and f.sha=?""",key,digest)
        if not item:
            return jsonify(error="归档附件不存在"),404
        data=bytes(item["content"])
        require(len(data)==item["byte_size"] and hashlib.sha256(data).hexdigest()==digest,"归档附件校验失败，请联系管理员")
        return send_file(io.BytesIO(data),mimetype="application/octet-stream",
                         as_attachment=True,download_name=item["filename"])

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
