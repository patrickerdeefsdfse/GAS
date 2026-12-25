"""Vendor survey workbooks. Read saved values only; retain the uploaded original separately."""
import re
import unicodedata
import zipfile
from contextlib import contextmanager
from io import BytesIO
from pathlib import PurePosixPath
from urllib.parse import unquote
from xml.parsers import expat
from defusedxml import ElementTree as safe_xml
from defusedxml.common import DefusedXmlException
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from core import Problem, require
from reports import validate_pdf

MAX_BYTES = 20 * 1024 * 1024
MAX_EXPANDED = 160 * 1024 * 1024
MAX_ROWS = 30000
MAX_COLUMNS = 80
CID = re.compile(r"CID\d{6}", re.ASCII)
LINK_HELP = "请在副本中将冶炼厂清单粘贴为值，再到「数据 → 工作簿链接」断开链接，另存为 XLSX 后上传。"
LINK_HINT = "工作簿含不支持的外部引用。" + LINK_HELP
LINK_TARGET_HINT = "工作簿含不支持的外部引用（地址格式异常或非普通工作簿）。" + LINK_HELP
LINK_OBJECT_HINT = "工作簿含不支持的外部引用（DDE 或嵌入对象）。请删除外部对象。" + LINK_HELP
_SPREADSHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELATIONS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_EXTLINKS = "http://schemas.microsoft.com/office/spreadsheetml/2021/extlinks2021"
_MISSING_LINK = "http://schemas.microsoft.com/office/2006/relationships/xlExternalLinkPath/xlPathMissing"
_CACHE_ELEMENTS = {"externalLink", "externalBook", "sheetNames", "sheetName", "definedNames",
                   "definedName", "sheetDataSet", "sheetData", "row", "cell", "v", "extLst", "ext"}


def _cached_book_target(target):
    # Validate the textual relationship only. Never open, stat or resolve a path.
    raw = target.replace("\\", "/")
    path = unquote(raw).replace("\\", "/")
    if path.casefold() in {"", "#ref!", "null", "about:blank", "about:invalid"}:
        return True  # deleted source retained in an otherwise usable cache
    # Official RMI files can point to a source XLSM, XLSB or SharePoint workbook.
    # This string is inert metadata. The uploaded file itself must be an ordinary
    # XLSX and is still checked for macros, OLE, DDE and embedded content.
    if re.match(r"(?i)^https://",path):
        path=re.split(r"[?#]",path,1)[0]
    if re.match(r"(?i)^(?:https:|file:(?:/|//)?)?//[^/]",raw):
        network = re.fullmatch(r"(?i)(?:https:|file:(?://)?)?//([\w.-]+)/(.+)", path)
        if network and network[1].strip(".-"):
            path = network[2]
    else:
        # Excel can omit the drive in a cached Windows path (\Users\...\book.xlsm),
        # or emit an absolute /Users/... path. Strip only a literal single root.
        # A doubled or encoded leading separator must not turn into a local path.
        root = re.match(r"(?i)^(?:file:)?/(?!/)", raw)
        if root and path.startswith(root[0]):
            path = path[root.end():]
    path = re.sub(r"(?i)^file:(?:/{1,3}|//localhost/)(?=[a-z]:/)", "", path)
    if path.casefold().startswith("file:///") and not path.startswith("file:////"):
        path = path[len("file:///"):]
    return (path.strip()==path and "//" not in path and
            re.fullmatch(r'(?i)(?:[a-z]:/)?[^/:?#%\x00-\x1f][^:?#%\x00-\x1f]*\.(?:xlsx|xls|xltx|xlsm|xlsb|xltm)',path) is not None)


