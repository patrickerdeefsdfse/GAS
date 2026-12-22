"""The item-level RoHS and composition sheet used in the employee product dossier."""
import json
import math
from datetime import date
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import get_column_letter

from customer_layouts import write_cell
from material_policy import required_results
from reports import test_key


_TEST_COLUMNS = ("Pb", "Cd", "Hg", "Cr6+", "PBB", "PBDE", "DEHP", "BBP", "DBP", "DIBP")
_LEADING_HEADERS = ("物料编码", "物料名称", "物料重量（g）", "均质材料名称", "均质材料型号", "材料类别", "均质材料重量（g）")
_TRAILING_HEADERS = ("报告编号", "报告日期", "物质名称", "CAS No.", "物质含量%")
_HEADER_EDGE = Side(style="thin", color="343434")
_HEADER_BORDER = Border(left=_HEADER_EDGE, right=_HEADER_EDGE, top=_HEADER_EDGE, bottom=_HEADER_EDGE)
_HEADER_FONT = Font(name="宋体", size=11, bold=True)
_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
_BODY = Alignment(vertical="center", wrap_text=True)


def _column_widths(sheet, widths):
    for column, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(column)].width = width


def _header(sheet, row, column, text):
    cell = sheet.cell(row, column, text)
    cell.font = _HEADER_FONT
    cell.border = _HEADER_BORDER
    cell.alignment = _CENTER


def _main_header(sheet):
    first_test = len(_LEADING_HEADERS) + 1
    last_test = first_test + len(_TEST_COLUMNS) - 1
    for start, labels in ((1, _LEADING_HEADERS), (last_test + 1, _TRAILING_HEADERS)):
        for column, label in enumerate(labels, start):
            _header(sheet, 1, column, label)
            sheet.merge_cells(start_row=1, start_column=column, end_row=2, end_column=column)
    _header(sheet, 1, first_test, "测试结果Test Result（PPM）")
    sheet.merge_cells(start_row=1, start_column=first_test, end_row=1, end_column=last_test)
    for column, analyte in enumerate(_TEST_COLUMNS, first_test):
        _header(sheet, 2, column, analyte)
    _column_widths(sheet, (23, 32, 17, 24, 24, 16, 19, 11, 11, 11, 20, 11, 11, 11, 11, 11, 11, 28, 16, 38, 17, 17))
    sheet.row_dimensions[1].height = 23
    sheet.row_dimensions[2].height = 22
    sheet.freeze_panes = "C3"
    sheet.print_title_rows = "1:2"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A3
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0


def _add_row(sheet, row, values):
    for column, value in enumerate(values, 1):
        # Retain workbook data types and store user-supplied strings literally.
        write_cell(sheet, row, column, value)
        sheet.cell(row, column).alignment = _BODY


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


def item_workbook(item, materials, issues):
    """Render one line per component and append reading warnings to the package's issue list."""
    workbook = Workbook()
    workbook.properties.creator = "麦格米特"
    workbook.properties.title = f"{item['code']} 物料明细"
    sheet = workbook.active
    sheet.title = "物料明细"
    _main_header(sheet)
    index_rows = []
    row = 3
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
            _add_row(sheet, row, [*common, substance, component.get("cas"), ppm / 1_000_000 if ppm is not None else None])
            sheet.cell(row, 19).number_format = "yyyy-mm-dd"
            sheet.cell(row, 22).number_format = "0.00####%"
            row += 1
        attachments = material.get("attachment_names", {})
        index_rows.append([str(first_row) if row == first_row + 1 else f"{first_row}–{row-1}",
                           material["id"], material["name"], material["model"], material["supplier"], material["revision"],
                           attachments.get("TEST"), attachments.get("MSDS")])
    if not materials:
        _add_row(sheet, row, (item["code"], item["description"]))
    if len(index_rows) > 1 or any(".zip / " in (path or "") for entry in index_rows for path in entry[-2:]):
        index = workbook.create_sheet("报告索引")
        _column_widths(index, (18, 30, 25, 24, 26, 10, 58, 58))
        for col, label in enumerate(("物料明细行号", "均质材料编码", "均质材料名称", "均质材料型号",
                                     "供应商", "版本", "RoHS 测试报告原件", "MSDS 原件"), 1):
            _header(index, 1, col, label)
        for i, record in enumerate(index_rows, 2):
            _add_row(index, i, record)
        index.freeze_panes = "A2"
    profile=workbook.create_sheet("基础信息")
    _column_widths(profile,(22,75))
    _header(profile,1,1,"项目")
    _header(profile,1,2,"物料与供货信息")
    for i,(field,label) in enumerate((
        ("code","物料编码"), ("description","物料名称"), ("supplier_code","供应商编码"), ("supplier_name","供应商名称"),
        ("english_name","英文名称"), ("category_code","物料分类编码"), ("category_name","物料分类"),
        ("environment","环保要求"), ("erp_status","ERP 状态码"), ("revision","修订版"), ("organization","所属组织")
    ),2):
        _add_row(profile,i,(label,item.get(field)))
    if issues:
        notes = workbook.create_sheet("资料提示")
        _column_widths(notes, (96,))
        _header(notes, 1, 1, "待核对的导出资料")
        for i, message in enumerate(dict.fromkeys(issues), 2):
            _add_row(notes, i, (message,))
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
