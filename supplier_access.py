"""Email-verified supplier activation and password recovery."""
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import time
from contextlib import nullcontext
from urllib.parse import urlencode
from datetime import datetime, timezone

from flask import current_app, g, jsonify, request, session

from core import audit, one, require, rows
from communications import company_directory
from mineral_mail import SUPPLIER_ENTRY
from notification_worker import PLATFORM_NAME, SUPPLIER_PORTAL_URL, SendFailure, SmtpSender, configured_sender, mailbox

CODE_SECONDS = 600
FIRST_INVITE_DAYS = 30
FIRST_INVITE_SECONDS = FIRST_INVITE_DAYS * 24 * 60 * 60
PUBLIC_REQUESTS_PER_HOUR = 16
STAFF_INVITES_PER_HOUR = 120


def mail_line(value):
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(value or "")).split())


def access_notice(db, target, name, purpose, code, key, link_token, *, multiple=False):
    title = "供应商账号验证码"
    operation = "激活账号" if purpose == "activate" else "重置密码"
    tag = "【"+PLATFORM_NAME+"】"
    message_ref = hashlib.sha256(key.encode("ascii")).hexdigest()
    if link_token is None:
        body = f"本次{operation}验证码为 {code}，10 分钟内有效。如非本人操作请忽略。\n{SUPPLIER_PORTAL_URL}"
        return {"kind":title,"subject":tag+title,"recipient":target["email"],"body":body,"ref":message_ref}
    vendor = mail_line(target["company"])
    identifier = mail_line(name)
    has_company = bool(vendor and vendor.casefold() != identifier.casefold())
    title_vendor = f"{vendor} / {identifier}" if has_company else identifier
    addressee = f"{vendor} 负责人" if has_company else "供应商环保负责人"
    fallback = "如需核实，请联系日常对接的麦格米特采购或环保专员。"
    contacts = company_directory(db)
    if purpose != "activate":
        contacts = contacts[:3]
    help_lines = []
    for c in contacts:
        line = "　".join(mail_line(c[field]) for field in ("name","email","phone") if c[field])
        if purpose == "activate" and c.get("component_types"):
            line += "　负责" + c["component_types"]
        help_lines.append(line)
    help_text = "麦格米特环保联系人\n"+"\n".join(help_lines) if any(help_lines) else fallback
    fragment = urlencode({"account":name,"challenge":key,"link_token":link_token,"purpose":purpose})
    if purpose == "activate":
        title = f"请激活供应商账号（{title_vendor}）"
        origin = mail_line(mailbox(os.environ["ENV_SMTP_FROM"]))
        group = ("贵司多个登记邮箱会分别收到本账号的同一份邀请。请由一位负责人完成激活，"
                 "完成后其他邮件中的激活链接随即失效，无需重复操作。\n" if multiple else "")
        body = (f"{addressee}，您好！\n\n"
                f"自2027年1月1日起，麦格米特原环保系统停止使用，环保业务正式切换至「{PLATFORM_NAME}」。"
                "请贵司环保负责人激活账号，后续在新平台接收认证任务、提交资料和更新报告。\n\n"
                f"【供应商登录入口】\n{SUPPLIER_ENTRY}\n登录账号（厂商代码）　{identifier}\n"
                "请认准 megmeet.com 域名。原系统密码无法直接使用。\n\n"
                f"【激活账号】\n{group}请点击以下一次性链接，设置至少 12 位的新密码。链接在 {FIRST_INVITE_DAYS} 天内有效，请勿转发。\n"
                f"{SUPPLIER_ENTRY}#{fragment}\n\n"
                "如链接已过期或无法打开，请从上方供应商入口选择「首次激活」，输入厂商代码，"
                "重新获取验证码，并使用最新邮件中的验证码设置密码。\n\n"
                "【首次登录后】\n请确认环保负责人、业务负责人和环保部门负责人的联系方式，"
                "再到「认证流程 → 待办任务」查看需要办理的事项。"
                "如需新建均质材料，请进入「材料填报 → 创建均质材料」上传 RoHS 测试报告和 MSDS 文件。\n"
                f"认证任务和报告到期提醒将由 {origin} 发出，建议将该邮箱加入白名单，避免漏收。\n\n"
                f"【业务咨询】\n{help_text}\n\n"
                "本邮件由系统自动发送，请勿直接回复。如您并非账号负责人，请勿转发激活链接或验证码，"
                "请联系贵司环保负责人核对登记邮箱。\n深圳麦格米特电气股份有限公司 · 环保合规团队")
        return {"kind":title,"subject":tag+title,"recipient":target["email"],"body":body,"ref":message_ref}
    else:
        title = f"供应商账号密码重置链接（{identifier}）"
        intro = "深圳麦格米特电气股份有限公司已为贵司发送密码重置链接。请由账号负责人设置新密码。"
        validity = "10 分钟"
    body = (f"{addressee}，您好！\n\n厂商代码 {identifier}\n请认准 megmeet.com 域名，供应商平台入口如下\n{SUPPLIER_PORTAL_URL}\n\n{intro}\n\n"
            f"方式一　点开以下一次性链接，设置至少 12 位的新密码。链接在 {validity}内有效。\n"
            f"{SUPPLIER_PORTAL_URL}#{fragment}\n\n"
            f"方式二　如不便点击链接或链接已过期，请在浏览器输入上述平台网址，进入「供应商 → 忘记密码」，填写厂商代码并获取验证码，"
            f"使用最新邮件中的六位验证码设置新密码。本次{operation}验证码为 {code}，10 分钟内有效。\n\n"
            f"\n【核实与联系】\n{help_text}\n\n本邮件由{PLATFORM_NAME}自动发送，请勿直接回复。如您并非负责人，请告知贵司环保负责人从官方入口办理。\n"
            "深圳麦格米特电气股份有限公司 · 环保合规团队")
    return {"kind":title,"subject":tag+title,"recipient":target["email"],"body":body,"ref":message_ref}


