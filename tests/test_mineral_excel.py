"""Exercise supplier workbook layouts and file validation without external data or services."""
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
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


def empty_declaration(kind, *, answers=None, missing=None, blank_sheet=False):
    """A synthetic bilingual RMI-style declaration with no smelters."""
    wb=Workbook()
    s=wb.active
    s.title="Declaration"
    s["D2"]=kind+" Reporting Template"
    extra=4 if kind=="EMRT" else 0
    fields={8:("Company Name (*):","QA"),9:("申报范围或种类 (*)：","A. Company"),
            15+extra:("联系人姓名 (*)","Alice"),16+extra:("Email – Contact (*)","aa@example.invalid"),
            17+extra:("Phone - Contact (*)","555-0001"),18+extra:("Authorizer (*)","Lee"),
            20+extra:("Email - Authorizer (*)","bb@example.invalid"),
            22+extra:("生效日期 (*)","2027-01-01")}
    for line,(label,value) in fields.items():
        s["B"+str(line)]=label
        if missing!=line:
            s["D"+str(line)]=value
    metals=["Cobalt","Copper","Graphite","Lithium","Mica","Nickel"] if extra else ["钽","Tin","Gold","Tungsten"]
    if extra:
        s["B12"]="Select Minerals/Metals in Scope (*)"
        for key,value in zip(("D12","E12","G12","D13","E13","G13"),metals):
            s[key]=value
    line=25+extra
    s["B"+str(line)]="1) Is any mineral intentionally added?"
    s["D"+str(line)]="Answer"
    for i,metal in enumerate(metals):
        s["B"+str(line+1+i)]=metal+" (*)"
        s["D"+str(line+1+i)]=(answers or {}).get(i,"No")
        s["G"+str(line+1+i)]="Yes is only a comment"
    s["B"+str(line+len(metals)+2)]="2) Next question"
    s["D"+str(line+len(metals)+3)]="Yes"
    declared=wb.create_sheet("Smelter List")
    if not blank_sheet:
        declared.append(HEADERS)
    return workbook_bytes(wb)


def table(title, rows):
    wb = Workbook()
    wb.active.title = title
    for row in rows:
        wb.active.append(row)
    return workbook_bytes(wb)


