"""The item-level RoHS and composition sheet used in the employee product dossier."""
import json
import math
import re
from unicodedata import east_asian_width
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from dossier_rows import Rows, quiet_progress
from core import require
from display_labels import display_label, display_model
from material_policy import required_results
from reports import test_key


_TEST_COLUMNS = ("Pb", "Cd", "Hg", "Cr6+", "PBB", "PBDE", "DEHP", "BBP", "DBP", "DIBP")
_LEADING_HEADERS = ("物料编码", "物料名称", "物料重量（g）", "均质材料名称", "均质材料型号", "材料类别", "均质材料重量（g）")
_TRAILING_HEADERS = ("RoHS测试报告编码", "RoHS测试报告日期", "物质名称", "CAS No.", "物质含量%",
                     "数量", "供应商名称", "豁免条款", "REACH测试报告编码", "REACH测试报告日期",
                     "无卤测试报告编码", "无卤测试报告日期", "单位", "供应商编码", "BOM清单序号", "母件料号", "供货来源")
_HEADER_EDGE = Side(style="thin", color="343434")
_HEADER_BORDER = Border(left=_HEADER_EDGE, right=_HEADER_EDGE, top=_HEADER_EDGE, bottom=_HEADER_EDGE)
_HEADER_FONT = Font(name="宋体", size=11, bold=True)
_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_BODY = Alignment(vertical="center", wrap_text=True)


def _column_widths(sheet, widths):
    for column, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(column)].width = width


def _cell(sheet, value):
    cell = WriteOnlyCell(sheet)
    if isinstance(value, str):
        cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
        cell.data_type = "s"  # Even a leading "=" is a literal in ERP data.
    elif value is not None:
        cell.value = value
    return cell


def _header(sheet, labels):
    result = []
    for text in labels:
        if text is None:
            result.append(None)
            continue
        cell = _cell(sheet, text)
        cell.font = _HEADER_FONT
        cell.border = _HEADER_BORDER
        cell.alignment = _CENTER
        cell.fill = PatternFill("solid", fgColor="DBEEE8")
        result.append(cell)
    sheet.append(result)


def _main_header(sheet):
    first_test = len(_LEADING_HEADERS) + 1
    last_test = first_test + len(_TEST_COLUMNS) - 1
    for column in (*range(1, first_test), *range(last_test+1, last_test+1+len(_TRAILING_HEADERS))):
        letter = get_column_letter(column)
        sheet.merged_cells.add(f"{letter}1:{letter}2")
    sheet.merged_cells.add(f"{get_column_letter(first_test)}1:{get_column_letter(last_test)}1")
    _column_widths(sheet, (23, 32, 17, 24, 24, 16, 19, 11, 11, 11, 20, 11, 11, 11, 11, 11, 11, 28, 21, 38, 17, 17,
                          16, 36, 48, 28, 22, 28, 22, 12, 20, 17, 22, 26))
    sheet.row_dimensions[1].height = 23
    sheet.row_dimensions[2].height = 22
    sheet.freeze_panes = "C3"
    sheet.print_title_rows = "1:2"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = Worksheet.PAPERSIZE_A3
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0

    _header(sheet, [*_LEADING_HEADERS, "测试结果Test Result（PPM）",
                    *([None] * (len(_TEST_COLUMNS)-1)), *_TRAILING_HEADERS])
    _header(sheet, [*([None] * len(_LEADING_HEADERS)), *_TEST_COLUMNS])


def _add_row(sheet, row, values, *, detail=False):
    require(row <= 1048576, f"{sheet.title}超过 Excel 工作表行数上限，请按子件分别导出。")
    cells = []
    for column, value in enumerate(values, 1):
        if (value is None or value == "") and column < len(values):
            cells.append(None)
            continue
        cell = _cell(sheet, value)
        cell.alignment = _BODY
        if detail and column in (19, 27, 29):
            cell.number_format = "yyyy-mm-dd"
        if detail and column == 22:
            cell.number_format = "0.00####%"
        cells.append(cell)
    sheet.append(cells)


