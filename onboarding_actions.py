"""Approved supplier roster: read-only preview and one confirmed action per supplier.

The batch worker owns transactions. In particular it must commit the reservation
and private revised_row before calling deliver(), which never opens the database.
"""
from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
import time

import supplier_access as access
from communications import supplier_email_valid
from core import audit, registered_mail_contacts_for, js, one, require, rows
from supplier_onboarding import _parts, _status, STATES


def _fingerprint(value):
    return hashlib.sha256(js(value).encode()).hexdigest()


def _address_owners(db, wanted):
    """Even a one-company preview must detect sharing with other suppliers."""
    owners = defaultdict(set)
    for r in rows(db, "select code,emails from supplier_onboarding_reference"):
        for address in _parts(r["emails"]):
            if address.casefold() in wanted:
                owners[address.casefold()].add(r["code"])
    sql = """select supplier,email from (
        select supplier,email from contact
        union all select supplier,email from supplier_role_contact
        union all select supplier,email from supplier_recovery_mailbox
        union all select supplier,email from supplier_reference_contact
        union all select supplier,email from supplier_directory_supplement
        union all select '',contact_value from supplier_directory_conflict where field='email'
    ) sources"""
    params = ()
    if len(wanted) <= 400:
        params = tuple(wanted)
        sql += " where lower(trim(email)) in (" + ",".join("?" for _ in params) + ")"
    for r in rows(db, sql, *params) if wanted else ():
        email = (r["email"] or "").strip().casefold()
        if email in wanted:
            owners[email].add(r["supplier"] or "")
    return owners


def _account_key(r):
    if r["account_version"] is None:
        return None
    return _fingerprint([r["code"], r["account_version"], bytes(r["salt"]).hex()])


def _approved_fields(entry):
    # Sharing annotations and order may change if another vendor adds the same
    # email. The primary, actual address sets, account and opt-ins must not.
    return {key: sorted(value) if isinstance(value, list) else value for key,value in entry.items()
            if key not in ("shared_emails", "reason", "pending")}


def _legacy_defaults(db, roster, existing, reserved):
    """Distinguish placeholders imported with mail off from an actual opt-out."""
    codes = [r["code"] for r in roster if (reserved or r["account_version"] is None)
             and any(not c["enabled"] for c in existing.get(r["code"], ()))]
    if not codes:
        return {}
    disabled_ids, disabled_emails = set(), set()
    for change in rows(db, """select actor,action,detail from audit
                              where action in ('调整联系人邮件推送','contact','remove_contact')"""):
        try:
            d = json.loads(change["detail"])
        except (TypeError, ValueError):
            continue
        if not isinstance(d, dict) or (change["action"] != "remove_contact"
                                      and d.get("mail_enabled") not in (False, 0, "0", "false")):
            continue
        if d.get("id") is not None:
            disabled_ids.add(str(d["id"]))
        if d.get("email"):
            disabled_emails.add((d.get("supplier") or change["actor"], str(d["email"]).strip().casefold()))
    candidates = defaultdict(list)
    for start in range(0, len(codes), 400):
        part = codes[start:start+400]
        marks = ",".join("?" for _ in part)
        for c in rows(db, f"""select c.supplier,c.id,c.name,c.email,c.phone,p.gender
            from contact c join contact_preference p on p.contact_id=c.id
            where c.supplier in ({marks}) and c.job='供应商联系人' and p.mail_enabled=0 and p.remark=''
            and not exists(select 1 from supplier_role_contact rc where rc.supplier=c.supplier
                           and lower(trim(rc.email))=lower(trim(c.email)))
            and not exists(select 1 from contact dc where dc.supplier=c.supplier and dc.id<>c.id
                           and lower(trim(dc.email))=lower(trim(c.email)))""", *part):
            key = (c["supplier"], (c["email"] or "").strip().casefold())
            if str(c["id"]) not in disabled_ids and key not in disabled_emails:
                candidates[key].append(c)
    return {key:items[0] for key,items in candidates.items() if len(items)==1}


