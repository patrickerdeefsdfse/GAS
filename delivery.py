from contextlib import nullcontext
from io import BytesIO
import json
import os
import re
import tempfile
import unicodedata
import zipfile
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from openpyxl import Workbook
from core import assess, audit, bom_sources, catalog_links, js, latest, one, require, rows, standards_for
from display_labels import display_label
from files import attachment_root, evidence_bytes, retention_metadata
from reports import add_library_status
from substances import material_components, readable_labels
from material_policy import check_claims
from customer_layouts import binding, boss_declaration, delivery_material, layout_workbook
from supplemental_results import CATALOG, KEYS


_XML_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def spreadsheet(headers, records):
    w = Workbook()
    sheet = w.active
    sheet.title = "清单"
    for row,values in enumerate(chain([headers],records),start=1):
        for column,value in enumerate(values,start=1):
            if isinstance(value,str):
                cell = sheet.cell(row=row,column=column,value=_XML_CONTROL.sub("�",value))
                cell.data_type = "s"
            else:
                sheet.cell(row=row,column=column,value=value)
    sheet.freeze_panes="A2"
    sheet.auto_filter.ref=sheet.dimensions
    out=BytesIO()
    w.save(out)
    return out.getvalue()


def supplemental_rows(assays, evidence):
    for eid,assay in sorted(assays.items()):
        source=evidence[eid]
        for substance in CATALOG[assay["kind"]]:
            value=assay["readings"].get(substance["key"])
            if value is None or value=="":
                continue
            yield [", ".join(sorted(assay["items"])),source["material"],source["revision"],assay["kind"],
                   substance["key"],substance["zh"],substance["en"],substance["cas"],value,"ppm",
                   source["number"],source["filename"],source["path"],source["sha256"],assay["issued"],assay["expires"]]


IMPACT_PREVIEW_ROWS = 500
IMPACT_EXPORT_ROWS = 20000
IMPACT_QUERY_HINT = "请至少输入两个字母、数字或汉字，也可以输入单个汉字如铅，或用 / 查看其它成分。"


