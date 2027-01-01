"""Staff-only survey picker. IQC observations and address suggestions never grant an account."""
from datetime import timedelta

from communications import supplier_email_valid
from core import require, rows
from erp_catalog import REFERENCE_CONTACTS, business_supplier_filter, literal_search


def search_factories(db, today, term):
    return rows(db, f"""select distinct x.code from mineral_iqc_candidate i
        join supplier_master x on x.code=i.supplier and x.source='ERP' and trim(x.name)=i.supplier_name
        where {business_supplier_filter("x",db)} and i.day between ? and ? and trim(i.factory)<>''
        and lower(i.factory) like ? escape '!' and (i.matched_by='code' or
            (select count(*) from supplier_master s where s.source='ERP' and trim(s.name)=i.supplier_name)=1)
        order by x.code limit 50""", (today-timedelta(days=364)).isoformat(), today.isoformat(),literal_search(term))


def add_candidates(db, today, info, codes):
    if not codes:
        return
    marks=",".join("?" for _ in codes)
    # Each stored row is one day of IQC observations, not one goods receipt.
    for r in rows(db,f"""select i.supplier,i.factory,count(distinct i.day) days,max(i.day) latest
        from mineral_iqc_candidate i join supplier_master s on s.code=i.supplier
        where i.day between ? and ? and i.supplier in ({marks}) and s.source='ERP'
          and trim(s.name)=i.supplier_name and trim(i.factory)<>''
          and (i.matched_by='code' or i.supplier_name not in (
            select trim(name) from supplier_master where source='ERP' group by trim(name) having count(*)>1))
        group by i.supplier,i.factory order by i.supplier,days desc,latest desc,i.factory""",
        (today-timedelta(days=364)).isoformat(),today.isoformat(),*codes):
        entry=info[r["supplier"]]
        entry["iqc_factories"].append(r["factory"])
        entry.setdefault("observations",{})[r["factory"]]=dict(days=r["days"],latest=r["latest"])


def add_addresses(db, info, contacts, codes):
    """Registered business addresses are live. All other hints require separate confirmation."""
    if not codes:
        return
    for code in codes:
        item=info[code]
        if item.get("pending"):
            continue
        registered=contacts.get(code,[])
        item["emails"]=[c["email"] for c in registered if c["enabled"]]
        if registered and not item["emails"]:
            item["mail_disabled"]=True
    missing=[c for c in codes if info[c].get("emails")==[] and not contacts.get(c)]
    if not missing:
        return
    marks=",".join("?" for _ in missing)
    # Reuse the supplier directory's company, collision and visibility checks.
    for r in rows(db,f"""select supplier,email,'系统登记邮箱' origin from supplier_recovery_mailbox
            where supplier in ({marks}) union all
        select supplier,email,job origin from {REFERENCE_CONTACTS} d
            where supplier in ({marks}) and email<>'' order by supplier,email""",*missing,*missing):
        if supplier_email_valid(r["email"]):
            info[r["supplier"]].setdefault("mail_suggestions",{})[r["email"]]=r["origin"]


def validate_target(db, entry, supplier, contacts):
    """Bind an explicit reviewer confirmation to this company and this survey only."""
    contact=entry.get("contact")
    if contact is None:
        return []
    code=supplier["code"]
    require(isinstance(contact,dict) and contact.get("confirmed") is True and
            contact.get("name")==supplier["name"].strip(),f"{code} 请重新核实本次调查的供应商及邮箱")
    # Older clients post a single email. Overrides replace the defaults for this task only.
    emails=contact.get("emails",[contact.get("email")])
    require(not ("email" in contact and "emails" in contact) and isinstance(emails,list)
            and 1<=len(emails)<=20,f"{code} 请指定 1 至 20 个调查收件邮箱")
    confirmed={}
    disabled={c["email"].lower() for c in contacts if not c["enabled"]}
    for email in emails:
        require(isinstance(email,str) and 0<len(email)<=254 and supplier_email_valid(email),
                f"{code} 请填写有效的调查收件邮箱")
        key=email.lower()
        require(key not in disabled,f"{code} 该联系邮箱已关闭邮件推送，请核实后再下发")
        confirmed.setdefault(key,email)
    require(not other_supplier_addresses(db,code,confirmed,contacts),f"{code} 该邮箱已关联其他供应商，请重新核实")
    return list(confirmed.values())


def other_supplier_addresses(db, code, emails, registered):
    """A mailbox registered and enabled here may also serve other companies."""
    own={c["email"].lower() for c in registered if c["enabled"]}
    keys={email.lower() for email in emails} - own
    if not keys:
        return set()
    marks=",".join("?" for _ in keys)
    return {r["address"] for r in rows(db,f"""select distinct lower(email) address from (
        select supplier,email from contact union all
        select supplier,email from supplier_role_contact union all
        select supplier,email from supplier_recovery_mailbox union all
        select supplier,email from mineral_notice_target union all
        select t.supplier,a.email from mineral_notice_extra a join mineral_notice_target t on t.task=a.task
    ) addresses where supplier<>? and lower(email) in ({marks})""",code,*keys)}