def _entry(r, owners, existing, defaults, reserved=False, approved_primary=None):
    code = r["code"]
    entry = dict(line=r["source_row"], supplier=code, name=r["company"], multiple=True,
                 activation_email="", activation_emails=[], business_emails=[],
                 shared_emails=[], reactivate_emails=[], action="skip",
                 source_pending="信息来源待核" in json.loads(r["findings"]))
    def skip(reason):
        return dict(entry, reason=reason)

    state = _status(r)
    if state != "matched":
        return skip(STATES[state])
    if r["alias"] or r["account_version"] is not None and (
            r["role"] != "supplier" or r["supplier"] != code):
        return skip("厂商编号与已有账号不一致，请核实")
    active = r["account_version"] is not None
    if active and not r["enabled"]:
        return skip("账号已停用")
    if active:
        if not r["activated"] and not reserved:
            return skip("已有待激活账号，不重复邀请")
        if reserved and r["activated"]:
            return skip("账号已激活")
    elif reserved or r["pending"] or r["activated"]:
        return skip("存在历史账号或待处理邀请，请先核实")
    registered = {c["email"].strip().casefold(): bool(c["enabled"]) for c in existing}
    if active and not reserved and registered and not any(registered.values()):
        return skip("已有业务邮箱全部关闭，保留原设置")
    eligible = {}
    for address in _parts(r["emails"]):
        key = address.casefold()
        if (len(address) <= 254 and supplier_email_valid(address) and code in owners[key]
                and (registered.get(key, True) or (code,key) in defaults)):
            eligible.setdefault(key, address)
    if not eligible:
        return skip("没有可用邮箱，请核实格式或停收设置")
    # Only an address explicitly listed for this company can be selected.
    # Other sources classify shared mailboxes, never supply a new destination.
    selected = sorted(eligible.values(), key=lambda email: owners[email.casefold()] != {code})
    original = r["recovery"] or r["primary_email"] or approved_primary
    if original and (not active or reserved):
        if not supplier_email_valid(original) or original.casefold() not in eligible:
            return skip("原登记邮箱与名单不符或已停收，请核实")
        selected = [original] + [v for v in selected if v.casefold() != original.casefold()]
    additions = [email for email in selected if not registered.get(email.casefold())]
    if active and not reserved:
        if not additions:
            return skip("已有业务邮箱，未重复添加")
        entry.update(action="contacts", reason="仅补充业务邮箱，不发送激活邮件")
    else:
        entry.update(action="activate", activation_email=selected[0], activation_emails=selected,
                     reason=f"向 {len(selected)} 个邮箱分别发送同一份激活邀请，任一完成即可")
    entry["business_emails"] = additions
    entry["reactivate_emails"] = [v for v in additions if (code,v.casefold()) in defaults]
    reactivated = [defaults[code,v.casefold()] for v in entry["reactivate_emails"]]
    if reactivated:
        entry["reason"] += f"。确认后将在激活时启用 {len(reactivated)} 个历史默认关闭的邮箱"
        entry["reactivate_ids"] = [v["id"] for v in reactivated]
    used = entry["activation_emails"] or additions
    entry["shared_emails"] = [v for v in used if owners[v.casefold()] != {code}]
    if entry["shared_emails"]:
        entry["reason"] += "。含多家供应商共用邮箱，按供应商分别处理"
    if entry["source_pending"]:
        entry["reason"] += "。联系方式来源待核实"
    entry["signature"] = _fingerprint([_approved_fields(entry), r["batch"], r["emails"],
                                      sorted(reactivated,key=lambda v:v["id"]),
                                      _account_key(r) if active and not reserved else None])
    return entry


def _entries(db, codes, reserved=False, approved_primary=None):
    selected = set(codes or ())
    sql = f"""select r.*, m.name as master,m.active,g.frozen,
        a.credential_version as account_version,a.salt,a.enabled,a.role,a.supplier,
        exists(select 1 from account b where b.supplier=r.code and b.name<>r.code) as alias,
        p.signature as pending,s.email as recovery,c.email as primary_email,used.name as activated
        from supplier_onboarding_reference r
        left join supplier_master m on m.code=r.code and m.source in ('ERP','业务补录')
        left join gate g on g.supplier=r.code
        left join account a on a.name=r.code
        left join (select distinct name from ({access.ACTIVATED_ACCOUNTS}) activity) used on used.name=r.code
        left join supplier_onboarding_pending p on p.supplier=r.code
        left join supplier_recovery_mailbox s on s.supplier=r.code
        left join supplier_role_contact c on c.supplier=r.code and c.role='环保负责人'"""
    params = ()
    if len(selected) == 1:
        sql += " where r.code=?"
        params = tuple(selected)
    roster = [r for r in rows(db, sql+" order by r.source_row", *params)
              if not selected or r["code"] in selected]
    owners = _address_owners(db, {v.casefold() for r in roster for v in _parts(r["emails"])})
    existing = {}
    names = [r["code"] for r in roster]
    for i in range(0, len(names), 400):
        existing.update(registered_mail_contacts_for(db, names[i:i+400]))
    defaults = _legacy_defaults(db, roster, existing, reserved)
    result = [_entry(r, owners, existing.get(r["code"], ()), defaults, reserved, approved_primary) for r in roster]
    unmatched = sorted(selected.difference(names))
    first_extra = max((r["source_row"] for r in roster), default=1)+1
    for index, code in enumerate(unmatched, first_extra):
        result.append(dict(line=index, supplier=code, name="", action="skip", reason="不在需通知的供应商名单中",
                           activation_email="", activation_emails=[], business_emails=[], shared_emails=[], multiple=True,
                           source_pending=False, reactivate_emails=[]))
    return result


