"""Local CAS dictionary lookup and reviewed, source-attributed CSV imports."""
import csv
import hashlib
import io
import re
import threading
import time
import unicodedata
from collections import OrderedDict

from core import audit, one, require, rows
from database import Postgres
from paging import page_number
from workflow import cas_ok


DICTIONARY_SELECT = """select c.cas,c.name,s.source,s.source_ref,n.source as name_source,
    l.name_zh,l.name_en,l.source as label_source
    from chemical c left join chemical_source s on s.cas=c.cas
    left join chemical_name_source n on n.cas=c.cas left join chemical_labels l on l.cas=c.cas"""


CATALOG_IDENTIFIER = re.compile(
    r"(?:[\d-]+|(?:CID|CHEMBL|DTXSID|DTXCID|NSC|SCHEMBL|CHEBI|CHEMIDPLUS|UNII|EINECS|EC|MFCD|AKOS|ZINC|CHEMSPIDER|BRN)[\s:#_-]*[\d-]+"
    r"|UNII-[A-Z0-9]{10}|[A-Z]{14}-[A-Z]{10}-[A-Z]|CAS\s*[\d-]+)", re.I)


def readable_labels(record):
    original = record.get("name") or ""
    canonical = re.sub(r" \[CAS [\d-]+\]$", "", original)
    missing = (not canonical or canonical == record["cas"] or
               canonical.startswith(("待核对 CAS ", "PubChem CAS ")) or CATALOG_IDENTIFIER.fullmatch(canonical))
    if not missing:
        if re.search(r"[\u3400-\u9fff]", canonical):
            record["name_zh"] = record.get("name_zh") or canonical
        elif re.search(r"[A-Za-z]", canonical):
            record["name_en"] = record.get("name_en") or canonical
    if missing:
        record["name"] = record.get("name_zh") or record.get("name_en") or original
    return record


def material_components(db, mid, revision=None):
    query="""select p.material,p.revision,p.cas,coalesce(ol.ppm,p.ppm) as ppm,c.name,l.name_zh,l.name_en,
        coalesce(ol.remark,d.remark,'') as remark,coalesce(ol.name,'') as other_name,
        case when p.cas='/' then coalesce(ol.line_no,1) end as line_no
        from composition p join chemical c on c.cas=p.cas left join chemical_labels l on l.cas=p.cas
        left join draft_other_detail d on d.material=p.material and d.revision=p.revision and p.cas='/'
        left join composition_other_line ol on ol.material=p.material and ol.revision=p.revision and ol.cas=p.cas
        where p.material=?"""
    params=[mid]
    if revision is not None:
        query+=" and p.revision=?"
        params.append(revision)
    found=rows(db,query+" order by p.revision desc,p.cas,ol.line_no",*params)
    for row in found:
        if row["other_name"]:
            row.update(name=row["other_name"],name_en=None,name_zh=None)
    return [readable_labels(r) for r in found]


def resolve_chemical(db, query):
    """Return exact choices, or suggestions only when the input isn't a valid CAS."""
    query = unicodedata.normalize("NFKC", query).strip()
    exact = list_chemicals(db, query, exact_only=True)
    if exact or not query:
        return dict(exact_cas=[r["cas"] for r in exact], chemicals=exact)
    if cas_ok(query):
        # A complete number must not resolve to a similar substance.
        return dict(exact_cas=[], chemicals=[], missing_cas=True)
    return dict(exact_cas=[], chemicals=list_chemicals(db, query, _suggestions=True))