def impact(db, query, *, export=False, preview=False):
    require(isinstance(query, str) and len(query) <= 400, "物质名称、别名或 CAS 查询内容不能超过 200 字。")
    term = unicodedata.normalize("NFKC", query).casefold().strip()
    require(len(term) <= 200 and term.isprintable() and (term == "/" or re.fullmatch(r"[\u3400-\u9fff]", term)
            or sum(c.isalnum() for c in term) >= 2), IMPACT_QUERY_HINT)
    # Preserve the original array contract for integrations. New UI requests
    # explicitly opt in to previews with a flag indicating further matches.
    preview = preview and not export
    limit = IMPACT_EXPORT_ROWS if export else IMPACT_PREVIEW_ROWS if preview else 1000
    # Normalize in Python so SQLite and PostgreSQL agree on full-width text and Unicode casefold.
    # Substring matching treats %, _ and backslash literally; user input never becomes SQL syntax.
    matches = {}
    # Reverse search covers business compositions, regardless of the dictionary's size.
    other_names=set()
    candidates = db.execute("""select ch.cas,ch.name,a.term,l.name_zh,l.name_en,null as other_name from (select distinct cas from composition) used
                              join chemical ch on ch.cas=used.cas left join alias a on a.cas=ch.cas
                              left join chemical_labels l on l.cas=ch.cas
                              union all select distinct '/',null,null,null,null,ol.name from composition_other_line ol where ol.name<>''""")
    for chemical in candidates:
        if chemical["other_name"]:
            if term in unicodedata.normalize("NFKC",chemical["other_name"]).casefold():
                other_names.add(chemical["other_name"])
            continue
        for field, value in (("cas", chemical["cas"]), ("name", chemical["name"]), ("alias", chemical["term"]),
                             ("name", chemical["name_zh"]), ("name", chemical["name_en"])):
            if value is not None and term in unicodedata.normalize("NFKC", value).casefold():
                cas = chemical["cas"]
                if cas not in matches:
                    labels = readable_labels(dict(chemical))
                    matches[cas] = {"by": set(), "terms": set(),
                                    "substance": labels["name_zh"] or labels["name_en"] or labels["name"]}
                match = matches[cas]
                match["by"].add(field)
                match["terms"].add(value)
    found = []
    chemical_ids = sorted(matches)
    # Batch the joined lookup, rather than running one query per substance/material.
    # Keep within the traditional SQLite parameter limit without a database-specific extension.
    # Filter other substances before the LIMIT, so an unrelated "/" row cannot
    # crowd out the exact names found above. Use disjoint batches with one budget.
    targets = [("c.cas", chemical_ids)]
    if other_names and "/" not in matches:
        targets.append(("ol.name", sorted(other_names)))
    for column, batch in ((column, values[i:i+500]) for column, values in targets for i in range(0, len(values), 500)):
        if len(found) > limit:
            break
        placeholders = ",".join("?" for _ in batch)
        found.extend(rows(db,"""select distinct c.cas,m.id material,m.name,m.supplier,m.state,coalesce(ol.ppm,c.ppm) as ppm,
             ol.name as other_name,ol.line_no,
             c.revision,m.revision as current_revision,(c.revision<>m.revision) as history,
             l.item,b.bom,b.project from composition c
             left join composition_other_line ol on ol.material=c.material and ol.revision=c.revision and ol.cas=c.cas
             join material m on m.id=c.material
             left join link l on l.material=m.id left join bom b on b.item=l.item
             where m.state<>'DELETED' and """ + column + """ in (""" + placeholders + """) and (
               c.revision=m.revision or (
                 m.state<>'PUBLISHED' and c.revision=coalesce((
                   select max(h.revision) from material_revision h where h.material=m.id and h.revision<m.revision),m.revision-1)
                 and not exists(select 1 from discarded_material_revision d where d.material=c.material and d.revision=c.revision)
                 and not exists(select 1 from composition n left join composition_other_line nol
                                  on nol.material=n.material and nol.revision=n.revision and nol.cas=n.cas
                                  where n.material=m.id and n.revision=m.revision and n.cas=c.cas
                                  and (n.cas<>'/' or coalesce(nol.name,'')=coalesce(ol.name,'')))
               )
             ) order by material,l.item,b.project,b.bom,c.cas,ol.line_no limit ?""", *batch, limit + 1 - len(found)))
    more = len(found) > limit
    if more and not preview:
        require(False, f"影响清单超过 {limit} 行，请缩小查询范围后再导出。" if export
                else f"影响清单超过 {limit} 行，请缩小查询范围或导出 Excel。")
    results=[]
    for record in found[:limit]:
        matched=matches.get(record["cas"])
        if not matched and record["other_name"] not in other_names:
            continue
        if not matched:
            matched={"by":{"name"},"terms":{record["other_name"]}}
        record["substance"] = record["other_name"] or matched["substance"]
        record["matched_by"] = sorted(matched["by"])
        record["matched_terms"] = sorted(matched["terms"])
        record["composition_source"] = "previous_revision_fallback" if record["history"] else "current_revision"
        record["history_note"] = "修订尚未发布，当前修订未填写此物质，展示上一修订成分供追溯；不代表当前已认证。" if record["history"] else None
        results.append(record)
    results.sort(key=lambda record: (record["material"] or "",record["item"] or "",record["project"] or "",
                                     record["bom"] or "",record["cas"],record["line_no"] or 0))
    if export:
        for record in results:
            record["project"] = display_label(record["project"])
    return {"records": results, "more": more, "export_limit": IMPACT_EXPORT_ROWS} if preview else results