def _renewal(db, code):
    """Only explicitly named existing accounts with a registered destination and no live invitation."""
    row = _entries(db, [code], reserved=True)[0]
    if row["action"] != "activate":
        return row
    owner = access.protect("account:"+code)
    target = access.recovery_destination(db, code)
    if (not target or target["email"] != row["activation_email"] or _pending(db, code)
            or one(db, """select 1 from supplier_access_challenge where owner=?
                      and coalesce(expires_at,created_at+600)>?""", owner, int(time.time()))):
        return dict(row, action="skip", reason="已有有效邀请、正在办理或登记邮箱变化，不重复发送")
    return dict(row, renewal=_credential_key(db, code), reason="已有账号，重新邀请 · "+row["reason"])


def plan(db, codes=None, multiple=True, *, renew_inactive=False):
    """Only a scoped, reviewed renewal job may revisit unactivated accounts."""
    if renew_inactive:
        require(codes and len(codes)<=100, "请指定需重新邀请的供应商")
        return [_renewal(db, code) for code in dict.fromkeys(codes)]
    return _entries(db, codes)


def _append(db, row, actor):
    addresses = row["business_emails"]
    code = row["supplier"]
    reactivate = row["reactivate_emails"]
    for ident in row.get("reactivate_ids", ()):
        changed = db.execute("""update contact_preference set mail_enabled=1
            where contact_id=? and mail_enabled=0 and remark='' and exists(
                select 1 from contact where id=? and supplier=? and job='供应商联系人')""", (ident,ident,code))
        require(changed.rowcount == 1, "联系人推送设置已变化，请重新核实")
    additions = [v for v in addresses if v not in reactivate]
    if additions:
        db.executemany("""insert into contact(supplier,name,job,email,phone)
                          values(?,'','环保业务收件人',?,'')""", [(code, v) for v in additions])
    if addresses:
        db.execute("delete from supplier_contact_check where supplier=?", (code,))
        audit(db, actor, "批量补充供应商业务邮箱", {"supplier":code, "count":len(addresses),
                                                   "reactivated":len(reactivate)})


def _credential_key(db, code):
    r = one(db, """select name as code,salt,credential_version as account_version from account
                   where name=? and enabled=1 and role='supplier' and supplier=name""", code)
    return _account_key(r) if r else None


def _pending(db, code):
    return one(db, "select * from supplier_onboarding_pending where supplier=?", code)


def _matches(db, row, pending, actor):
    code = row["supplier"]
    return (pending and pending["actor"] == actor and
            pending["signature"] == row.get("pending") ==
            _fingerprint([actor, row["signature"], _credential_key(db, code)]) and
            (access.recovery_destination(db, code) or {}).get("email") == row["activation_email"])


def apply_pending(db, name):
    """Called only on verified first password setup, before credential_version changes."""
    pending = _pending(db, name)
    if not pending:
        return False
    data = json.loads(pending["addresses"])
    if data.get("state") not in ("sent", "retry"):
        return False
    actor = pending["actor"]
    live = _entries(db, [name], reserved=True)[0]
    live["pending"] = pending["signature"]
    if live["action"] == "activate" and _matches(db, live, pending, actor):
        _append(db, live, actor)
        db.execute("delete from supplier_onboarding_pending where supplier=?", (name,))
    else:
        # Keep fallback mail disabled until an employee confirms the changed addresses.
        data["state"] = "review"
        db.execute("update supplier_onboarding_pending set addresses=? where supplier=?", (js(data), name))
        audit(db, actor, "激活时业务邮箱信息有变，未自动补充", {"supplier":name})
    return True


@dataclass(repr=False, frozen=True)
class _Delivery:
    supplier: str
    owner: str
    key: str
    created: int
    notice: dict
    recipients: tuple
    pending: str


