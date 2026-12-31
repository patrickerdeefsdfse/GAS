"""Conservative, local MSDS ingredient-table reading for employee review."""
from decimal import Decimal
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from io import BytesIO
from pathlib import Path

from files import MAX_REPORT_BYTES, evidence_bytes


_DASHES = str.maketrans("‐‑‒–—−", "------")
_CAS = r"[0-9]{2,7}\s*-\s*[0-9]{2}\s*-\s*[0-9]"
_HIDDEN = r"confidential|trade\s*secret|proprietary|not\s+(?:available|disclosed|applicable|assigned)|保密|机密|未公开|未披露|无资料|不适用|[Nn]\s*/\s*[Aa]|-{1,3}"
_COLS = re.compile(r"\s{2,}")
_SECTION = re.compile(r"^\s*(?:(?:section\s*)?\d{1,2}(?:\s*[.、:：)]\s*|\s+)(?=[^\W\d_])|第\s*[一二三四五六七八九十0-9]+\s*部分|[一二三四五六七八九十]+\s*、)", re.I)
_COMPOSITION = re.compile(r"composition\s*(?:[/&]|\s+and\s+)\s*information\s*(?:on|of|for)\s*ingredients?|(?:product\s*name\s*/\s*composition)|(?:材料|物料)?成分\s*[/、和与]?\s*(?:组成|构成)(?:信息|资料)?|(?:组成|构成)\s*[/、和与]?\s*成分(?:信息|资料)?|ingredients?\s*(?:information|composition)|material\s*ingredients|成分信息|\bcomposition\s*(?:$|[：:])", re.I)
_STOP = re.compile(r"first\s*aid|hazards?\s*identification|exposure\s*controls?|fire\s*fighting|fire-fighting|accidental\s*release|急救措施|危害(?:性)?(?:概述|识别)|接触控制|消防措施", re.I)
_CAS_HEAD = re.compile(r"\bcas\s*(?:no\b\.?|number\b|registry\b|#|号|编号|登录号)|cas\s*号|化学文摘", re.I)
_NAME_HEAD = re.compile(r"(?:chemical|ingredient|substance|component)\s*(?:name|/)|chemical\s*name|物质名称|化学(?:品)?名称|组分名称|成分名称|成\s*分", re.I)
_CONTENT_HEAD = re.compile(r"concentrat|content|percentage|percent|weight\s*%|含量|浓度|质量分数|重量百分比|组成比例", re.I)
# Keep text extraction in step with the exact mass units accepted by material_auto.
# ppm alone is not proof of a mass basis. An explicit mg/kg concentration is.
_MASS_BASIS = re.compile(r"\bw\s*/\s*w\b|\bm\s*/\s*m\b|(?<![a-z])(?:wt\.?\s*%|mg\s*/\s*kg\b)|%\s*wt\b"
                         r"|\b(?:by\s+(?:weight|mass)|mass\s+fraction|(?:mass|weight)\s*(?:percent|%))|质量(?:分数|百分比)|重量百分比", re.I)
_OTHER_BASIS = re.compile(r"\b(?:v\s*/\s*[vwm]|[wm]\s*/\s*v)\b|by volume|vol(?:ume)?\.?\s*%|体积|體積|摩尔|莫耳|mol(?:e)?\s*%",re.I)
_RATIO = r"(?:[wv]\s*/\s*[wv]|m\s*/\s*m)"
_UNIT = rf"(?:%\s*(?:\({_RATIO}\)|{_RATIO}|wt\b)?|wt\.?\s*%|ppm\b|mg\s*/\s*kg\b)"
_VALUE = rf"(?:>=|<=|≥|≤|>|<|~|≈)?\s*\d{{1,7}}(?:\.\d{{1,8}})?\s*(?:{_UNIT})?"
_CONTENT = re.compile(rf"{_VALUE}(?:(?:-|~|to\b|至|到)\s*{_VALUE})?", re.I)
_CAS_FIELD = re.compile(rf"(?:{_CAS}|{_HIDDEN})", re.I)
_CAS_INLINE = re.compile(rf"(?<![\w.-])(?:{_CAS})(?![\w-])")
_MISSING_NAME = re.compile(rf"^(?:{_HIDDEN}|unknown|不详|未知|无)$", re.I)
_MAX_ROWS = 100

