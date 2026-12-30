"""Export an item's published homogeneous material records and their report originals."""
from contextlib import nullcontext
from itertools import chain
import json
import re
import shutil
import tempfile
import zipfile

from core import _weight_total, catalog_links, one, rows
from display_labels import display_label, display_model
from dossier_evidence import dossier_reports
from dossier_rows import Rows, Warnings, quiet_progress
from files import evidence_bytes, report_pdf_signature, stored_file_bytes
from substances import material_components


KINDS = {"TEST": "RoHS", "MSDS": "MSDS", "REACH": "REACH", "HALOGEN": "无卤"}
GROUP_FILES = {k: v + ("-安全数据表.zip" if k=="MSDS" else "-测试报告.zip") for k,v in KINDS.items()}


def filename_part(value, fallback):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", value or "")
    return text.encode("utf-8")[:125].decode("utf-8", "ignore").strip(" .") or fallback


def dossier_sources(db, item, scope="all"):
    # An ERP source without a material breakdown still needs a blank template.
    # Do not infer suppliers from manufacturers, or drop historical material links.
    sources=rows(db, """select x.code,coalesce(s.name,'') as name,s.active from (
                        select supplier as code from relation where item=?
                        union select m.supplier from link l join material m on m.id=l.material
                            where l.item=? and m.state<>'DELETED') x
                        left join supplier_master s on s.code=x.code where x.code<>'' order by x.code""",item,item)
    return [s for s in sources if scope=="all" or
            (item.startswith("QA-") or s["code"].startswith("QA-"))==(scope=="demo")]


def published_materials(db, item, supplier, issues):
    catalog = catalog_links(db, item, supplier)
    if catalog["links"] and catalog["total_g"] is None:
        issues.append("此供应商的物料拆分重量不完整，物料重量已留空。")
    positions = {}
    for link in catalog["links"]:
        if link["state"] == "DELETED":
            continue
        revision = abs(link["valid_revision"]) or link["revision"]
        positions.setdefault((link["material"], revision), []).append(link)
    selected = []
    for (mid, revision), links in sorted(positions.items()):
        link = links[0]
        if link["state"] == "PUBLISHED" and link["revision"] == revision:
            material = {"id": mid, **{k: link[k] for k in ("name", "model", "class", "supplier", "state", "revision")}}
            if any(position["valid_revision"] <= 0 for position in links):
                issues.append(f"{mid} 的料号关联待复核，本表列出已发布的第 {revision} 版资料。")
        else:
            archived = one(db, "select snapshot from material_revision where material=? and revision=?", mid, revision)
            material = json.loads(archived["snapshot"]).get("material") if archived else None
            if not material or material.get("state") != "PUBLISHED" or material.get("supplier") != supplier:
                issues.append(f"{mid} 没有可用于此关联的已发布版本，未纳入明细。")
                continue
            issues.append(f"{mid} 的关联正在变更，本次导出该关联原已发布的第 {revision} 版资料。")
        material["item_weight_g"] = catalog["total_g"]
        material["material_weight_g"] = _weight_total([position["grams"] for position in links])
        if material["material_weight_g"] is None:
            issues.append(f"{mid} 第 {revision} 版的使用位置重量不完整，均质材料重量已留空。")
        material["components"] = material_components(db, mid, revision)
        material["reports"] = dossier_reports(db, mid, revision)
        material["attachment_names"] = {}
        selected.append(material)
    return selected


def attachment_refs(db, material, kind, issues):
    label = KINDS[kind]
    primary = material["reports"].get(kind)
    if primary:
        yield primary
    elif kind in ("TEST", "MSDS"):
        issues.append(f"{material['name']}（{material['id']} 第 {material['revision']} 版）缺少 {label} 主报告。")
    yield from rows(db, """select f.filename,f.sha from material_file_version f
                           where f.material=? and f.revision=? and f.kind=? and f.slot<>'primary' and f.sha<>''
                           and not exists (select 1 from material_file_version n where n.material=f.material
                           and n.revision=f.revision and n.kind=f.kind and n.slot=f.slot and n.version>f.version)
                           order by f.slot""", material["id"], material["revision"], kind)