def item_export(db, item):
    """Internal parts register with provenance and state for each material row."""
    from portal import material_return_context

    require(one(db,"select code from item where code=?",item),"料号不存在")
    links = catalog_links(db,item)["links"]
    materials = {}
    for link in links:
        materials.setdefault(link["material"],{
            "id":link["material"],"revision":link["revision"],"state":link["state"],
        })
    add_library_status(db,list(materials.values()))
    material_return_context(db, materials.values())
    states = {"DRAFT":"草稿","REVIEW":"待审核","PUBLISHED":"通过"}
    report_kinds = (("TEST","RoHS 测试报告","rohs_expiry_revision"),("MSDS","MSDS 文件","msds_expiry_revision"))
    source_revisions = {(material["id"],revision) for material in materials.values()
                        for revision in (material["revision"],material["rohs_expiry_revision"],material["msds_expiry_revision"])
                        if revision is not None}
    reports = {source: latest(db,*source) for source in source_revisions}

    def report_refs(material, library=False):
        refs = []
        for kind, label, expiry_revision in report_kinds:
            revision = material[expiry_revision] if library else material["revision"]
            report = reports.get((material["id"],revision),{}).get(kind)
            if report:
                refs.append(f"{label} {report['number']}（第 {revision} 版，失效日期 {report['expires'] or '待核实'}）")
        return "、".join(refs)

    result = []
    for link in links:
        material = materials[link["material"]]
        path = link["path"] and json.loads(link["path"])
        if path is not None:
            path = " / ".join(f"{step['name']} × {step.get('qty','待核实')}" for step in path) or "直接关联"
        if link["state"]=="PUBLISHED" and link["valid_revision"]==0:
            relation = "关联变更待复核"
        elif link["valid_revision"]!=link["revision"]:
            relation = "待重认证"
        else:
            relation = "已确认" if link["state"]=="PUBLISHED" else "随材料待审"
        flow_state = "驳回" if material.get("returned") else states.get(material["state"],"待核实")
        current_reports = report_refs(material)
        status_reports = report_refs(material, library=True)
        status_reference = "见当前版本报告" if status_reports and status_reports == current_reports else status_reports
        result.append([item,link["material"],link["name"],link["supplier"],link["revision"],
                       flow_state,material["report_status"],relation,path,link["quantity"],link["weight"],
                       link["unit"],link["grams"],current_reports,status_reference])
    return spreadsheet(["物料编码","均质材料编码","均质名称","填报供应商","版本","流程状态","报告状态","关联状态",
                        "使用位置","材料数量","单个材料重量","重量单位","用量重量（g）","当前版本报告","报告状态依据"],result)


def test_values_text(report):
    try:
        readings = json.loads((report or {}).get("values_json") or "{}")
    except (ValueError,TypeError):
        return ""
    if not isinstance(readings,dict):
        return ""
    return "; ".join(f"{key} {value:g} ppm" if type(value) in (int,float) else f"{key} {value}"
                     for key,value in sorted(readings.items()))


DELIVERY_ACTIONS = {
    "setup": ("环保负责人 · 模板与标准", "核实客户要求的模板和标准版本，在系统维护后重新预检。"),
    "source": ("采购或物料负责人 · 供货来源", "核实项目使用的供应商、品牌和型号，以及对应的拆分和用量。"),
    "materials": ("供应商与资料经办人 · 补充资料", "打开对应料号或材料档案，补齐缺少的资料，再提交审核。"),
    "review": ("环保审核员 · 核对依据", "从预检明细打开判定依据，核对样品、报告版本和适用规则。"),
}


def delivery_actions(summary, guide=None):
    by_category = {}
    for gap in summary["gaps"]:
        if gap["issue"] == "PENDING" and gap.get("detail", {}).get("gaps"):
            continue
        category = gap.get("category", "review")
        facts = by_category.setdefault(category, {})
        key = (gap["customer"], gap.get("item"), gap.get("material"), gap["issue"])
        facts[key] = {field:gap[field] for field in ("customer","item","material","issue") if field in gap}
    result=[]
    for category,(owner,instruction) in DELIVERY_ACTIONS.items():
        if category in by_category:
            facts=by_category[category]
            first=next(iter(facts.values()))
            subject=" · ".join(str(first[k]) for k in ("customer","item","material") if first.get(k))
            focus=(subject+"：" if subject else "")+first["issue"]
            result.append(dict(owner=owner,action=guide["checks"][category] if guide else instruction,
                               focus=focus,count=len(facts),examples=list(facts.values())[:5]))
    return result


def _file_label(value):
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', "_", text)[:24].strip(" .")