def list_chemicals(db, query, limit=50, *, exact_only=False, _suggestions=False):
    query = unicodedata.normalize("NFKC", query.strip())[:120]
    if (not query and exact_only) or (query and not query.isprintable()):
        return []
    sql = DICTIONARY_SELECT
    like = None
    records = []
    if query == "/" or cas_ok(query):
        records = rows(db, sql + " where c.cas=?", query)
        if records or exact_only:
            return with_aliases(db, records, "%" + query + "%")
    # Numeric fragments are CAS suggestions. Never turn a number embedded in
    # another substance's name/alias into a match for that CAS.
    if re.fullmatch(r"[0-9]{1,7}(?:-[0-9]{0,2}(?:-[0-9]?)?)?", query):
        if exact_only:
            return []
        return _cas_suggestions(db, query, limit)
    if query and not records:
        term = query.lower()
        escaped = term.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        like = "%" + escaped + "%"
        if not _suggestions:
            records = exact_chemical_names(db, term, escaped, limit)
        if exact_only:
            return with_aliases(db, records, like)
        if len(records) < limit:
            # Exact matches already lead the list. Limit the label search before
            # joining sources and names, even for very common substrings.
            labeled = rows(db, """with selected as (select cas from chemical_labels
                 where lower(name_zh) like ? escape '!' or lower(name_en) like ? escape '!'
                 order by cas limit ?) """ + sql + """ join selected x on x.cas=c.cas order by c.cas""",
                 like, like, limit)
            known = {r["cas"] for r in records}
            records = (records + [r for r in labeled if r["cas"] not in known])[:limit]
        if len(records) == limit:
            return with_aliases(db, records, like)
        unicode_slice = isinstance(db, Postgres) and any("\u3400" <= ch <= "\u9fff" for ch in query)
        partial = []
        if isinstance(db, Postgres):
            db.execute("savepoint chemical_partial_lookup")
        try:
            if isinstance(db, Postgres):
                db.execute("set local statement_timeout='3000ms'")
            if len(query) < 3:
                if isinstance(db, Postgres):
                    # Avoid random-IO full scans along chemical_name_key on 1-2 char queries over 4M+ rows.
                    numeric_query = all(ch.isdecimal() or ch == "-" for ch in query)
                    fetch_limit = min(limit * 4, 200)
                    name_slice = " and octet_length(name)>length(name)" if unicode_slice else ""
                    alias_slice = " and octet_length(term)>length(term)" if unicode_slice else ""
                    direct_where = (f"(cas like ? escape '!' or lower(name) like ? escape '!'{name_slice})"
                                    if numeric_query else f"lower(name) like ? escape '!'{name_slice}")
                    direct_params = (like, like, fetch_limit) if numeric_query else (like, fetch_limit)
                    partial = rows(db, f"""with aliased as (
                          select distinct cas from alias where lower(term) like ? escape '!'{alias_slice} limit ?
                        ), direct as (
                          select cas from chemical where {direct_where} limit ?
                        ), matched as (
                          select cas from aliased union select cas from direct
                        ) """ + sql + """ join matched m on m.cas=c.cas order by c.name,c.cas limit ?""",
                        like, fetch_limit, *direct_params, limit)
                else:
                    # Use the name-ordered index to stop early on common short searches.
                    partial = rows(db, sql + """ where c.cas like ? escape '!' or lower(c.name) like ? escape '!'
                          or exists(select 1 from alias a where a.cas=c.cas and lower(a.term) like ? escape '!')
                          order by c.name,c.cas limit ?""", like, like, like, limit)
            else:
                # Bound inner GIN candidates before sorting so common substrings (e.g. 'acid') never sort millions of rows.
                name_slice = " and octet_length(name)>length(name)" if unicode_slice else ""
                alias_slice = " and octet_length(a.term)>length(a.term)" if unicode_slice else ""
                numeric_query = all(ch.isdecimal() or ch == "-" for ch in query)
                candidate_cap = max(limit * 20, 400)
                if isinstance(db, Postgres):
                    partial = rows(db, f"""with numbered as (
                          select cas from chemical where ? and cas like ? escape '!' limit ?
                        ), named as (
                          select cas from chemical where lower(name) like ? escape '!'{name_slice} limit ?
                        ), aliased as (
                          select distinct a.cas from alias a
                          where lower(a.term) like ? escape '!'{alias_slice} limit ?
                        ), matched as (
                          select cas from numbered union select cas from named union select cas from aliased
                        ) """ + sql + """ join matched m on m.cas=c.cas order by c.name,c.cas limit ?""",
                        numeric_query, like, candidate_cap, like, candidate_cap, like, candidate_cap, limit)
                else:
                    partial = rows(db, f"""with numbered as (
                          select cas from chemical where ? and cas like ? escape '!' order by name,cas limit ?
                        ), named as (
                          select cas from chemical where lower(name) like ? escape '!'{name_slice} order by name,cas limit ?
                        ), aliased as (
                          select distinct a.cas,c.name from alias a join chemical c on c.cas=a.cas
                          where lower(a.term) like ? escape '!'{alias_slice} order by c.name,a.cas limit ?
                        ), matched as (
                          select cas from numbered union select cas from named union select cas from aliased
                        ) """ + sql + """ join matched m on m.cas=c.cas order by c.name,c.cas limit ?""",
                        numeric_query, like, limit, like, limit, like, limit, limit)
        except Exception as exc:
            if isinstance(db, Postgres) and getattr(exc, "sqlstate", None) == "57014":
                db.execute("rollback to savepoint chemical_partial_lookup")
                partial = []
            else:
                raise
        finally:
            if isinstance(db, Postgres):
                db.execute("release savepoint chemical_partial_lookup")
                db.execute("set local statement_timeout='0'")
        exact_cas = {record["cas"] for record in records}
        records = (records + [record for record in partial if record["cas"] not in exact_cas])[:limit]
    elif not query:
        records = rows(db, sql + " order by c.name,c.cas limit ?", limit)
        if limit>1 and records and not any(r["cas"]=="/" for r in records):
            other = one(db, sql + " where c.cas='/'")
            if other:
                records = [other, *records[:limit-1]]
    return with_aliases(db,records,like)


