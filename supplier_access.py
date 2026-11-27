"""Email-verified supplier activation and password recovery."""
import hashlib
import hmac
import os
import re
import secrets
import time
from urllib.parse import urlencode
from datetime import datetime, timezone

from flask import current_app, g, jsonify, request, session

from core import audit, one, require, rows
from notification_worker import SmtpSender, configured_sender, mailbox


def verification_mail_configured():
    try:
        return configured_sender(os.environ) is not None
    except ValueError:
        return False


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def protect(value):
    return hmac.new(current_app.secret_key, value.encode(), hashlib.sha256).hexdigest()


def recovery_destination(db, name):
    account = one(db, """select a.credential_version as version, s.email from account a
                          join supplier_master m on m.code=a.supplier and m.active=1
                          left join supplier_recovery_mailbox s on s.supplier=m.code
                          where a.name=? and a.supplier=a.name and a.role='supplier' and a.enabled=1""", name)
    if not account:
        return None
    if not account["email"]:
        primary = one(db, "select email from supplier_role_contact where supplier=? and role='环保负责人'", name)
        account["email"] = primary["email"] if primary else ""
    return account if account["email"] else None


def activation_available(db, name):
    completed = one(db, """select 1 from supplier_login_device where name=?
        union all select 1 from audit where actor=? and action in ('供应商邮箱激活','供应商找回密码') limit 1""", name, name)
    return not completed


def manage_recovery_mailbox(db, name, email):
    if email is None:
        return
    require(isinstance(email,str) and len(email)<=254,"请填写有效的登记邮箱")
    email=email.strip()
    if email:
        db.execute("""insert into supplier_recovery_mailbox(supplier,email) values(?,?)
                      on conflict(supplier) do update set email=excluded.email""", (name,mailbox(email)))
    else:
        db.execute("delete from supplier_recovery_mailbox where supplier=?", (name,))


def record_device(db, name):
    db.execute("insert into supplier_login_device(id,name,at_time,peer,device) values(?,?,?,?,?)",
               (secrets.token_hex(12),name,timestamp(),request.remote_addr or "",request.user_agent.string[:300]))
    db.execute("""delete from supplier_login_device where name=? and id not in
                  (select id from supplier_login_device where name=? order by at_time desc,id desc limit 30)""",(name,name))


def updated_supplier_password(db,name):
    db.execute("""insert into supplier_password_policy(name,changed_at) values(?,?)
                  on conflict(name) do update set changed_at=excluded.changed_at""",(name,int(time.time())))