def _check_link_element(tag, attrs, *, relationships):
    # Only an ordinary saved workbook cache is accepted. Excel may retain the
    # author's local source file even after all results were pasted as values.
    # Never resolve the path or follow the relationship.
    namespace, _, local = tag.partition("}")
    if not relationships:
        require(local not in {"ddeLink","oleLink"},LINK_OBJECT_HINT)
        # Excel can save alternative *relationship IDs* and compatibility wrappers
        # for one local source. Validate every associated path in the .rels part.
        if namespace==_EXTLINKS:
            if local=="alternateUrls":
                require(set(attrs)<={"driveId","itemId"},LINK_HINT)
            else:
                require(local in {"absoluteUrl","relativeUrl"} and set(attrs)=={_RELATIONS+"}id"}
                        and re.fullmatch(r"[\w.-]+",attrs[_RELATIONS+"}id"]),LINK_HINT)
            return
        if namespace=="http://schemas.openxmlformats.org/markup-compatibility/2006":
            require(local in {"AlternateContent","Choice","Fallback"},LINK_HINT)
            return
        require(namespace==_SPREADSHEET and local in _CACHE_ELEMENTS,LINK_HINT)
        return
    require(namespace == "http://schemas.openxmlformats.org/package/2006/relationships"
            and local in {"Relationships", "Relationship"}, LINK_HINT)
    if local != "Relationship":
        return
    require(attrs.get("Type") in {_RELATIONS+"/externalLinkPath",_MISSING_LINK}
            and attrs.get("TargetMode") == "External" and "Target" in attrs, LINK_HINT)
    require(_cached_book_target(attrs["Target"]),LINK_TARGET_HINT)


def _validate_zip(data, *, report=False):
    require(0 < len(data) <= MAX_BYTES, "请选择不超过 20 MB 的 XLSX 文件")
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            require(len(entries) <= 3000 and sum(z.file_size for z in entries) <= MAX_EXPANDED,
                    "工作簿解压后过大，请删除无关内容后重试")
            names = set()
            for z in entries:
                name = z.filename.casefold()
                require(z.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                        "工作簿压缩格式不受支持，请用 Excel 另存为 XLSX")
                require(name not in names and not (z.flag_bits & 1) and "\\" not in name and
                        not name.startswith("/") and ".." not in PurePosixPath(name).parts, "工作簿目录无效或已加密")
                require(not any(name.startswith("xl/" + p) for p in
                            ("vbaproject", "activex/", "embeddings/", "macrosheets/")),
                        "工作簿含宏、控件或嵌入对象。请移除这些内容后另存为普通 XLSX。")
                if not z.is_dir() and name.startswith("xl/externallinks/"):
                    require(report and re.fullmatch(
                        r"xl/externallinks/(?:externallink\d+\.xml|_rels/externallink\d+\.xml\.rels)",name),
                        LINK_HINT)
                names.add(name)
            require({"[content_types].xml", "xl/workbook.xml"} <= names, "请选择有效的 XLSX 工作簿")
            limit = 2 * 1024 * 1024
            manifest = archive.getinfo("[Content_Types].xml")
            require(manifest.file_size <= limit, "工作簿内容类型无效")
            with archive.open(manifest) as part:
                raw = part.read(limit+1)
            require(len(raw)<=limit, "工作簿内容类型无效")
            root = safe_xml.fromstring(raw, forbid_dtd=True)
            namespace = "{http://schemas.openxmlformats.org/package/2006/content-types}"
            require(root.tag == namespace+"Types", "工作簿内容类型无效")
            overrides, defaults = {}, {}
            for child in root:
                mime = child.get("ContentType", "").strip().casefold()
                require(mime and not any(key in mime for key in ("macroenabled","vbaproject","activex","oleobject")), "请上传普通 XLSX 工作簿")
                if child.tag == namespace+"Override":
                    name = child.get("PartName","")
                    require(name.startswith("/") and len(name)>1, "工作簿内容类型无效")
                    mapping,key = overrides,name[1:].casefold()
                else:
                    require(child.tag == namespace+"Default", "工作簿内容类型无效")
                    mapping,key = defaults,child.get("Extension","").casefold()
                require(key and key not in mapping, "工作簿内容类型重复或无效")
                mapping[key] = mime
            require(overrides.get("xl/workbook.xml")=="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
                    "请上传普通 XLSX 工作簿")
            def reject_dtd(*args):
                raise Problem("工作簿含不受支持的 XML 文档类型定义")
            expanded = len(raw)
            has_padding = any(name.startswith("[trash]/") for name in names)
            for part in entries:
                if part == manifest or part.is_dir():
                    continue
                name = part.filename.casefold()
                mime = overrides.get(name,defaults.get(name.rsplit(".",1)[-1],""))
                if not mime and re.fullmatch(r"\[trash\]/[0-9]{4,8}\.dat",name):
                    # Some Office writers retain an empty recycling slot outside
                    # the OPC manifest. Only null/FF padding can be ignored.
                    require(part.file_size<=65536 and not archive.read(part).strip(b"\x00\xff"),
                            "工作簿回收区含未知数据，请在 Excel 中另存为普通 XLSX 工作簿后上传")
                    expanded += part.file_size
                    continue
                require(mime, f"工作簿中存在未声明类型的内容（{name[:120]}），请用 Excel 另存为普通 XLSX 工作簿后上传")
                xml = mime.endswith(("+xml","/xml")) or name.endswith((".xml",".rels",".vml")) or mime.endswith(".vmldrawing")
                link = name.startswith("xl/externallinks/")
                require(link or not mime.endswith(".externallink+xml"),LINK_HINT)
                if link:
                    relationships = name.endswith(".rels")
                    # WPS may drop the relationship after unlinking a source but
                    # leave the cached cell values behind. Orphan targets are not OK.
                    if relationships:
                        require(name.replace("_rels/","").removesuffix(".rels") in names,LINK_HINT)
                    required = ("application/vnd.openxmlformats-package.relationships+xml" if relationships
                                else "application/vnd.openxmlformats-officedocument.spreadsheetml.externallink+xml")
                    require(mime==required, LINK_HINT)
                parser = expat.ParserCreate(namespace_separator="}" if link else None) if xml else None
                if parser:
                    parser.StartDoctypeDeclHandler = reject_dtd
                    if link:
                        def check_cache(tag,attrs):
                            try:
                                _check_link_element(tag,attrs,relationships=relationships)
                            except Problem as exc:
                                raise Problem(f"{exc}（位置 {name}）") from exc
                        parser.StartElementHandler = check_cache
                    elif has_padding and name.endswith(".rels"):
                        def reject_recycled_target(tag,attrs):
                            target = unquote(attrs.get("Target","")).replace("\\","/").casefold()
                            require("[trash]/" not in target, "工作簿引用了回收区，请另存为普通 XLSX 工作簿后上传")
                        parser.StartElementHandler = reject_recycled_target
                with archive.open(part) as source:
                    while chunk := source.read(64*1024):
                        expanded += len(chunk)
                        require(expanded<=MAX_EXPANDED, "工作簿解压后过大，请删除无关内容后重试")
                        if parser:
                            parser.Parse(chunk, False)
                if parser:
                    parser.Parse(b"", True)
    except (KeyError, OSError, zipfile.BadZipFile, expat.ExpatError, DefusedXmlException, safe_xml.ParseError) as exc:
        raise Problem("无法读取 XLSX，请确认文件完整、未加密") from exc


