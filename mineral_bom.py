"""Read-only BOM → supplier source → declared smelters for product exports."""
from collections import defaultdict
import json

from bom_export_rows import export_rows
from core import one, require
from mineral_manufacturers import _field


MISSING = "未获取"
REPORT_FIELDS = ("kind", "cid", "metal", "name", "status", "verdict")


def _batches(items):
    codes = sorted({r["item"] for r in items})
    for start in range(0,len(codes),400):
        group = codes[start:start+400]
        yield ",".join("?" for _ in group), group


def product_members(db, project, bom):
    require(one(db,"select 1 from bom where project=? and bom=? limit 1",project,bom), "项目或 BOM 无物料")
    items = export_rows(db,project=project,bom=bom,scope="all")[1:]
    models = defaultdict(list)
    for marks, group in _batches(items):
        for row in db.execute(f"""select r.item,r.supplier,r.brand,r.mpn,m.name
              from relation r join supplier_master m on m.code=r.supplier
             where r.active=1 and m.active=1 and r.item in ({marks})""",group):
            models[row["item"]].append(row)
    for seq,item in enumerate(items,1):
        selected = item["selected_supplier"]
        options = [r for r in models[item["item"]] if not selected or selected==r["supplier"]]
        unique = len({r["supplier"] for r in options}) == 1
        item.update(seq=seq, choices=len(options), supplier=options[0]["supplier"] if unique else selected,
                    supplier_name=options[0]["name"] if unique else None,
                    brand=options[0]["brand"] if len(options)==1 else None,
                    mpn=options[0]["mpn"] if len(options)==1 else None)
        if len(options)!=1:
            issue = "供货来源不唯一" if options else "未匹配到有效供货来源"
            item["note"] = (item["note"]+" "+issue).strip()
    return items


def _references(db, items):
    sources, makers = defaultdict(list), defaultdict(list)
    for marks, group in _batches(items):
        sql = f"""select e.kind,e.payload from erp_reference e
                  where e.kind in ('sources','manufacturers') and {_field(db,"e","item")} in ({marks})"""
        for row in db.execute(sql,group):
            ref = json.loads(row["payload"])
            if row["kind"] == "sources":
                sources[tuple(ref.get(k) for k in ("item","supplier","mpn","brand"))].append(ref)
            else:
                makers[ref.get("item"),ref.get("manufacturer_code")].append(ref)
    return sources, makers


def _factory_names(item, sources, makers):
    # Match literal names and brands only. The legacy ERP placeholder contains
    # a manufacturer code, not the name of a brand or a survey participant.
    brand = (item["brand"] or "").strip()
    aliases = {brand} if brand and not brand.startswith("旧 ERP 厂家编码 · ") else set()
    key = tuple(item[k] for k in ("item","supplier","mpn","brand"))
    refs = sources.get(key)
    if not refs:
        return "", aliases
    if len(refs) != 1 or refs[0].get("active") is not True:
        return "", set()
    detail = refs[0].get("details") or {}
    name = (detail.get("manufacturer_name") or "").strip()
    code = detail.get("manufacturer_code")
    model = "model_code" if detail.get("model_code") else "model_id"
    if code and detail.get(model):
        matches = [m for m in makers.get((item["item"],code),()) if m.get(model) == detail[model]]
        if matches:
            maker = matches[0]
            if len(matches) != 1 or maker.get("active") is not True or any(
                    detail.get(k) and maker.get(k) and detail[k] != maker[k]
                    for k in ("manufacturer_id","model_id","manufacturer_name")):
                return "", set()
            name = (maker.get("manufacturer_name") or name).strip()
    if name:
        aliases.add(name)
    return name, aliases


def product_rows(db, project, bom, records, *, members=None):
    """Return only exact supplier/factory matches. Never lose a BOM member."""
    items = members if members is not None else product_members(db,project,bom)
    sources, makers = _references(db,items)
    declarations = defaultdict(list)
    for record in records:
        factory = (record.get("factory") or "").strip()
        if factory and factory != MISSING and record.get("supplier") and record.get("kind") in ("CMRT","EMRT"):
            declarations[record["supplier"],factory].append(record)
    output = []
    for item in items:
        base = dict(project=project,bom=bom,item=item["item"],supplier=item["supplier"] or MISSING,
                    supplier_name=item["supplier_name"] or MISSING,brand=item["brand"] or MISSING,
                    mpn=item["mpn"] or MISSING)
        if members is not None:
            base.update(seq=item["seq"],level=item["level"],parent=item["parent"],member_bom=item["bom"])
        name, aliases = _factory_names(item,sources,makers) if item["choices"] == 1 else ("",set())
        matches = [f for f in aliases if (item["supplier"],f) in declarations]
        if len(matches) != 1:
            output.append(dict(base,factory=name or MISSING,**dict.fromkeys(REPORT_FIELDS,MISSING)))
            continue
        factory = matches[0]
        for record in declarations[item["supplier"],factory]:
            output.append(dict(base,factory=factory,**{k:record.get(k) or MISSING for k in REPORT_FIELDS}))
    return output