class MineralExcelTests(unittest.TestCase):
    def test_empty_declaration_requires_explicit_complete_question_one(self):
        for kind in ("CMRT","EMRT"):
            with self.subTest(kind=kind):
                self.assertEqual(parse_report(empty_declaration(kind,answers={0:"否",1:"Unknown",2:"Not declaring"}),kind),[])
                self.assertEqual(parse_report(empty_declaration(kind,blank_sheet=True),kind),[])
                for value in ("Yes","是","No / Yes",None,""):
                    with self.assertRaisesRegex(Problem,"问题 1"):
                        parse_report(empty_declaration(kind,answers={2:value}),kind)
                for line in (8,9,16,20,22) if kind=="CMRT" else (8,9,19,22,26):
                    with self.assertRaisesRegex(Problem,"声明页补齐"):
                        parse_report(empty_declaration(kind,missing=line),kind)
        with self.assertRaisesRegex(Problem,"上传栏"):
            parse_report(empty_declaration("CMRT"),"EMRT")

    def test_emrt_uncached_question_two_heading_ends_question_one(self):
        wb=load_workbook(BytesIO(empty_declaration("EMRT")))
        sheet=wb["Declaration"]
        sheet["B37"]=sheet["D38"]=None
        dictionary=wb.create_sheet("L")
        dictionary.append([None,"Declaration","B41","2) Does any of the specified mineral/metal remain in the product(s)?"])
        sheet["B41"]="=L!D1"
        sheet["D42"]="Yes"
        self.assertEqual(parse_report(workbook_bytes(wb),"EMRT"),[])
        sheet["D35"]="Yes"
        with self.assertRaisesRegex(Problem,"问题 1"):
            parse_report(workbook_bytes(wb),"EMRT")

    def test_emrt_scope_can_start_in_later_slot(self):
        wb=load_workbook(BytesIO(empty_declaration("EMRT")))
        sheet=wb["Declaration"]
        for addr in ("D12","E12","G12","D13","E13"):
            sheet[addr]=None
        for row in range(30,35):
            sheet[f"B{row}"]=sheet[f"D{row}"]=None
        self.assertEqual(parse_report(workbook_bytes(wb),"EMRT"),[])
        sheet["G13"]=None
        with self.assertRaisesRegex(Problem,"申报矿种"):
            parse_report(workbook_bytes(wb),"EMRT")

    def test_legacy_biff_only_allowed_for_supplier_reports(self):
        content=(Path(__file__).parent/"fixtures"/"synthetic-mineral.xls").read_bytes()
        def file(data):
            return SimpleNamespace(filename="old.xls",stream=BytesIO(data))
        with self.assertRaises(Problem):
            read_mineral_upload(file(content),report=True)
        with self.assertRaises(Problem):
            read_mineral_upload(file(empty_declaration("CMRT")),report=True,allow_xls=True)
        self.assertEqual(read_mineral_upload(file(content),report=True,allow_xls=True)[1],content)
        self.assertEqual(parse_report(content,"CMRT")[0]["cid"],"CID000013")
        with self.assertRaises(Problem):
            parse_report(content[:72],"CMRT")

    def test_saved_workbook_reference_in_returned_reports_is_not_followed(self):
        def workbook(target="file:///C:/Templates/Tables%20v2.xlsx",tag="externalBook",extra="",unlink=False,missing=False):
            buf = BytesIO()
            rows=[["CID000009","Mica","Demo"]]
            with ZipFile(BytesIO(report("EMRT",rows))) as src, ZipFile(buf,"w") as out:
                for part in src.infolist():
                    data=src.read(part)
                    if part.filename=="[Content_Types].xml":
                        data=data.replace(b"</Types>",b'<Override PartName="/xl/externalLinks/externalLink1.xml" '
                            b'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.externalLink+xml"/></Types>')
                    if part.filename=="xl/_rels/workbook.xml.rels":
                        data=data.replace(b'</Relationships>',b'<Relationship Id="rId100" '
                            b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLink" '
                            b'Target="externalLinks/externalLink1.xml"/></Relationships>')
                    if part.filename=="xl/workbook.xml":
                        data=data.replace(b'</sheets>',b'</sheets><externalReferences><externalReference '
                            b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                            b'r:id="rId100"/></externalReferences>')
                    out.writestr(part,data)
                out.writestr("xl/externalLinks/externalLink1.xml",
                    '<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                    f'<{tag} r:id="rId1">{extra}</{tag}></externalLink>')
                if not unlink:
                    relation=("http://schemas.microsoft.com/office/2006/relationships/xlExternalLinkPath/xlPathMissing" if missing
                              else "http://schemas.openxmlformats.org/officeDocument/2006/relationships/externalLinkPath")
                    out.writestr("xl/externalLinks/_rels/externalLink1.xml.rels",
                        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                        '<Relationship Id="rId1" TargetMode="External" '
                        f'Type="{relation}" '
                        f'Target="{target}"/></Relationships>')
            return buf.getvalue()
        raw=workbook()
        upload=SimpleNamespace(filename="EMRT.xlsx",stream=BytesIO(raw))
        with patch("socket.socket.connect",side_effect=AssertionError("must not access external data")):
            self.assertEqual(read_mineral_upload(upload,report=True)[1],raw)
            self.assertEqual(parse_report(raw,"EMRT")[0]["cid"],"CID000009")
            cache=('<sheetDataSet><sheetData sheetId="0"><row r="1"><cell r="A1" t="str">'
                   '<v>CID999999</v></cell></row></sheetData></sheetDataSet>'
                   '<x:alternateUrls driveId="volume" itemId="42" '
                   'xmlns:x="http://schemas.microsoft.com/office/spreadsheetml/2021/extlinks2021">'
                   '<x:relativeUrl r:id="rId1"/></x:alternateUrls><extLst/>')
            for target in ("file:/C:/Templates/old.xls","../source 1.xls","file:///Users/project/cache.xlsx",
                           "https://example.invalid/book.xlsx","file://server/share/book.xlsx",
                           "https://example.invalid/source.xlsm?web=1","file:///C:/Templates/RMI%20EMRT.xlsb",
                           "file:////server/share/book.xlsx",r"\\server\share\book%20v2.xlsx",
                           r"\Users\Example\AppData\Local\INetCache\Content.Outlook\RMI%20Checker(EMRT2.11).xlsm",
                           r"\Users\Example\Downloads\Checker(EMRT2.11)%20(002).xlsm",
                           "/Users/Example/EMRT.xlsx","/C:/Templates/EMRT.XLSX","file:/Users/Example/book.xlsx",
                           "#REF!", "NULL", "about:blank", "about:invalid", None):
                with self.subTest(path=target):
                    data=workbook(target,extra=cache,unlink=target is None,missing=target=="NULL")
                    incoming=SimpleNamespace(filename="EMRT.xlsx",stream=BytesIO(data))
                    self.assertEqual(read_mineral_upload(incoming,report=True)[1],data)
                    validate_template(data,"EMRT")
                    self.assertEqual([r["cid"] for r in parse_report(data,"EMRT")],["CID000009"])
        with self.assertRaisesRegex(Problem,"外部引用"):
            read_mineral_upload(SimpleNamespace(filename="名单.xlsx",stream=BytesIO(raw)))
        with self.assertRaisesRegex(Problem,"上传栏"):
            parse_report(raw,"CMRT")
        for path in ("https://example.invalid/book.exe","https://user@example.invalid/book.xlsx",
                     "ftp://example.invalid/book.xlsx","file:///%5C%5Cserver/share/book.xlsx",
                     "%5C%5Cserver/share/book.xlsx",r"\%5Cserver\share\book.xlsx","/%2Fhost/book.xlsx",
                     r"\Users\Example\foreign.bin",r"\Users\Example\book.xlsm.exe",
                     r"\Users\Example\a%0Abook.xlsx","local.exe","local.xls?junk.xlsx"):
            with self.subTest(path=path), self.assertRaisesRegex(Problem,"地址格式异常.*externallink1.xml.rels"):
                parse_report(workbook(path),"EMRT")
        for tag in ("oleLink","ddeLink"):
            with self.subTest(tag=tag), self.assertRaisesRegex(Problem,"DDE"):
                parse_report(workbook(tag=tag),"EMRT")
            with self.assertRaisesRegex(Problem,"DDE"):
                parse_report(workbook(extra=f"<extLst><ext><{tag}/></ext></extLst>"),"EMRT")

    def test_only_empty_office_recycling_slots_are_ignored(self):
        def with_slot(raw, name="[trash]/0000.dat", data=b"\xff"*330+b"\0"*7, referenced=False):
            buf=BytesIO()
            with ZipFile(BytesIO(raw)) as src, ZipFile(buf,"w") as out:
                for entry in src.infolist():
                    part=src.read(entry)
                    if referenced and entry.filename=="_rels/.rels":
                        part=part.replace(b"</Relationships>",b'<Relationship Id="x" Type="test" Target="%5Btrash%5D/0000.dat"/></Relationships>')
                    out.writestr(entry,part)
                out.writestr(name,data)
            return buf.getvalue()
        raw=table("供应商",[["供应商编码"],["00123"]])
        self.assertEqual(parse_supplier_codes(with_slot(raw)),["00123"])
        emrt=report("EMRT",[["CID000009","Mica","Demo"]])
        self.assertEqual(parse_report(with_slot(emrt),"EMRT")[0]["cid"],"CID000009")
        for kwargs in (dict(data=b"binary"),dict(name="other.dat"),dict(name="[trash]/custom.dat"),
                       dict(data=b"\0"*65537),dict(referenced=True)):
            with self.assertRaisesRegex(Problem,"回收区|未声明类型"):
                parse_report(with_slot(emrt,**kwargs),"EMRT")

    def test_official_chinese_formula_output_columns(self):
        for kind,metal,country in (("EMRT","钴","冶炼工厂地址（国家） (*)"),
                                   ("CMRT","锡","冶炼厂所在国家或地区 (*)")):
            head=["冶炼厂识别号码输入列","金属 (*)","冶炼厂查找 (*)","冶炼厂名称 (1)",country,"冶炼厂识别"]
            raw=table(kind+"_冶炼厂清单",[head,[None,metal,"别名","厂名","中国","CID000222"]])
            self.assertEqual(parse_report(raw,kind),[
                dict(metal=metal,cid="CID000222",name="厂名",country="中国",status="")])

    def test_lost_formula_headings_use_rmi_dictionary_and_explicit_ids_only(self):
        wb=Workbook()
        wb.active.title="Declaration"
        wb.active["D2"]='=L!D1'
        labels=wb.create_sheet("L")
        labels.append([None,"Declaration","D2","Extended Minerals Reporting Template (EMRT)"])
        sheet=wb.create_sheet("Smelter List")
        for col,caption in zip("ABCDEF",HEADERS):
            labels.append([None,"Smelter List",col+"4",caption])
            sheet[col+"4"]='=L!D'+str(labels.max_row)
        sheet["A5"]="CID000007"
        ref=wb.create_sheet("Smelter Look-up")
        ref.append(["Metal","Smelter Look-up (*)","Standard Smelter Names","Smelter Facility Location: Country","Smelter ID"])
        ref.append(["Mica","alias","Recovered","CHINA","CID000007"])
        ref.append(["Mica","other","Not declared","CANADA","CID000002"])
        raw=workbook_bytes(wb)
        self.assertEqual(parse_report(raw,"EMRT"),[
            dict(metal="Mica",cid="CID000007",name="Recovered",country="CHINA",status="")])
        sheet["B4"]="金属 (*)"
        self.assertEqual(parse_report(workbook_bytes(wb),"EMRT"),parse_report(raw,"EMRT"))
        with self.assertRaisesRegex(Problem,"上传栏"):
            parse_report(raw,"CMRT")
        ref.append(["Nickel","another","Ambiguous","FRANCE","CID000007"])
        self.assertEqual(parse_report(workbook_bytes(wb),"EMRT")[0]["name"],"")

    def test_missing_cid_formula_cache_is_not_a_silent_partial_success(self):
        for cid_formula, cell in ((['="CID000001"'], "A4"), (["=OtherSheet!A1"], "A4"),
                                  ([None, "Mica", None, "Demo", None, '="CID000001"'], "F4")):
            raw = report("EMRT", [["CID000009", "Cobalt"], cid_formula])
            with self.subTest(cell=cell), self.assertRaisesRegex(
                    Problem, rf"Smelter List.*{cell}.*xl/worksheets/sheet3\.xml.*重新计算.*粘贴为值"):
                parse_report(raw, "EMRT")
        raw = table("CMRT_冶炼厂清单", [["金属", "CID", "冶炼厂名称"], ["Tin", "CID000001"],
                                      [None, "=B2"]])
        with self.assertRaisesRegex(Problem, "冶炼厂清单.*B3.*sheet1"):
            parse_report(raw, "CMRT")

    def test_cached_id_and_prefilled_blank_formula_rows_are_accepted(self):
        rows = [["CID000009", "Cobalt"], ['="CID000001"'], [None, "Mica", "Not listed"]]
        rows.extend([[None] for _ in range(100)])
        for number, row in enumerate(rows, 3):
            row.extend([None] * (5 - len(row)))
            row.append(f'=IF(A{number}="","",A{number})')
        raw = report("EMRT", rows)
        # Simulate saved Excel results without calculating any formula.
        buf = BytesIO()
        with ZipFile(BytesIO(raw)) as src, ZipFile(buf, "w") as out:
            for entry in src.infolist():
                part = src.read(entry)
                if entry.filename == "xl/worksheets/sheet3.xml":
                    # openpyxl emits either <v/> or <v></v> depending on its XML backend.
                    sheet = ET.fromstring(part)
                    cell = sheet.find(".//{*}c[@r='A4']")
                    self.assertEqual(cell.findtext("{*}f"), '"CID000001"')
                    cell.set("t", "str")
                    cell.find("{*}v").text = "CID000001"
                    part = ET.tostring(sheet, encoding="utf-8")
                out.writestr(entry, part)
        self.assertEqual([r["cid"] for r in parse_report(buf.getvalue(), "EMRT")],
                         ["CID000009", "CID000001", ""])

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

    def test_partial_scope_emrt_empty_declaration_allows_blank_out_of_scope_minerals(self):
        wb=Workbook()
        decl=wb.active
        decl.title="Declaration"
        decl.append([None,"Company Name",None,"Example Vendor"])
        decl.append([None,"Declaration Scope",None,"Company"])
        decl.append([None,"Contact Name",None,"Alice"])
        decl.append([None,"Authorizer",None,"Bob"])
        decl.append([None,"Effective Date",None,"2026-12-01"])
        decl.append([None,"Select Minerals/Metals in Scope",None,"Cobalt","Mica"])
        decl.append([None,"Q1. Are any of the minerals intentionally added?",None,"Answer"])
        decl.append([None,"Cobalt",None,"No"])
        decl.append([None,"Mica",None,"No"])
        decl.append([None,"Copper",None,""])
        decl.append([None,"Lithium",None,""])
        decl.append([None,"Nickel",None,""])
        decl.append([None,"Natural Graphite",None,""])
        sm=wb.create_sheet("Smelter List")
        sm.append(HEADERS)
        self.assertEqual(parse_report(workbook_bytes(wb),"EMRT"),[])
        # Leaving an in-scope mineral blank must still fail!
        decl["D9"]=""
        with self.assertRaisesRegex(Problem,"没有可读取"):
            parse_report(workbook_bytes(wb),"EMRT")
