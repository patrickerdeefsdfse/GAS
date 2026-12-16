"""Read-only BOM → supplier source → declared smelters for product exports."""
from collections import defaultdict
import json

from core import require, rows
from mineral_manufacturers import _field


MISSING = "未获取"
REPORT_FIELDS = ("kind", "cid", "metal", "name", "status", "verdict")


def _sources(db, project, bom):
    # bom_source fixes only the supplier. Multiple active models from that
    # supplier are still ambiguous. A stale selection cannot pick a replacement.
    items = rows(db, """
        with available as (
            select r.item,r.supplier,r.brand,r.mpn,m.name
              from relation r join supplier_master m on m.code=r.supplier
             where r.active=1 and m.active=1
        )
        select b.item,s.supplier selected,count(a.item) choices,count(distinct a.supplier) vendors,
               min(a.supplier) supplier,min(a.name) supplier_name,min(a.brand) brand,min(a.mpn) mpn
          from bom b left join bom_source s on s.project=b.project and s.bom=b.bom and s.item=b.item
          left join available a on a.item=b.item and (s.supplier is null or a.supplier=s.supplier)
         where b.project=? and b.bom=? group by b.item,s.supplier order by b.item""", project, bom)
    require(items, "项目或 BOM 无物料")
    for item in items:
        if item["vendors"] != 1:
            item.update(supplier=item["selected"],supplier_name=None)
        if item["choices"] != 1:
            item.update(brand=None,mpn=None)
    return items


def _references(db, project, bom):
    """Read the BOM's reference records in one query, including legacy model IDs."""
    sources, makers = defaultdict(list), defaultdict(list)
    sql = f"""select e.kind,e.payload from erp_reference e
              join bom b on b.item={_field(db,"e","item")}
              where b.project=? and b.bom=? and e.kind in ('sources','manufacturers')"""
    for row in db.execute(sql, (project,bom)):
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


def product_rows(db, project, bom, records):
    """Return only exact supplier/factory matches. Never lose a BOM member."""
    items = _sources(db,project,bom)
    sources, makers = _references(db,project,bom)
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
        name, aliases = _factory_names(item,sources,makers) if item["choices"] == 1 else ("",set())
        matches = [f for f in aliases if (item["supplier"],f) in declarations]
        if len(matches) != 1:
            output.append(dict(base,factory=name or MISSING,**dict.fromkeys(REPORT_FIELDS,MISSING)))
            continue
        factory = matches[0]
        for record in declarations[item["supplier"],factory]:
            output.append(dict(base,factory=factory,**{k:record.get(k) or MISSING for k in REPORT_FIELDS}))
    return output