class _ActivationOutcome(dict):
    """Per-mailbox statuses plus an in-memory signal to pause the batch."""
    transport = False


def _pause_activation(exc):
    # SmtpSender preserves the underlying response. A temporary relay/recipient
    # refusal or a disconnect during DATA also warrants pausing subsequent sends.
    if exc.transport or exc.uncertain:
        return True
    cause = exc.__cause__
    if isinstance(cause, smtplib.SMTPRecipientsRefused):
        return any(400 <= code < 500 for code, _ in cause.recipients.values())
    return isinstance(cause, smtplib.SMTPResponseException) and 400 <= cause.smtp_code < 500


def deliver_activation(notice, recipients):
    """One supplier's single-use invitation, sent privately to each approved address.

    Never include SMTP errors, tokens or the body in the per-address status.
    """
    outcomes = _ActivationOutcome.fromkeys(recipients, "failed")
    try:
        sender = SmtpSender(os.environ)
        with getattr(sender, "batch_session", nullcontext)():
            for email in outcomes:
                try:
                    sender(dict(notice, recipient=email))
                except SendFailure as exc:
                    outcomes[email] = "uncertain" if exc.uncertain else "failed"
                    if _pause_activation(exc):
                        outcomes.transport = True
                        break
                except Exception:
                    outcomes[email] = "uncertain"
                    outcomes.transport = True
                    break
                else:
                    outcomes[email] = "sent"
    except Exception:
        # Session setup/close failure. Keep all known delivery results.
        outcomes.transport = True
    return outcomes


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
    account = one(db, """select a.credential_version as version, s.email,m.name as company from account a
                          join supplier_master m on m.code=a.supplier and m.active=1
                          left join supplier_recovery_mailbox s on s.supplier=m.code
                          where a.name=? and a.supplier=a.name and a.role='supplier' and a.enabled=1""", name)
    if not account:
        return None
    if not account["email"]:
        primary = one(db, "select email from supplier_role_contact where supplier=? and role='环保负责人'", name)
        account["email"] = primary["email"] if primary else ""
    return account if account["email"] else None


