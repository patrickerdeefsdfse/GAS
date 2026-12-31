"""Read-only enrichment for the employee ERP item explorer. No supplier inference."""
import json
import re
import sqlite3

from core import require, rows
from display_labels import display_label, display_model
from erp_legacy_source import MANUFACTURER_LABEL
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


def _source_models(db, codes, relation_scope):
    # A source's supplier is used only as part of the exact ERP lookup key.
    # Its name and its enabled state do not describe the manufacturer.
    found = rows(db, f"""select item,supplier,mpn,brand from relation r
        where r.item in ({_marks(codes)}) and {relation_scope}
        order by item,active desc,brand,mpn,supplier""", *codes)
    for start in range(0, len(found), 400):
        keys = [(r["item"],r["supplier"],r["mpn"],r["brand"]) for r in found[start:start+400]]
        refs = _references(db, "sources", keys)
        for key in keys:
            item, _, mpn, brand = key
            d = refs.get(key, {}).get("details", {})
            maker = dict(manufacturer_code=d.get("manufacturer_code", ""),
                         manufacturer_name=d.get("manufacturer_name", ""),
                         brand="" if (brand or "").startswith(MANUFACTURER_LABEL) else brand or "",
                         model_name=display_model(d.get("model_name") or mpn),
                         model_id=d.get("model_id", ""),
                         model_code=d.get("model_code", ""))
            if any(maker.values()):
                yield item, dict(maker, active=None, origin="sources")


def _maker_profiles(db, codes, relation_scope):
    # Keep item paging outside this query. The PostgreSQL expression matches
    # erp_reference_mfg_item, including for large lists of BOM children.
    item = "json_extract(payload,'$.item')" if isinstance(db, sqlite3.Connection) else "(payload::jsonb ->> 'item')"
    result = {code: [] for code in codes}
    codes = list(result)
    for start in range(0, len(codes), 400):
        batch = codes[start:start+400]
        sql = f"""select payload from erp_reference
                  where kind='manufacturers' and {item} in ({_marks(batch)})"""
        identities, labels, missing_names = {}, set(), {}
        for row in db.execute(sql, tuple(batch)):
            ref = json.loads(row["payload"])
            code = ref["item"]
            maker = {k:ref.get(k, "") for k in
                     ("manufacturer_code", "manufacturer_name", "brand", "model_name", "model_code", "model_id")}
            maker.update(active=ref.get("active"), origin="manufacturers")
            result[code].append(maker)
            identities[code, maker["manufacturer_code"], maker["model_code"]] = maker
            for field in ("manufacturer_code", "manufacturer_name", "brand"):
                if maker[field]:
                    labels.add((code, field, maker[field], maker["model_name"], ""))
        for code, maker in _source_models(db, batch, relation_scope):
            mc, model = maker["manufacturer_code"], maker["model_code"]
            field = "manufacturer_code" if mc else "manufacturer_name" if maker["manufacturer_name"] else "brand"
            label = (code, field, maker[field], maker["model_name"], model)
            key = (code, mc, model)
            if mc and model and key in identities:
                if not identities[key]["model_name"] and maker["model_name"]:
                    missing_names.setdefault(key, set()).add(maker["model_name"])
                continue
            if label in labels:
                continue
            result[code].append(maker)
            labels.add(label)
            if mc and model:
                identities[key] = maker
        # A source can fill a missing model label only when the full
        # item/manufacturer/model key agrees and its label is unambiguous.
        for key, names in missing_names.items():
            if len(names) == 1:
                identities[key]["model_name"] = next(iter(names))
        for code in batch:
            result[code].sort(key=lambda m: (m["active"] is False,
                m["manufacturer_code"] or m["manufacturer_name"] or m["brand"], m["model_name"], m["model_code"]))
    return result


def makers_for_items(db, codes, scope="formal"):
    """Return all manufacturer/model pairs keyed by item, preserving unassigned items."""
    from erp_catalog import _scope_filter
    require(scope in ("all", "formal", "demo"), "数据范围无效")
    visible = (c for c in codes if c and (scope == "all" or c.startswith("QA-") == (scope == "demo")))
    return _maker_profiles(db, visible, _scope_filter("relations", scope, "r"))


def describe_items(db, records, relation_scope):
    items = {r["code"]:r for r in records}
    refs = _references(db,"items",items)
    profiles = _maker_profiles(db,items,relation_scope)
    for code,record in items.items():
        ref = refs.get(code,{})
        d = ref.get("details",{})
        makers = profiles[code]
        record.update(english_name=d.get("english_name",""),category_name=d.get("category_name",""),
                      category_code=d.get("category_code",""),revision=d.get("revision",""),
                      organization=d.get("organization",""),erp_status=d.get("status_code",""),
                      environment=_environment(d),makers=makers,maker_count=len(makers))
        brands = [m["brand"] or m["manufacturer_name"] for m in makers]
        models = [m["model_name"] for m in makers]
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
        if not entry.get("active") and d.get("remark1"):
            from vendor_identity import ITEM_STOP,MODEL_STOP
            if d["remark1"] in (ITEM_STOP,MODEL_STOP):
                entry["supply_hold"]=d["remark1"]
        entry.update(manufacturer_code=d.get("manufacturer_code",""),manufacturer_name=d.get("manufacturer_name",""),
                     model_name=display_model(d.get("model_name") or entry["mpn"],
                                              d.get("model_code"), d.get("model_id")),
                     is_default=d.get("is_default"))
        if entry["manufacturer_code"]:
            ids[key] = (entry["item"],entry["manufacturer_code"],d.get("model_code") or d.get("model_id",""))
    makers = _references(db,"manufacturers",ids.values())
    for key,entry in keys.items():
        maker = makers.get(ids.get(key),{})
        entry["manufacturer_name"] = entry["manufacturer_name"] or maker.get("manufacturer_name","")
        if not entry["model_name"]:
            entry["model_name"] = display_model(maker.get("model_name"))
        entry["source_brand"] = ((maker.get("brand") or entry["manufacturer_name"] or display_label(entry["brand"]))
                                 if (entry["brand"] or "").startswith(MANUFACTURER_LABEL) else entry["brand"])
    # ERP explorer supplies one item per request. All four fields are matched
    # again in SQL to avoid retrieving unrelated tasks for a high-volume item.
    marks = ",".join("(?,?,?,?)" for _ in keys)
    for task in rows(db, f"""with requested(item,supplier,mpn,brand) as (values {marks}),
        recent as (select t.item,t.supplier,t.mpn,t.brand,t.id,t.state,t.account_hold,
            row_number() over(partition by t.item,t.supplier,t.mpn,t.brand order by t.id desc) rn
            from requested r join task t on t.item=r.item and t.supplier=r.supplier
                and t.mpn=r.mpn and t.brand=r.brand where t.kind<>'环保调查')
        select t.*,n.flow_no,case when s.review_note<>'' then 1 else 0 end as returned
        from recent t left join task_flow_number n on n.task_id=t.id
        left join task_submission s on s.task_id=t.id where t.rn=1""", *(v for key in keys for v in key)):
        entry = keys[(task["item"],task["supplier"],task["mpn"],task["brand"])]
        entry.update(task_id=task["id"],flow_no=task["flow_no"],task_status=task["state"],
                     account_hold=bool(task["account_hold"]),returned=bool(task["returned"]))
