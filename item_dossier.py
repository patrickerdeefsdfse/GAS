"""Export an item's published homogeneous material records and their report originals."""
import json
import re
import shutil
import tempfile
import zipfile

from core import _weight_total, catalog_links, latest, one, rows
from files import evidence_bytes, report_pdf_signature, stored_file_bytes
from substances import material_components


KINDS = {"TEST": "RoHS", "MSDS": "MSDS"}
GROUP_FILES = {"TEST": "RoHS-测试报告.zip", "MSDS": "MSDS-安全数据表.zip"}


def filename_part(value, fallback):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", value or "")
    return text.encode("utf-8")[:125].decode("utf-8", "ignore").strip(" .") or fallback


def dossier_sources(db, item, scope="all"):
    # An ERP source without a material breakdown still needs a blank template.
    # Do not infer suppliers from manufacturers, or drop historical material links.
    sources=rows(db, """select x.code,coalesce(s.name,'') as name from (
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
        material["reports"] = latest(db, mid, revision)
        material["attachment_names"] = {}
        selected.append(material)
    return selected


def attachment_refs(db, material, kind, issues):
    label = KINDS[kind]
    primary = material["reports"].get(kind)
    if primary:
        yield primary
    else:
        issues.append(f"{material['name']}（{material['id']} 第 {material['revision']} 版）缺少 {label} 主报告。")
    yield from rows(db, """select f.filename,f.sha from material_file_version f
                           where f.material=? and f.revision=? and f.kind=? and f.slot<>'primary' and f.sha<>''
                           and not exists (select 1 from material_file_version n where n.material=f.material
                           and n.revision=f.revision and n.kind=f.kind and n.slot=f.slot and n.version>f.version)
                           order by f.slot""", material["id"], material["revision"], kind)


def write_report_group(db, archive, materials, kind, issues, folder=""):
    label = KINDS[kind]
    names = {}
    # Keep memory bounded by one PDF even when an item has many distinct reports.
    with tempfile.TemporaryFile() as staging:
        with zipfile.ZipFile(staging, "w") as group:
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
                                          f"的 {label} 文件「{ref['filename']}」未打包。{exc}")
                            continue
                        original_name = (ref["filename"] or "").replace("\\", "/").rsplit("/", 1)[-1]
                        stem = re.sub(r"\.pdf$", "", original_name, flags=re.IGNORECASE)
                        name = f"{label}-{len(names)+1:02d}-{filename_part(stem, label)}.pdf"
                        group.writestr(name, data)
                        del data
                        names[sha] = name
                    if names[sha] not in member_names:
                        member_names.append(names[sha])
                material["attachment_names"][kind] = member_names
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


def dossier_package(db, item, suppliers, issues, scope="all"):
    from item_workbook import item_workbook
    from erp_item_profile import describe_items
    from erp_catalog import _scope_filter

    stem = filename_part(item["code"], "物料")
    describe_items(db,[item],_scope_filter("relations",scope,"r"))
    package = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(package, "w") as archive:
            for index,source in enumerate(suppliers or [{"code":"","name":""}],1):
                supplier=source["code"]
                folder=""
                if len(suppliers)>1:
                    # Ordinal prevents collisions between identifiers after filename cleanup.
                    folder=f"{index:03d}-"+filename_part(supplier,"供应商")+"/"
                notes=[]
                materials=published_materials(db,item["code"],supplier,notes) if supplier else []
                if materials:
                    for kind in KINDS:
                        write_report_group(db, archive, materials, kind, notes, folder)
                else:
                    if not supplier:
                        notes.append("当前范围未找到供货关系或材料关联，请核对 ERP 供货来源。")
                    notes.append("此料号尚无可导出的已发布均质材料。「物料明细」仅为待补模板，空白检测值不代表未检出或合规。")
                profile={**item,"supplier_code":supplier,"supplier_name":source["name"]}
                archive.writestr(folder+stem+"-物料明细.xlsx",item_workbook(profile,materials,notes))
                issues.extend(notes)
        package.seek(0)
        return package, stem + "-环保资料.zip"
    except BaseException:
        package.close()
        raise