def prepare(db, row, actor):
    """Requires the worker's write transaction and a confirmed, server-side preview row."""
    code = row["supplier"]
    retry = bool(row.get("pending"))
    renewal = not retry and bool(row.get("renewal"))
    live = (_renewal(db, code) if renewal else
            _entries(db, [code], reserved=retry, approved_primary=row.get("activation_email"))[0])
    if live["action"] == "skip":
        return dict(status="skipped", message=live["reason"])
    if _approved_fields(row) != _approved_fields(live):
        return dict(status="skipped", message="名单、账号或邮箱已变化，请重新预检")
    if live["action"] == "contacts":
        _append(db, live, actor)
        db.execute("delete from supplier_onboarding_pending where supplier=?", (code,))
        return dict(status="done", message=f"已补充 {len(live['business_emails'])} 个业务邮箱，未发邀请")
    owner = access.protect("account:"+code)
    if retry:
        pending = _pending(db, code)
        if (not _matches(db, row, pending, actor) or json.loads(pending["addresses"])["state"] != "retry"
                or one(db, "select 1 from supplier_access_challenge where owner=? and delivered=1", owner)):
            return dict(status="skipped", message="账号或邀请已变更，不重复发送")
    if not access.verification_mail_configured():
        return dict(status="failed", message="激活邮件服务未配置，请核对后重试", transport=True)
    now = int(time.time())
    peer = access.protect("invite-employee:"+actor)
    retry_at = access.challenge_retry_at(db, owner, peer, access.STAFF_INVITES_PER_HOUR, now)
    if retry_at:
        return dict(status="wait", message="已达发送频率上限，稍后继续", retry_at=retry_at)
    if not retry and not renewal:
        from app import password_hash
        from portal import admin_action
        admin_action(db, "supplier_account", dict(supplier=code, enabled=True, email_activation=True,
                     recovery_email=live["activation_email"]), {"name": actor}, password_hash)
    key, pin, token, _, target = access.reserve_challenge(db, code, "activate", True, now, owner, peer)
    require(target and target["email"] == live["activation_email"], "激活邮箱已变更，请重新预检")
    recipients = tuple(live["activation_emails"])
    notice = access.access_notice(db, target, code, "activate", pin, key, token, multiple=len(recipients)>1)
    signature = _fingerprint([actor, live["signature"], _credential_key(db, code)])
    data = js(dict(multiple=live["multiple"], emails=live["business_emails"], state="sending"))
    if retry:
        db.execute("update supplier_onboarding_pending set addresses=? where supplier=?", (data, code))
    else:
        db.execute("""insert into supplier_onboarding_pending(supplier,signature,addresses,actor)
                      values(?,?,?,?)""", (code, signature, data, actor))
    return dict(status="sent_pending", message="待投递激活邀请", revised_row=dict(live, pending=signature),
                delivery=_Delivery(code, owner, key, now, notice, recipients, signature))


def deliver(delivery):
    """Do not log delivery or exception text. Tokens and the link live only in memory."""
    return access.deliver_activation(delivery.notice, delivery.recipients)


def finish(db, delivery, outcome, actor):
    code = delivery.supplier
    transport = getattr(outcome, "transport", False)
    labels = {"sent":"已发送", "failed":"未发出", "uncertain":"结果待核实"}
    states = {email:outcome.get(email, "uncertain") for email in delivery.recipients}
    counts = {k:sum(v == k for v in states.values()) for k in labels}
    details = "；".join(f"{email}（{labels[status]}）" for email,status in states.items())
    totals = "，".join(f"{labels[k]} {n} 个" for k,n in counts.items() if n)
    audit(db, actor, "批量激活邀请投递结果", {"supplier":code, **counts})
    pending = _pending(db, code)
    data = json.loads(pending["addresses"]) if pending else {}
    challenge = one(db, """select version,recipient_hash,expires_at from supplier_access_challenge
                           where id=? and owner=? and delivered=0""", delivery.key, delivery.owner)
    if (data.get("state") != "sending" or pending["signature"] != delivery.pending or pending["actor"] != actor
            or not challenge):
        return dict(status="uncertain", message="账号或邀请状态已变化，请核实投递记录", result=details,
                    transport=transport)
    target = access.recovery_destination(db, code)
    if counts["failed"] == len(states):
        db.execute("delete from supplier_access_challenge where id=? and delivered=0", (delivery.key,))
        data["state"] = "retry"
        result = dict(status="failed", message=f"邀请全部未发出，共 {len(states)} 个邮箱。请核实邮箱或通道后重试")
    elif (counts["sent"] and target and challenge["version"] == target["version"]
          and challenge["recipient_hash"] == access.protect(target["email"])
          and challenge["expires_at"] > time.time() and access.activation_available(db, code)
          and not one(db, "select 1 from gate where supplier=? and frozen=1", code)
          and access.confirm_challenge(db, delivery.key, delivery.owner, delivery.created)):
        audit(db, actor, "发送供应商密码设置链接", {"supplier":code, "purpose":"activate"})
        data["state"] = "sent"
        warning = "。请核实账号登记邮箱的收件情况" if states[target["email"]] != "sent" else ""
        result = dict(status="done", message=f"激活邀请{totals}。链接有效期 {access.FIRST_INVITE_DAYS} 天，任一完成即可{warning}")
    else:
        data["state"] = "uncertain"
        result = dict(status="uncertain", message=f"激活邀请{totals}。请核实投递及账号状态，不自动重发")
    result["result"] = details
    result["transport"] = transport
    db.execute("update supplier_onboarding_pending set addresses=? where supplier=?", (js(data), code))
    return result