ACTIVATED_ACCOUNTS = """select name from supplier_login_device
    union all select actor as name from audit where action in ('供应商邮箱激活','供应商找回密码')"""


def activation_available(db, name):
    completed = one(db, "select 1 from ("+ACTIVATED_ACCOUNTS+") activated where name=? limit 1", name)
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


def challenge_retry_at(db, owner, peer, peer_limit, now):
    """Single invitations and batches share the same rolling limits."""
    db.execute("delete from supplier_access_challenge where created_at<=? and coalesce(expires_at,created_at+600)<=?",(now-3600,now))
    staff = one(db, """select count(*) as n,min(created_at) as oldest from supplier_access_challenge
                       where peer=? and created_at>?""", peer, now-3600)
    user = one(db, """select count(*) as n,min(created_at) as oldest,max(created_at) as latest
                      from supplier_access_challenge where owner=? and created_at>?""", owner, now-3600)
    return max(staff["oldest"]+3600 if staff["n"]>=peer_limit else 0,
               user["oldest"]+3600 if user["n"]>=5 else 0,
               user["latest"]+60 if user["n"] and user["latest"]>now-60 else 0)


def reserve_challenge(db, name, purpose, invitation, now, owner, peer):
    """Persist only digests. The caller must commit before handing the message to SMTP."""
    key=secrets.token_urlsafe(24)
    code=f"{secrets.randbelow(1_000_000):06d}"
    link_token=secrets.token_urlsafe(32) if invitation else None
    lifetime=FIRST_INVITE_SECONDS if invitation and purpose=="activate" else CODE_SECONDS
    target=recovery_destination(db,name)
    if target and purpose=="activate" and not activation_available(db,name):
        target=None
    dest=protect(target["email"]) if target else ""
    db.execute("""insert into supplier_access_challenge
        (id,owner,purpose,peer,created_at,code_hash,recipient_hash,version,delivered,attempts,expires_at,link_hash)
        values(?,?,?,?,?,?,?,?,0,0,?,?)""",
        (key,owner,purpose,peer,now,protect(key+":"+code),dest,target["version"] if target else 0,
         now+lifetime,protect(key+":link:"+link_token) if invitation else None))
    return key,code,link_token,lifetime,target


def normalize_supplier_name(db, name):
    if not isinstance(name, str):
        return name
    cleaned = name.strip()
    if not cleaned or len(cleaned) > 200 or "\x00" in cleaned:
        return cleaned
    if one(db, "select 1 from account where name=?", cleaned):
        return cleaned
    matches = rows(db, "select name from account where lower(name)=lower(?) and role='supplier' and supplier=name", cleaned)
    return matches[0]["name"] if len(matches) == 1 else cleaned


def activation_recipients(db, name, target):
    recipients = [target["email"]]
    if not activation_available(db, name):
        return recipients
    pending = one(db, "select addresses from supplier_onboarding_pending where supplier=?", name)
    if pending:
        try:
            if json.loads(pending["addresses"]).get("state") == "review":
                return recipients
        except (TypeError, ValueError):
            return recipients
    from onboarding_actions import _entries
    live = _entries(db, [name], reserved=True)[0]
    if live["action"] == "activate" and live["activation_email"].casefold() == target["email"].casefold():
        seen = {target["email"].casefold()}
        for email in live["activation_emails"]:
            if email.casefold() not in seen:
                seen.add(email.casefold())
                recipients.append(email)
    return recipients