def read_mineral_upload(file_storage, *, allow_pdf=False, report=False):
    require(file_storage is not None, "请先选择要上传的文件")
    name = (file_storage.filename or "").strip()
    require(0 < len(name) <= 240 and not re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', name), "上传文件名无效")
    pdf = allow_pdf and name.lower().endswith(".pdf")
    require(pdf or name.lower().endswith(".xlsx"), "请选择 XLSX 或 PDF 文件" if allow_pdf else "请选择 XLSX 文件")
    data = file_storage.stream.read(MAX_BYTES + 1)
    require(0 < len(data) <= MAX_BYTES, "单个文件须有内容且不超过 20 MB")
    if not pdf:
        _validate_zip(data,report=report)
    if pdf:
        require(validate_pdf(data), "PDF 损坏或无法打开")
    return name, data


@contextmanager
def _workbook(data, *, report=False, formulas=False):
    _validate_zip(data,report=report)
    book = None
    try:
        book = load_workbook(BytesIO(data), read_only=True, data_only=not formulas, keep_links=False)
        yield book
    except Problem:
        raise
    except (zipfile.BadZipFile, KeyError, ValueError, IndexError, TypeError, OSError, InvalidFileException) as exc:
        raise Problem("工作簿内容损坏或格式不受支持，请在 Excel 中重新保存后上传") from exc
    finally:
        if book is not None:
            book.close()


def _text(value):
    return "" if value is None else str(value).strip()


def _key(value):
    clean = unicodedata.normalize("NFKC", _text(value)).casefold()
    return re.sub(r"[\W_]+", "", re.sub(r"\(\s*(?:\d+|\*)\s*\)", "", clean))


COLUMNS = {
    "cid": ("CID", "冶炼厂ID", "冶炼厂识别", "冶炼厂识别号", "冶炼厂识别号码", "冶炼厂识别号码输入列", "冶炼厂识别号输入栏", "冶炼厂识别号输入列",
            "Smelter Identification Number", "Smelter Identification", "Smelter Identification Number Input Column",
            "Facility ID", "Smelter ID", "RMI Smelter ID", "SOR ID"),
    "name": ("名称", "冶炼厂名称", "冶炼厂", "标准冶炼厂名称", "Smelter Name", "Standard Smelter Name", "Standard Smelter Names", "Facility Name", "Standard Facility Name", "Smelter", "SOR Name", "Refiner Name"),
    "lookup": ("Smelter Look-up", "冶炼厂查询", "冶炼厂查找", "冶炼厂搜索"),
    "metal": ("金属", "金属分类", "金属类型", "矿物", "矿产", "Metal", "Mineral", "Mineral/Metal", "Metals Classification", "Metal Type"),
    "country": ("国家", "冶炼厂国家", "冶炼厂所在国家", "所在国家地区", "冶炼工厂地址（国家）", "冶炼厂地址：国家或地区", "冶炼厂所在国家或地区",
                "Smelter Country", "Smelter Facility Location: Country", "Country", "Facility Country", "Facility Location", "Country Location", "Country Location of Smelter"),
    "status": ("RMAP状态", "RMAP Status", "RMAP Audit Status", "Assessment Status", "Audit Status", "审核状态", "RMAP评估状态", "状态", "Status"),
    "supplier": ("供应商编码", "供应商代码", "厂商编码", "厂商代码", "供应商编号", "Supplier Code", "Supplier Number", "Vendor Code")
}
ALIASES = {_key(label): field for field, labels in COLUMNS.items() for label in labels}


def _columns(row, reference=False):
    found = {}
    for index, value in enumerate(row):
        labels = [_text(value), *re.split(r"[\r\n]+", _text(value))]
        for label in labels:
            key = _key(label)
            field = "assessment_program_status" if reference and key == "duediligenceassessmentprogramstatus" else ALIASES.get(key)
            if field:
                found.setdefault(field, []).append(index)
                break
    if "assessment_program_status" in found:
        found["status"] = found.pop("assessment_program_status")
    return found


def _check_cid_cache(sheet, captions, cid_columns, header_line):
    # data_only hides formulas with no saved result. RMI also pre-fills
    # thousands of blank lookup rows, so distinguish input from derived IDs.
    columns = {get_column_letter(i + 1) for i in cid_columns}
    inputs = {get_column_letter(i + 1) for i in cid_columns
              if re.search(r"输入[栏列]|inputcolumn", _key(captions[i]))}
    if len(columns) == 1:
        inputs = columns
    ns = "{" + _SPREADSHEET + "}"
    with sheet._get_source() as source:
        for _, cell in safe_xml.iterparse(source, events=("end",), forbid_dtd=True):
            if cell.tag == ns + "row":
                cell.clear()
            if cell.tag != ns + "c":
                continue
            address = cell.get("r", "")
            match = re.fullmatch(r"([A-Z]{1,3})([1-9]\d{0,6})", address)
            if match and match[1] in columns and int(match[2]) > header_line:
                formula, cached = cell.find(ns + "f"), cell.find(ns + "v")
                if formula is not None and (cached is None or not cached.text):
                    expression = _text(formula.text)
                    # Excel records calculated empty strings as t="str" plus
                    # an empty <v>. An uncalculated formula often has <v/> alone.
                    blank = expression == '""' or (cached is not None and cell.get("t") == "str")
                    literal = re.fullmatch(r'"CID[0-9]{6}"', expression, re.I)
                    if literal or (match[1] in inputs and not blank):
                        raise Problem(f"工作表「{sheet.title}」单元格 {address}（{sheet._worksheet_path}）"
                                      "的 CID 公式缺少计算结果。请在 Excel 中重新计算并保存，"
                                      "或将冶炼厂清单粘贴为值后另存为 XLSX 再上传。")
            cell.clear()


def _table(sheet, required, cell_objects=False, reference=False, headings=None, check_cid_cache=False):
    # Some published workbooks have stale dimensions. Read actual row records,
    # cap the width explicitly and reject oversized tables instead of truncating them.
    sheet.reset_dimensions()
    rows = sheet.iter_rows(max_col=MAX_COLUMNS, values_only=not cell_objects)
    for line, row in enumerate(rows, start=1):
        if line > 40:
            break
        values = [cell.value for cell in row] if cell_objects else row
        if headings and line in headings:
            # Keep real captions (including any user edits). Only replace
            # missing formula values if the remaining columns still line up.
            labels = headings[line]
            if all(not _text(v) or ALIASES.get(_key(v)) == ALIASES.get(_key(labels.get(i)))
                   for i,v in enumerate(values)):
                values = [v if _text(v) else labels.get(i) for i,v in enumerate(values)]
        fields = _columns(values, reference)
        if all(any(k in fields for k in alternatives) for alternatives in required):
            if check_cid_cache:
                _check_cid_cache(sheet, values, fields["cid"], line)
            return fields, enumerate(rows, start=line + 1)
    return {}, ()


SHEET_TITLES = {"smelterlist", "smelterprocessorlist", "冶炼厂清单", "冶炼厂列表", "冶炼厂名单", "冶炼厂名录", "冶炼厂一览表", "熔炼厂清单"}
KINDS = ("CMRT", "EMRT")
KNOWN_METALS = {
    "CMRT": {"tantalum", "tin", "tungsten", "gold", "钽", "锡", "钨", "金"},
    "EMRT": {"cobalt", "mica", "copper", "nickel", "lithium", "naturalgraphite", "钴", "云母", "铜", "镍", "锂", "天然石墨"},
}


def _kind_marks(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("_", " ")
    found = set()
    if re.search(r"\bcmrt\b|conflict minerals? reporting template|冲突矿产报告模板", text):
        found.add("CMRT")
    if re.search(r"\bemrt\b|extended minerals? reporting template|扩展矿[产物]报告模[板版]", text):
        found.add("EMRT")
    return found


def _template_labels(wb, sheet):
    # RMI's multilingual templates calculate captions from the L sheet. WPS
    # exports can omit cached headings. Read the literal English dictionary
    # entries keyed by worksheet and cell address; never evaluate a formula.
    headings, marks = {}, set()
    if "L" not in wb.sheetnames or "Declaration" not in wb.sheetnames:
        return headings, marks
    for title, address, caption in wb["L"].iter_rows(
            min_col=2,max_col=4,max_row=1000,values_only=True):
        if title=="Declaration" and address=="D2":
            marks.update(_kind_marks(_text(caption)))
        if title!=sheet.title or not _text(caption):
            continue
        match=re.fullmatch(r"([A-Z])([1-9]\d?)",_text(address))
        if match and int(match[2])<=40:
            headings.setdefault(int(match[2]),{})[ord(match[1])-ord("A")]=caption
    return headings, marks


def _report_table(wb, kind, template):
    require(kind in KINDS, "请选择 CMRT 或 EMRT")
    sheets = []
    marks = set()
    for s in wb.worksheets:
        key = _key(s.title)
        if key in SHEET_TITLES or re.sub("cmrt|emrt", "", key) in SHEET_TITLES:
            sheets.append(s)
            marks.update(_kind_marks(s.title))
        if key in {"declaration", "声明", "宣告", "申报", "cmrt", "emrt"}:
            marks.update(_kind_marks(s.title))
            # The declaration's top heading identifies the template. Other sheets may describe both.
            for row in s.iter_rows(max_row=5, max_col=15, values_only=True):
                for v in row:
                    marks.update(_kind_marks(_text(v)))
    require(len(sheets) == 1, "工作簿应包含一张填写好的 Smelter List（冶炼厂清单）工作表")
    headings, dictionary_marks = _template_labels(wb, sheets[0])
    marks.update(dictionary_marks)
    require(not marks or marks == {kind}, "工作簿声明的报告类型与当前 CMRT / EMRT 上传栏不一致")
    if template:
        require(marks == {kind}, "空白模板需在 Declaration 标题或 Smelter List 页名中标明 CMRT 或 EMRT")
    fields, rows = _table(sheets[0], (("cid",), ("metal",), ("name", "lookup")),
                          headings=headings, check_cid_cache=not template)
    require(fields, "Smelter List 缺少金属、冶炼厂名称或 CID 列；若表头由公式生成，请用 Excel 重新计算并保存")
    return fields, rows


def validate_template(data, kind):
    with _workbook(data, report=True) as wb:
        _report_table(wb, kind, True)


def _reject_reporting_template(wb):
    for sheet in wb.worksheets:
        key=_key(sheet.title)
        if re.sub("cmrt|emrt","",key) in SHEET_TITLES:
            headings,marks=_template_labels(wb,sheet)
            fields,_=_table(sheet,(("cid",),("metal",),("name","lookup")),headings=headings)
            if fields and (marks or _kind_marks(sheet.title) or "Declaration" in wb.sheetnames):
                raise Problem("此文件是 CMRT 或 EMRT 模板，请选择对应的模板类型发布。")


def validate_guide(data,filename):
    if filename.lower().endswith(".pdf"):
        return
    with _workbook(data) as wb:
        _reject_reporting_template(wb)
        for sheet in wb.worksheets:
            fields,_=_table(sheet,(("cid",),("status",)),reference=True)
            require(not fields,"此文件含有 CID 和 RMAP 状态列，请选择合规冶炼厂清单发布。")


def _value(row, fields, key):
    return next((_text(row[i]) for i in fields.get(key, ()) if _text(row[i])), "")


def _record(row, fields, line, reference=False):
    metal = _value(row, fields, "metal")
    name = _value(row, fields, "name") or _value(row, fields, "lookup")
    country = _value(row, fields, "country")
    status = _value(row, fields, "status")
    ids = {unicodedata.normalize("NFKC",_text(row[i])).upper() for i in fields.get("cid", []) if _text(row[i])}
    if not (metal or name or country or status or ids):
        return None
    require(len(ids) <= 1, f"第 {line} 行的两个 CID 不一致，请核对原表")
    cid = next(iter(ids), "")
    if reference:
        require(CID.fullmatch(cid) and status, f"清单第 {line} 行需要有效的 CID 和 RMAP 状态")
    elif cid and not CID.fullmatch(cid):
        # Preserve a supplier's explicit unknown identifier as an unlisted row, never match it.
        require(cid.casefold() in {"unknown", "not listed", "not applicable", "n/a", "not available", "未收录", "未知"},
                f"Smelter List 第 {line} 行 CID 格式无效，请核对该行")
        cid = ""
    require(max(map(len, (metal, name, country, status))) <= 512, f"第 {line} 行字段过长")
    return {"cid": cid, "metal": metal, "name": name, "country": country, "status": status}


def _complete_declared_ids(wb, records):
    # Option A of both RMI templates lets suppliers enter just the CID.
    # Only complete fields for explicit, unambiguous identifiers. The master
    # directory must never add an undeclared facility or supply a verdict.
    details=("metal","name","country")
    needed={r["cid"] for r in records if r["cid"] and any(not r[k] for k in details)}
    if not needed or "Smelter Look-up" not in wb.sheetnames:
        return
    sheet=wb["Smelter Look-up"]
    headings,_=_template_labels(wb,sheet)
    fields,rows=_table(sheet,(("cid",),("metal",),("name",)),headings=headings)
    directory={}
    for line,row in rows:
        require(line<=MAX_ROWS,"冶炼厂参考目录超出可解析行数")
        cid=_value(row,fields,"cid").upper()
        if cid not in needed:
            continue
        info={k:_value(row,fields,k) for k in details}
        if any(len(v)>512 for v in info.values()) or directory.setdefault(cid,info)!=info:
            directory[cid]=None
    for rec in records:
        info=directory.get(rec["cid"])
        if info:
            for k in details:
                rec[k]=rec[k] or info[k]


def parse_report(data, kind):
    with _workbook(data,report=True) as wb:
        fields, rows = _report_table(wb, kind, False)
        other_metals = KNOWN_METALS["EMRT" if kind == "CMRT" else "CMRT"]
        result = []
        for line, row in rows:
            require(line <= MAX_ROWS, "冶炼厂清单超出可解析行数")
            record = _record(row, fields, line)
            if record is not None:
                metal = _key(record["metal"])
                require(metal not in other_metals, f"Smelter List 第 {line} 行的矿种与所选报告类型不符")
                result.append(record)
        require(result, "Smelter List 没有可读取的冶炼厂记录，请在冶炼厂清单中填写数据，重新计算并保存后上传。")
        _complete_declared_ids(wb,result)
        require(all(_key(r["metal"]) not in other_metals for r in result),"冶炼厂清单中的 CID 对应矿种与所选报告类型不符")
        return result


def parse_reference(data):
    with _workbook(data) as wb:
        _reject_reporting_template(wb)
        records = {}
        for sheet in wb.worksheets:
            if sheet.sheet_state != "visible":
                continue
            fields, rows = _table(sheet, (("cid",), ("status",)), reference=True)
            for line, row in rows:
                require(line <= MAX_ROWS, "合规清单超出可解析行数")
                rec = _record(row, fields, line, reference=True)
                if not rec:
                    continue
                previous = records.get(rec["cid"])
                require(not previous or previous["status"].casefold() == rec["status"].casefold(),
                        f'清单中的 {rec["cid"]} 存在不同状态，请核对后发布')
                records[rec["cid"]] = rec
        require(records, "合规清单须包含 CID 和 RMAP 状态列以及至少一条有效记录")
        return list(records.values())


def parse_supplier_codes(data):
    with _workbook(data) as wb:
        codes = {}
        for sheet in wb.worksheets:
            if sheet.sheet_state != "visible":
                continue
            fields, rows = _table(sheet, (("supplier",),), cell_objects=True)
            for line, row in rows:
                require(line <= MAX_ROWS, "厂商编码清单超出可解析行数")
                cell = row[fields["supplier"][0]]
                code = _text(cell.value)
                if code and cell.data_type == "n":
                    require(isinstance(cell.value, (int, float)) and cell.value >= 0 and
                            int(cell.value) == cell.value and cell.value < 10 ** 15,
                            f"第 {line} 行的数字编码可能失真，请以文本格式填写")
                    code = str(int(cell.value))
                    if re.fullmatch(r"0{1,100}", cell.number_format or ""):
                        code = code.zfill(len(cell.number_format))
                if code:
                    require(len(code) <= 100 and code.isprintable(), f"第 {line} 行厂商编码无效")
                    codes[code] = None
        require(codes, "未找到供应商编码，请使用“供应商编码”表头并以文本格式填写")
        return list(codes)


def export_rows(title, columns, rows, *, extra=()):
    wb = Workbook(write_only=True)
    for name, headers, records in [(title, columns, rows), *extra]:
        _export_sheet(wb, name, headers, records)
    stream = BytesIO()
    wb.save(stream)
    return stream.getvalue()


def _export_sheet(wb, title, columns, rows):
    sheet = wb.create_sheet(title[:31])
    sheet.freeze_panes = "A2"
    header = []
    for i, (_, label) in enumerate(columns,1):
        sheet.column_dimensions[get_column_letter(i)].width = max(16,min(45,len(label)*2+10))
        cell = WriteOnlyCell(sheet,value=label)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="315B4C")
        header.append(cell)
    sheet.append(header)
    row_no=1
    for row_no, record in enumerate(rows, 2):
        require(row_no<=1048576, "导出条数超出单张工作表上限，请缩小筛选范围")
        values = []
        for key, _ in columns:
            value = record.get(key,"")
            if isinstance(value, str):
                value = re.sub(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]","",value)
                cell = WriteOnlyCell(sheet,value=value)
                cell.data_type = "s"
                values.append(cell)
            else:
                values.append(value)
        sheet.append(values)
    sheet.auto_filter.ref = "A1:"+get_column_letter(len(columns))+str(row_no)
