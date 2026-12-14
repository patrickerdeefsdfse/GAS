"""Exercise supplier workbook layouts and file validation without external data or services."""
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook

from core import Problem
from mineral_excel import (export_rows, parse_reference, parse_report, parse_supplier_codes,
                           read_mineral_upload, validate_template)


def workbook_bytes(wb):
    stream = BytesIO()
    wb.save(stream)
    return stream.getvalue()


HEADERS = ["Smelter Identification Number Input Column", "Metal (*)", "Smelter Look-up (*)",
           "Smelter Name (1)", "Smelter Country (*)", "Smelter Identification Number", "RMAP Status"]


def report(kind, rows):
    wb = Workbook()
    wb.active.title = "Declaration"
    wb.active["A2"] = kind + " Reporting Template"
    ref = wb.create_sheet("Smelter Look-up")
    ref.append(HEADERS)
    ref.append(["CID000099", "Gold", "lookup list does not declare this facility"])
    declared = wb.create_sheet("Smelter List")
    declared.append(["Instructions"])
    declared.append(HEADERS)
    for row in rows:
        declared.append(row)
    return workbook_bytes(wb)


def table(title, rows):
    wb = Workbook()
    wb.active.title = title
    for row in rows:
        wb.active.append(row)
    return workbook_bytes(wb)


