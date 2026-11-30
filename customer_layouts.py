"""Populate reviewed customer sheet layouts with the selected, certified BOM source."""
import io
import json
import zipfile
from functools import lru_cache
from pathlib import Path
from xml.dom.minidom import parseString

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from core import one, rows
from reports import ROHS_KEYS, effective_expiry, test_key
from substances import material_components

VERSION = "系统预置-20261125-v1"
HALOGENS = ("Cl", "Br", "F", "I")
MAPPING = {"物料编码":"item","物料名称":"description","均质材料":"name","本次用量（g）":"grams",
           "报告编号":"report","检测值及单位":"test_values","成分及含量":"composition"}


@lru_cache(maxsize=1)
def layouts():
    return json.loads((Path(__file__).parent/"references"/"customer-layouts-v1.json").read_text(encoding="utf-8"))


def layout_presets():
    return {name:{"title":name+" · 客户样表","customer":name,"mapping":MAPPING,"surveys":[],
                  "sheets":[s["title"] for s in sheets],"manual":[s["manual"] for s in sheets]}
            for name,sheets in layouts().items()}


def binding(db, customer, version):
    row=one(db,"select layout from customer_template_layout where customer=? and version=?",customer,version)
    return row["layout"] if row else None


def install(db, actor):
    from workflow import apply

    installed=[]
    for name in layouts():
        if one(db,"select 1 from template where customer=? and (active=1 or version=?)",name,VERSION):
            continue
        layout_workbook(name,[trial_material()],trial=True)
        apply(db,"template",dict(customer=name,version=VERSION,preset=name,mapping=MAPPING,surveys=[]),
              {"name":actor,"role":"reviewer"})
        installed.append(name)
    return installed


def report_columns(db, report):
    metadata=one(db,"""select (select issuer from report_metadata where evidence_id=?) as issuer,
        (select sample from evidence_sample where evidence_id=?) as sample""",report["id"],report["id"])
    return dict(report=report["number"],filename=report["filename"],issued=report["issued"],
                issuer=metadata["issuer"],sample=metadata["sample"])


def delivery_material(db, values, link, files, claims):
    report=files.get("TEST")
    source=report_columns(db, report) if report else {}
    parts=material_components(db,link["material"],link["revision"])
    grams=link["grams"]
    usage=" / ".join(step["name"] for step in json.loads(link["path"] or "[]"))
    data={**values,**source,"class":link["class"],"position":usage or values["description"],
          "grams":grams,"mg":grams*1000 if grams is not None else None,"expires":effective_expiry(report) if report else None,
          "exemption":"、".join(dict.fromkeys(c["code"] for c in claims)), "parts":parts}
    for key,val in json.loads((report or {}).get("values_json") or "{}").items():
        canonical=test_key(key)
        if canonical=="Cr6+" and isinstance(val,str) and "cm" in val.lower():
            data["area_reading"]=val
        elif canonical in (*ROHS_KEYS,*HALOGENS) and val not in (None,""):
            data[canonical]=val
            data["rohs_unit" if canonical in ROHS_KEYS else "halogen_unit"]="ppm"
    halogen=files.get("HALOGEN")
    if halogen:
        other_source=report_columns(db,halogen)
        measurement=json.loads(halogen["values_json"] or "{}")
        data["halogen_source"]=other_source
        data["halogen_readings"]={k:measurement[k] for k in HALOGENS if measurement.get(k) not in (None,"")}
        # Separate registrations of a multipage PDF may concern different samples.
        data["same_report"]=bool(report and report["sha"] and source["sample"]) and report["sha"]==halogen["sha"] and source==other_source
    return data


def trial_material():
    return dict(item="示例料号",description="示例部件",position="示例位置",project="试生成",name="示例材料",
                model="示例规格",maker="示例厂商",supplier="示例供方",issuer="示例机构",report="示例报告",
                issued="2000-01-01",mg=10,grams=0.01,Pb="ND",**{"class":"示例类别"},
                parts=[dict(cas="7440-50-8",ppm=1000000,name_zh="铜",name_en="Copper",name="铜")])


def write_cell(sheet, row, col, value):
    if value is None or value=="":
        return
    cell=sheet.cell(row,col)
    if isinstance(value,str):
        cell.value=ILLEGAL_CHARACTERS_RE.sub("",value)
        cell.data_type="s"
    else:
        cell.value=value


def material_rows(material, fields, seq):
    values={**material,"seq":seq}
    halogen=material.get("halogen_source")
    readings=material.get("halogen_readings",{})
    separate=None
    if "halogen_number" in fields:
        if halogen:
            for key in HALOGENS:
                values[key]=readings.get(key)
        elif any(material.get(key) not in (None,"") for key in HALOGENS):
            halogen=material
        if halogen:
            values.update(halogen_date=halogen["issued"],halogen_number=halogen["report"],
                          halogen_issuer=halogen.get("issuer"))
    elif any(key in fields for key in readings):
        if material["same_report"] and all(values.get(k) in (None,"",v) for k,v in readings.items()):
            values.update(readings,halogen_unit="ppm")
        else:
            # A form with just one report reference needs a separate row for the second original.
            identity={k:material.get(k) for k in ("item","description","position","name","model","class","maker")}
            separate={**identity,**halogen,**readings,"halogen_unit":"ppm"}
    parts=material["parts"] if "cas" in fields else []
    for index,part in enumerate(parts or [{}]):
        record=dict(values)
        if index:
            for field in ("seq","mg","grams"):
                record.pop(field,None)
        if part:
            fraction=part["ppm"]/1000000
            record.update(substance=part.get("name_en") or part.get("name_zh") or part["name"],
                          substance_en=part.get("name_en"),cas=part["cas"] if part["cas"]!="/" else None,
                          fraction=fraction,percent=fraction*100,substance_mg=material["mg"]*fraction if material.get("mg") is not None else None,
                          mass_unit="mg")
        yield record
    if separate:
        yield separate


