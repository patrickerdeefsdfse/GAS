"""Read-only employee detail for one exact item and its current BOM receipts."""
from collections import defaultdict
import json
import re
import sqlite3
from urllib.parse import urlencode

from bom_export_rows import _visible
from bom_pending_preview import pending_bom
from core import one, require, rows
from erp_catalog import _scope_filter, literal_search
from erp_item_profile import _references, project_parents
from erp_legacy_bom import PROJECT, WAIT_KIND, digest
from mineral_excel import export_rows
from product_bom import supplements


def _query(query, *, download=False):
    allowed = {"item", "scope", "ref"} if download else {"item", "scope"}
    require(set(query) <= allowed and (not hasattr(query, "getlist")
            or all(len(query.getlist(k)) == 1 for k in query)), "请只查询一个料号")
    code, scope = query.get("item"), query.get("scope", "formal")
    require(isinstance(code, str) and code.isprintable() and code.strip() and len(code) <= 120,
            "请填写 120 字以内的完整料号")
    require(scope in ("formal", "demo", "all"), "数据范围无效")
    code = code.strip()
    if re.fullmatch("r[0-9]{8}", code):
        code = code.upper()
    if download:
        ref = query.get("ref")
        require(isinstance(ref, str) and re.fullmatch("[0-9a-f]{64}", ref), "请从当前待核对 BOM 下载")
    return code, scope


def _environment(db, code, scope):
    """Mirror the current or explicitly linked published revision used by item_dossier."""
    formal = "and substr(m.supplier,1,3)<>'QA-'" if scope == "formal" else ""
    revision = "coalesce(nullif(abs(l.valid_revision),0),m.revision)"
    for row in db.execute(f"""select m.supplier,
          m.state='PUBLISHED' and m.revision={revision} as published, v.snapshot
        from link l join material m on m.id=l.material
        left join material_revision v on v.material=l.material and v.revision={revision}
          and (m.state<>'PUBLISHED' or m.revision<>{revision})
        where l.item=? and m.state<>'DELETED' and m.supplier<>'' {formal}""", (code,)):
        if row["published"]:
            return True
        if row["snapshot"]:
            archived = json.loads(row["snapshot"]).get("material") or {}
            if archived.get("state") == "PUBLISHED" and archived.get("supplier") == row["supplier"]:
                return True
    return False


def _counts(db, codes, scope, parents):
    """Count direct children only; reverse and transitive BOM links are not parenthood."""
    counts = defaultdict(int)
    visible = "" if scope == "all" else ("and substr(b.item,1,3)" +
              ("='QA-'" if scope == "demo" else "<>'QA-'"))
    keys = [(c, PROJECT, c) for c in codes] + [p for p in parents if p[0] in codes]
    for start in range(0, len(keys), 200):
        batch = keys[start:start+200]
        marks = ",".join("(?,?,?)" for _ in batch)
        for row in db.execute(f"""with wanted(code,project,bom) as (values {marks})
                select w.code,count(*) n from wanted w join bom b on b.project=w.project and b.bom=w.bom
                where 1=1 {visible} group by w.code""", tuple(v for key in batch for v in key)):
            counts[row["code"]] += row["n"]
    # R31 software components can be retained in the active engineering
    # snapshot before an item master exists, so no bom membership row yet.
    deferred = _references(db, WAIT_KIND, [(PROJECT, c) for c in codes])
    for (_, code), ref in deferred.items():
        counts[code] += sum(_visible(item, scope) for item in ref.get("items", ()))
    return counts


def _model(description):
    parts = description.replace("／", "/").split("/", 2)
    token = parts[1].strip() if len(parts) > 1 else ""
    # Only a distinctive complete model token. Reject ratings, dimensions,
    # package sizes and common standards even when many items share them.
    if (not re.fullmatch(r"[A-Za-z][A-Za-z0-9._+-]{6,79}", token)
            or not re.search(r"[A-Za-z]{2}", token) or not re.search(r"[0-9]{2}", token)
            or re.fullmatch(r"(?:AC|DC|UL|AWG|SMD|LED|SOP|QFN|BGA|DIN|ISO|IEC)[-._0-9]+[A-Za-z0-9.]*",
                            token, re.I)):
        return ""
    return token


