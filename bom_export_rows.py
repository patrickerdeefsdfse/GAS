"""Expand the current ERP product structure for employee detail exports."""
from collections import defaultdict
import re

from core import one, require
from erp_catalog import _scope_filter
from erp_item_profile import _references, project_parents
from erp_legacy_bom import PROJECT as LEGACY
from product_bom import PRODUCT, read_level, supplement


def _visible(code, scope):
    return scope == "all" or code.startswith("QA-") == (scope == "demo")


def _row(item, key, line=None, selected="", scope="all"):
    line = line or {}
    hidden = bool(selected and not _visible(selected, scope))
    notes = ["已选供应商不在当前数据范围"] if hidden else []
    if line.get("pending_master"):
        notes.append("子件主档待补，保留原用量，未判定合规")
    waiting = [v for v in line.get("pending_replacements", ()) if _visible(v, scope)]
    if waiting:
        notes.append("替代料主档待补：" + "、".join(waiting))
    model = line.get("manufacturer_model", "")
    if not model:
        for key_name in ("remark1", "remark2", "remark3"):
            match = re.fullmatch(r"厂家型号\s*[:：]\s*(.+)", line.get(key_name, ""))
            if match:
                model = match[1].strip()
                break
    return dict(item=item, project=key[0], bom=key[1], line_id=line.get("line_id", ""),
                manufacturer_model=model,
                quantity=line.get("quantity", ""), unit=line.get("unit", ""),
                replacement_list=[c for c in line.get("replacement_list", ()) if _visible(c, scope)],
                selected_supplier="" if hidden else selected, selection_out_of_scope=hidden,
                note="；".join(notes))


def _read_level(db, keys, scope, *, include_sources=True):
    """Batch related trees by their exact keys, including assemblies without sources."""
    for start in range(0, len(keys), 100):
        batch = keys[start:start+100]
        marks = ",".join("(?,?)" for _ in batch)
        supplier = "s.supplier" if include_sources else "'' as supplier"
        source = ("left join bom_source s on s.project=b.project and s.bom=b.bom and s.item=b.item"
                  if include_sources else "")
        sql = f"""with wanted(project,bom) as (values {marks})
            select w.project,w.bom,b.item,{supplier},v.source_version
              from wanted w left join bom b on b.project=w.project and b.bom=w.bom
              {source}
              left join erp_bom_snapshot v on v.project=w.project and v.bom=w.bom
             where {_scope_filter("boms", scope, "w")} order by w.project,w.bom,b.item"""
        members, versions = defaultdict(dict), {}
        for r in db.execute(sql, tuple(v for k in batch for v in k)):
            key = (r["project"], r["bom"])
            if r["item"] and _visible(r["item"], scope):
                members[key][r["item"]] = r["supplier"] or ""
            if r["source_version"] is not None:
                versions[key] = r["source_version"]
        refs = _references(db, "bom", versions)
        for key in batch:
            sources = members[key]
            ref = refs.get(key, {})
            lines, seen = [], set()
            # Membership can change separately from a snapshot. Do not revive
            # removed rows or use engineering quantities from an old revision.
            if key in versions and ref.get("source_version") == versions[key]:
                for line in ref.get("components", ()):
                    code = line["item"]
                    if code in sources or (line.get("pending_master") and key[0]==LEGACY and _visible(code,scope)):
                        lines.append(_row(code, key, line, sources.get(code,""), scope))
                        seen.add(code)
            # A basic BOM has no per-line quantity. Preserve that distinction
            # from a real zero and keep repeated engineering rows separate.
            lines.extend(_row(c, key, None, s, scope) for c, s in sources.items() if c not in seen)
            yield key, lines


def export_rows(db, item="", **options):
    """List interface for callers which need indexed access to the tree."""
    return list(iter_export_rows(db, item, **options))