def _cas_suggestions(db, term, limit):
    # Try indexed prefixes before an infix lookup. Limit identifiers before
    # joining display data; ordering millions of rows by name is unnecessary.
    if _byte_order(db):
        # ':' immediately follows digits in ASCII; CAS only contains digits
        # and dashes. An explicit range also works with prepared query plans.
        selected = rows(db, """select cas from chemical where cas>=? and cas<?
                            order by cas limit ?""", term, term+":", limit)
    else:
        selected = rows(db, "select cas from chemical where cas like ? order by cas limit ?",
                        term + "%", limit)
    first = term.split("-", 1)[0]
    if len(selected) < limit and len(first) < 7:
        # With only one or two digits before a dash, the trigram index can
        # expand very large posting lists. Walk the ordered CAS index instead.
        if isinstance(db, Postgres) and len(first) < 3:
            predicate, value = "strpos(cas,?)>1", term
        else:
            predicate, value = "cas like ?", "%" + term + "%"
        selected += rows(db, f"""select cas from chemical where {predicate}
                            and cas not like ? order by cas limit ?""",
                         value, term+"%", limit-len(selected))
    if not selected:
        return []
    ids = [r["cas"] for r in selected]
    marks = ",".join("?" for _ in ids)
    found = rows(db, DICTIONARY_SELECT + f" where c.cas in ({marks})", *ids)
    found.sort(key=lambda r: (not r["cas"].startswith(term), r["cas"]))
    return with_aliases(db, found)


def _byte_order(db):
    if not isinstance(db, Postgres):
        return True
    locale=one(db,"select datcollate from pg_database where datname=current_database()")
    return locale and locale["datcollate"] in ("C","C.UTF-8","C.utf8","POSIX")


def exact_chemical_names(db, term, escaped, limit):
    # The long, common words in a polymer name can make the trigram LIKE
    # branch more expensive than a scan. With byte ordering the existing
    # lower(name) B-tree can select precisely the range of "name [cas ...]".
    prefix = "lower(name) like ? escape '!'"
    params = [escaped + " [cas %]"]
    if isinstance(db, Postgres) and _byte_order(db):
        prefix = "lower(name)>=? and lower(name)<?"
        params = [term+" [cas ",term+" [cas!"]
    return rows(db, f"""with exact as (
            select cas,0 as priority from chemical where lower(name)=?
            union all
            select cas,1 from chemical where {prefix}
                and lower(name)=? || ' [cas ' || cas || ']'
            union all
            select cas,2 from alias where lower(term)=?
            union all
            select cas,0 from chemical_labels where lower(name_zh)=?
            union all
            select cas,0 from chemical_labels where lower(name_en)=?
        ), ranked as (
            select cas,min(priority) as priority from exact group by cas
        ) """ + DICTIONARY_SELECT + """
        join ranked r on r.cas=c.cas order by r.priority,c.name,c.cas limit ?""",
        term, *params, term, term, term, term, limit)


_TOTALS = OrderedDict()
_TOTALS_LOCK = threading.Lock()
_TOTAL_TTL = 900  # A changed table identity, DML counters or audit count still invalidates immediately.
_TOTAL_SQL = "select count(*) as n from chemical where cas<>'/'"