def _report_values(report, category, issues):
    if not report:
        return [None] * len(_TEST_COLUMNS)
    number = report.get("number") or ""
    try:
        raw = json.loads(report.get("values_json") or "{}")
        if not isinstance(raw, dict):
            raise ValueError
    except (TypeError, ValueError):
        issues.append(f"报告 {number} 的检测结果无法读取，请对照原件核实。")
        return [None] * len(_TEST_COLUMNS)
    values = {}
    invalid = set()
    for name, value in raw.items():
        key = test_key(name)
        if key not in _TEST_COLUMNS:
            continue
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                pass  # Keep qualifiers such as ND, NA and results carrying an area unit.
        if isinstance(value, (list, dict, bool)) or isinstance(value, float) and not math.isfinite(value):
            issues.append(f"报告 {number} 的 {key} 读数无法读取，请对照原件核实。")
            invalid.add(key)
        else:
            values[key] = value
    missing = [key for key in required_results(category) if key not in invalid and values.get(key) in (None, "")]
    if missing:
        issues.append(f"报告 {number} 未登记{'、'.join(missing)}的检测结果，相应单元格已留空。")
    return [values.get(key) for key in _TEST_COLUMNS]


def _date_value(value):
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return value  # Preserve older records that didn't use an ISO date.
    return value


def _quantity(raw):
    if raw in (None, ""):
        return None
    try:
        number = Decimal(str(raw))
        if number.is_finite() and len(number.as_tuple().digits) <= 15 and -307 <= number.adjusted() <= 307:
            return number
    except InvalidOperation:
        pass
    return str(raw)


def _extra(item, reports):
    values = [_quantity(item.get("quantity")), item.get("supplier_name"), reports.get("TEST", {}).get("exemption_clauses")]
    for kind in ("REACH", "HALOGEN"):
        report = reports.get(kind, {})
        values.extend((report.get("number"), _date_value(report.get("issued"))))
    return values + [item.get(k) for k in ("unit", "supplier_code", "index", "parent", "source_status")]


def _detail_rows(sheet, row, item, materials, issues, index_rows):
    for material in materials:
        report = material["reports"].get("TEST") or {}
        identity = [item["code"], item["description"], material["item_weight_g"], material["name"],
                    material["model"], material["class"], material["material_weight_g"]]
        common = identity + _report_values(report, material["class"], issues) + [report.get("number"), _date_value(report.get("issued"))]
        first_row = row
        if not material["components"]:
            issues.append(f"{material['name']}（{material['id']} 第 {material['revision']} 版）未登记成分明细。")
        for component in material["components"] or [{}]:
            ppm = component.get("ppm")
            substance = component.get("other_name") or component.get("name_zh") or component.get("name_en") or component.get("name")
            _add_row(sheet, row, [*common, substance, component.get("cas"), ppm / 1_000_000 if ppm is not None else None,
                                  *_extra(item, material["reports"])], detail=True)
            row += 1
        attachments = material.get("attachment_names", {})
        index_rows.append([str(first_row) if row == first_row + 1 else f"{first_row}–{row-1}",
                           material["id"], material["name"], material["model"], material["supplier"], material["revision"],
                           attachments.get("TEST"), attachments.get("MSDS"), attachments.get("REACH"), attachments.get("HALOGEN")])
    if not materials:
        _add_row(sheet, row, [item["code"], item["description"], *([None]*20), *_extra(item, {})])
        row += 1
    return row


def _listing(book, title, labels, widths, records, freeze="B2"):
    sheet = book.create_sheet(title)
    _column_widths(sheet, widths)
    sheet.freeze_panes = freeze
    sheet.row_dimensions[1].height = 26
    sheet.print_title_rows = "1:1"
    _header(sheet, labels)
    i = 1
    for i, record in enumerate(records, 2):
        _add_row(sheet, i, record)
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(labels))}{i}"
    return sheet