class MineralExcelTests(unittest.TestCase):
    def test_report_uses_declared_facilities_only_and_keeps_missing_ids(self):
        data = report("CMRT", [
            ["cid000001", "Tin", "alias", "Standard One", "China", "CID000001", "Active"],
            [None, "Gold", "Smelter not listed", None, "France", None, None],
        ])
        self.assertEqual(parse_report(data, "CMRT"), [
            {"cid": "CID000001", "metal": "Tin", "name": "Standard One", "country": "China", "status": "Active"},
            {"cid": "", "metal": "Gold", "name": "Smelter not listed", "country": "France", "status": ""},
        ])
        with self.assertRaisesRegex(Problem, "上传栏"):
            parse_report(data, "EMRT")

    def test_kind_markers_and_blank_template(self):
        data = report("EMRT", [])
        validate_template(data, "EMRT")
        with self.assertRaisesRegex(Problem, "没有可读取"):
            parse_report(data, "EMRT")
        with self.assertRaisesRegex(Problem, "上传栏"):
            validate_template(data, "CMRT")
        headers = ["金属", "CID", "冶炼厂名称", "国家"]
        named = table("EMRT_冶炼厂清单", [headers, ["钴", "CID000002", "厂商", "中国"]])
        validate_template(named, "EMRT")
        self.assertEqual(parse_report(named, "EMRT")[0]["country"], "中国")
        with self.assertRaisesRegex(Problem, "矿种"):
            parse_report(table("Smelter List", [headers, ["钴", "CID000002", "厂商", "中国"]]), "CMRT")

    def test_contradictory_ids_and_incomplete_schema_are_rejected(self):
        with self.assertRaisesRegex(Problem, "两个 CID"):
            parse_report(report("CMRT", [["CID000001", "Tin", None, "n", "c", "CID000002"]]), "CMRT")
        with self.assertRaisesRegex(Problem, "缺少"):
            parse_report(table("Smelter List", [["name"], ["one"]]), "EMRT")

    def test_reference_conflict_is_not_overwritten_and_unknown_state_preserved(self):
        header = ["Facility ID", "RMAP Audit Status", "Smelter Name"]
        row = ["cid000001", "Not yet evaluated", "n1"]
        self.assertEqual(parse_reference(table("List", [header, row, row]))[0]["status"], "Not yet evaluated")
        with self.assertRaisesRegex(Problem, "存在不同状态"):
            parse_reference(table("List", [header, row, ["CID000001", "Conformant", "n1"]]))
        with self.assertRaisesRegex(Problem, "需要有效"):
            parse_reference(table("List", [header, ["123", "Conformant", "n"]]))

    def test_supplier_codes_text_numeric_format_deduplication(self):
        wb = Workbook()
        sheet = wb.active
        sheet.append(["厂商编码", "备注"])
        sheet.append(["00012", ""])
        sheet.append([13, ""])
        sheet["A3"].number_format = "00000"
        sheet.append(["00012", ""])
        self.assertEqual(parse_supplier_codes(workbook_bytes(wb)), ["00012", "00013"])
        sheet.append([1234567890123456, ""])
        with self.assertRaisesRegex(Problem, "失真"):
            parse_supplier_codes(workbook_bytes(wb))

    def test_reference_program_status_has_priority_over_operation_or_generic_status(self):
        data=table("Sheet1", [
            ["Exported data"],
            ["Metal","Facility ID","Standard Facility Name","Facility Operational Status","Status","Country Location",
             "Due Diligence Assessment Program Status"],
            ["Tin","CID000001","Example","In Operation","Test","China","Active"],
            ["Nickel","CID000002","Example 2","In Operation","Test","Japan","Outreach Required"],
            ["\xa0"],
        ])
        records=parse_reference(data)
        self.assertEqual(len(records),2)
        self.assertEqual(records[0],dict(cid="CID000001",metal="Tin",name="Example",country="China",status="Active"))
        self.assertEqual(records[1]["status"],"Outreach Required")

    def test_export_text_is_literal_and_headers_stable(self):
        data = export_rows("比对结果", [("supplier", "供应商"), ("name", "名称")], [
            {"supplier": "0008", "name": "=1+1"}, {"supplier": "0009", "name": "+2\x01\n示例"},
        ])
        wb = load_workbook(BytesIO(data))
        try:
            self.assertEqual(wb.active["B2"].data_type, "s")
            self.assertEqual(list(wb.active.values), [("供应商", "名称"), ("0008", "=1+1"), ("0009", "+2\n示例")])
        finally:
            wb.close()

    def test_filesize_and_unsupported_content(self):
        data = report("CMRT", [])
        def upload(body=data, name="供应商.xlsx"):
            return SimpleNamespace(filename=name, stream=BytesIO(body))
        self.assertEqual(read_mineral_upload(upload()), ("供应商.xlsx", data))
        with self.assertRaises(Problem):
            read_mineral_upload(upload(b"fake"))
        with self.assertRaises(Problem):
            read_mineral_upload(upload(name="bad.xlsm"))
        with patch("mineral_excel.MAX_BYTES", 50), self.assertRaisesRegex(Problem, "20 MB"):
            read_mineral_upload(upload())
        stream = BytesIO(data)
        with ZipFile(stream, "a") as z:
            z.writestr("xl/embeddings/unwanted.bin", b"x")
        with self.assertRaisesRegex(Problem, "嵌入对象"):
            read_mineral_upload(upload(stream.getvalue()))
        stream = BytesIO(data)
        with ZipFile(stream, "a") as z:
            z.writestr("xl/supplemental.xml", '<!DOCTYPE data><data/>'.encode("utf-16"))
        with self.assertRaisesRegex(Problem, "文档类型"):
            read_mineral_upload(upload(stream.getvalue()))

    def test_unsupported_compression_and_declared_xml_parts(self):
        from zipfile import ZIP_BZIP2, ZIP_DEFLATED
        from mineral_excel import _validate_zip
        for compression,name,content,reason in (
            (ZIP_BZIP2,"memo.txt",b"ordinary note","压缩格式"),
            (ZIP_DEFLATED,"custom/check.part",b"<unfinished","无法读取"),
        ):
            with self.subTest(name=name):
                buf=BytesIO()
                with ZipFile(BytesIO(report("CMRT",[]))) as source, ZipFile(buf,"w") as out:
                    for info in source.infolist():
                        data=source.read(info)
                        if info.filename=="[Content_Types].xml":
                            data=data.replace(b"</Types>",b'<Default Extension="part" ContentType="application/xml"/></Types>')
                        out.writestr(info,data)
                    out.writestr(name,content,compress_type=compression)
                with self.assertRaisesRegex(Problem,reason):
                    _validate_zip(buf.getvalue())