# Traditional SDS headings and alternative column orders used on bilingual forms.
_COMPOSITION_ALT = re.compile(r"(?:成[分份]|组分)\s*[/、]?\s*(?:组[成分]信息|辨[識识][資资]料)")
_CAS_LABEL = re.compile(r"\bCAS\s*[.\-]?\s*(?:NO\b|NUMBER\b|#)|化[學学]文摘",re.I)
_NAME_LABEL = re.compile(r"成[分份](?:之中英文)?名[称稱]?|材料名称|\b(?:common|material)\s*name\b|\bsubstance\b|\bcomposition\b", re.I)
_PERCENT_LABEL = re.compile(r"含量|[浓濃]度|[重質]量\s*(?:百分比|%)|\bweigh(?:t)?\s*%|\bcontent\b", re.I)
_TEXT_MASS = re.compile(r"重量\s*%|質量百分比|\bweigh(?:t)?\s*%", re.I)
_RANGE_CELL = re.compile(rf"\s+({_CONTENT.pattern})\s*$", re.I)
_POSSIBLE_INGREDIENT = re.compile(r"\d\s*(?:%|wt\.?\s*%|ppm\b|mg\s*/\s*kg)|\d{3}-\d{3}-\d\b|"
                                  r"confidential|trade\s*secret|proprietary|保密|机密|未披露|未公开", re.I)


def _normalized(value):
    return unicodedata.normalize("NFKC", value).translate(_DASHES)


def _clean(value, limit):
    value = " ".join(value.split()).strip(" :：|")
    return value if len(value) <= limit and value.isprintable() else ""


def _content(value, implied_unit):
    value = _clean(value, 60)
    if not value or not _CONTENT.fullmatch(value):
        return None
    units = [re.sub(r"\s+", "", unit).lower() for unit in re.findall(_UNIT, value, re.I)]
    if len(set(units)) > 1 or (not units and not implied_unit):
        return None
    numbers = [float(number) for number in re.findall(r"\d+(?:\.\d+)?", value)]
    unit = units[0] if units else implied_unit
    if implied_unit and ("%" in implied_unit) != ("%" in unit):
        return None
    limit = 100 if "%" in unit else 1_000_000
    if max(numbers) > limit or (len(numbers) == 2 and numbers[0] > numbers[1]):
        return None
    return value if units else f"{value} {implied_unit}"


def _section(line):
    return _SECTION.match(line)


def _name(value):
    value = _clean(value, 170)
    if not value or _MISSING_NAME.fullmatch(value) or _CAS_HEAD.search(value) or not any(ch.isalpha() for ch in value):
        return None
    return value


_SUM_ROW = re.compile(r"^(?:(?:合[计計]|[总總][计計量]|[总總]和)\s*(?:total)?|total)\s*:?\s*100(?:\.0+)?\s*%$",re.I)
_DOUBLE_PERCENT = re.compile(
    rf"^\s*([^:%]{{1,90}}?)\s*:\s*(\d{{1,3}}(?:\.\d{{1,8}})?)\s*%\s+"
    rf"([^:%]{{1,70}}?)\s*:\s*(\d{{1,3}}(?:\.\d{{1,8}})?)\s*%\s+({_CAS})\s*$")


def _bilingual_percent(line,page):
    """One CAS, with the name and amount independently printed in both languages."""
    match=_DOUBLE_PERCENT.fullmatch(line)
    if not match:
        return None
    en,a,zh,b,cas=match.groups()
    if (not re.search("[A-Za-z]",en) or re.search(r"[\u3400-\u9fff]",en)
            or not re.search(r"[\u3400-\u9fff]",zh) or _CAS_INLINE.search(en+" "+zh)
            or Decimal(a)!=Decimal(b)):
        return _unresolved(page,"中英文成分或含量不一致，请核对原件")
    row=_row(f"{en.strip()}/{zh.strip()}     {cas}     {a}%",page,"%",False)
    if row:
        row["bilingual_percent"]=True
    return row


