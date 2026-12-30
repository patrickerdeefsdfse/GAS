"""Read missing product structures from an immutable, verified BOM database.

The application never writes to this file. A product is selected as a whole by
exact part number, never by model or by matching supplier names. The normal ERP
snapshot (even a deliberately empty one) takes precedence at each assembly.
"""
from contextlib import closing
from decimal import Decimal
from pathlib import Path
import os
import re
import sqlite3

from core import one, require, rows
from erp_legacy_bom import PROJECT as ERP, OWNER_KIND, _chunks
from erp_record_details import reference_key

PRODUCT = "产品 BOM"
ARCHIVE = (None if os.environ.get("ENV_TEST_DATABASE_URL") else
           Path("/data/env-workbench/gpcm-reference/bom.sqlite"))
_CODE = re.compile(r"[A-Z0-9_.-]{1,120}")


def _open():
    db = sqlite3.connect(ARCHIVE.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=off")
    return db


def _headers(src, codes):
    result = {}
    ambiguous = set()
    for group in _chunks(codes):
        marks = ",".join("?" for _ in group)
        for row in src.execute(f"""select p.code, p.erp_id, p.name as description, p.status, h.bom_id,
                (select count(*) from lines l where l.bom_id=h.bom_id) n
            from parts p join headers h on h.part_id=p.part_id
            where p.code in ({marks}) and p.is_main=1 and h.code=p.code and h.company_id=p.company_id
                and h.bom_type='1' and h.is_procurement=0 and h.disabled is null""", group):
            code = row["code"]
            if code in result:
                ambiguous.add(code)
            result[code] = dict(row)
    return {k:v for k,v in result.items() if k not in ambiguous and v["n"]}


def supplements(db, codes, scope, parents=None):
    if scope == "demo" or not ARCHIVE or not ARCHIVE.is_file():
        return {}
    codes = {c for c in codes if c and not c.startswith("QA-") and _CODE.fullmatch(c)}
    if not codes:
        return {}
    with closing(_open()) as src:
        products = _headers(src, codes)
    if not products:
        return {}
    if parents is None:
        from erp_item_profile import project_parents
        from erp_catalog import _scope_filter
        parents = project_parents(db, ERP, _scope_filter("boms", scope, "s"))
    for parent, _, _ in parents:
        products.pop(parent, None)
    # Both a deleted snapshot with retained ownership and a named BOM with
    # exactly the same number are authoritative. Do not resurrect stale lines.
    for group in _chunks(list(products)):
        marks = ",".join("?" for _ in group)
        for row in rows(db, f"""select bom from erp_bom_snapshot where project in (?,?) and bom in ({marks})
                union select bom from bom where project in (?,?) and bom in ({marks})""",
                        ERP, PRODUCT, *group, ERP, PRODUCT, *group):
            products.pop(row["bom"], None)
        keys = {reference_key((ERP,k)):k for k in group if k in products}
        if keys:
            for row in rows(db, f"""select record_key from erp_reference where kind in ('bom',?)
                and record_key in ({','.join('?' for _ in keys)})""", OWNER_KIND, *keys):
                products.pop(keys[row["record_key"]], None)
    if products:
        from erp_item_profile import _references
        for group in _chunks(list(products)):
            for code, ref in _references(db, "items", group).items():
                current = ref.get("details",{}).get("erp_id")
                if current and products[code]["erp_id"] and str(current)!=products[code]["erp_id"]:
                    products.pop(code)
    return products


def supplement(db, code, scope="formal"):
    return supplements(db, [code], scope).get(code)


def _basic_name(product):
    if not product or str(product["status"]) != "1":
        return ""
    name = (product.get("description") or "").strip()
    return name if name.isprintable() and len(name) <= 1000 else ""


def bom_description(db, code):
    """Only a unique active product with actual children can supply a name."""
    return _basic_name(supplement(db, code))


def _insert_basic(db, code, product):
    name = _basic_name(product)
    if not name or one(db, "select 1 from erp_reference where kind='items' and record_key=?",reference_key(code)):
        return False
    db.execute("insert into item(code,description) values(?,?)", (code,name))
    db.execute("insert into bom_item_basic(code,description,erp_id,bom_id) values(?,?,?,?)",
               (code,name,str(product.get("erp_id") or ""),product["bom_id"]))
    return True


def ensure_bom_item(db, code):
    """Inside a confirmed write only. This never fabricates ERP or compliance fields."""
    if one(db,"select 1 from item where code=?",code):
        return True
    return _insert_basic(db, code, supplement(db, code))


def _substitutes(src, records):
    keys = {x.strip().lower() for r in records for x in (r["substitute_part_guids"] or "").split(",") if x.strip()}
    result = {}
    for group in _chunks(keys):
        marks = ",".join("?" for _ in group)
        for row in src.execute(f"select part_id,code,status from parts where part_id in ({marks})", group):
            result[row["part_id"]] = row["code"], row["status"]
    return result


def members(src, product):
    records = src.execute("""select l.line_id,l.qty,l.substitute_part_guids,c.code,c.name,c.unit,c.status
        from lines l left join parts c on c.part_id=l.child_part_id
        where l.bom_id=? order by l.line_id""", (product["bom_id"],)).fetchall()
    require(records and len(records)==product["n"], "BOM 已变化，请刷新后重试")
    alternatives = _substitutes(src, records)
    for r in records:
        code = r["code"] or ""
        require(code and not code.startswith("QA-"), "该 BOM 有待核对子件，无法在当前范围展开")
        # Keep the line and its exact quantity even for disabled, zero-usage
        # and placeholder entries. Alternative models of the same part are
        # not additional parts and must never contribute to the total.
        notes = []
        if r["status"]!=1:
            notes.append("子件已停用")
        if code=="替代料丢失":
            notes.append("子件编码缺失，待核对")
        qty = Decimal(r["qty"])
        if qty <= 0:
            notes.append("用量待核对")
        replacements = {}
        for key in (r["substitute_part_guids"] or "").split(","):
            if not key.strip():
                continue
            alt, status = alternatives.get(key.strip().lower(), ("", None))
            if alt and alt!=code and alt!="替代料丢失" and not alt.startswith("QA-") and status==1:
                replacements[alt] = None
        yield dict(item=code, description=r["name"] or "", line_id=str(r["line_id"]),
                   quantity=format(qty.normalize(),"f"), unit=r["unit"] or "",
                   replacement_list=list(replacements), note="，".join(notes))


def product_detail(db, code):
    product = supplement(db, code)
    if not product:
        return None
    with closing(_open()) as src:
        lines = list(members(src, product))
    current = {}
    for group in _chunks([r["item"] for r in lines]):
        marks = ",".join("?" for _ in group)
        current.update((r["code"],r["description"]) for r in rows(db,
            f"select code,description from item where code in ({marks})", *group))
    items = []
    for line in lines:
        name = current.get(line["item"]) or line["description"]
        if line["note"]:
            name += "（" + line["note"] + "）"
        items.append(dict(item=line["item"],description=name,options=[],supplier=None))
    components = [{k:v for k,v in line.items() if k!="description"} for line in lines]
    return dict(project=PRODUCT,bom=code,items=items,erp=dict(components=components),supplemental=True)


def read_level(db, codes, scope, parents):
    products = supplements(db,codes,scope,parents)
    if not products:
        return {}
    with closing(_open()) as src:
        return {code:(header,list(members(src,header))) for code,header in products.items()}