def _makers(entries):
    seen = set()
    for item, _ in entries:
        if not item["code"] or item["code"] in seen:
            continue
        seen.add(item["code"])
        groups = {}
        for maker in item.get("makers", []):
            key = next(((k, maker[k]) for k in ("manufacturer_code","manufacturer_name","brand") if maker.get(k)), ("",""))
            groups.setdefault(key, []).append(maker)
        for group in groups.values():
            def joined(field):
                return "\n".join(dict.fromkeys(display_label(m[field]) for m in group if m.get(field)))
            yield (item["code"], item["description"], joined("manufacturer_code"), joined("manufacturer_name"),
                   joined("brand"), "\n".join(display_model(m.get("model_name")) or "—" for m in group),
                   "\n".join(display_model("", m.get("model_code"), m.get("model_id")) or "—" for m in group),
                   "\n".join({True:"启用",False:"停用"}.get(m.get("active"), "未提供") for m in group))


_BOM_REPORT_HEADERS = ("豁免条款","RoHS测试报告编码","RoHS测试报告日期","REACH测试报告编码",
                       "REACH测试报告日期","无卤测试报告编码","无卤测试报告日期")


def _bom_reports(materials):
    # Keep number and issue date paired even when a product has several
    # materials or the same report is used more than once.
    exemptions = dict.fromkeys(m["reports"].get("TEST",{}).get("exemption_clauses") for m in materials)
    yield "\n".join(filter(None,exemptions))
    for kind in ("TEST","REACH","HALOGEN"):
        pairs = dict.fromkeys((r.get("number"),r.get("issued")) for m in materials
                              if (r:=m["reports"].get(kind)) and (r.get("number") or r.get("issued")))
        if len(pairs)<=1:
            number,issued=next(iter(pairs),(None,None))
            yield number
            yield _date_value(issued)
        else:
            yield "\n".join(str(n or "—") for n,_ in pairs)
            yield "\n".join(str(d or "—") for _,d in pairs)


_PRODUCT_HEADERS = ("序号","供应商","供应商状态","物料编号","中文名称","英文名称","规格描述","环保要求","零件重量（mg）",
                    "数量","单位","品牌 / 制造商","厂家型号","供应商编码","供货来源","层级","母件料号","修订版",
                    "备注",*_BOM_REPORT_HEADERS,"项目","BOM","子件行号","替代料号","物料分类","所属组织")
_PRODUCT_WIDTHS = (9,30,14,19,34,35,29,19,19,15,10,25,27,18,25,9,21,12,40,
                   36,28,22,28,22,28,22,27,23,16,32,22,20)


def _specification(description):
    # Keep the complete source description in the previous column. Extract
    # only the specification part of ERP's common 名称/规格 convention.
    name,sep,spec=description.partition("/")
    if sep and re.search(r"[\u4e00-\u9fff]",name):
        return spec.strip()
    return ""


def _structure(entries):
    for item, materials in entries:
        grams = materials[0]["item_weight_g"] if materials else None
        reports=tuple(_bom_reports(materials))
        variants=item.get("variants") or [(None,None,None)]
        for pos,(maker,model,active) in enumerate(variants):
            status=item["source_status"]
            if active is False:
                status+=" · 关系停用"
            quantity=_quantity(item.get("quantity")) if item.get("first") and pos==0 else None
            yield (item.get("index"),item["supplier_name"],item["supplier_status"],item["code"],item["description"],
                   item.get("english_name"),_specification(item["description"]),item.get("environment"),
                   Decimal(str(grams))*1000 if grams is not None else None,quantity,item.get("unit"),maker,model,
                   item["supplier_code"],status,item["level"],item.get("parent"),display_label(item.get("revision")),
                   item.get("note"),*reports,display_label(item.get("project")),item.get("bom"),item.get("line_id"),
                   "、".join(item.get("replacement_list",())),item.get("category_name"),item.get("organization"))


