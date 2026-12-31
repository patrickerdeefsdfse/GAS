"""Operator-only reconciliation. A reference is never an account, recipient or recovery mailbox."""
from collections import Counter, defaultdict
import hashlib
import re
from unicodedata import normalize

from communications import supplier_email_valid, supplier_phone_valid
from core import audit, js, require

EXCLUDED = {"编码非标准，MES未匹配到记录", "近两年无送检记录"}
_SEPARATOR = re.compile(r"[,，;；、\r\n]+")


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


def _parts(value):
    return [s.strip() for s in _SEPARATOR.split(value) if s.strip()]


def _candidates(record):
    """Split explicit lists as company-level references only, never pair by position."""
    person,phone,email,source = record
    if not any(_SEPARATOR.search(s) for s in (person,phone,email)):
        yield _clean(record)
        return
    for fields in ([("",v,"",source) for v in _parts(phone)],
                   [("","",v,source) for v in _parts(email)]):
        cleaned = list(map(_clean,fields))
        # An ambiguous value (e.g. a phone followed by a comma and extension)
        # invalidates that list. Other fields are still independent.
        if all(t or e for _,t,e,_ in cleaned):
            yield from cleaned


def _keys(phone,email):
    return [k for k in [("p",_number(phone or "")),("e",(email or "").strip().lower())] if k[1]]


def _roster_owners(roster):
    # Even an excluded company or the valid part of an unusable list may
    # disclose that a contact also belongs to another supplier.
    owners = defaultdict(set)
    for code,row in roster.items():
        for _,phone,email,_ in row["contacts"]:
            for value in _parts(phone):
                if supplier_phone_valid(value):
                    owners[("p",_number(value))].add(code)
            for value in _parts(email):
                if supplier_email_valid(value):
                    owners[("e",value.lower())].add(code)
    return owners


def _references(records):
    candidates = [c for record in records for c in _candidates(record)]
    people = defaultdict(set)
    for person,phone,email,_ in candidates:
        if person:
            for k in _keys(phone,email):
                people[k].add(person)
    for person,phone,email,source in candidates:
        if person and any(len(people[k])>1 for k in _keys(phone,email)):
            # A shared switchboard or mailbox cannot identify a specific person.
            if phone:
                yield ("" if len(people["p",_number(phone)])>1 else person,phone,"",source)
            if email:
                yield ("" if len(people["e",email])>1 else person,"",email,source)
        else:
            yield person,phone,email,source


def _conflicts(db, roster, companies, workbook_owners):
    """Only distinct, master-matched companies in this workbook can challenge a reference."""
    matched = {code for code,row in roster.items() if companies.get(code)==row["company"]}
    masks = set()
    for table in ("supplier_reference_contact","supplier_directory_supplement"):
        for row in db.execute(f"select supplier,supplier_name,phone,email from {table}"):
            code,company,phone,email = (row[i] for i in range(4))
            if companies.get(code)!=company:
                continue
            for key in _keys(phone,email):
                if any(other in matched and other!=code and companies[other]!=company
                       for other in workbook_owners.get(key,())):
                    field,value = ("phone",phone) if key[0]=="p" else ("email",email)
                    masks.add((code,company,field,value))
    for row in db.execute("select supplier,supplier_name,field,contact_value from supplier_directory_conflict"):
        masks.discard(tuple(row[i] for i in range(4)))
    return sorted(masks)


def plan(db, roster):
    companies = {r[0]:r[1] for r in db.execute("""select code,name from supplier_master
                  where active=1 and (source in ('ERP','业务补录') or (source='内部测试' and substr(code,1,3)='QA-'))""")}
    registered = set()
    used, owners, previous = set(), _roster_owners(roster), defaultdict(list)
    conflicts = _conflicts(db, roster, companies, owners)
    counts = Counter()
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
            for k in _keys(tel,mail):
                owners[k].add(code)
                if table!="supplier_reference_contact":
                    used.add(k)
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
        for person,phone,email,source in sorted(_references(row["contacts"]),key=lambda x:-sum(bool(v) for v in x[:3])):
            if not phone and not email:
                continue
            valid = {k for k in _keys(phone,email) if len(owners[k])==1 and k not in used}
            if ("p",_number(phone)) not in valid:
                phone=""
            if ("e",email) not in valid:
                email=""
            if not valid:
                continue
            if any((not email or email==e) and (not phone or _number(phone)==_number(p))
                   and (not person or n) for n,p,e in previous[code]):
                continue
            if any(person and n and n!=person and valid.intersection(_keys(p,e)) for n,p,e in previous[code]):
                continue
            used.update(valid)
            additions.append((code,company,person,email,phone,source))
        counts["enriched" if before<len(additions) else "unchanged"]+=1
        if before<len(additions) and not previous[code]:
            counts["new_coverage"]+=1
    counts.update(exclusions=len(excluded),contacts=len(additions),conflict_fields=len(conflicts),
                  conflict_suppliers=len({row[0] for row in conflicts}))
    return dict(counts=dict(counts),excluded=excluded,contacts=additions,conflicts=conflicts)


def fingerprint(change):
    return hashlib.sha256(js(change).encode()).hexdigest()


def apply_plan(db, change, batch, expected):
    require(fingerprint(change)==expected and re.fullmatch("[0-9a-f]{64}",batch),"比对结果已变化，请重新核对")
    if not change["excluded"] and not change["contacts"] and not change["conflicts"]:
        return
    db.executemany("insert into supplier_directory_review(supplier,supplier_name,reason,batch) values(?,?,?,?)",
                   [(*row,batch) for row in change["excluded"]])
    db.executemany("insert into supplier_directory_supplement(supplier,supplier_name,name,email,phone,origin,batch) values(?,?,?,?,?,?,?)",
                   [(*row,batch) for row in change["contacts"]])
    db.executemany("""insert into supplier_directory_conflict(supplier,supplier_name,field,contact_value,batch)
                      values(?,?,?,?,?)""",[(*row,batch) for row in change["conflicts"]])
    audit(db,"GPM-directory","供应商管理名单核对",dict(batch=batch,counts=change["counts"]))
