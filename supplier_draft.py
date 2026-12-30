"""Read a supplier's PDF text layer for a provisional, human-reviewed form."""
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from collections import defaultdict
from datetime import date,datetime
from io import BytesIO
from pathlib import Path

from files import MAX_REPORT_BYTES, MAX_ROHS_PAGES, decode_report_pdf as decode_pdf, report_pdf_signature
from reports import REPORT_KINDS


def _empty(warning, status="MANUAL_REVIEW"):
    return {"records": [], "samples": [], "warning": warning, "read_status": status}


def extract_draft(original,kind):
    if kind not in REPORT_KINDS:
        raise ValueError("请选择报告类别")
    if not report_pdf_signature(original) or len(original)>MAX_REPORT_BYTES:
        raise ValueError("请选择 20 MB 以内的 PDF 原件")
    for args in ([[],["--pages-only"]] if kind=="TEST" else [[]]):
        try:
            process=subprocess.run([sys.executable,str(Path(__file__).resolve()),kind,*args],input=original,
                                   stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=14,check=False)
            if process.returncode or not 0<len(process.stdout)<=512*1024:
                raise ValueError("no bounded PDF reading")
            result=json.loads(process.stdout)
            break
        except subprocess.TimeoutExpired:
            result=_empty("读取 PDF 超时，请重新读取或对照原件填写。","TIMED_OUT")
        except (OSError,ValueError):
            result=_empty("未能读取 PDF，请重新读取或对照原件填写。","READ_ERROR")
    result["source_sha"]=hashlib.sha256(original).hexdigest()
    return result


def _row(key,raw,unit,value,sample,page,issue=None,*,label=None):
    return dict(key=key,raw=raw,unit=unit,value=value,sample=sample,page=page,
                **({"group_label":label} if label and key in ("PBB","PBDE") else {}),
                issue=issue or ("原件单位或结果形式无法直接填入 ppm 栏" if value is None else ""))


_CTI_GROUP_ISSUE="原件此行未列组别总值，请核对后填写。"
_AREA_UNIT=r"(?:μg|µg|ug)\s*/\s*cm(?:\^?2|²)"
_CHINESE_COLUMNS={"测试项目":"item","检测项目":"item","测定项目":"item","限值":"limit","单位":"unit(s)",
                  "方法检出限":"mdl","检出限":"mdl","测试结果":"result","检测结果":"result","结果":"result"}


def _reading(raw,key):
    from supplier_interpretation import non_detect_marker
    if raw=="--":
        return "NA"
    if marker:=non_detect_marker(raw,key):
        return marker
    marker=raw.upper().replace(".","")
    if marker in ("ND","NA"):
        return marker
    if re.fullmatch(r"\d+(?:\.\d+)?",raw) and float(raw)<=1_000_000:
        return float(raw)
    return None


def _cti_issue(key,cells):
    if key in ("PBB","PBDE") and len(cells)==1:
        return _CTI_GROUP_ISSUE
    if any(re.search(r"/\s*cm\s*(?:²|2|\^2)",cell,re.I) for cell in cells[1:]):
        return "原件按面积计量，无法直接换算为 ppm，请核对。"
    return ""


