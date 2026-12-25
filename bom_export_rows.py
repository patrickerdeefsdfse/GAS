"""Expand the current ERP product structure for employee detail exports."""
from collections import defaultdict

from core import one, require
from erp_catalog import _scope_filter
from erp_item_profile import _references, project_parents
from erp_legacy_bom import PROJECT as LEGACY


def _visible(code, scope):
    return scope == "all" or code.startswith("QA-") == (scope == "demo")


def _row(item, key, line=None, selected="", scope="all"):
    line = line or {}
    hidden = bool(selected and not _visible(selected, scope))
    return dict(item=item, project=key[0], bom=key[1], line_id=line.get("line_id", ""),
                quantity=line.get("quantity", ""), unit=line.get("unit", ""),
                replacement_list=[c for c in line.get("replacement_list", ()) if _visible(c, scope)],
                selected_supplier="" if hidden else selected, selection_out_of_scope=hidden,
                note="已选供应商不在当前数据范围" if hidden else "")


def _read_level(db, keys, scope):
    """Batch related trees by their exact keys, including assemblies without sources."""
    for start in range(0, len(keys), 100):
        batch = keys[start:start+100]
        marks = ",".join("(?,?)" for _ in batch)
        sql = f"""with wanted(project,bom) as (values {marks})
            select b.project,b.bom,b.item,s.supplier,v.source_version
              from wanted w join bom b on b.project=w.project and b.bom=w.bom
              left join bom_source s on s.project=b.project and s.bom=b.bom and s.item=b.item
              left join erp_bom_snapshot v on v.project=b.project and v.bom=b.bom
             where {_scope_filter("boms", scope, "b")} order by b.project,b.bom,b.item"""
        members, versions = defaultdict(dict), {}
        for r in db.execute(sql, tuple(v for k in batch for v in k)):
            if _visible(r["item"], scope):
                key = (r["project"], r["bom"])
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
                    if code in sources:
                        lines.append(_row(code, key, line, sources[code], scope))
                        seen.add(code)
            # A basic BOM has no per-line quantity. Preserve that distinction
            # from a real zero and keep repeated engineering rows separate.
            lines.extend(_row(c, key, None, s, scope) for c, s in sources.items() if c not in seen)
            yield key, lines


def export_rows(db, item="", *, project="", bom="", scope="formal"):
    """Return a level-zero header per product BOM followed by its full subtree.

    Quantities refer to the immediate parent. Alternatives remain annotations
    on their own line, so they never count as additional installed components.
    """
    require(scope in ("formal", "demo", "all"), "数据范围无效")
    require(bool(project) == bool(bom) and (project or item), "请选择物料或完整的项目与 BOM 编号")
    if item:
        require(_visible(item, scope) and one(db, "select 1 from item where code=?", item),
                "当前数据范围内没有该物料")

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

    output = []
    for row in _walk(db, roots, scope, named, dict.fromkeys(roots,item)):
        output.append(row)
        require(len(output)<1048576, "展开后超过 Excel 工作表行数上限，请按子件分别导出")
    require(output or not project, "当前数据范围内没有该项目的 BOM 成员")
    return output or [dict(_row(item, ("", "")), parent="", level=0)]


def member_counts(db, roots, parents):
    """Count exact engineering lines without exporting 50 independent trees."""
    named, items = defaultdict(list), {}
    counts = dict.fromkeys(roots,0)
    for code,p,b in parents:
        named[code].append((p,b))
        items[p,b] = code
    for row in _walk(db, roots, "all", named, items):
        if not row["level"]:
            key = (row["project"],row["bom"])
        else:
            counts[key] += 1
            require(counts[key]<1048575,"展开后超过 Excel 工作表行数上限，请按子件分别查询")
    return counts


def _walk(db, roots, scope, named, items):
    def children(p, code):
        if p == LEGACY:
            return [(LEGACY, code)]
        return sorted(k for k in named.get(code, ()) if k[0] == p)

    # Load each subassembly once even when multiple branches reuse it.
    graph, pending = {}, set(roots)
    while pending:
        current, pending = sorted(pending), set()
        for key, lines in _read_level(db, current, scope):
            graph[key] = lines
            for line in lines:
                pending.update(children(key[0], line["item"]))
        pending.difference_update(graph)

    for root in roots:
        if not graph[root]:
            continue
        item = root[1] if root[0] == LEGACY else items.get(root, "")
        header = _row(item, root)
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