def package(db, project, bom, customers, preview, actor, record_audit=True, *, mode="formal", files=None):
    """Write to an optional caller-owned file set, or return the legacy archive stream."""
    require(mode in ("formal","working"),"请选择有效的资料包类型")
    working=mode=="working"
    require(isinstance(customers,list) and customers and all(isinstance(customer,str) and customer.strip()
            for customer in customers) and len(customers)==len(set(customers)),"请选择客户")
    sources = {item["item"]:item for item in bom_sources(db,project,bom)["items"]}
    project_label = display_label(project)
    items=[{"code":s["item"],"description":s["description"]} for s in sources.values()]
    plans=[]
    gaps=[]
    checked={}
    for customer in customers:
        tpl=one(db,"select * from template where customer=? and active=1",customer)
        if not tpl:
            gaps.append(dict(customer=customer,issue="缺客户模板",category="setup"))
            if not working:
                continue
            tpl={"version":None,"mapping":js({"BOM 料号":"item","物料名称":"description","供应商":"supplier",
                 "均质材料":"name","用量（g）":"grams","RoHS 报告":"report","MSDS 报告":"msds","已登记读数":"test_values"}),"surveys":"[]"}
        mapping=json.loads(tpl["mapping"])
        if working and "item" not in mapping.values():
            header="BOM 料号"
            while header in mapping:
                header+="（系统）"
            mapping={header:"item",**mapping}
        layout=binding(db,customer,tpl["version"])
        layout_materials=[]
        output=[]
        evidence={}
        assays={}
        declarations=[]
        standard_gaps=standards_for(db,customer)[2] if working else []
        for i in items:
            item=i["code"]
            source = sources[item]
            supplier = source["supplier"]
            base=dict(item=item,description=i["description"],project=project_label,bom=bom,customer=customer,
                      version=tpl["version"],supplier=supplier)
            source_issue=""
            if source.get("pending_replacements"):
                gaps.append(dict(customer=customer,item=item,category="source",
                                 issue="替代料待补主档，尚未判定合规："+"、".join(source["pending_replacements"])))
            if source.get("pending_master"):
                source_issue="R31 子件待补主档，尚未判定合规"
            elif not source["valid"]:
                source_issue="BOM 选定供应商已失效或交易关系已删除，请重新选源"
            elif working:
                options=[o for o in source["options"] if supplier is None or o["supplier"]==supplier]
                if len(options)!=1:
                    source_issue="请为此 BOM 行选定唯一的有效供货来源"
                else:
                    supplier=base["supplier"]=options[0]["supplier"]
                    source_issue=options[0].get("source_issue")
            if source_issue:
                gaps.append(dict(customer=customer,item=item,issue=source_issue,category="source"))
                if working:
                    if not source["valid"]:
                        base["supplier"]=None
                    gaps.extend(dict(customer=customer,item=item,issue=issue,category="setup") for issue in standard_gaps)
                    gaps.append(dict(customer=customer,item=item,issue="缺少该供货来源已确认的均质材料拆分",category="materials"))
                    gaps.append(dict(customer=customer,item=item,issue="缺少该供货来源已确认的拆分重量",category="materials"))
                    output.append([base.get(field) for field in mapping.values()])
                    layout_materials.append({**base,"parts":[]})
                continue
            result=assess(db,item,customer,supplier=supplier,checked=checked)
            if result["verdict"]!="PASS":
                gaps.append(dict(customer=customer,item=item,issue=result["verdict"],detail=result,category="review"))
                source_issues={option["source_issue"] for option in source["options"] if option.get("source_issue")}
                for reason in result["gaps"]:
                    category="source" if reason in source_issues else "setup" if reason.startswith("缺少已批准的标准版本") else "review"
                    gaps.append(dict(customer=customer,item=item,issue=reason,category=category))
            tree=catalog_links(db,item,supplier=supplier)
            if tree["total_g"] is None:
                gaps.append(dict(customer=customer,item=item,issue=tree["weight_gap"] or "缺少拆分或重量",
                                 category="source" if tree["weight_gap"] else "materials"))
            if working and not tree["links"]:
                output.append([base.get(field) for field in mapping.values()])
                layout_materials.append({**base,"parts":[]})
            for l in tree["links"]:
                mid,rev=l["material"],l["revision"]
                surveys=[s["name"] for s in rows(db,"select name from survey where material=? and revision=?",mid,rev)]
                missing=sorted(set(json.loads(tpl["surveys"]))-set(surveys))
                if missing:
                    gaps.append(dict(customer=customer,item=item,material=mid,issue="缺调查 "+", ".join(missing),category="materials"))
                reports=latest(db,mid,rev)
                if working:
                    for kind in ("TEST","MSDS"):
                        if not reports.get(kind):
                            gaps.append(dict(customer=customer,item=item,material=mid,
                                issue="缺少 "+("RoHS" if kind=="TEST" else kind)+" 报告",category="materials"))
                report=reports.get("TEST")
                claims=[]
                if report:
                    try:
                        claims=check_claims(db,report["id"],l["class"],approve=True,delivery_customer=customer)
                    except ValueError as error:
                        gaps.append(dict(customer=customer,item=item,material=mid,issue=str(error),category="review"))
                        if not working:
                            continue
                included=["TEST","MSDS"]
                for kind in ("HALOGEN","REACH"):
                    ref=reports.get(kind)
                    if not ref:
                        continue
                    readings={k:v for k,v in json.loads(ref["values_json"] or "{}").items()
                              if k in KEYS[kind] and v is not None and v!=""}
                    if not working and not layout and not readings:
                        continue
                    eid=ref["id"]
                    included.append(kind)
                    if eid not in assays:
                        if preview or not working:
                            try:
                                evidence_bytes(db,eid)
                            except (ValueError,OSError):
                                gaps.append(dict(customer=customer,item=item,material=mid,issue=kind+" 原件缺失或摘要不一致",category="materials"))
                        assays[eid]=dict(items=set(),kind=kind,issued=ref["issued"],expires=ref["expires"],readings=readings)
                    assays[eid]["items"].add(item)
                if preview or (not working and (result["verdict"]!="PASS" or tree["total_g"] is None or missing)):
                    continue
                if not working:
                    for claim in claims or [{}]:
                        declarations.append([customer,project_label,bom,item,mid,rev,result["verdict"],js(result["versions"]),
                            report["number"],claim.get("substance"),claim.get("code","无已选条款"),claim.get("description"),
                            claim.get("rationale"),claim.get("expires"),claim.get("customer_acceptance"),
                            claim.get("basis_filename"),claim.get("basis_sha"),claim.get("approved_by")])
                for kind in included:
                    if kind not in reports:
                        continue
                    report = reports[kind]
                    eid = report["id"]
                    path = f"reports/{eid}-{report['kind']}.pdf"
                    if files is not None:
                        label = _file_label(report["number"] or mid)
                        path = f"{eid}-{'RoHS' if kind == 'TEST' else kind}-{label}.pdf"
                    ref=evidence.setdefault(eid,{
                        "material": mid, "revision": rev, "number": report["number"],
                        "filename": report["filename"], "sha256": report["sha"],
                        "path": path, "retention": retention_metadata()
                    })
                    if working:
                        item_codes=ref.setdefault("items",[])
                        if not item_codes or item_codes[-1]!=item:
                            item_codes.append(item)
                values=dict(**base,verdict=None if working and result["verdict"]=="PENDING" else result["verdict"],material=mid,name=l["name"],
                     material_revision=rev,unit=l["unit"],weight=l["weight"],quantity=l["quantity"],
                     model=l["model"],maker=l["maker"],
                     grams=l["grams"],report=reports.get("TEST",{}).get("number"),msds=reports.get("MSDS",{}).get("number"),
                     surveys=", ".join(surveys),pfas_survey="已登记 PFAS 调查" if "PFAS" in surveys else "尚未登记")
                values["supplier"]=l["supplier"]
                if any(field in ("cas","composition") for field in mapping.values()):
                    parts=material_components(db,mid,rev)
                    values["cas"]=", ".join(part["cas"] for part in parts if part["cas"]!="/")
                    values["composition"]="; ".join(
                        f"{(part['other_name'] or '其它') if part['cas']=='/' else part['cas']} {part['ppm']:g} ppm"
                        +(f"（{part['remark']}）" if part["cas"]=="/" and part["remark"] else "") for part in parts)
                if "test_values" in mapping.values():
                    values["test_values"]=test_values_text(reports.get("TEST"))
                output.append([values[v] for v in mapping.values()])
                if layout:
                    layout_materials.append(delivery_material(db,values,l,reports,claims))
        plans.append((customer,tpl["version"],mapping,output,evidence,declarations,layout,layout_materials,assays))
    summary=dict(project=project,bom=bom,customers=customers,item_count=len(items),ready=not gaps,gaps=gaps)
    if working:
        summary["mode"]="working"
    if preview or (gaps and not working):
        return summary,None
    stream = None
    if files is None:
        export_dir = Path(os.environ.get("ENV_EXPORT_DIR", attachment_root(db).parent / "exports"))
        export_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
        stream = tempfile.TemporaryFile(mode="w+b", dir=export_dir)
    returning_stream = False
    try:
        destination = nullcontext(files) if files is not None else zipfile.ZipFile(stream,"w",zipfile.ZIP_DEFLATED,allowZip64=True)
        with destination as z:
            manifest=[]
            for n,(customer,version,mapping,output,evidence,declarations,layout,layout_materials,assays) in enumerate(plans,1):
                folder = f"customer-{n}/" if files is None else ""
                prefix = f"客户{n:02d}-{_file_label(customer)}-" if files is not None else ""

                def write_file(name, data):
                    # Manifest paths are relative to folder. A flat writer may sanitize
                    # or shorten a filename, so use its final name in every index.
                    actual = z.writestr(folder + prefix + name, data)
                    return actual or prefix + name

                for eid in sorted(evidence):
                    ref=evidence[eid]
                    try:
                        original=evidence_bytes(db,eid)
                    except (ValueError,OSError):
                        gap=dict(customer=customer,material=ref["material"],report=ref["number"],
                                 issue="报告原件缺失、不可读或摘要不一致",category="materials")
                        if working:
                            gaps.extend(dict(gap,item=item) for item in ref["items"])
                        else:
                            gaps.append(gap)
                        summary["ready"]=False
                        if not working:
                            return summary,None
                        ref["path"]=None
                    else:
                        ref["path"] = (files.original(prefix + ref["path"], ref["sha256"], len(original), eid)
                                       if files is not None else write_file(ref["path"], original))
                        del original
                manifest.append(dict(customer=customer,version=version,folder=folder,
                                     generated_at=datetime.now(timezone.utc).isoformat(),
                                     reports=[evidence[eid] for eid in sorted(evidence)]))
                if working:
                    pending=[g for g in gaps if g["customer"]==customer]
                    # A working copy never certifies a row with unresolved delivery prerequisites.
                    blocked={g.get("item") for g in pending}
                    fields=list(mapping.values())
                    item_column=fields.index("item")
                    for col,key in enumerate(fields):
                        if key=="verdict":
                            for row in output:
                                if row[col]=="PASS" and (None in blocked or row[item_column] in blocked):
                                    row[col]=None
                    for row in layout_materials:
                        if row.get("verdict")=="PASS" and (None in blocked or row["item"] in blocked):
                            row["verdict"]=None
                    manifest[-1].update(mode="working",ready=not pending,gap_count=len(pending))
                    gap_list = write_file("资料缺口（工作稿）.xlsx",spreadsheet(
                        ["客户","BOM 料号","均质材料","报告编号","待补或待核对事项"],
                        [[customer,g.get("item"),g.get("material"),g.get("report"),g["issue"]] for g in pending]))
                    if files is not None:
                        manifest[-1]["gap_list"] = gap_list
                checklist = write_file("资料清单（工作稿）.xlsx" if working else "资料清单.xlsx",spreadsheet(list(mapping),output))
                if files is not None:
                    manifest[-1]["checklist"] = checklist
                if not working:
                    declaration_details = write_file("符合性声明（DoC）明细.xlsx",spreadsheet(
                        ["客户","项目","BOM","料号","均质材料","修订","系统判定","判据版本","RoHS报告编号",
                         "申报物质","豁免条款号","条款适用条件","适用性说明","有效期至","客户接受情况","依据文件","依据摘要 SHA-256","核定人"],
                        declarations))
                    if files is not None:
                        manifest[-1]["declaration_details"] = declaration_details
                if any(s["readings"] for s in assays.values()):
                    filename="卤素及SVHC检测明细"+("（工作稿）" if working else "")+".xlsx"
                    path_header = "下载文件名" if files is not None else "包内原件路径"
                    manifest[-1]["supplemental_results"] = write_file(filename,spreadsheet(
                        ["适用物料编码","均质材料编码","材料修订","报告类型","项目编号","中文物质名称","英文物质名称",
                         "CAS号","填报结果","填报单位","报告编号","原件文件名",path_header,"原件SHA-256","生效日期","失效日期"],
                        supplemental_rows(assays,evidence)))
                if layout:
                    filename=layout+("客户样表（工作稿）.xlsx" if working else "客户样表（交付核对底表）.xlsx")
                    manifest[-1]["customer_workbook"] = write_file(filename,layout_workbook(layout,layout_materials,working=working))
                    if layout=="老板" and not working:
                        declaration="有害物质声明（待复核签署）.docx"
                        manifest[-1]["unsigned_declaration"] = write_file(declaration,boss_declaration(layout_materials))
            z.writestr("工作稿索引.json" if working else "交付索引.json",js(manifest))
        if record_audit:
            audit(db,actor,"下载客户资料工作稿" if working else "客户资料交付",summary)
        if files is not None:
            return summary,files
        stream.seek(0)
        returning_stream = True
        return summary,stream
    finally:
        if stream is not None and not returning_stream:
            stream.close()