def _report_files(db, group, materials, kind, issues, prefix=""):
    label = KINDS[kind]
    names = {}
    # Keep memory bounded by one PDF even when an item has many distinct reports.
    for material in materials:
        member_names = []
        for ref in attachment_refs(db, material, kind, issues):
            sha = ref["sha"]
            if sha not in names:
                try:
                    data = evidence_bytes(db, ref["id"]) if "id" in ref else stored_file_bytes(db, sha)
                    if not report_pdf_signature(data):
                        raise ValueError("原件内容不是 PDF")
                except (ValueError, OSError) as exc:
                    issues.append(f"{material['name']}（{material['id']} 第 {material['revision']} 版）"
                                  f"的 {label} 文件「{ref['filename']}」未导出。{exc}")
                    continue
                original_name = (ref["filename"] or "").replace("\\", "/").rsplit("/", 1)[-1]
                stem = re.sub(r"\.pdf$", "", original_name, flags=re.IGNORECASE)
                name = f"{label}-{len(names)+1:02d}-{filename_part(stem, label)}.pdf"
                saved = (group.original(prefix+name, sha, len(data), ref.get("id"))
                         if prefix else group.writestr(name, data))
                del data
                names[sha] = saved or name
            if names[sha] not in member_names:
                member_names.append(names[sha])
        material["attachment_names"][kind] = member_names
    return names


def write_report_group(db, archive, materials, kind, issues, folder="", *, direct_prefix=""):
    if direct_prefix:
        _report_files(db, archive, materials, kind, issues, direct_prefix)
        for material in materials:
            material["attachment_names"][kind] = "\n".join(material["attachment_names"][kind])
        return
    # Existing integrations still consume the legacy grouped archive.
    with tempfile.TemporaryFile() as staging:
        with zipfile.ZipFile(staging, "w") as group:
            names = _report_files(db, group, materials, kind, issues)
        if names:
            staging.seek(0)
            if len(names) == 1:
                name = next(iter(names.values()))
                with zipfile.ZipFile(staging) as group, group.open(name) as pdf, archive.open(folder+name, "w") as dest:
                    shutil.copyfileobj(pdf, dest)
            else:
                with archive.open(folder+GROUP_FILES[kind], "w", force_zip64=True) as dest:
                    shutil.copyfileobj(staging, dest)
    prefix = GROUP_FILES[kind] + " / " if len(names) > 1 else ""
    for material in materials:
        material["attachment_names"][kind] = "\n".join(prefix + n for n in material["attachment_names"][kind])


def _source_variants(db,codes,scope):
    """Model alternatives belong to an exact distributor, not every supplier of a part."""
    from erp_catalog import _scope_filter
    from erp_item_profile import _references

    variants={}
    for start in range(0,len(codes),300):
        block=codes[start:start+300]
        marks=",".join("?" for _ in block)
        data=rows(db,f"""select item,supplier,mpn,brand,active from relation r
                       where item in ({marks}) and {_scope_filter("relations",scope,"r")}
                       order by item,supplier,active desc,brand,mpn""",*block)
        for offset in range(0,len(data),350):
            batch=data[offset:offset+350]
            keys=[(r["item"],r["supplier"],r["mpn"],r["brand"]) for r in batch]
            refs=_references(db,"sources",keys)
            for key,r in zip(keys,batch):
                item,supplier,mpn,brand=key
                d=refs.get(key,{}).get("details",{})
                # Keep the four-part source key intact until after the lookup.
                maker=display_label(d.get("manufacturer_name") or brand or d.get("manufacturer_code"))
                model=display_model(d.get("model_name") or mpn, d.get("model_code"), d.get("model_id"))
                variants.setdefault((item,supplier),[]).append((maker,model,bool(r["active"])))
    return variants


def _supplier_status(source):
    return {1:"启用",0:"停用"}.get(source.get("active"),"")