def _row(line, page, implied_unit, components, content_first=False, formula_column=False):
    from workflow import cas_ok

    if components:
        # Commercial forms often put a merged component cell on its middle row.
        # Trust that label only on the line where it was actually read.
        layout = [column for column in re.split(r"\s{5,}", line.strip()) if column]
        if len(layout) >= 5 and _content(layout[1], "%"):
            component, line = _name(layout[0]), "     ".join(layout[2:])
        else:
            component = None
    else:
        component = None
    cols = [column for column in _COLS.split(line.strip()) if column]
    matches = list(_CAS_INLINE.finditer(line))
    if len(matches) > 1:
        return {"name": None, "cas": None, "content": None, "component": component, "page": page,
                "read_source": "TEXT", "issues": ["同一行有多个 CAS 号，未自动配对，请对照原件"],
                "status": "缺项／待核对"}
    match = matches[0] if matches else None
    cas_ix = next((i for i, col in enumerate(cols) if _CAS_FIELD.fullmatch(col)), None)
    if content_first:
        # These forms give name, concentration, then CAS. Some PDFs provide
        # only one space between the last two columns when the % is present.
        tail=match or (re.search(rf"\s+({_HIDDEN})\s*$",line,re.I) if cas_ix is not None else None)
        if tail is None:
            return None
        # Some forms append a hazard classification after the CAS column.
        # Never guess if the trailing text contains another amount or identifier.
        extra=line[tail.end():].strip()
        if extra and (_POSSIBLE_INGREDIENT.search(extra) or _CONTENT.fullmatch(extra)):
            return None
        raw=tail.group().strip()
        before=line[:tail.start()].rstrip()
        amount=_RANGE_CELL.search(before)
        if not amount:
            return None
        raw_value=amount[1].strip()
        raw_name=before[:amount.start()].strip()
        raw_name=re.sub(r"^composition\s+proportion\s*\(weight\s*%\)\s{2,}", "", raw_name, flags=re.I)
    elif cas_ix is not None:
        raw = cols[cas_ix]
        left, right = cols[:cas_ix], cols[cas_ix+1:]
        if _MISSING_NAME.fullmatch(raw) and any(_CAS_INLINE.search(col) for col in cols[cas_ix+1:]):
            valid_col = next((i for i,col in enumerate(cols) if _CAS_INLINE.fullmatch(col)), None)
            if valid_col is not None:
                cas_ix = valid_col
                raw, left, right = cols[cas_ix], cols[:cas_ix], cols[cas_ix+1:]
        # A confidential name can itself precede a confidential CAS column.
        if not left and _MISSING_NAME.fullmatch(raw) and len(right) >= 2 and _MISSING_NAME.fullmatch(right[0]):
            left, raw, right = [raw], right[0], right[1:]
        raw_name = " ".join(left)
        if formula_column:
            raw_value=right[-1] if len(right)>=2 else ""
        else:
            raw_value = right[0] if right and (not components or "%" in right[0]) else ""
    elif match:
        raw = match[0]
        raw_name = line[:match.start()]
        raw_value = line[match.end():]
    elif len(cols) == 2 and _name(cols[0]) and _content(cols[1], implied_unit):
        raw, raw_name, raw_value = "", cols[0], cols[1]
    elif len(cols) == 1 and components:
        return None
    else:
        return None
    name = _name(raw_name)
    candidate = re.sub(r"\s*", "", raw)
    cas = candidate if candidate.isascii() and cas_ok(candidate) else None
    content = _content(raw_value, implied_unit)
    issues = []
    if not name:
        issues.append("物质名称在原件中未披露或未识别")
    if not cas:
        if re.fullmatch(_CAS, raw):
            issues.append("识别到的 CAS 校验位无效，请核对原件")
        else:
            issues.append("CAS 号在原件中未披露或未识别")
    if not content:
        issues.append("含量缺失或单位、范围未能确认")
    if not any((name, cas, content)) or (not cas and not raw and not content):
        return None
    row={"name": name, "cas": cas, "content": content, "component": component, "page": page,
         "read_source":"TEXT","issues":issues,"status":"缺项／待核对" if not all((name,cas,content)) else "待确认"}
    if re.fullmatch(_HIDDEN,raw,re.I):
        row["cas_withheld"]=True
    return row


def _unresolved(page,message):
    return dict(name=None,cas=None,content=None,component=None,page=page,read_source="TEXT",
                issues=[message],status="缺项／待核对",component_table=False,mass_basis=False)