def _chemical_total(db):
    """Reuse only exact counts in read-only PostgreSQL snapshots."""
    if not isinstance(db, Postgres):
        return one(db, _TOTAL_SQL)["n"]
    # PostgreSQL statistics can lag a commit. The audit entries are committed
    # together with dictionary edits and imports, so also check those directly.
    stamp = one(db, """select current_user as username, c.oid, c.relfilenode,
                     pg_relation_size(c.oid) as bytes, pg_stat_get_tuples_inserted(c.oid) as ins,
                     pg_stat_get_tuples_deleted(c.oid) as del, pg_stat_get_tuples_updated(c.oid) as upd,
                     (select count(*) from audit where action in
                        ('chemical','导入CAS物质字典','新增CAS物质字典')) as edits
                  from pg_class c where c.oid='chemical'::regclass
                     and current_setting('transaction_read_only')='on'
                     and current_setting('track_counts')='on'""")
    if not stamp:
        return one(db, _TOTAL_SQL)["n"]
    key = (hashlib.sha256(db.url.encode()).digest(), stamp["username"], stamp["oid"])
    now = time.monotonic()
    with _TOTALS_LOCK:
        entry = _TOTALS.get(key)
        if entry and now < entry[0] and entry[1] == stamp:
            _TOTALS.move_to_end(key)
            return entry[2]
    total = one(db, _TOTAL_SQL)["n"]
    with _TOTALS_LOCK:
        _TOTALS[key] = (now + _TOTAL_TTL, stamp, total)
        _TOTALS.move_to_end(key)
        while len(_TOTALS) > 16:
            _TOTALS.popitem(last=False)
    return total


def browse_chemicals(db, after, limit=100, number=None):
    require(not after or after=="/" or after.isascii() and cas_ok(after), "CAS 翻页位置无效")
    position=page_number(number,after)
    if number is not None:
        # Count once on the first page. Skip dictionary metadata joins for all skipped rows.
        records=rows(db,DICTIONARY_SELECT+""" where c.cas in (
            select cas from chemical where cas<>'/' order by cas limit ? offset ?
        ) order by c.cas""",limit+1,(position-1)*limit)
    else:
        records = rows(db, DICTIONARY_SELECT + " where c.cas>? and c.cas<>'/' order by c.cas limit ?", after, limit+1)
    page = records[:limit]
    result = {"chemicals":with_aliases(db,page), "next_cursor":page[-1]["cas"] if len(records)>limit else None}
    if number is not None:
        result["page"]=position
    if (number is not None and position==1) or (number is None and not after):
        result["total"] = len(page) if len(records)<=limit else _chemical_total(db)
    return result


def with_aliases(db, records, like=None):
    if records:
        ids = [r["cas"] for r in records]
        marks = ",".join("?" for _ in ids)
        alias_order = "case when lower(term) like ? escape '!' then 0 else 1 end,term" if like else "term"
        parameters = [like, *ids] if like else ids
        aliases = {}
        for alias in rows(db, f"""select cas,term from (
                    select cas,term,row_number() over (partition by cas order by {alias_order}) as position
                    from alias where cas in ({marks})
                ) dictionary_alias where position<=24 order by cas,position""", *parameters):
            aliases.setdefault(alias["cas"], []).append(alias["term"])
        for record in records:
            record["aliases"] = aliases.get(record["cas"], [])
            readable_labels(record)
    return records


def label_chemical(db, data, actor):
    cas = data.get("cas")
    require(isinstance(cas,str) and cas_ok(cas) and one(db,"select 1 from chemical where cas=?",cas), "请选择已有 CAS 条目")
    zh, en = data.get("name_zh",""), data.get("name_en","")
    require(all(isinstance(s,str) and len(s)<=500 and (not s or s.isprintable()) for s in (zh,en)), "名称格式无效")
    zh, en = zh.strip(), en.strip()
    require(zh or en, "请至少填写一个名称")
    require(not zh or re.search(r"[\u3400-\u9fff]",zh), "中文名需包含汉字")
    require(not en or re.search(r"[A-Za-z]",en) and not re.search(r"[\u3400-\u9fff]",en), "请核对英文名称")
    db.execute("""insert into chemical_labels(cas,name_zh,name_en,source) values(?,?,?,'员工核对')
        on conflict(cas) do update set name_zh=coalesce(nullif(excluded.name_zh,''),chemical_labels.name_zh),
        name_en=coalesce(nullif(excluded.name_en,''),chemical_labels.name_en),source='员工核对'""",(cas,zh,en))
    audit(db,actor,"补录CAS中英文名称",{"cas":cas})
    return {"saved":True}


