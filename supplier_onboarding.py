"""Private planning list for account managers. No account or delivery integration."""
import json
import re
from collections import Counter, defaultdict

from communications import supplier_email_valid, supplier_phone_valid
from core import audit, js, require, rows
from mes_vendor_scope import formal_vendor
from supplier_directory_import import _number

FIELDS = ("code", "company", "source_row", "batch", "people", "phones", "emails", "findings")
STATES = {"matched": "已匹配", "missing": "缺厂商主档", "inactive": "厂商已停用",
          "mismatch": "名称不符", "excluded": "不在正式范围", "frozen": "厂商已冻结"}
PAGE_SIZE = 20


def _parts(value):
    return [p.strip() for p in re.split("[；;、\\r\\n]+", value) if p.strip()]


def prepare(db, records, batch):
    """Keep company-level data independent. Never zip people to telephone or email lists."""
    require(records and re.fullmatch("[a-f0-9]{64}", batch), "请核对名单批次")
    codes, indices = set(), set()
    mailboxes, phones = defaultdict(set), defaultdict(set)
    for r in rows(db, """select supplier,email,phone from contact
        union all select supplier,email,phone from supplier_role_contact
        union all select supplier,email,'' from supplier_recovery_mailbox
        union all select supplier,email,phone from supplier_reference_contact
        union all select supplier,email,phone from supplier_directory_supplement
        union all select '',case when field='email' then contact_value else '' end,
                         case when field='phone' then contact_value else '' end from supplier_directory_conflict"""):
        if r["email"]:
            mailboxes[r["email"].strip().casefold()].add(r["supplier"])
        if r["phone"]:
            phones[_number(r["phone"])].add(r["supplier"])
    for r in records:
        code, index = r["code"], r["row"]
        require(isinstance(index, int) and index > 1 and index not in indices and
                re.fullmatch(r"[0-9A-Z]{1,32}", code) and code not in codes and r["name"].strip(),
                "名单中存在无效或重复的行号、厂商代码或名称")
        require(all(isinstance(r[k], str) and len(r[k]) <= 4096 and "\x00" not in r[k]
                    for k in ("name", "person", "phone", "email")), "名单字段异常")
        codes.add(code)
        indices.add(index)
        for value in _parts(r["email"]):
            mailboxes[value.casefold()].add(code)
        for value in _parts(r["phone"]):
            phones[_number(value)].add(code)
    result = []
    for r in records:
        code = r["code"]
        emails, numbers = _parts(r["email"]), _parts(r["phone"])
        findings = []
        valid = [v for v in emails if len(v) <= 254 and supplier_email_valid(v)]
        if not valid:
            findings.append("缺有效邮箱")
        if len(valid) != len(emails):
            findings.append("邮箱格式待核")
        if any(mailboxes[v.casefold()] != {code} for v in valid):
            findings.append("邮箱归属待核")
        if any(not supplier_phone_valid(v) for v in numbers):
            findings.append("电话格式待核")
        if any(phones[_number(v)] != {code} for v in numbers):
            findings.append("电话归属待核")
        if not r["person"].strip():
            findings.append("缺姓名")
        if not numbers:
            findings.append("缺电话")
        if any(x in r.get("flags", []) for x in ("source_pending", "source_none")):
            findings.append("信息来源待核")
        result.append((code, r["name"].strip(), r["row"], batch, r["person"], r["phone"],
                       r["email"], js(findings)))
    return sorted(result)


def store_initial(db, values, actor):
    """Called by offline import under a writer transaction. Refuse replacement or partial replay."""
    require(values and len({x[3] for x in values}) == 1, "请核对导入批次")
    existing = rows(db, "select * from supplier_onboarding_reference")
    if existing:
        require(sorted(tuple(r[k] for k in FIELDS) for r in existing) == sorted(values),
                "已有名单与本批不一致，已停止写入")
        return 0
    db.executemany("insert into supplier_onboarding_reference (" + ",".join(FIELDS) +
                   ") values (?,?,?,?,?,?,?,?)", values)
    audit(db, actor, "supplier_onboarding_reference", {"count": len(values), "batch": values[0][3]})
    return len(values)


def _status(r):
    if r["master"] is None:
        return "missing"
    if r["master"] != r["company"]:
        return "mismatch"
    if not r["active"]:
        return "inactive"
    if not formal_vendor(r["code"], r["master"]):
        return "excluded"
    return "frozen" if r["frozen"] else "matched"


def directory(db, args):
    state = args.get("state", "")
    page = args.get("page", "1")
    term = args.get("q", "").strip().casefold()
    require(state in ("", "attention", "email", *STATES) and re.fullmatch("[1-9][0-9]{0,5}", page)
            and len(term) <= 100, "请检查筛选项和页码")
    # Never associate an imported record via an internal ID or via the name alone.
    entries = rows(db, """select r.code,r.company,r.source_row,r.findings,m.name as master,m.active,
            g.frozen, a.enabled as account_enabled
        from supplier_onboarding_reference r
        left join supplier_master m on m.code=r.code and m.source in ('ERP','业务补录')
        left join gate g on g.supplier=r.code
        left join (select supplier,max(enabled) as enabled from account
                   where role='supplier' group by supplier) a on a.supplier=r.code
        order by r.source_row""")
    selected = []
    counts = Counter()
    for r in entries:
        key = _status(r)
        issues = json.loads(r["findings"])
        attention = key != "matched" or bool(issues)
        email = any("邮箱" in i for i in issues)
        counts[key] += 1
        counts["attention"] += attention
        counts["email"] += email
        if state and state != key and not (state == "attention" and attention or state == "email" and email):
            continue
        if term and term not in r["code"].casefold() and term not in r["company"].casefold():
            continue
        account = {None:"未创建", 0:"已停用", 1:"已启用"}[r["account_enabled"]] if key == "matched" else "—"
        selected.append(dict(code=r["code"], company=r["company"], source_row=r["source_row"],
                             state=STATES[key], account_state=account, review="、".join(issues) or "—"))
    pages = max(1, (len(selected)+PAGE_SIZE-1)//PAGE_SIZE)
    page = min(pages, int(page))
    part = selected[(page-1)*PAGE_SIZE:page*PAGE_SIZE]
    if part:
        contacts = {r["code"]:r for r in rows(db, """select code,people,phones,emails
            from supplier_onboarding_reference where code in (""" + ",".join("?" for _ in part) + ")",
            *(r["code"] for r in part))}
        for r in part:
            r.update(contacts[r["code"]])
    return dict(rows=part, page=page, pages=pages, total=len(selected), size=len(entries), counts=dict(counts))
