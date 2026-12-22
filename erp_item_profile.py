"""Read-only enrichment for the employee ERP item explorer. No supplier inference."""
import json
import re
import sqlite3

from core import rows
from erp_legacy_source import MANUFACTURER_LABEL, MODEL_LABEL
from erp_record_details import reference_key


def _marks(values):
    return ",".join("?" for _ in values)


def _references(db, kind, keys):
    """Batch by the same exact identifiers used by ERP writes."""
    index = {reference_key(k):k for k in keys}
    if not index:
        return {}
    return {index[r["record_key"]]:json.loads(r["payload"]) for r in rows(db,
        f"select record_key,payload from erp_reference where kind=? and record_key in ({_marks(index)})",
        kind,*index)}


def project_parents(db, legacy, scope):
    """For named projects take the explicit parent from the current snapshot.

    The old ERP uses the parent as its BOM number and already has a fast
    lookup. Split the other (rare) project keys into two indexed ranges to
    avoid reading every old ERP snapshot or searching their large JSON blobs.
    """
    links=[]
    for sign in ("<",">"):
        current = db.execute(f"""select s.project,s.bom,s.source_version from erp_bom_snapshot s
            where s.project{sign}? and {scope} and exists (
                select 1 from bom b where b.project=s.project and b.bom=s.bom)""",(legacy,))
        records = iter(current)
        from itertools import islice
        while batch:=list(islice(records,100)):
            versions={(r["project"],r["bom"]):r["source_version"] for r in batch}
            for (project,bom),ref in _references(db,"bom",versions).items():
                code=ref.get("details",{}).get("parent_item")
                if code and ref.get("source_version")==versions[(project,bom)]:
                    links.append((code,project,bom))
    return links


def _environment(details):
    # Legacy remark columns are free text. Never invent a requirement from
    # the material category, a standard default, or unrelated internal notes.
    tags = []
    for field in ("remark1","remark2","remark3","remark"):
        text = details.get(field,"")
        if re.match(r"^(?:环保要求[：: ]|RoHS|REACH|SVHC|无卤|无铅|Halogen[- ]free|HF\b|ELV\b)",text,re.I) and text not in tags:
            tags.append(text)
    return "、".join(tags)


def _makers(db, codes):
    # PostgreSQL uses erp_reference_mfg_item. Keep response size bounded even
    # for items with many registered models, and prefer rows with a real model.
    def field(name):
        if isinstance(db,sqlite3.Connection):
            return f"json_extract(payload,'$.{name}')"
        return f"(payload::jsonb ->> '{name}')"

    item = field("item")
    sql = f"""select payload, model_count from (
        select payload, count(*) over(partition by {item}) model_count,
        row_number() over(partition by {item} order by
            case when {field("active")} in ('false','0') then 1 else 0 end,
            case when coalesce({field("model_name")},'')='' then 1 else 0 end,
            {field("manufacturer_code")},record_key) rn
        from erp_reference where kind='manufacturers' and {item} in ({_marks(codes)})
        ) listed where rn<=8 order by rn"""
    for row in rows(db, sql, *codes):
        ref = json.loads(row["payload"])
        yield ref["item"], row["model_count"], {
            k:ref.get(k) for k in ("manufacturer_code","manufacturer_name","brand","model_name","model_code","active")
        }


def describe_items(db, records, relation_scope):
    items = {r["code"]:r for r in records}
    refs = _references(db,"items",items)
    for code,record in items.items():
        ref = refs.get(code,{})
        d = ref.get("details",{})
        record.update(english_name=d.get("english_name",""),category_name=d.get("category_name",""),
                      category_code=d.get("category_code",""),revision=d.get("revision",""),
                      organization=d.get("organization",""),erp_status=d.get("status_code",""),
                      environment=_environment(d),makers=[],maker_count=0)
    for code,total,maker in _makers(db,items):
        items[code]["makers"].append(maker)
        items[code]["maker_count"] = total
    # Native commercial brand and model can also be provided without a maker
    # catalog. Exclude legacy aliases which encode IDs, not commercial brands.
    summaries = {c:([],[]) for c in items}
    for entry in rows(db, f"""select item,brand,mpn from (select item,brand,mpn,
            row_number() over(partition by item order by active desc,supplier,brand,mpn) rn
            from relation r where r.item in ({_marks(items)}) and {relation_scope})
            listed where rn<=8 order by rn""", *items):
        brands, models = summaries[entry["item"]]
        if entry["brand"] and not entry["brand"].startswith(MANUFACTURER_LABEL):
            brands.append(entry["brand"])
        if entry["mpn"] and MODEL_LABEL not in entry["mpn"]:
            models.append(entry["mpn"])
    for code,record in items.items():
        brands,models = summaries[code]
        for maker in record["makers"]:
            brands.append(maker["brand"] or maker["manufacturer_name"])
            models.append(maker["model_name"])
        record["brand"] = "、".join(dict.fromkeys(filter(None,brands)))
        record["model_name"] = "、".join(dict.fromkeys(filter(None,models)))


def describe_relations(db, records):
    # Exact four-part commercial source identity. Never borrow a flow from
    # a different supplier or model, even if its display name is identical.
    keys = {(r["item"],r["supplier"],r["mpn"],r["brand"]):r for r in records}
    refs = _references(db,"sources",keys)
    ids = {}
    for key,entry in keys.items():
        d = refs.get(key,{}).get("details",{})
        entry.update(manufacturer_code=d.get("manufacturer_code",""),manufacturer_name=d.get("manufacturer_name",""),
                     model_name=d.get("model_name") or entry["mpn"],is_default=d.get("is_default"))
        if entry["manufacturer_code"]:
            ids[key] = (entry["item"],entry["manufacturer_code"],d.get("model_code") or d.get("model_id",""))
    makers = _references(db,"manufacturers",ids.values())
    for key,entry in keys.items():
        maker = makers.get(ids.get(key),{})
        entry["manufacturer_name"] = entry["manufacturer_name"] or maker.get("manufacturer_name","")
        entry["source_brand"] = (maker.get("brand","") if (entry["brand"] or "").startswith(MANUFACTURER_LABEL)
                                 else entry["brand"])
    # ERP explorer supplies one item per request. All four fields are matched
    # again in SQL to avoid retrieving unrelated tasks for a high-volume item.
    marks = ",".join("(?,?,?,?)" for _ in keys)
    for task in rows(db, f"""with requested(item,supplier,mpn,brand) as (values {marks}),
        recent as (select t.item,t.supplier,t.mpn,t.brand,t.id,t.state,
            row_number() over(partition by t.item,t.supplier,t.mpn,t.brand order by t.id desc) rn
            from requested r join task t on t.item=r.item and t.supplier=r.supplier
                and t.mpn=r.mpn and t.brand=r.brand where t.kind<>'环保调查')
        select t.*,n.flow_no,case when s.review_note<>'' then 1 else 0 end as returned
        from recent t left join task_flow_number n on n.task_id=t.id
        left join task_submission s on s.task_id=t.id where t.rn=1""", *(v for key in keys for v in key)):
        entry = keys[(task["item"],task["supplier"],task["mpn"],task["brand"])]
        entry.update(task_id=task["id"],flow_no=task["flow_no"],task_status=task["state"],returned=bool(task["returned"]))