def import_chemicals(db, data, actor):
    document = data.get("csv")
    require(isinstance(document, str) and 0 < len(document) <= 2_000_000, "CAS 导入仅接受 2 MB 以内的 UTF-8 CSV")
    source = io.StringIO(document.lstrip("\ufeff"), newline="")
    reader = csv.DictReader(source, strict=True)
    try:
        require(reader.fieldnames and len(reader.fieldnames)==len(set(reader.fieldnames)) and
                {"cas", "name"}.issubset(reader.fieldnames), "CSV 表头至少需包含 cas、name")
        records = list(reader)
    except csv.Error:
        require(False, "CAS CSV 列格式无效")
    require(0 < len(records) <= 5000, "每批请提供 1 至 5000 条 CAS")
    inserted, existing, alias_conflicts = 0, 0, 0
    for line, record in enumerate(records, 2):
        require(None not in record and all(value is not None for value in record.values()), f"第 {line} 行列数无效")
        cas, name = record["cas"].strip(), record["name"].strip()
        require(cas_ok(cas) and 0 < len(name) <= 500, f"第 {line} 行 CAS 校验位或物质名称无效")
        prior = one(db, "select name from chemical where cas=?", cas)
        if prior:
            existing += 1
        else:
            same = one(db, "select cas from chemical where lower(name)=?", name.lower())
            require(not same, f"第 {line} 行名称已登记到其他 CAS，请核对名称")
            db.execute("insert into chemical(cas,name) values(?,?)", (cas, name))
            source_type = record.get("source", "").strip() or "内部导入"
            reference = record.get("source_ref", "").strip()
            require(len(source_type) <= 120 and len(reference) <= 500, f"第 {line} 行来源字段过长")
            if source_type.casefold() == "pubchem":
                require(reference.isascii() and reference.isdigit() and 0 < len(reference) <= 15,
                        f"第 {line} 行 PubChem 来源须填写数字 CID")
            db.execute("insert into chemical_source(cas,source,source_ref) values(?,?,?)", (cas, source_type, reference))
            inserted += 1
        for term in dict.fromkeys(term.strip() for term in (cas, name, *record.get("aliases", "").split("|"))):
            if not term:
                continue
            require(len(term) <= 500, f"第 {line} 行别名过长")
            match = one(db, "select cas from alias where lower(term)=?", term.lower())
            if match:
                alias_conflicts += int(match["cas"] != cas)
                continue
            db.execute("insert into alias(term,cas) values(?,?)", (term, cas))
    result = {"inserted": inserted, "existing": existing, "alias_conflicts": alias_conflicts}
    audit(db, actor, "导入CAS物质字典", result)
    return result


def add_chemical(db, data, actor):
    """Add an employee-supplied dictionary entry without editing prior records."""
    from core import string

    cas, name = string(data,"cas"), string(data,"name")
    require(cas.isascii() and cas_ok(cas), "CAS 号码或校验位无效")
    aliases = data.get("aliases", [])
    reference = data.get("source_ref", "")
    require(isinstance(aliases,list) and len(aliases)<=20 and
            all(isinstance(term,str) and 0<len(term.strip())<=500 and term.strip().isprintable() for term in aliases),
            "别名最多 20 个，每个必须为 1 至 500 字")
    require(len(name)<=500 and name.isprintable() and isinstance(reference,str) and
            len(reference.strip())<=500 and (not reference.strip() or reference.strip().isprintable()),
            "物质名称和来源备注均不得超过 500 字")
    if one(db,"select cas from chemical where cas=?",cas):
        return {"error":f"CAS {cas} 已存在，请先核对已有条目"}
    if one(db,"select cas from chemical where lower(name)=?",name.lower()):
        return {"error":"名称已登记到其他 CAS，请填写能区分物质的名称"}
    terms = {}
    for text in (cas,name,*aliases):
        term = text.strip()
        terms.setdefault(term.lower(),term)
    for lower, term in terms.items():
        if one(db,"select cas from alias where lower(term)=?",lower):
            return {"error":f"名称或别名「{term}」已登记到其他 CAS"}
    written = db.execute("insert into chemical(cas,name) values(?,?) on conflict do nothing",(cas,name))
    if not written.rowcount:
        return {"error":"CAS 或名称刚被登记，请刷新后核对已有条目"}
    db.executemany("insert into alias(term,cas) values(?,?)",[(term,cas) for term in terms.values()])
    db.execute("insert into chemical_source(cas,source,source_ref) values(?,?,?)",(cas,"员工新增",reference.strip()))
    audit(db,actor,"新增CAS物质字典",{"cas":cas,"name":name,"aliases":list(terms.values())})
    return {"saved":True,"cas":cas,"name":name}
