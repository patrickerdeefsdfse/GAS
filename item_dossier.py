"""Export an item's published homogeneous material records and their report originals."""
import json
import re
import shutil
import tempfile
import zipfile

from core import latest, one, rows
from files import evidence_bytes, report_pdf_signature, stored_file_bytes
from substances import material_components


KINDS = {"TEST": "RoHS", "MSDS": "MSDS"}
GROUP_FILES = {"TEST": "RoHS-测试报告.zip", "MSDS": "MSDS-安全数据表.zip"}


def filename_part(value, fallback):
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", value or "")
    return text.encode("utf-8")[:125].decode("utf-8", "ignore").strip(" .") or fallback


def dossier_sources(db, item):
    return rows(db, """select distinct m.supplier as code,coalesce(s.name,m.supplier) as name
                       from link l join material m on m.id=l.material
                       left join supplier_master s on s.code=m.supplier
                       where l.item=? and m.state<>'DELETED' order by code""", item)


def published_materials(db, item, supplier, issues):
    links = rows(db, """select distinct m.id,m.name,m.model,m.class,m.supplier,m.state,m.revision,l.valid_revision
                        from link l join material m on m.id=l.material
                        where l.item=? and m.supplier=? and m.state<>'DELETED'
                        order by m.id,l.valid_revision""", item, supplier)
    selected = {}
    for link in links:
        mid, valid = link["id"], link["valid_revision"]
        revision = abs(valid) if valid else link["revision"]
        if (mid, revision) in selected:
            continue
        if link["state"] == "PUBLISHED" and link["revision"] == revision:
            material = link.copy()
            if valid <= 0:
                issues.append(f"{mid} 的料号关联待复核，本表列出已发布的第 {revision} 版资料。")
        else:
            archived = one(db, "select snapshot from material_revision where material=? and revision=?", mid, revision)
            material = json.loads(archived["snapshot"]).get("material") if archived else None
            if not material or material.get("state") != "PUBLISHED" or material.get("supplier") != supplier:
                issues.append(f"{mid} 没有可用于此关联的已发布版本，未纳入明细。")
                continue
            issues.append(f"{mid} 的关联正在变更，本次导出该关联原已发布的第 {revision} 版资料。")
        material["components"] = material_components(db, mid, revision)
        material["reports"] = latest(db, mid, revision)
        material["attachment_names"] = {}
        selected[mid, revision] = material
    return list(selected.values())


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


def write_report_group(db, archive, materials, kind, issues):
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
                with zipfile.ZipFile(staging) as group, group.open(name) as pdf, archive.open(name, "w") as dest:
                    shutil.copyfileobj(pdf, dest)
            else:
                with archive.open(GROUP_FILES[kind], "w", force_zip64=True) as dest:
                    shutil.copyfileobj(staging, dest)
    prefix = GROUP_FILES[kind] + " / " if len(names) > 1 else ""
    for material in materials:
        material["attachment_names"][kind] = "\n".join(prefix + n for n in material["attachment_names"][kind])


def dossier_package(db, item, materials, issues):
    from item_workbook import item_workbook

    stem = filename_part(item["code"], "物料")
    package = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(package, "w") as archive:
            for kind in KINDS:
                write_report_group(db, archive, materials, kind, issues)
            archive.writestr(stem + "-物料明细.xlsx", item_workbook(item, materials, issues))
        package.seek(0)
        return package, stem + "-环保资料.zip"
    except BaseException:
        package.close()
        raise