def _extract(pages, *, image_pages=()):
    """Limit suggestions to the disclosed composition, not exposure or regulatory lists."""
    records, in_section, table, unit, components = [], False, False, None, False
    mass_basis = non_mass_basis = content_first = formula_column = serial = False
    for page, text in pages:
        section_page=in_section
        lines = _normalized(text).splitlines()
        for index, raw in enumerate(lines):
            line = raw.strip()
            if not line:
                continue
            if len(line)>420:
                if in_section and (_CAS_INLINE.search(line) or _POSSIBLE_INGREDIENT.search(line)):
                    records.append(_unresolved(page,"成分行过长，请核对原件"))
                    if len(records)>=_MAX_ROWS:
                        return records
                continue
            # "Section 3 -Hazards Identification" ends a composition table
            # just as "3. Hazards Identification" does.
            section = _section(line) or re.match(r"^section\s*\d{1,2}\s*-\s*\w",line,re.I)
            heading = (_COMPOSITION.search(line) or _COMPOSITION_ALT.search(line)) and not _CAS_INLINE.search(line)
            if heading and (section or not in_section):
                if not in_section:
                    unit, components = None, False
                in_section, table = True, False
                section_page=True
                continue
            if section and _STOP.search(line[:160]):
                in_section, table = False, False
                continue
            if not in_section:
                continue
            candidate=bool(_CAS_INLINE.search(line) or _POSSIBLE_INGREDIENT.search(line))
            if section and not (candidate or _CONTENT_HEAD.search(line)):
                in_section, table = False, False
                continue
            cas_header=_CAS_HEAD.search(line) or _CAS_LABEL.search(line)
            if cas_header and not candidate:
                surrounding = re.sub(r"\s+", " ", " ".join(lines[max(0, index-2):index+3])).strip()
                # Some sheets label the concentration column with just its unit.
                # Never infer the header from units on a nearby ingredient row.
                has_amount = (_CONTENT_HEAD.search(surrounding) or _PERCENT_LABEL.search(surrounding)
                              or _MASS_BASIS.search(line))
                if (_NAME_HEAD.search(surrounding) or _NAME_LABEL.search(surrounding)) and has_amount:
                    table = True
                    unit = None
                    components = bool(re.search(r"total\s*weight.*substance\s+in|组分中|成分中", surrounding, re.I))
                    headers = " ".join(line for line in lines[max(0,index-2):index+3]
                                       if not re.search(r"\d",line) and not _CAS_FIELD.fullmatch(line.strip()))
                    mg_kg = bool(re.search(r"\bmg\s*/\s*kg\b",headers,re.I))
                    ppm = bool(re.search(r"\bppm\b",headers,re.I))
                    percentage = bool(re.search(r"%|百分比", headers))
                    # A heading with both scales does not identify the concentration column.
                    non_mass_basis = bool(_OTHER_BASIS.search(headers) or percentage and (mg_kg or ppm))
                    mass_basis = bool(_MASS_BASIS.search(headers) or _TEXT_MASS.search(headers)) and not non_mass_basis
                    # Spellings and columns come from the header itself, not a neighbouring row value.
                    before_cas = line[:cas_header.start()]
                    content_first = not components and bool(_PERCENT_LABEL.search(before_cas) or _MASS_BASIS.search(before_cas))
                    serial=bool(re.match(r"^(?:序号|序號|No\.)\s+",before_cas,re.I))
                    # A tall, wrapped header may put the CAS label on its own line
                    # above a second header line with the name and the mass unit.
                    if not components and cas_header.start()==0 and not line[cas_header.end():].strip(" .:") and index+1<len(lines):
                        continuation = lines[index+1]
                        if _NAME_LABEL.search(continuation) and _MASS_BASIS.search(continuation) and not re.search(r"\d",continuation):
                            content_first = True
                    formula_column=bool(re.search(r"\bformula\b|化[學学]式",line[cas_header.end():],re.I)) and not components
                    if re.search(r"%\s*(?:w\s*/\s*w|m\s*/\s*m)", headers, re.I):
                        unit = "% w/w"
                    elif percentage:
                        unit = "%"
                    elif mg_kg:
                        unit = "mg/kg"
                    elif ppm:
                        unit = "ppm"
                continue
            if table and serial and _CAS_INLINE.search(raw):
                raw = re.sub(r"^\s*\d{1,3}\s{2,}","",raw)
            if table and records and _SUM_ROW.fullmatch(line):
                continue
            row = _bilingual_percent(raw,page) if table and not components else None
            if not row and table:
                row = _row(raw, page, unit, components,content_first,formula_column)
            if not row and (candidate or (table and len(_COLS.split(line))>=3 and
                                        any(_CONTENT.fullmatch(cell) for cell in _COLS.split(line)))):
                row=_unresolved(page,"疑似成分行未能可靠配对，请核对原件")
            if row:
                other_basis = non_mass_basis or bool(_OTHER_BASIS.search(row["content"] or ""))
                row["mass_basis"] = not other_basis and (mass_basis or bool(_MASS_BASIS.search(row["content"] or "")))
                if other_basis:
                    row["non_mass_basis"] = True
                row["component_table"] = components
                records.append(row)
                if len(records) >= _MAX_ROWS:
                    return records
        if section_page and page in image_pages:
            records.append(_unresolved(page,"成分章节含图片，请核对是否另有成分或含量"))
            if len(records)>=_MAX_ROWS:
                return records
    return records