def _candidates(db, code, model, scope, parents):
    # Keep the trigram-indexed prefilter, then require literal full segment
    # equality. In particular, a model with an extra suffix is a different item.
    text = "replace(i.description,'／','/')"
    if isinstance(db, sqlite3.Connection):
        rest = f"substr({text},instr({text},'/')+1)"
        part = f"trim(substr({rest},1,instr({rest}||'/','/')-1))"
    else:
        part = f"trim(split_part({text},'/',2))"
    found = rows(db, f"""select i.code,i.description from item i where i.code<>?
            and {_scope_filter("items", scope, "i")} and lower(i.description) like ? escape '!'
            and {part}=? order by i.code limit 21""", code, literal_search(model), model)
    if not found or len(found) > 20:
        return []
    items = {r["code"]: r for r in found if _model(r["description"]) == model}
    if not items:
        return []
    counts = _counts(db, items, scope, parents)
    products = supplements(db, [c for c in items if not counts[c]], scope, parents)
    for key, entry in items.items():
        entry.update(bom_count=counts[key] or products.get(key, {}).get("n", 0), relation_count=0)
    marks = ",".join("?" for _ in items)
    for row in db.execute(f"""select r.item,count(*) n from relation r where r.item in ({marks})
            and {_scope_filter("relations", scope, "r")} group by r.item""", tuple(items)):
        items[row["item"]]["relation_count"] = row["n"]
    return [r for r in items.values() if r["bom_count"] > 0]


def _receipt(db, code, scope):
    record = pending_bom(db, code)
    if not record or not all(_visible(c["item"], scope) for c in record["children"]):
        return None
    ref = digest([scope, code, record])
    params = urlencode({"item": code, "scope": scope, "ref": ref})
    return dict(source="ERP", bom=code, parent_id=record["parent_id"], version=record["job_id"],
                message_id=record["message_id"], row=record["row"], received_at=record["received_at"],
                reason=record["reason"], components=record["children"], ref=ref,
                sheet_url="/api/catalog/item-clues.xlsx?" + params)


def item_clues(db, query):
    code, scope = _query(query)
    result = dict(item=code, has_master=False, has_parent_bom=False, has_environment=False,
                  notices=[], model="", candidates=[], pending_boms=[])
    if not _visible(code, scope):
        return result
    master = one(db, "select description from item where code=?", code)
    result["has_master"] = bool(master)
    if master:
        result["has_environment"] = _environment(db, code, scope)
    visible = "" if scope == "all" else ("and substr(item,1,3)" +
              ("='QA-'" if scope == "demo" else "<>'QA-'"))
    direct = one(db, f"select 1 from bom where project=? and bom=? {visible} limit 1", PROJECT, code)
    parents = []
    if not direct:
        parents = project_parents(db, PROJECT, _scope_filter("boms", scope, "s"))
        direct = _counts(db, [code], scope, parents)[code]
    product = None if direct else supplements(db, [code], scope, parents).get(code)
    result["has_parent_bom"] = bool(direct or product)
    if result["has_parent_bom"]:
        if not master and (not product or str(product.get("status")) != "2"):
            result["notices"].append("可按产品 BOM 查看子件并导出明细。未提供的字段留空。")
        if product and str(product.get("status")) == "2":
            result["notices"].append(f"{code} 已停用，请核对当前适用的产品料号和版本。")
    elif not master:
        if record := _receipt(db, code, scope):
            result["pending_boms"].append(record)
    elif model := _model(master["description"]):
        result.update(model=model, candidates=_candidates(db, code, model, scope, parents))
    return result


def reference_sheet(db, query):
    code, scope = _query(query, download=True)
    current = item_clues(db, dict(item=code, scope=scope))
    receipt = next((r for r in current["pending_boms"] if r["ref"] == query["ref"]), None)
    require(receipt, "待核对 BOM 已变化或不在当前数据范围，请重新查询后下载")
    columns = [("bom", "母件料号"), ("parent_id", "母件 ID"), ("item", "子件料号"), ("item_id", "子件 ID"),
               ("description", "子件名称"), ("quantity", "单层用量"), ("unit", "单位"), ("master", "子件主档"),
               ("message_id", "ERP 报文号"), ("row", "报文行号"), ("version", "作业号"),
               ("received_at", "接收时间"), ("reason", "待核对原因"), ("note", "用途")]
    lines = (dict(receipt, **c, master="已收到" if c["has_master"] else "待补",
                  note="仅供核对，未计入正式 BOM 或合规判定。") for c in receipt["components"])
    return export_rows("待核对 BOM 参考清单", columns, lines)