def _layout_sheets(customer, materials):
    workbook=Workbook()
    workbook.remove(workbook.active)
    sections=layouts()[customer]
    for layout in sections:
        sheet=workbook.create_sheet(layout["title"])
        for address,value in layout["headers"].items():
            cell=sheet[address]
            write_cell(sheet,cell.row,cell.column,value)
            cell.font=Font(bold=True,color="173B30",size=10)
            cell.fill=PatternFill("solid",fgColor="E4F0E9")
            cell.alignment=Alignment(vertical="center",wrap_text=True)
            sheet.row_dimensions[cell.row].height=max(sheet.row_dimensions[cell.row].height or 30,
                min(120,15*(1+len(value)//24+value.count("\n"))))
        for merged in layout["merges"]:
            sheet.merge_cells(merged)
        fields=layout["columns"]
        for col in range(1,max(sheet.max_column,len(fields))+1):
            sheet.column_dimensions[get_column_letter(col)].width=19
        sheet.freeze_panes=f"B{layout['first']}"
        row=layout["first"]
        for seq,material in enumerate(materials,1):
            for values in material_rows(material,fields,seq):
                for col,field in enumerate(fields,1):
                    write_cell(sheet,row,col,values.get(field))
                    if field=="fraction":
                        sheet.cell(row,col).number_format="0.####%"
                row+=1
    return workbook


def blank_layout_workbook(customer):
    workbook=_layout_sheets(customer,())
    target=io.BytesIO()
    workbook.save(target)
    return target.getvalue()


def layout_workbook(customer, materials, *, trial=False, working=False):
    workbook=_layout_sheets(customer,materials)
    sections=layouts()[customer]
    notes=workbook.create_sheet("交付核对")
    notes.column_dimensions["A"].width=34
    notes.column_dimensions["B"].width=90
    purpose="内部工作稿，请按资料缺口清单补全并复核。" if working else "已审核数据工作底表，供经办人复核交付"
    entries=[("交付客户",customer),("用途","试生成 · 全部为示例数据" if trial else purpose),
             ("未填写栏位","请按客户要求补齐或确认适用性，空白不代表零或未检出。"),
             ("重量","均质材料重量取该物料、供货来源和使用位置的实际用量，含历史数量与层级倍数；成分质量按该用量乘以质量分数。成品单重、子部件单重须另行核实。"),
             ("格式","按客户提供的表头填入系统可追溯字段。客户宏、签署、原版导入及附页由经办人核对。")]
    entries.extend((s["title"],s["manual"]) for s in sections)
    entries.extend((m["name"],"六价铬原件读数 "+m["area_reading"]+"；面积单位另列，ppm 栏留空。")
                   for m in materials if m.get("area_reading"))
    for row,(label,value) in enumerate(entries,1):
        write_cell(notes,row,1,label)
        write_cell(notes,row,2,value)
        notes.cell(row,2).alignment=Alignment(wrap_text=True,vertical="center")
        notes.row_dimensions[row].height=32
    target=io.BytesIO()
    workbook.save(target)
    return target.getvalue()


def boss_declaration(materials, *, trial=False):
    """Populate only factual identifiers. Customer compliance symbols and signature stay blank."""
    target=io.BytesIO()
    blank=Path(__file__).parent/"references"/"customer-boss-blank.docx"
    with zipfile.ZipFile(blank) as source, zipfile.ZipFile(target,"w",zipfile.ZIP_DEFLATED) as result:
        for name in source.namelist():
            content=source.read(name)
            if name=="word/document.xml":
                document=parseString(content)
                table=document.getElementsByTagName("w:tbl")[0]
                prototype=table.getElementsByTagName("w:tr")[6]
                for seq,material in enumerate(materials,1):
                    record=prototype.cloneNode(True)
                    cells=record.getElementsByTagName("w:tc")
                    for i,value in ((0,seq),(2,material["description"]),(3,material["name"]),
                                    (10,material["report"]),(11,material["issued"])):
                        node=cells[i].getElementsByTagName("w:t")[0]
                        node.appendChild(document.createTextNode(ILLEGAL_CHARACTERS_RE.sub("",str(value or ""))))
                    table.insertBefore(record,prototype)
                table.removeChild(prototype)
                if trial:
                    title=table.getElementsByTagName("w:t")[0]
                    title.appendChild(document.createTextNode(" · 示例数据"))
                content=document.toxml(encoding="UTF-8")
                document.unlink()
            result.writestr(name,content)
    return target.getvalue()