def read_msds(original):
    """Return only bounded structured fields; no external model receives document data."""
    process = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--read-msds"],
                             input=original, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=15, check=False)
    if process.returncode or not process.stdout or len(process.stdout) > 131_072:
        raise ValueError("MSDS worker failed")
    return json.loads(process.stdout)


def all_pages_without_text(original, page_count):
    """Probe the native PDF text layer. An uncertain result keeps the original parser path."""
    try:
        import pymupdf

        with pymupdf.open(stream=original, filetype="pdf") as pdf:
            if pdf.is_repaired or len(pdf) != page_count or (pdf.needs_pass and not pdf.authenticate("")):
                return False
            return all(not page.get_text("text").strip() for page in pdf)
    except (ImportError, OSError, RuntimeError, ValueError):
        return False


def review_msds(db, report_id):
    from core import one, require

    report = one(db, "select id,kind,number from evidence where id=?", report_id)
    require(report and report["kind"] == "MSDS", "MSDS 报告不存在")
    original = evidence_bytes(db, report_id)
    try:
        result = read_msds(original)
    except subprocess.TimeoutExpired:
        result = {"warning": "本地识别达到时间上限，请打开原件人工核对。"}
    except (OSError, ValueError):
        result = {"warning": "未能完成原件的本地识别，请打开原件人工核对。"}
    records = result.get("records", [])
    return {"id":report_id, "kind":"MSDS", "number":report["number"], "records":records,
            "recognized":len(records), "read_warning":result.get("warning"),
            "source_sha":hashlib.sha256(original).hexdigest()}


def _read_pdf():
    if sys.platform != "win32":
        import resource
        memory = 256 * 1024 * 1024
        size = 16 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))
    from pypdf import PdfReader
    from pypdf.constants import UserAccessPermissions
    from reports import _image_only_page

    original = sys.stdin.buffer.read(MAX_REPORT_BYTES + 1)
    if len(original) > MAX_REPORT_BYTES:
        return
    pdf = PdfReader(BytesIO(original), strict=False)
    if pdf.is_encrypted and (not pdf.decrypt("") or not (pdf.user_access_permissions & UserAccessPermissions.EXTRACT)):
        print(json.dumps({"warning":"PDF 禁止提取文字，请打开原件人工核对。"}))
        return
    if not 1 <= len(pdf.pages) <= 60:
        return
    if all_pages_without_text(original, len(pdf.pages)):
        numbers = "、".join(str(number) for number in range(1, len(pdf.pages)+1))
        print(json.dumps({"records": [], "warning": f"第 {numbers} 页无可读文字，无法从文字层提取成分表。请打开原件人工核对。"}))
        return
    pages, sparse, total, image_pages = [], [], 0, set()
    for number, page in enumerate(pdf.pages, start=1):
        if _image_only_page(page):
            sparse.append(number)
            continue
        if len(page.images):
            image_pages.add(number)
        text = page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or ""
        total += len(text)
        if total > 500_000:
            return
        if not text.strip():
            sparse.append(number)
        else:
            pages.append((number, text))
    records = _extract(pages,image_pages=image_pages)
    warning = None
    if sparse:
        warning = "第 " + "、".join(map(str,sparse)) + " 页无可读文字，请打开原件人工核对。"
    if not records:
        warning = (warning + " " if warning else "") + "未可靠识别到成分行，请对照成分章节人工补充；空白不代表未检出。"
    elif len(records) == _MAX_ROWS:
        warning = (warning + " " if warning else "") + "成分行达到显示上限，请核对完整原件。"
    print(json.dumps({"records":records,"warning":warning}))


if __name__ == "__main__" and sys.argv[1:] == ["--read-msds"]:
    _read_pdf()