def dossier_package(db, item, suppliers, issues, scope="all", *, single_supplier=False, project="", bom="", files=None,
                    progress=quiet_progress, release_snapshot=None):
    from bom_export_rows import iter_export_rows
    from item_workbook import item_workbook
    from erp_item_profile import describe_items
    from erp_catalog import _scope_filter

    if not single_supplier:
        progress("展开 BOM")
        structure = iter_export_rows(db, item["code"], project=project, bom=bom, scope=scope)
        first = next(structure)
        if first["bom"]:
            warnings = Warnings()
            result = _bom_package(db, chain((first,), structure), scope, warnings, files, progress, release_snapshot)
            issues.extend(warnings)
            return result
    stem = filename_part(item["code"], "物料")
    describe_items(db,[item],_scope_filter("relations",scope,"r"))
    summary=files is not None and not single_supplier
    variants=_source_variants(db,[item["code"]],scope) if summary else {}
    package = tempfile.TemporaryFile() if files is None else None
    try:
        with nullcontext(files) if files is not None else zipfile.ZipFile(package, "w") as archive:
            for index,source in enumerate(suppliers or [{"code":"","name":""}],1):
                supplier=source["code"]
                folder=""
                if len(suppliers)>1:
                    # Ordinal prevents collisions between identifiers after filename cleanup.
                    folder=f"{index:03d}-"+filename_part(supplier,"供应商")+("-" if files is not None else "/")
                progress("核对供应商资料",index)
                notes=[]
                materials=published_materials(db,item["code"],supplier,notes) if supplier else []
                if materials:
                    for kind in KINDS:
                        write_report_group(db, archive, materials, kind, notes, folder,
                                           direct_prefix=folder+stem+"-" if files is not None else "")
                else:
                    if not supplier:
                        notes.append("当前范围未找到供货关系或材料关联，请核对 ERP 供货来源。")
                    notes.append("此料号尚无可导出的已发布均质材料。「物料明细」仅为待补模板，空白检测值不代表未检出或合规。")
                profile={**item,"supplier_code":supplier,"supplier_name":source["name"]}
                if not single_supplier:
                    profile["bom_note"]="未找到以此料号为母件的 BOM，仅导出料号本身。若为产品，请先核对 ERP 的母件和版本。"
                    if profile["bom_note"] not in issues:
                        issues.append(profile["bom_note"])
                if summary:
                    profile.update(variants=variants.get((item["code"],supplier),[]),
                                   supplier_status=_supplier_status(source),
                                   source_status="供货关系" if (item["code"],supplier) in variants
                                   else "仅材料关联" if supplier else "未获取",
                                   note=profile["bom_note"],level=0)
                archive.writestr(folder+stem+"-物料明细.xlsx",item_workbook(profile,materials,notes,summary=summary))
                issues.extend(notes)
        if files is not None:
            return files, ""
        package.seek(0)
        return package, stem + "-环保资料.zip"
    except BaseException:
        if package is not None:
            package.close()
        raise


def _bom_profiles(db, codes, scope):
    """Batch master data. Only load a material breakdown for an actual link."""
    from erp_catalog import _scope_filter
    from erp_item_profile import describe_items
    items, sources = {}, {}
    for start in range(0, len(codes), 300):
        block = codes[start:start+300]
        marks = ",".join("?" for _ in block)
        profiles = rows(db, f"select code,description from item where code in ({marks})", *block)
        if profiles:
            describe_items(db, profiles, _scope_filter("relations", scope, "r"))
            items.update((r["code"], r) for r in profiles)
        data = rows(db, f"""with sources as (
            select item,supplier,active,0 as linked from relation r where item in ({marks})
              and {_scope_filter("relations", scope, "r")}
            union all select l.item,m.supplier,0,1 from link l join material m on m.id=l.material
              where l.item in ({marks}) and m.state<>'DELETED')
            select x.item,x.supplier,max(x.active) as enabled,max(x.linked) as linked,
                   s.name,s.active from sources x left join supplier_master s on s.code=x.supplier
             where x.supplier<>'' group by x.item,x.supplier,s.name,s.active order by x.item,x.supplier""",
            *block, *block)
        for r in data:
            if scope=="all" or r["supplier"].startswith("QA-")== (scope=="demo"):
                sources.setdefault(r["item"], {})[r["supplier"]] = r
    return items, sources