def _lines(value,width):
    return sum(max(1,math.ceil(sum(2 if east_asian_width(c) in ("W","F") else 1 for c in line)/(width-3)))
               for line in value.split("\n"))


def _product_sheet(book,entries,title,progress):
    sheet=book.create_sheet(title)
    _column_widths(sheet,_PRODUCT_WIDTHS)
    sheet.row_dimensions[1].height=35
    sheet.freeze_panes="E2"
    sheet.sheet_properties.outlinePr.summaryBelow=False
    sheet.sheet_view.showGridLines=False
    sheet.sheet_view.zoomScale=85
    sheet.print_title_rows="1:1"
    sheet.sheet_properties.pageSetUpPr.fitToPage=True
    sheet.page_setup.orientation="landscape"
    sheet.page_setup.paperSize=Worksheet.PAPERSIZE_A3
    sheet.page_setup.fitToWidth=2
    sheet.page_setup.fitToHeight=0
    product_fill=PatternFill("solid",fgColor="C7E5DB")
    band=PatternFill("solid",fgColor="F2F7F5")
    bold=Font(name="Microsoft YaHei",size=10,bold=True,color="124D41")
    normal=Font(name="Microsoft YaHei",size=10,color="203933")
    _header(sheet, _PRODUCT_HEADERS)
    row = 1
    for row,values in enumerate(_structure(entries),2):
        if row % 256 == 0:
            progress("写入清单", row-1)
        require(row<=1048576,"展开供货来源后超过 Excel 行数上限，请按子件分别导出")
        serial,level=values[0],values[15]
        fill=product_fill if not level else band if serial%2==0 else None
        dim=sheet.row_dimensions[row]
        dim.outlineLevel=min(level,7)
        lines=1
        cells=[]
        for col,(value,width) in enumerate(zip(values,_PRODUCT_WIDTHS,strict=True),1):
            if value is None or value=="":
                if fill:
                    empty=WriteOnlyCell(sheet)
                    empty.fill=fill
                    cells.append(empty)
                else:
                    cells.append(None)
                continue
            cell=_cell(sheet,value)
            cells.append(cell)
            cell.font=bold if not level or col==4 else normal
            cell.alignment=_CENTER if col in (1,3,11,16,18,22,24,26) else _BODY
            if fill:
                cell.fill=fill
            if isinstance(value,date):
                cell.number_format="yyyy-mm-dd"
            elif isinstance(value,str):
                lines=max(lines,_lines(value,width))
        dim.height=min(405,max(31 if not level else 24,lines*17+6))
        sheet.append(cells)
        # openpyxl keeps one RowDimension per line even with write_only=True.
        del sheet.row_dimensions[row]
    sheet.auto_filter.ref=f"A1:{get_column_letter(len(_PRODUCT_HEADERS))}{row}"


def item_workbook(item, materials, issues, *, entries=None, summary=False, output=None, progress=quiet_progress):
    """Stream each sheet. The optional replayable entries retain no per-occurrence cells."""
    workbook = Workbook(write_only=True)
    try:
        _sheets(workbook, item, materials, issues, entries, summary, progress)
        progress("生成下载文件")
        if output is None:
            output = BytesIO()
            workbook.save(output)
            return output.getvalue()
        workbook.save(output)
    except BaseException:
        # A failed write-only book isn't saved, so openpyxl cannot do its usual
        # worksheet XML cleanup. Release those private scratch files immediately.
        from contextlib import suppress
        for sheet in workbook.worksheets:
            if not sheet.closed:
                with suppress(Exception):
                    sheet.close()
            with suppress(Exception):
                sheet._writer.cleanup()
        raise