def _table_rows(layout,page):
    """Map explicit result columns, including geometrically located SGS blanks."""
    from report_cti import _mass_result, _SYMBOL_BYTES
    from report_sgs import _LIMIT
    from reports import rohs_not_detected, table_reading_key

    def centers(line):
        return [(match.start()+match.end())/2 for match in re.finditer(r"\S+(?:\s\S+)*",line)]

    def position_matches(index, value):
        center=sgs_centers[index]
        gap=center-sgs_centers[index-1]
        if index+1<len(sgs_centers):
            gap=min(gap,sgs_centers[index+1]-center)
        return abs(value-center)<=min(5,gap/3)

    def sparse_sgs_results(line,cells):
        positions=centers(line)
        if len(positions)!=len(cells) or any(not position_matches(i,positions[i]) for i in range(1,sgs_header)):
            return None
        aligned=[None]*len(names)
        for raw, position in zip(cells[sgs_header:],positions[sgs_header:]):
            candidates=[i for i in range(len(names)) if position_matches(sgs_header+i,position)]
            if len(candidates)!=1 or aligned[candidates[0]] is not None:
                return None
            aligned[candidates[0]]=raw
        return aligned

    lines=unicodedata.normalize("NFKC",layout.translate(_SYMBOL_BYTES)).splitlines()
    kind=None
    names=[]
    cti_offsets=[]
    sgs_header=0
    sgs_centers=[]
    rows=[]
    samples=set()
    unknown=False
    for line in lines:
        if not line.strip():
            continue
        cells=re.split(r"\s{2,}",line.strip())
        values=[_CHINESE_COLUMNS.get(v,v.casefold()) for v in cells]
        if values[0] in ("test item(s)","tested item(s)","item"):
            names=[]
            cti_offsets=[]
            kind=None
            if values[1:4]==["limit","unit(s)","mdl"] or values[1:3]==["unit(s)","mdl"]:
                sgs_header=4 if values[1]=="limit" else 3
                names=[n.upper() for n in cells[sgs_header:]]
                if names and len(set(names))==len(names) and all(re.fullmatch(r"A\d+",n) for n in names):
                    kind="SGS"
                    sgs_centers=centers(line)
                    samples.update(names)
                else:
                    unknown=True
            elif values[-2:]==["mdl","limit"] and values[1:-2] and all(v=="result" for v in values[1:-2]):
                kind="CTI"
                cti_offsets=[match.start() for match in re.finditer(r"\bResult\b|(?:测试|检测)?结果",line,re.I)]
            continue
        if cti_offsets:
            offsets=list(re.finditer(r"\S+",line))
            if (len(offsets)==len(cti_offsets) and len(set(cells))==len(cti_offsets)
                    and all(re.fullmatch(r"[0-9]{3}",m.group()) and abs(m.start()-pos)<=8 for m,pos in zip(offsets,cti_offsets))):
                names=[m.group() for m in offsets]
                samples.update(names)
            else:
                kind=None
                unknown=True
            cti_offsets=[]
            continue
        if values[0].startswith(("remark:","sample/part description","test method","note:")):
            kind=None
        key=table_reading_key(cells[0])
        if not kind or not key or not names:
            continue
        if kind=="SGS" and sgs_header<=len(cells)<=sgs_header+len(names):
            limit=cells[1] if sgs_header==4 else "-"
            unit,mdl=cells[sgs_header-2:sgs_header]
            results=cells[sgs_header:]
            if not (_LIMIT.fullmatch(limit) and _LIMIT.fullmatch(mdl)):
                continue
            if len(results)<len(names):
                results=sparse_sgs_results(line,cells) if len(sgs_centers)==sgs_header+len(names) else None
                if results is None:
                    continue
            for sample,raw in zip(names,results):
                if raw is None:
                    rows.append(_row(key,None,unit,None,sample,page,"原件结果栏为空，请核对。",label=cells[0]))
                    continue
                value=None
                if re.fullmatch(r"mg\s*/\s*kg|ppm",unit,re.I):
                    value=_reading(raw,key)
                elif key=="Cr6+" and re.fullmatch(_AREA_UNIT,unit,re.I):
                    unit="µg/cm²"
                    value=_reading(raw,key)
                elif (raw=="--" or rohs_not_detected(key,raw)) and unit in ("-","—","/"):
                    value=_reading(raw,key)
                rows.append(dict(_row(key,raw,unit,value,sample,page,label=cells[0]),mdl_raw=mdl,limit_raw=limit))
        elif kind=="CTI":
            issue=_cti_issue(key,cells)
            if (key=="Cr6+" and len(cells)==len(names)+4 and re.fullmatch(r"\d+(?:\.\d+)?",cells[-3])
                    and re.fullmatch(_AREA_UNIT+r"(?:\s*\(LOQ\))?",cells[-2],re.I)):
                cells=cells[:-3]+[cells[-3]+" "+cells[-2],cells[-1]]
            if len(cells)==len(names)+3:
                mdl,limit=cells[-2:]
                unit=re.sub(r"^[\d.]+\s*","",mdl)
                for sample,raw in zip(names,cells[1:-2]):
                    value=_mass_result(raw,mdl,limit)
                    actual_unit=re.sub(r"^[\d.]+\s*","",raw) if re.match(r"^\d",raw) else unit
                    if key=="Cr6+" and re.fullmatch(r"\d+(?:\.\d+)?\s*"+_AREA_UNIT+r"(?:\s*\(LOQ\))?",mdl,re.I):
                        marked=_reading(raw,key) if not re.match(r"\d",raw) else None
                        area=re.fullmatch(r"(\d+(?:\.\d+)?)\s*"+_AREA_UNIT,raw,re.I)
                        value=marked if not area else _reading(area[1],key)
                        if value is not None:
                            actual_unit="µg/cm²"
                    if value is None:
                        marker=_reading(raw,key)
                        if marker in ("ND","NA","Negative") and re.fullmatch(r"mg\s*/\s*kg|ppm",actual_unit,re.I):
                            value=marker
                        elif (raw=="--" or rohs_not_detected(key,raw)) and actual_unit in ("","-","—","/"):
                            value=marker
                    rows.append(dict(_row(key,raw,actual_unit,value,sample,page,issue if value is None else None,label=cells[0]),mdl_raw=mdl,limit_raw=limit))
            elif issue:
                # A group label or split area unit explains a missing field,
                # but it does not identify a per-sample numerical result.
                rows.extend(_row(key,"","",None,sample,page,issue,label=cells[0]) for sample in names)
    return rows,samples,unknown or bool(cti_offsets)


