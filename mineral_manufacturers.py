"""Recent investigation manufacturers and separately identified ERP and IQC suggestions."""
from datetime import timedelta
import re
import sqlite3

from core import rows
from erp_catalog import business_supplier_filter, literal_search


def _field(db, alias, path):
    # SQL identifiers and JSON paths below are fixed in this module.
    if isinstance(db, sqlite3.Connection):
        return f"json_extract({alias}.payload, '$.{path}')"
    if "." in path:
        return f"({alias}.payload::jsonb #>> '{{{path.replace('.', ',')}}}')"
    return f"({alias}.payload::jsonb ->> '{path}')"


def manufacturer_rows(db, today, *, codes=None, search=None):
    if codes is not None and not codes:
        return []
    scope = ""
    if codes is not None:
        marks = ",".join("?" for _ in codes)
        scope = f" and s.code in ({marks})"
    # Use the actual investigation creation instant. A late edit to a historical
    # investigation does not renew it. Native creation times are stored as UTC.
    from datetime import datetime, time, timezone
    from zoneinfo import ZoneInfo
    zone = ZoneInfo("Asia/Shanghai")
    def start(day):
        return datetime.combine(day, time.min, zone).astimezone(timezone.utc).isoformat()
    bounds = (start(today-timedelta(days=364)), start(today+timedelta(days=1)))
    history = f"""select distinct s.code,trim(f.name) name,'history' origin
        from mineral_task t join supplier_master s on s.code=t.supplier and s.active=1
        join mineral_factory f on f.task=t.id
        left join mineral_issue_member b on b.task=t.id
        where t.created>=? and t.created<? and trim(f.name)<>'' {scope}
          and (b.task is not null or (lower(trim(f.name))<>lower(trim(s.name))
                and exists (select 1 from mineral_factory other where other.task=t.id and other.name<>f.name)))"""
    src = lambda path: _field(db, "sr", path)
    maker = lambda path: _field(db, "m", path)
    # GPM receipt time bounds the freshness of the source, not the date of an
    # investigation. ERP suggestions must stay separate from investigated names.
    active = "'true'" if not isinstance(db, sqlite3.Connection) else "1"
    pairs = " and ".join(f"r.{k}={src(k)}" for k in ("item","supplier","mpn","brand"))
    postgres = not isinstance(db, sqlite3.Connection)
    source_scope = scope
    if postgres and codes is not None and all(len(code.encode("utf8"))<=512 for code in codes):
        source_scope = f" and octet_length({src('supplier')})<=512 and {src('supplier')} in ({marks})"
    eligible = f"""select s.code,r.item,sr.record_key,
             {src('details.model_code')} model_code,{src('details.model_id')} model_id,
             {src('details.manufacturer_code')} maker_code,{src('details.manufacturer_id')} maker_id,
             {src('details.manufacturer_name')} maker_name
        from erp_reference sr join relation r on r.active=1 and {pairs}
        join supplier_master s on s.code=r.supplier and s.active=1
        where sr.kind='sources' and sr.updated_at>=? and sr.updated_at<?
          and {src('active')}={active} and trim({src('details.manufacturer_code')})<>'' {source_scope}"""

    prefilter = ""
    extra_params = []
    if postgres and search is not None:
        # A search by name must not suppress a second, conflicting name for
        # the same manufacturer. Narrow only by code, then resolve all names
        # for those codes and apply the exact pattern after the ambiguity check.
        # For very short strings a trigram index cannot narrow the search.
        if (re.search(r"[^\W_]{3}",search) and
                db.execute("select to_regclass('erp_survey_name_trgm')").fetchone()[0]):
            prefilter = f""" and {src("details.manufacturer_code")} in (
                select {maker("manufacturer_code")} from erp_reference m
                where m.kind='manufacturers' and lower(trim({maker("manufacturer_name")})) like ? escape '!')"""
            extra_params.append(literal_search(search))
        # Parse each qualifying JSON record once. Resolve its exact item key
        # before joining the directory, even when one supplier has many parts.
        eligible = f"""with source_rows as materialized (
            select sr.record_key,sr.payload::jsonb as payload
            from erp_reference sr where sr.kind='sources' and sr.updated_at>=? and sr.updated_at<?
            and {src("active")}={active} and trim({src("details.manufacturer_code")})<>'' {prefilter}
        ) select s.code,r.item,sr.record_key,
                 {src('details.model_code')} model_code,{src('details.model_id')} model_id,
                 {src('details.manufacturer_code')} maker_code,{src('details.manufacturer_id')} maker_id,
                 {src('details.manufacturer_name')} maker_name
            from source_rows sr join lateral (
                select r.item,r.supplier from relation r where r.active=1 and {pairs} limit 1
            ) r on true join supplier_master s on s.code=r.supplier and s.active=1 where true {scope}"""

    def consistent(a,b):
        return f"(coalesce({a},'')='' or coalesce({b},'')='' or {a}={b})"

    item_key = f"""m.kind='manufacturers' and {maker('item')}=e.item
                       and {maker('manufacturer_code')}=e.maker_code"""
    exact = f"""select e.code,min(trim({maker('manufacturer_name')})) name,'erp' origin
        from eligible e join erp_reference m on {item_key}
            and ((coalesce(e.model_code,'')<>'' and {maker('model_code')}=e.model_code)
               or (coalesce(e.model_code,'')='' and coalesce(e.model_id,'')<>'' and {maker('model_id')}=e.model_id))
        where {maker('active')}={active} and trim({maker('manufacturer_name')})<>''
          and {consistent('e.maker_id',maker('manufacturer_id'))} and {consistent('e.model_id',maker('model_id'))}
          and {consistent('e.maker_name',maker('manufacturer_name'))}
        group by e.code,e.record_key having count(*)=1"""

    # Missing same-item records may use the *name* of an ERP manufacturer only.
    # Never infer a supplier, product model, or survey result from another item.
    # Any same-item entry (even disabled or inconsistent) blocks this fallback.
    missing = f"""select distinct e.code,e.maker_code,e.maker_id,e.maker_name from eligible e
        where trim(e.maker_id)<>'' and
          (select 1 from erp_reference m where {item_key} limit 1) is null"""
    identity = f"""m.kind='manufacturers' and {maker('manufacturer_code')}=p.maker_code
        and {maker('manufacturer_id')}=p.maker_id"""
    label = f"trim({maker('manufacturer_name')})"
    if postgres:
        identity += f""" and octet_length({maker('manufacturer_code')})<=512
                         and octet_length({maker('manufacturer_id')})<=512"""
        label = f"left({label},181)"
    # Use the endpoints of the ordered identity index once per distinct pair.
    # A conflict in the registry suppresses the suggestion even for name searches.
    registry = f"""select p.*,
          (select {label} from erp_reference m where {identity} order by {label} asc limit 1) first_name,
          (select {label} from erp_reference m where {identity} order by {label} desc limit 1) last_name,
          (select 1 from erp_reference m where {identity} and {maker('active')}={active} limit 1) enabled
        from (select distinct maker_code,maker_id from missing) p"""
    fallback = """select f.code,d.first_name as name,'erp' origin from missing f
        join registry d on d.maker_code=f.maker_code and d.maker_id=f.maker_id
        where d.enabled=1 and d.first_name=d.last_name and length(d.first_name) between 1 and 180
          and (coalesce(f.maker_name,'')='' or f.maker_name=d.first_name)"""
    # A vendor may be deactivated, renamed, or cease to be unique after import.
    # Never attach its cached IQC candidates to another code or a product.
    iqc = f"""select distinct s.code,i.factory name,'iqc' origin
        from mineral_iqc_candidate i join supplier_master s on s.code=i.supplier
        where i.day between ? and ? and s.active=1 and s.source='ERP'
          and trim(s.name)=i.supplier_name {scope}
          and (i.matched_by='code' or i.supplier_name not in (
            select trim(name) from supplier_master where source='ERP' group by trim(name) having count(*)>1))"""
    sql = f"""with eligible as materialized ({eligible}),missing as materialized ({missing}),
            registry as materialized ({registry}), names as ({history} union all {exact} union all {fallback}
            union all {iqc}) """
    params = [*bounds, *extra_params, *(codes or ()), *bounds, *(codes or ()),
              (today-timedelta(days=364)).isoformat(),today.isoformat(),*(codes or ())]
    if search is not None:
        # Apply the business directory before the limit, without changing how
        # duplicate identities and historic ERP/IQC evidence are resolved.
        return rows(db,sql+f"""select distinct n.code from names n join supplier_master x on x.code=n.code
                    where {business_supplier_filter("x",db)} and lower(n.name) like ? escape '!'
                    order by n.code limit 50""",
                    *params,literal_search(search))
    return rows(db,sql+"select distinct code,name,origin from names order by code,name,origin",*params)