def _bom_package(db, structure, scope, issues, files, progress=quiet_progress, release_snapshot=None):
    # The same subassembly can occur on thousands of paths. Keep one metadata
    # record per part/source, and replay the actual occurrences in their original
    # order from an automatically removed file. No Cartesian product in memory.
    with Rows() as lines:
        codes = {}
        index = 0
        for row in structure:
            if row["level"]:
                index += 1
            if row["item"]:
                codes[row["item"]] = None
            if row["note"]:
                issues.append(f"{row['bom']} {row['item']} {row['note']}")
            lines.append(dict(row, index=index if row["level"] else None))
            if lines.count % 512 == 0:
                progress("展开 BOM", lines.count)
        return _bom_files(db, lines, list(codes), scope, issues, files, progress, release_snapshot)


def _bom_files(db, lines, codes, scope, issues, files, progress, release_snapshot):
    from item_workbook import item_workbook

    progress("核对供货关系")
    profiles, sources = _bom_profiles(db, codes, scope)
    variants = _source_variants(db,codes,scope)
    seen, unique = {}, {}

    def candidates():
        for line in lines:
            chosen = line["selected_supplier"]
            pool = sources.get(line["item"], {})
            options = [chosen] if chosen else (() if line["selection_out_of_scope"] else pool)
            for pos, supplier in enumerate(options or ("",)):
                yield line, pos, supplier, pool.get(supplier, {})

    progress("核对均质材料")
    for row, _, supplier, source in candidates():
        code = row["item"]
        key = (code, supplier)
        if key in seen:
            continue
        if len(seen) % 128 == 0:
            progress("核对均质材料", len(seen))
        notes = []
        materials = published_materials(db, code, supplier, notes) if source.get("linked") else []
        if not supplier and code and not row["selection_out_of_scope"]:
            notes.append("未找到供货关系或材料关联。")
        elif supplier and not source.get("enabled"):
            notes.append("未找到有效供货关系，请核对来源。")
        if supplier and not materials:
            notes.append("暂无已发布的均质材料，检测值留空。")
        issues.extend(f"{code} {supplier} {note}" for note in notes)
        seen[key] = materials
        for material in materials:
            unique[(material["id"],material["revision"])] = material

    def entries():
        for row, pos, supplier, source in candidates():
            code = row["item"]
            key = (code, supplier)
            label = ("BOM 已指定" if row["selected_supplier"] else "候选（未指定）" if supplier else "未获取")
            if supplier and not source.get("enabled"):
                label += " · 供货待核对"
            entry = {**profiles.get(code, {"code":code, "description":row.get("fallback_description","")}), **row,
                     "first":not pos, "source_status":label, "variants":variants.get(key,[]),
                     "supplier_code":supplier, "supplier_name":source.get("name") or "",
                     "supplier_status":_supplier_status(source)}
            yield entry, seen[key]

    first = next(entries())[0]
    stem = filename_part(first["code"] or first["bom"], "产品")
    package = tempfile.TemporaryFile() if files is None else None
    try:
        with nullcontext(files) if files is not None else zipfile.ZipFile(package, "w") as archive:
            if unique:
                for kind in KINDS:
                    progress(f"核对 {KINDS[kind]} 原件")
                    write_report_group(db, archive, unique.values(), kind, issues,
                                       direct_prefix=stem+"-" if files is not None else "")
                for materials in seen.values():
                    for m in materials:
                        m["attachment_names"] = unique[(m["id"],m["revision"])]["attachment_names"]
            if release_snapshot:
                release_snapshot()  # The following Excel work needs no open DB transaction.
            progress("写入清单")
            name = stem + "-物料明细.xlsx"
            with (files.workbook(name) if files is not None else archive.open(name, "w")) as output:
                item_workbook(first, [], issues, entries=entries, output=output, progress=progress)
        if files is not None:
            return files, ""
        package.seek(0)
        return package, stem+"-BOM环保资料.zip"
    except BaseException:
        if package is not None:
            package.close()
        raise