def _sheets(workbook, item, materials, issues, entries, summary, progress):
    workbook.properties.creator = "麦格米特"
    workbook.properties.title = f"{item['code']} 物料明细"
    if entries is not None:
        if not callable(entries):
            original = entries
            entries = lambda: iter(original)
        _product_sheet(workbook,entries(),"BOM清单",progress)
    else:
        def entries():
            return iter([(item, materials)])
        if summary:
            _product_sheet(workbook,entries(),"料号清单",progress)
    sheet = workbook.create_sheet("物料明细")
    _main_header(sheet)
    has_makers = False
    row = 3
    with Rows() as index_rows:
        for pos, (profile, group) in enumerate(entries(),1):
            if pos % 256 == 0:
                progress("写入物料明细",row-3)
            row = _detail_rows(sheet, row, profile, group, issues, index_rows)
            has_makers |= bool(profile.get("makers"))
        if has_makers:
            _listing(workbook, "制造商明细", ("物料编码","物料名称","制造商编码","制造商名称","品牌","厂家型号","型号编码","型号状态"),
                     (23,42,22,32,25,38,25,15),_makers(entries()))
        if index_rows.count>1 or any(r[8] or r[9] or any("\n" in (path or "") or ".zip / " in (path or "")
                                    for path in r[-4:]) for r in index_rows):
            progress("写入报告索引")
            _listing(workbook,"报告索引",("物料明细行号", "均质材料编码", "均质材料名称", "均质材料型号",
                     "供应商", "版本", "RoHS 测试报告原件", "MSDS 原件", "REACH 原件", "无卤原件"),
                     (18, 30, 25, 24, 26, 10, 58, 58, 58, 58),index_rows,"A2")
    profile=workbook.create_sheet("基础信息")
    _column_widths(profile,(22,75))
    profile.row_dimensions[15].height = 48 if "BOM清单" in workbook.sheetnames else 38
    for i in range(16,20):
        profile.row_dimensions[i].height=36
    _header(profile, ["项目", "物料与供货信息"])
    for i,(field,label) in enumerate((
        ("code","物料编码"), ("description","物料名称"), ("supplier_code","供应商编码"), ("supplier_name","供应商名称"),
        ("english_name","英文名称"), ("category_code","物料分类编码"), ("category_name","物料分类"),
        ("environment","环保要求"), ("erp_status","ERP 状态码"), ("revision","修订版"), ("organization","所属组织")
    ),2):
        value = item.get(field)
        _add_row(profile,i,(label,display_label(value) if field == "revision" else value))
    _add_row(profile, 13, ("豁免条款", "按所选 RoHS 报告的申报记录列示，适用性以审核结论为准。"))
    _add_row(profile, 14, ("检测结果", "空白表示未取得相应资料，不能据此判定未检出或合规。"))
    if "BOM清单" in workbook.sheetnames:
        _add_row(profile, 15, ("数量", "以 BOM 清单为准，表示相对于直接母件的单级用量。同序号的供应商和型号共用一次数量。物料明细按成分重复列示，不可累加。"))
        _add_row(profile, 16, ("来源", "未指定供应商的行仅列候选资料，须确认实际供货来源。替代料未计入装配数量。"))
    elif item.get("bom_note"):
        _add_row(profile, 15, ("BOM", item["bom_note"]))
        profile.append([])  # Line 16 is reserved for BOM-specific instructions.
    if summary or "BOM清单" in workbook.sheetnames:
        _add_row(profile,17,("规格描述","按 ERP 中文名称中第一个斜杠后的内容展示。完整品名、厂家型号和修订版另列。"))
        _add_row(profile,18,("零件重量","按该供应商的物料拆分总重换算为毫克，未乘 BOM 数量。重量资料不全时留空。"))
        _add_row(profile,19,("报告范围","按物料与供应商列示已发布的均质材料报告，同供应商多种型号共用该组资料。"))
    if issues:
        notes = workbook.create_sheet("资料提示")
        _column_widths(notes, (96,))
        _header(notes, ["待核对的导出资料"])
        for i, message in enumerate(dict.fromkeys(issues), 2):
            _add_row(notes, i, (message,))