def rohs_draft(pages):
    from reports import _text_rows,has_cti_table_heading,has_sgs_table_heading

    records=[]
    samples=set()
    has_table=False
    ambiguous=False
    for page,text,layout in pages:
        if (has_cti_table_heading(text) or has_sgs_table_heading(text) or has_cti_table_heading(layout)
                or has_sgs_table_heading(layout) or re.search(r"Test Item\(s\)\s+Unit\(s\)\s+MDL\s+A\d+",layout,re.I)
                or re.search(r"^\s*(?:测试|检测|测定)项目\s{2,}(?:限值|单位|(?:测试|检测)?结果)\s{2,}",layout,re.M)):
            has_table=True
            rows,ids,unknown=_table_rows(layout,page)
            records.extend(rows)
            samples.update(ids)
            ambiguous|=unknown
    if ambiguous or (has_table and not samples):
        return _empty("结果列或样品编号未能可靠对应，请对照原件手动填报。")
    if not has_table:
        if any(re.search(r"\b(?:sample|specimen)\s*(?:id|no\.?|#|:|\d)|样品\s*(?:号|编号|\d)",t,re.I)
               for _,t,_ in pages):
            return _empty("原件中含样品标记，无法可靠对应所用结果列，请手动核对。")
        for page,text,_ in pages:
            for key,value,unit,raw in _text_rows(text):
                records.append(_row(key,raw,unit or "",value,"",page))
    if len(records)>500 or len(samples)>40:
        return _empty("原件包含较多样品或结果，请对照原件手动填报。")
    result_keys={(row["sample"],row["key"]) for row in records if row["issue"]!=_CTI_GROUP_ISSUE}
    records=[row for row in records if row["issue"]!=_CTI_GROUP_ISSUE or (row["sample"],row["key"]) not in result_keys]
    from rohs_qualifiers import effective_rows
    records=effective_rows(records)
    grouped=defaultdict(set)
    for row in records:
        dimension="area" if re.fullmatch(_AREA_UNIT,row["unit"] or "",re.I) else "mass"
        value="ND" if row["key"]=="Cr6+" and row["value"]=="Negative" else row["value"]
        grouped[(row["sample"],row["key"])].add((value,dimension))
    for row in records:
        if len(grouped[(row["sample"],row["key"])])>1:
            row.update(value=None,issue="同一样品同一项目有不同读数，请核对原页")
    warning="" if records else "未找到能可靠对应的检测结果，请手动填报。"
    if any(row["issue"] for row in records):
        warning="部分检测项目需要对照原件核对。"
    return dict(records=records,samples=sorted(samples),warning=warning)