def register_supplier_access(app, password_hash, manager):
    @app.post("/api/supplier-access/request-code")
    def supplier_request_code():
        data=request.get_json()
        name,purpose=data.get("name"),data.get("purpose")
        return issue_code(name,purpose)

    @app.post("/api/admin/supplier-invite")
    def supplier_invite():
        if not manager():
            return jsonify(error="需要供应商账号管理权限"),403
        name=request.get_json().get("supplier")
        require(isinstance(name,str) and recovery_destination(g.db,name),"请先启用账号并登记收件邮箱")
        return issue_code(name,"activate" if activation_available(g.db,name) else "recover",True)

    def issue_code(name,purpose,invitation=False):
        require(isinstance(name,str) and 0<len(name)<=200 and purpose in ("activate","recover"),"请填写厂商代码并选择用途")
        if not verification_mail_configured():
            return jsonify(error="验证码邮件服务暂未配置，请联系对接的麦米采购或环保专员办理。"),503
        now=int(time.time())
        peer=protect("ip:"+str(request.remote_addr))
        owner=protect("account:"+name)
        db=g.db
        db.execute("delete from supplier_access_challenge where created_at<=?",(now-3600,))
        if (one(db,"select count(*) as n from supplier_access_challenge where peer=?",peer)["n"]>=16 or
                one(db,"select count(*) as n from supplier_access_challenge where owner=?",owner)["n"]>=5 or
                one(db,"select 1 from supplier_access_challenge where owner=? and created_at>?",owner,now-60)):
            return jsonify(error="验证码请求过于频繁，请稍后再试。"),429
        # Reserve the request before mail delivery, without holding the application write lock.
        key=secrets.token_urlsafe(24)
        code=f"{secrets.randbelow(1_000_000):06d}"
        target=recovery_destination(db,name)
        if target and purpose=="activate" and not activation_available(db,name):
            target=None
        dest=protect(target["email"]) if target else ""
        db.execute("""insert into supplier_access_challenge
            (id,owner,purpose,peer,created_at,code_hash,recipient_hash,version,delivered,attempts)
            values(?,?,?,?,?,?,?,?,0,0)""",
            (key,owner,purpose,peer,now,protect(key+":"+code),dest,target["version"] if target else 0))
        db.commit()
        if target:
            try:
                body=f"本次{'激活账号' if purpose=='activate' else '重置密码'}验证码为 {code}，10 分钟内有效。如非本人操作请忽略。"
                if invitation:
                    fragment=urlencode({"account":name,"challenge":key,"code":code,"purpose":purpose})
                    body+="\n请打开一次性链接设置密码：https://gas.megmeet.com/#"+fragment
                SmtpSender(os.environ)({"recipient":target["email"],"kind":"供应商账号验证码","ref":key,
                    "body":body})
            except Exception as exc:
                # Return the same public response for every mailbox. Only operational metadata is logged.
                current_app.logger.warning("Supplier verification mail delivery failed (%s)",type(exc).__name__)
                if invitation:
                    return jsonify(error="邮件通道未成功投递，请核对通道和登记邮箱后重试。"),503
            else:
                db.execute("begin immediate")
                db.execute("update supplier_access_challenge set delivered=1 where id=?",(key,))
                db.execute("update supplier_access_challenge set delivered=0 where owner=? and id<>? and created_at<=?",
                           (owner,key,now))
                if invitation:
                    audit(db,g.user["name"],"发送供应商密码设置链接",{"supplier":name,"purpose":purpose})
                    return jsonify(sent=True)
        return jsonify(challenge=key,message="如厂商代码已启用且有登记邮箱，验证码会发至该邮箱，10 分钟内有效。")

    @app.post("/api/supplier-access/verify")
    def supplier_verify_code():
        data=request.get_json()
        name,key,code=data.get("name"),data.get("challenge"),data.get("code")
        require(isinstance(name,str) and 0<len(name)<=200 and isinstance(key,str) and len(key)<=100
                and isinstance(code,str) and re.fullmatch(r"[0-9]{6}",code),"请填写厂商代码及六位验证码")
        db=g.db
        challenge=one(db,"select * from supplier_access_challenge where id=?",key)
        target=recovery_destination(db,name)
        valid=(challenge and challenge["delivered"] and challenge["attempts"]<5 and
               challenge["created_at"]+600>time.time() and challenge["owner"]==protect("account:"+name) and
               target and challenge["version"]==target["version"] and challenge["recipient_hash"]==protect(target["email"])
               and (challenge["purpose"]!="activate" or activation_available(db,name)))
        if not valid or not hmac.compare_digest(challenge["code_hash"],protect(key+":"+code)):
            if challenge:
                db.execute("update supplier_access_challenge set attempts=attempts+1 where id=?",(key,))
                db.commit()
            return jsonify(error="验证码无效或已过期，请核对或重新获取。"),400
        salt,digest=password_hash(data.get("password"))
        db.execute("update account set salt=?,digest=?,credential_version=credential_version+1 where name=?",(salt,digest,name))
        updated_supplier_password(db,name)
        if challenge["purpose"]=="activate":
            db.execute("update supplier_password_policy set first_contacts=1 where name=?",(name,))
        db.execute("update supplier_access_challenge set delivered=0 where owner=?",(challenge["owner"],))
        db.execute("delete from auth_session where name=?", (name,))
        db.execute("delete from supplier_password_attempt where owner=?", (protect("account:"+name),))
        audit(db,name,"供应商邮箱激活" if challenge["purpose"]=="activate" else "供应商找回密码",{"supplier":name})
        return jsonify(saved=True)

    @app.post("/api/supplier/change-password")
    def supplier_change_password():
        if g.user["role"]!="supplier":
            return jsonify(error="仅供应商可修改本账号密码"),403
        data=request.get_json()
        old,new=data.get("current"),data.get("password")
        require(isinstance(old,str) and 0<len(old)<=1024 and old!=new,"请填写当前密码，并设置不同的新密码")
        name=g.user["name"]
        row=one(g.db,"select salt,digest from account where name=?",name)
        require(hmac.compare_digest(bytes(row["digest"]),hashlib.pbkdf2_hmac("sha256",old.encode(),bytes(row["salt"]),310000)),
                "当前密码错误")
        salt,digest=password_hash(new)
        g.db.execute("update account set salt=?,digest=?,credential_version=credential_version+1 where name=?",(salt,digest,name))
        updated_supplier_password(g.db,name)
        g.db.execute("delete from auth_session where name=?",(name,))
        session.clear()
        audit(g.db,name,"供应商修改密码",{"supplier":g.user["supplier"]})
        return jsonify(saved=True)

    @app.get("/api/supplier/login-devices")
    def supplier_login_devices():
        if g.user["role"]!="supplier":
            return jsonify(error="仅供应商可查看本账号设备"),403
        return jsonify(records=rows(g.db,"select at_time,peer,device from supplier_login_device where name=? order by at_time desc,id desc limit 30",g.user["name"]))