def confirm_challenge(db, key, owner, now):
    row = one(db, "select link_hash from supplier_access_challenge where id=? and owner=?", key, owner)
    if not row:
        return False
    if row["link_hash"] is None:
        current = db.execute("""update supplier_access_challenge set delivered=1 where id=? and owner=? and not exists
            (select 1 from supplier_access_challenge where owner=? and link_hash is null and created_at>? and delivered=1)""",
            (key, owner, owner, now))
        if current.rowcount != 1:
            return False
        db.execute("""update supplier_access_challenge set delivered=0
                      where owner=? and id<>? and link_hash is null and created_at<=?""",
                   (owner, key, now))
        return True
    current = db.execute("""update supplier_access_challenge set delivered=1 where id=? and owner=? and not exists
        (select 1 from supplier_access_challenge where owner=? and link_hash is not null and created_at>? and delivered=1)""",
        (key, owner, owner, now))
    if current.rowcount != 1:
        return False
    db.execute("update supplier_access_challenge set delivered=0 where owner=? and id<>? and created_at<=?",
               (owner, key, now))
    return True


def register_supplier_access(app, password_hash, manager, reauthorize):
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
        purpose="activate" if activation_available(g.db,name) else "recover"
        requested=request.get_json().get("purpose")
        require(requested is None or requested==purpose,"账号状态已更新，请刷新后再发送")
        return issue_code(name,purpose,True)

    def issue_code(name,purpose,invitation=False):
        require(isinstance(name,str),"请填写厂商代码并选择用途")
        name = normalize_supplier_name(g.db, name) if not invitation else name
        require(isinstance(name,str) and 0<len(name)<=200 and purpose in ("activate","recover"),"请填写厂商代码并选择用途")
        if not verification_mail_configured():
            return jsonify(error="验证码邮件服务暂未配置，请联系对接的麦米采购或环保专员办理。"),503
        now=int(time.time())
        if invitation:
            peer=protect("invite-employee:"+g.user["name"])
            peer_limit=STAFF_INVITES_PER_HOUR
        else:
            peer=protect("ip:"+str(request.remote_addr))
            peer_limit=PUBLIC_REQUESTS_PER_HOUR
        owner=protect("account:"+name)
        db=g.db
        if challenge_retry_at(db,owner,peer,peer_limit,now):
            return jsonify(error="验证码请求过于频繁，请稍后再试。"),429
        # Reserve the request before mail delivery, without holding the application write lock.
        key,code,link_token,lifetime,target=reserve_challenge(db,name,purpose,invitation,now,owner,peer)
        recipients = activation_recipients(db, name, target) if target else []
        db.commit()
        if target:
            submitting=False
            try:
                notice=access_notice(db,target,name,purpose,code,key,link_token,multiple=len(recipients)>1)
                db.commit()
                if len(recipients)>1:
                    submitting=True
                    outcomes=deliver_activation(notice,recipients)
                    sent_any=any(status=="sent" for status in outcomes.values())
                    uncertain_any=any(status=="uncertain" for status in outcomes.values())
                    if not sent_any:
                        raise SendFailure("activation multi-recipient delivery failed",uncertain=uncertain_any)
                else:
                    sender=SmtpSender(os.environ)
                    submitting=True
                    sender(notice)
            except Exception as exc:
                # Return the same public response for every mailbox. Only operational metadata is logged.
                current_app.logger.warning("Supplier verification mail delivery failed (%s)",type(exc).__name__)
                if invitation:
                    if submitting and (not isinstance(exc,SendFailure) or exc.uncertain):
                        return jsonify(error="邮件发送结果暂未确认，请先核实投递记录，再决定是否重发。"),503
                    db.rollback()
                    db.execute("begin immediate")
                    db.execute("delete from supplier_access_challenge where id=? and delivered=0",(key,))
                    db.commit()
                    return jsonify(error="邮件通道未成功投递，请核对通道和登记邮箱后重试。"),503
            else:
                db.execute("begin immediate")
                confirm_challenge(db,key,owner,now)
                if invitation:
                    audit(db,g.user["name"],"发送供应商密码设置链接",{"supplier":name,"purpose":purpose})
                    return jsonify(sent=True,purpose=purpose,expires_in=lifetime)
        return jsonify(challenge=key,message="如厂商代码已启用且有登记邮箱，验证码会发至该邮箱，10 分钟内有效。")

    @app.post("/api/supplier-access/verify")
    def supplier_verify_code():
        data=request.get_json()
        name,key,code=data.get("name"),data.get("challenge"),data.get("code")
        link_token=data.get("link_token")
        if isinstance(name,str):
            name=normalize_supplier_name(g.db,name)
        require(isinstance(name,str) and 0<len(name)<=200 and isinstance(key,str) and len(key)<=100
                and ((isinstance(code,str) and re.fullmatch(r"[0-9]{6}",code) and link_token is None)
                     or (isinstance(link_token,str) and re.fullmatch(r"[A-Za-z0-9_-]{43}",link_token) and not code)),
                "请输入厂商代码和六位验证码，或重新打开邮件中的完整链接")
        db=g.db
        def valid_challenge(challenge):
            target=recovery_destination(db,name)
            if not (challenge and challenge["delivered"] and challenge["attempts"]<5 and
                    challenge["owner"]==protect("account:"+name) and
                    target and challenge["version"]==target["version"] and challenge["recipient_hash"]==protect(target["email"])
                    and (challenge["purpose"]!="activate" or activation_available(db,name))):
                return False
            if link_token:
                return (challenge["link_hash"] and challenge["expires_at"] and challenge["expires_at"]>time.time()
                        and hmac.compare_digest(challenge["link_hash"],protect(key+":link:"+link_token)))
            return (challenge["created_at"]+CODE_SECONDS>time.time()
                    and hmac.compare_digest(challenge["code_hash"],protect(key+":"+code)))

        challenge=one(db,"select * from supplier_access_challenge where id=?",key)
        invalid_msg = ("激活或设密链接无效或已过期，请点击“改用邮箱验证码”重新获取验证码，或联系对接人员重发链接。"
                       if link_token else "验证码无效或已过期，请核对或重新获取。")
        if not valid_challenge(challenge):
            if challenge:
                db.execute("update supplier_access_challenge set attempts=attempts+1 where id=?",(key,))
                db.commit()
            return jsonify(error=invalid_msg),400
        # No changes have been made. Release the shared writer lock for the
        # costly hash, then revalidate under lock before consuming the proof.
        db.rollback()
        salt,digest=password_hash(data.get("password"))
        db.execute("begin immediate")
        current=one(db,"select * from supplier_access_challenge where id=?",key)
        if not valid_challenge(current) or any(current[k]!=challenge[k] for k in ("version","recipient_hash","purpose")):
            return jsonify(error=invalid_msg),400
        from onboarding_actions import apply_pending
        first_setup=apply_pending(db,name)
        db.execute("update account set salt=?,digest=?,credential_version=credential_version+1 where name=?",(salt,digest,name))
        updated_supplier_password(db,name)
        if challenge["purpose"]=="activate" or first_setup:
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
        name,supplier=g.user["name"],g.user["supplier"]
        row=one(g.db,"select salt,digest from account where name=?",name)
        g.db.rollback()
        require(hmac.compare_digest(bytes(row["digest"]),hashlib.pbkdf2_hmac("sha256",old.encode(),bytes(row["salt"]),310000)),
                "当前密码错误")
        salt,digest=password_hash(new)
        g.db.execute("begin immediate")
        refusal=reauthorize()
        if refusal is not None:
            return refusal
        if (g.user["role"]!="supplier" or g.user["name"]!=name or g.user["supplier"]!=supplier
                or not one(g.db,"select 1 as present from account where name=? and salt=? and digest=?",
                           name,row["salt"],row["digest"])):
            return jsonify(error="账号状态已更新，请重新登录"),401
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
