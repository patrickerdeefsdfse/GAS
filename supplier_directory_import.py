"""Operator-only reconciliation. A reference is never an account, recipient or recovery mailbox."""
from collections import Counter, defaultdict
import hashlib
import re
from unicodedata import normalize

from communications import supplier_email_valid, supplier_phone_valid
from core import audit, js, require

EXCLUDED = {"编码非标准，MES未匹配到记录", "近两年无送检记录"}


def _text(value):
    return "" if value is None else str(value).strip()


def _number(phone):
    digits = re.sub(r"\D", "", normalize("NFKC", phone))
    return re.sub(r"^(?:0086|86)(?=1\d{10}$)", "", digits)


def read_directory(path):
    from openpyxl import load_workbook
    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        main = iter(book["供应商联系方式"].values)
        headers = next(main)
        require((headers[1],headers[2],headers[13]) == ("供应商编码","供应商名称","MES查询说明"), "供应商表头不一致")
        roster = {}
        for row in main:
            code, company = map(_text, row[1:3])
            require(code and company and code not in roster, "供应商编号空白或重复")
            reason = _text(row[13])
            require(reason in EXCLUDED or row[10], "缺少送检日期或排除依据")
            roster[code] = dict(company=company, reason=reason, contacts=[])
        details = iter(book["联系人明细"].values)
        require(next(details)[:7] == ("供应商编码","供应商名称","姓名","角色","电话","邮箱","来源"),"联系人表头不一致")
        for row in details:
            code, company, person, _, phone, email, origin = map(_text,row[:7])
            require(code in roster and roster[code]["company"] == company, "明细与主表不符")
            # Preserve actual rows; multi-person summary cells do not imply a person-to-email mapping.
            roster[code]["contacts"].append((person,phone,email,origin))
        return roster
    finally:
        book.close()


def _clean(record):
    person, phone, email, source = record
    person = person if person.isprintable() and len(person)<=120 and "@" not in person and person.lower() not in ("null","none","-") else ""
    email = email.lower() if len(email)<=254 and supplier_email_valid(email) else ""
    phone = phone if len(phone)<=60 and supplier_phone_valid(phone) else ""
    return person, phone, email, ("MES" if source=="MES" else "SCM" if source=="SCM档案" else "综合资料")


def plan(db, roster):
    companies = {r[0]:r[1] for r in db.execute("select code,name from supplier_master where active=1 and (source='ERP' or (source='内部测试' and substr(code,1,3)='QA-'))")}
    registered = set()
    used, owners, previous = set(), defaultdict(set), defaultdict(list)
    counts = Counter()
    def keys(phone,email):
        return [k for k in [("p",_number(phone or "")),("e",(email or "").lower())] if k[1]]
    for table in ("contact","supplier_role_contact","supplier_recovery_mailbox","supplier_reference_contact","supplier_directory_supplement"):
        phone = "''" if table=="supplier_recovery_mailbox" else "phone"
        is_ref = table in ("supplier_reference_contact","supplier_directory_supplement")
        name = "name" if is_ref else "''"
        for r in db.execute(f"select supplier,{phone} as phone,email,{name} as name from {table}"):
            code, tel, mail, person = (r[i] or "" for i in range(4))
            if not is_ref and table!="supplier_recovery_mailbox":
                registered.add(code)
            if is_ref:
                previous[code].append((person,tel,mail.lower()))
            for k in keys(tel,mail):
                owners[k].add(code)
                if table!="supplier_reference_contact":
                    used.add(k)
    for code, row in roster.items():
        for rec in row["contacts"]:
            _,phone,email,_ = _clean(rec)
            for k in keys(phone,email):
                owners[k].add(code)
    excluded, additions = [], []
    existing = {r[0] for r in db.execute("select supplier from supplier_directory_review")}
    for code, row in roster.items():
        company = row["company"]
        if companies.get(code)!=company:
            counts["unmatched"]+=1
            continue
        if row["reason"] in EXCLUDED:
            counts[row["reason"]]+=1
            if code not in existing:
                excluded.append((code,company,row["reason"]))
            continue
        if code.startswith('QA-') or code in registered:
            counts["registered"]+=1
            continue
        before = len(additions)
        # Prefer rows with complete evidence. Never combine different people or different companies.
        for person,phone,email,source in sorted(map(_clean,row["contacts"]),key=lambda x:-sum(bool(v) for v in x[:3])):
            if not phone and not email:
                continue
            valid = {k for k in keys(phone,email) if len(owners[k])==1 and k not in used}
            if ("p",_number(phone)) not in valid:
                phone=""
            if ("e",email) not in valid:
                email=""
            if not valid:
                continue
            if any((not email or email==e) and (not phone or _number(phone)==_number(p))
                   and (not person or n) for n,p,e in previous[code]):
                continue
            if any(person and n and n!=person and valid.intersection(keys(p,e)) for n,p,e in previous[code]):
                continue
            used.update(valid)
            additions.append((code,company,person,email,phone,source))
        counts["enriched" if before<len(additions) else "unchanged"]+=1
        if before<len(additions) and not previous[code]:
            counts["new_coverage"]+=1
    counts.update(exclusions=len(excluded),contacts=len(additions))
    return dict(counts=dict(counts),excluded=excluded,contacts=additions)


def fingerprint(change):
    return hashlib.sha256(js(change).encode()).hexdigest()


def apply_plan(db, change, batch, expected):
    require(fingerprint(change)==expected and re.fullmatch("[0-9a-f]{64}",batch),"比对结果已变化，请重新核对")
    if not change["excluded"] and not change["contacts"]:
        return
    db.executemany("insert into supplier_directory_review(supplier,supplier_name,reason,batch) values(?,?,?,?)",
                   [(*row,batch) for row in change["excluded"]])
    db.executemany("insert into supplier_directory_supplement(supplier,supplier_name,name,email,phone,origin,batch) values(?,?,?,?,?,?,?)",
                   [(*row,batch) for row in change["contacts"]])
    audit(db,"GPM-directory","供应商管理名单核对",dict(batch=batch,counts=change["counts"]))