def iter_export_rows(db, item="", *, project="", bom="", scope="formal", include_sources=True):
    """Return a level-zero header per product BOM followed by its full subtree.

    Quantities refer to the immediate parent. Alternatives remain annotations
    on their own line, so they never count as additional installed components.
    """
    require(scope in ("formal", "demo", "all"), "数据范围无效")
    require(bool(project) == bool(bom) and (project or item), "请选择物料或完整的项目与 BOM 编号")
    if item:
        require(_visible(item, scope) and (one(db, "select 1 from item where code=?", item)
                or supplement(db,item,scope)),
                "当前数据范围内没有该物料")
    if project == PRODUCT and supplement(db,bom,scope):
        # Use the same traversal as ordinary by-item exports. Each level
        # uses the latest ERP snapshot when available, never a union of lines.
        require(not item or item==bom, "所选物料与 BOM 母件不一致")
        item, project, bom = bom, "", ""

    # Only the legacy project uses a part number as the parent key. Named
    # projects must provide an explicit parent in their current snapshot.
    named = defaultdict(list)
    parent = ""
    if project != LEGACY:
        for code, p, b in project_parents(db, LEGACY, _scope_filter("boms", scope, "s")):
            if (not project or project == p) and _visible(code, scope):
                named[code].append((p, b))
                if (p, b) == (project, bom):
                    parent = code
    if project:
        if project == LEGACY:
            parent = bom
        require(not item or item == parent, "所选物料与 BOM 母件不一致")
        item, roots = parent, [(project, bom)]
    else:
        roots = [(LEGACY, item), *sorted(named[item])]

    count = 0
    for row in _walk(db, roots, scope, named, dict.fromkeys(roots,item), include_sources=include_sources,
                     merge_products=not project or project==LEGACY):
        count += 1
        require(count<1048576, "展开后超过 Excel 工作表行数上限，请按子件分别导出")
        yield row
    require(count or not project, "当前数据范围内没有该项目的 BOM 成员")
    if not count:
        yield dict(_row(item, ("", "")), parent="", level=0)


def member_counts(db, roots, parents):
    """Count exact engineering lines without exporting 50 independent trees."""
    named, items = defaultdict(list), {}
    counts = dict.fromkeys(roots,0)
    for code,p,b in parents:
        named[code].append((p,b))
        items[p,b] = code
    for row in _walk(db, roots, "all", named, items, include_sources=False, merge_products=True):
        if not row["level"]:
            key = (row["project"],row["bom"])
        else:
            counts[key] += 1
            require(counts[key]<1048575,"展开后超过 Excel 工作表行数上限，请按子件分别查询")
    return counts


def _walk(db, roots, scope, named, items, *, include_sources=True, merge_products=False):
    def children(p, code):
        if p == LEGACY:
            return [(LEGACY, code)]
        return sorted(k for k in named.get(code, ()) if k[0] == p)

    # Load each subassembly once even when multiple branches reuse it.
    graph, pending, products = {}, set(roots), {}
    while pending:
        current, pending = sorted(pending), set()
        level = dict(_read_level(db, current, scope, include_sources=include_sources))
        if merge_products:
            missing = [code for (p,code),lines in level.items() if p==LEGACY and not lines and not named.get(code)]
            for code,(header,records) in read_level(db, missing, scope, None).items():
                products[code] = header
                for record in records:
                    row = _row(record["item"], (PRODUCT,code), record, scope=scope)
                    row.update(fallback_description=record["description"],note=record["note"])
                    level[LEGACY,code].append(row)
        for key, lines in level.items():
            graph[key] = lines
            for line in lines:
                pending.update(children(key[0], line["item"]))
        pending.difference_update(graph)

    for root in roots:
        if not graph[root]:
            continue
        item = root[1] if root[0] == LEGACY else items.get(root, "")
        header = _row(item, root)
        if root[0]==LEGACY and item in products:
            product = products[item]
            header.update(project=PRODUCT, fallback_description=product["description"])
            if product["status"]!=1:
                header["note"]="母件已停用，仅供核对"
        if not item:
            header["note"] = "未提供母件料号"
        yield dict(header, parent="", level=0)
        # Path-local cycle detection preserves the same part in unrelated
        # branches. Iterators avoid a recursion limit on deep product trees.
        active = {item}
        stack = [(item, iter(graph[root]))]
        while stack:
            parent, lines = stack[-1]
            line = next(lines, None)
            if line is None:
                stack.pop()
                active.remove(parent)
                continue
            row = dict(line, parent=parent, level=len(stack))
            code = row["item"]
            branches = [k for k in children(root[0], code) if graph[k]]
            if code in active:
                row["note"] = (row["note"] + " 循环引用，已停止向下展开").strip()
            elif branches:
                if len(branches) > 1:
                    row["note"] = (row["note"] + " 存在多个关联 BOM，已分别列出").strip()
                active.add(code)
                stack.append((code, (entry for k in branches for entry in graph[k])))
            yield row
