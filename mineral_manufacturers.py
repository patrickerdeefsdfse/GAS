"""Recent investigation manufacturers and separately identified ERP suggestions."""
from datetime import timedelta
import sqlite3

from core import rows
from erp_catalog import literal_search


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
    model_code, model_id = src("details.model_code"), src("details.model_id")
    maker_code, maker_id = src("details.manufacturer_code"), src("details.manufacturer_id")
    def consistent(a,b):
        return f"(coalesce({a},'')='' or coalesce({b},'')='' or {a}={b})"
    erp = f"""select s.code,min(trim({maker('manufacturer_name')})) name,'erp' origin
        from erp_reference sr join relation r on r.active=1 and {pairs}
        join supplier_master s on s.code=r.supplier and s.active=1
        join erp_reference m on m.kind='manufacturers' and {maker('item')}=r.item
            and {maker('manufacturer_code')}={maker_code}
            and ((coalesce({model_code},'')<>'' and {maker('model_code')}={model_code})
               or (coalesce({model_code},'')='' and coalesce({model_id},'')<>'' and {maker('model_id')}={model_id}))
        where sr.kind='sources' and sr.updated_at>=? and sr.updated_at<?
          and {src('active')}={active} and {maker('active')}={active}
          and trim({maker('manufacturer_name')})<>'' and coalesce({maker_code},'')<>'' {scope}
          and {consistent(maker_id,maker('manufacturer_id'))} and {consistent(model_id,maker('model_id'))}
          and {consistent(src('details.manufacturer_name'),maker('manufacturer_name'))}
        group by s.code,sr.record_key having count(*)=1"""
    sql = f"with names as ({history} union all {erp}) "
    params = [*bounds, *(codes or ()), *bounds, *(codes or ())]
    if search is not None:
        return rows(db,sql+"select distinct code from names where lower(name) like ? escape '!' order by code limit 50",
                    *params,literal_search(search))
    return rows(db,sql+"select distinct code,name,origin from names order by code,name,origin",*params)