_MONTH_TEXT=(r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
             r"Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
_DATE_TEXT=(rf"(?:\d{{4}}[-/.年]\s*\d{{1,2}}[-/.月]\s*\d{{1,2}}日?|"
            rf"{_MONTH_TEXT}\.?\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,2}}(?:\s+|-){_MONTH_TEXT}\.?[,]?(?:\s+|-)\d{{4}})")
_META_PATTERNS={
    "number":re.compile(r"(?<!\w)(?:report\s*(?:no\.?|number)|(?:检测|测试|检验)?报告(?:编号|号码|号))"
                        r"(?:\s*[:：#]\s*|\s{2,})([A-Z0-9][A-Z0-9._/-]{2,78}[A-Z0-9])\b",re.I),
    "issued":re.compile(r"(?<!\w)(?:date\s+of\s+issue|issue\s+date|issued\s+on|effective\s+date|report\s+date|date\s+of\s+report|签发日期|簽發日期|出具日期|报告日期|生效日期)"
                        r"\s*[:：]\s*("+_DATE_TEXT+r")(?![\w/.-])",re.I),
    "expires":re.compile(r"(?<!\w)(?:expir(?:ation|y)\s+date|valid\s+(?:until|through)|失效日期|报告有效期至)"
                         r"\s*[:：]\s*("+_DATE_TEXT+r")(?![\w/.-])",re.I),
    "issuer":re.compile(r"(?<!\w)(?:检测机构(?:名称)?|出具机构|检验检测机构|test(?:ing)? laboratory|issued by)"
                        r"\s*[:：]\s*(.{2,180})",re.I),
}
_FIRST_PAGE_DATE=re.compile(r"^\s*Date\s*:\s*("+_DATE_TEXT+r")\s*$",re.I)
_COVER_DATE=re.compile(r"^\s*(?:Test Report\s+No\.?\s*:\s*[\w./-]+\s{2,}Date\s*:\s*|"
                       r"Approved by\s{2,}Date(?:\s*:\s*|\s{2,}))("+_DATE_TEXT+r")(?:\s{2,}Page\s+1\s+of\s+\d+)?\s*$",re.I)
_CONCLUSION=re.compile(r"^\s*(?:(?:test(?:ing)?\s+)?conclusions?|检测结论|测试结论|判定结论)\s*[:：]\s*(\S.{0,499})$",re.I)


def report_fields(pages):
    from report_cti import _SYMBOL_BYTES
    found={key:{} for key in _META_PATTERNS}
    for page,_,layout in pages:
        lines=layout.translate(_SYMBOL_BYTES).splitlines()
        approval_block=any(re.match(r"^\s*Approved by\s{2,}Date\b",line,re.I) for line in lines)
        for index,line in enumerate(lines):
            if page==1:
                # Read the organization in the signed cover block. A client name,
                # an address or the name of the individual signatory is not an issuer.
                organization=None
                if index and re.fullmatch(r"\s*Signed for and on behalf of\s*:?[ \t]*",lines[index-1],re.I):
                    candidate=line.strip()
                    if len(candidate)<=180 and re.search(r"\b(?:Ltd|Limited|Inc|LLC|Laborator(?:y|ies)|GmbH)\b|有限公司",candidate,re.I):
                        organization=candidate
                elif approval_block and re.match(r"^\s*Centre Testing International\b",line,re.I):
                    organization=re.split(r"\s{2,}",line.strip(),maxsplit=1)[0]
                if organization:
                    found["issuer"].setdefault(organization,dict(value=organization,page=page,raw=organization))
            for field,pattern in _META_PATTERNS.items():
                if field=="issued" and page==1 and _FIRST_PAGE_DATE.fullmatch(line):
                    pattern=_FIRST_PAGE_DATE
                elif field=="issued" and page==1 and _COVER_DATE.fullmatch(line):
                    pattern=_COVER_DATE
                for match in pattern.finditer(line):
                    # Require a standalone field label. A reference to an old report
                    # or to the previous issue date is not this document's metadata.
                    prefix=line[:match.start()]
                    if field=="number":
                        prefix=re.sub(r"\bTest\s+$","",prefix,flags=re.I)
                    if prefix.strip() and not re.search(r"\s{2,}$|[|；;]\s*$",prefix):
                        continue
                    if re.search(r"(?:previous|prior|superseded|original|old|原|旧|上次|前次)\s*$",prefix,re.I):
                        continue
                    if field=="number" and line[match.end():].strip() and not re.match(r"\s{2,}|\s*[|；;]",line[match.end():]):
                        continue
                    raw=match[1].strip()
                    value=raw
                    if field=="number":
                        if not any(c.isdigit() for c in value):
                            continue
                    elif field in ("issued","expires"):
                        normalized=(re.sub(r"[年/.月]\s*","-",raw.rstrip("日")) if re.match(r"\d{4}[-/.年]",raw)
                                    else raw.replace(".","").replace(",","").replace("-"," "))
                        dt=None
                        for fmt in ("%Y-%m-%d","%b %d %Y","%B %d %Y","%d %b %Y","%d %B %Y"):
                            try:
                                dt=datetime.strptime(normalized,fmt).date()
                                break
                            except ValueError:
                                pass
                        if not dt or (field=="issued" and dt>date.today()):
                            continue
                        value=dt.isoformat()
                    else:
                        value=re.split(r"\s{2,}|[|；;]",value,maxsplit=1)[0].strip()
                        if len(value)<2 or not value.isprintable():
                            continue
                    found[field].setdefault(value,dict(value=value,page=page,raw=raw))
    return {key:next(iter(values.values())) for key,values in found.items() if len(values)==1}


def report_conclusion(pages):
    found={}
    for page,_,layout in pages:
        for line in layout.splitlines():
            match=_CONCLUSION.fullmatch(line)
            if match and (value := match[1].strip()).isprintable():
                found.setdefault(value,dict(value=value,page=page,raw=value))
    return next(iter(found.values())) if len(found)==1 else None


def vision_candidates(kind, pages, skipped, records, page_count, fields=None):
    """Order eligible pages without returning the extracted document text."""
    cues = re.compile(
        r"test item|tested item|test results?|检测项目|检测结果|试验结果|\bMDL\b" if kind=="TEST" else
        r"composition|ingredients?|成分|CAS\s*(?:no|number|号)" if kind=="MSDS" else
        r"conclusion|test result|检测结论|测试结论|判定结论", re.I)
    fixed = [r["page"] for r in records if r.get("page") and (r.get("issue") or r.get("issues"))]
    if kind in ("HALOGEN","REACH"):
        # On mixed reports a general conclusion can occur several pages before
        # the relevant assay. These cues select pages only, never readings.
        if not records:
            for key in ("number","issuer","issued"):
                fixed.append((fields or {}).get(key,{}).get("page") or 1)
        subject=re.compile(r"\b(?:chlorine|bromine|fluorine|Cl|Br|F)\b|[氯溴氟]" if kind=="HALOGEN" else
                           r"\bSVHCs?\b|\b\d{2,7}[-‐‑–－]\d{2}[-‐‑–－]\d\b",re.I)
        measurement=re.compile(r"(?<![A-Za-z])(?:ppm|mg\s*/\s*kg|MDL|LOQ)(?![A-Za-z])|wt\.?\s*%|%\s*\(\s*w/w\s*\)|检出限",re.I)
        assay_pages=[number for number,_,layout in pages if subject.search(layout) and measurement.search(layout)]
        if records:
            # A partially readable first table should not hide later assays
            # behind generic headings or pages already parsed successfully.
            parsed={r.get("page") for r in records if r.get("value") is not None and not r.get("issue")}
            fixed.extend(number for number in assay_pages if number not in parsed)
        else:
            fixed.extend(assay_pages[:1])
            fixed.extend(number for number,_,layout in pages if any(_CONCLUSION.fullmatch(line) for line in layout.splitlines()))
            fixed.extend(assay_pages[1:])
        fixed.extend(skipped)
    ranked = sorted(((number, len(cues.findall(layout))) for number,_,layout in pages),
                    key=lambda entry: (-entry[1],entry[0]))
    likely = [number for number, count in ranked if count]
    date_pages=[]
    if kind=="MSDS" and not (fields or {}).get("issued"):
        # Revisions often identify the document-control page alongside the
        # issue date. Only look there; a revision itself is not an issue date.
        labels=re.compile(r"date\s+of\s+issue|issue\s+date|effective\s+date|revis(?:e|ed|ion)\s+date|"
                          r"签发日期|出具日期|生效日期|修[订訂定]日期",re.I)
        date_pages=[number for number,_,layout in pages if labels.search(layout)]
    return list(dict.fromkeys([*fixed,*(likely if not records else []),*date_pages,*likely,*skipped,1,*range(1,page_count+1)]))


def _run(kind, *, pages_only=False):
    if sys.platform!="win32":
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(256*1024*1024,256*1024*1024))
        resource.setrlimit(resource.RLIMIT_CPU,(9,9))
    from pypdf import PdfReader
    from pypdf.constants import UserAccessPermissions
    from reports import _image_only_page, permits_report_page
    from msds_review import _extract, all_pages_without_text

    original=sys.stdin.buffer.read(MAX_REPORT_BYTES+1)
    if len(original)>MAX_REPORT_BYTES:
        return _empty("报告超过可读取大小，请对照原件填写。","SIZE_LIMIT")
    pdf=PdfReader(BytesIO(original))
    if pdf.is_encrypted and not pdf.decrypt(""):
        return _empty("原件需要打开密码。请向出具方索取可直接打开的版本。","PASSWORD_REQUIRED")
    page_count=len(pdf.pages)
    if kind=="TEST" and not 1<=page_count<=MAX_ROHS_PAGES:
        return _empty("RoHS 报告自动识别支持 1 至 128 页，超出范围请对照原件填写。","PAGE_LIMIT")
    if page_count<1 or (kind!="TEST" and page_count>60):
        return _empty("当前可读取 1 至 60 页的报告，请对照原件填写。","PAGE_LIMIT")
    permissions=pdf.user_access_permissions if pdf.is_encrypted else None
    pages_allowed=not pdf.is_encrypted or permits_report_page(kind,permissions)
    page_access={"page_count":page_count,"vision_page_allowed":pages_allowed,
                 "vision_auto_allowed":pages_allowed and (kind=="TEST" or not pdf.is_encrypted)}
    if pdf.is_encrypted and not ((permissions or 0) & UserAccessPermissions.EXTRACT):
        warning="原件设置了文字提取限制。可向出具方获取允许提取文字的版本，或对照原件填写。"
        if kind=="TEST":
            warning=("原件限制复制文字，允许按页打印，可使用模型补读报告页。" if pages_allowed else
                     "原件限制复制文字且不允许打印页面。请对照原件填写，或向出具方索取允许按页核对的版本。")
        return {**_empty(warning,"TEXT_RESTRICTED"),**page_access}
    # Keep the quick local parser bounded. Longer RoHS documents and expensive
    # text layers use the same per-page image pipeline as smaller scans.
    if kind=="TEST" and (pages_only or page_count>60):
        warning="" if pages_allowed else "原件无法完成文字预读，且不允许按页打印，请对照原件填写。"
        return {**_empty(warning,"PAGE_IMAGES"),**page_access}
    no_text = "这份 PDF 没有可读取的文字层。可上传带文字层的原始报告，或对照原件填写。"
    if all_pages_without_text(original,page_count):
        return {**_empty(no_text,"NO_TEXT_LAYER"),**page_access}
    pages=[]
    skipped=[]
    total=0
    for number,page in enumerate(pdf.pages,1):
        if _image_only_page(page):
            skipped.append(number)
            continue
        layout=page.extract_text(extraction_mode="layout",layout_mode_space_vertically=False) or ""
        text=(page.extract_text() or "") if kind=="TEST" else layout
        total+=len(text)+len(layout)
        if total>1_000_000:
            if kind=="TEST" and pages_allowed:
                return {**_empty("","PAGE_IMAGES"),**page_access}
            return _empty("原件文字量超过处理范围，请对照原件填写。","TEXT_LIMIT")
        if text.strip():
            pages.append((number,text,layout))
        else:
            skipped.append(number)
    if not pages:
        return {**_empty(no_text,"NO_TEXT_LAYER"),**page_access}
    if kind=="MSDS":
        image_pages={number for number,_,_ in pages if len(pdf.pages[number-1].images)}
        records=_extract([(number,layout) for number,_,layout in pages],image_pages=image_pages)
        result=dict(records=records,samples=[],warning="" if records else "未找到可读取的成分表，请人工填报。")
    elif kind=="TEST":
        result=rohs_draft(pages)
    else:
        from supplemental_results import assay_table
        result=assay_table(kind,pages)
    result["fields"]=report_fields(pages)
    if kind=="TEST":
        from rohs_identity import text_identity
        result["fields"].update(text_identity(pages))
    if kind=="MSDS":
        from msds_dates import read_dates
        # The generic report parser can treat an unrelated first-page "Date"
        # as the issue date. SDS use a separate set of document-control labels.
        result["fields"].pop("issued",None)
        dates=read_dates(pages)
        if dates.pop("msds_date_conflict",False):
            result["msds_date_conflict"]=True
        result["fields"].update(dates)
    else:
        from supplier_interpretation import document_exemptions
        result["observations"]=[*result.get("observations",[]),*document_exemptions(pages)]
        conclusion=report_conclusion(pages)
        if conclusion:
            result["fields"]["conclusion"]=conclusion
        elif not result["fields"] and not result["records"] and not result["warning"]:
            result["warning"]="未找到可确认的报告信息，请对照原件录入。"
    if result["records"]:
        result["read_status"]="EXTRACTED"
    elif result["fields"]:
        result["read_status"]="METADATA_ONLY"
    else:
        result.setdefault("read_status","MANUAL_REVIEW")
    if skipped:
        result["warning"]=(result["warning"]+" 第 "+ "、".join(map(str,skipped))+" 页没有可用文字层，请查看原件。").strip()
    result.update(page_access)
    result["text_completed_pages"]=[number for number,_,_ in pages]
    result["vision_candidates"]=vision_candidates(kind,pages,skipped,result["records"],page_count,result["fields"])
    return result


if __name__=="__main__" and sys.argv[1:2] and sys.argv[1] in REPORT_KINDS:
    print(json.dumps(_run(sys.argv[1],pages_only=sys.argv[2:]==["--pages-only"]),ensure_ascii=True))
