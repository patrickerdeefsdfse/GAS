"""Report validity, fixed RoHS inputs, and local document comparison."""
import hashlib
import json
import re
import subprocess
import sys
import unicodedata
from calendar import monthrange
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

from files import MAX_REPORT_BYTES, evidence_bytes
from report_cti import cti_table, has_cti_table_heading
from report_sgs import has_sgs_table_heading, sgs_table


ROHS_ITEMS = (
    ("Pb", "铅", ("Lead",)),
    ("Cd", "镉", ("Cadmium",)),
    ("Hg", "汞", ("Mercury",)),
    ("Cr6+", "六价铬", ("Cr6", "Cr(VI)", "Cr6＋", "Hexavalent chromium", "Chromium VI", "Chromium(VI)")),
    ("PBB", "多溴联苯", ("PBBs", "Polybrominated biphenyls", "Polybromobiphenyl")),
    ("PBDE", "多溴二苯醚", ("PBDEs", "Polybrominated diphenyl ethers", "Polybromodiphenyl ether")),
    ("BBP", "邻苯二甲酸丁苄酯", ("Benzyl butyl phthalate", "Butyl benzyl phthalate", "邻苯二甲酸丁基苄基酯")),
    ("DBP", "邻苯二甲酸二丁酯", ("Dibutyl phthalate", "邻苯二甲酸二正丁酯")),
    ("DEHP", "邻苯二甲酸二(2-乙基己)酯", ("Bis(2-ethylhexyl) phthalate", "Di(2-ethylhexyl) phthalate", "Di-(2-ethylhexyl) phthalate", "邻苯二甲酸二(2-乙基)己酯")),
    ("DIBP", "邻苯二甲酸二异丁酯", ("Diisobutyl phthalate", "Di-iso-butyl phthalate")),
)
ROHS_KEYS = tuple(key for key, _, _ in ROHS_ITEMS)
REPORT_YEARS = {"TEST": 1, "MSDS": 5, "HALOGEN": 1, "REACH": 1}
REPORT_KINDS = tuple(REPORT_YEARS)
LAB_REPORT_LABELS = {"TEST": "RoHS 测试报告", "HALOGEN": "卤素报告", "REACH": "REACH 报告"}


def permits_report_page(kind, permissions):
    """Both PDF readers expose the PDF user-permission bitmask for the open file."""
    from pypdf.constants import UserAccessPermissions

    required = UserAccessPermissions.PRINT if kind == "TEST" else UserAccessPermissions.EXTRACT
    return permissions is not None and bool(permissions & required)


def _normalize(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold())


_ROHS_ALIASES = {
    _normalize(alias): key
    for key, label, aliases in ROHS_ITEMS
    for alias in (key, label, *aliases)
}


def test_key(name):
    return _ROHS_ALIASES.get(_normalize(name), name)


def rohs_not_detected(key, value):
    """Recognize qualitative RoHS results without assigning a numeric concentration."""
    if not isinstance(value, str) or not isinstance(key, str):
        return False
    key = test_key(key)
    if key not in ROHS_KEYS:
        return False
    token = unicodedata.normalize("NFKC", value).strip().casefold()
    token = re.sub(r"\s+(?:ppm|mg\s*/\s*kg)$", "", token)
    if key == "Cr6+":
        token = re.sub(r"\s+(?:μ|u)g\s*/\s*cm\^?2$", "", token)
        token = re.sub(r"^(n\.?d\.?)\s*▼$",r"\1",token)
        if token in ("negative", "阴性", "陰性"):
            return True
    return token in ("nd", "n.d.", "n.d", "not detected", "未检出", "未檢出")


def max_expiry(kind, issued):
    start = date.fromisoformat(issued)
    year = start.year + REPORT_YEARS[kind]
    if year > date.max.year:
        return date.max.isoformat()
    if start.day > monthrange(year, start.month)[1]:
        return date(year, 2, 28).isoformat()
    anniversary = start.replace(year=year)
    return (anniversary if kind == "MSDS" else anniversary - timedelta(days=1)).isoformat()


def effective_expiry(report):
    """Apply the business window to prior uploads without changing their archive."""
    expires = report["expires"]
    if report["kind"] not in REPORT_YEARS or not report["issued"]:
        return expires
    try:
        cap=max_expiry(report["kind"], report["issued"])
        return min(date.fromisoformat(expires).isoformat(), cap) if expires else cap
    except (TypeError, ValueError):
        return None


def library_report_status(material, today):
    expiries = [material[field] for field in ("rohs_expires", "msds_expires") if material.get(field)]
    if not expiries:
        return None
    first = min(expiries)
    if first < today:
        return "已过期"
    current = date.fromisoformat(today)
    year, month = current.year + (current.month == 12), current.month % 12 + 1
    cutoff = date(year, month, min(current.day, monthrange(year, month)[1])) if year <= date.max.year else date.max
    return "即将过期" if first <= cutoff.isoformat() else "有效"


def add_library_status(db, materials, today=None):
    """Annotate lists and details with the same report-driven library status."""
    if not materials:
        return materials
    today = today or date.today().isoformat()
    by_material, published_by_material, numbers = {}, {}, {}
    # Bound placeholders for SQLite and avoid loading original files or test JSON.
    for offset in range(0, len(materials), 400):
        ids = [material["id"] for material in materials[offset:offset + 400]]
        placeholders = ",".join("?" for _ in ids)
        for row in db.execute(f"""select distinct e.material,e.number from evidence e
                               where e.material in ({placeholders}) and e.number is not null and e.number<>''
                                 and not exists(select 1 from discarded_material_revision d
                                                where d.material=e.material and d.revision=e.revision)
                               order by e.material,e.number""",tuple(ids)):
            numbers.setdefault(row["material"],[]).append(row["number"])
        for report in db.execute(
            f"""with chosen as (
                   select m.id,m.revision,case when m.state='PUBLISHED' then m.revision
                       else (select max(r.revision) from material_revision r
                             where r.material=m.id and r.revision<m.revision) end as published
                   from material m where m.id in ({placeholders})
               ) select m.id,m.revision,m.published,e.revision as report_revision,e.kind,e.issued,e.expires
                 from chosen m left join evidence e on e.material=m.id and e.revision in (m.revision,m.published)
                    and e.kind in ('TEST','MSDS')
                 order by m.id,e.issued desc nulls last,e.id desc""",
            tuple(ids),
        ):
            published_by_material[report["id"]] = report["published"]
            if report["report_revision"] is not None:
                key = (report["id"],report["report_revision"])
                by_material.setdefault(key, {}).setdefault(report["kind"], report)
    for material in materials:
        mid, current = material["id"],material["revision"]
        reports = by_material.get((mid,current), {})
        due = {kind: effective_expiry(report) for kind, report in reports.items()}
        if material["state"] == "REVIEW":
            status = "UNDER_REVIEW"
        elif material["state"] == "DRAFT":
            status = "PENDING_UPDATE" if material["revision"] > 1 else "DRAFT"
        elif any(expires and expires < today for expires in due.values()):
            status = "EXPIRED"
        elif not all(
            kind in reports and due[kind] and (reports[kind]["issued"] or "") <= today <= due[kind]
            for kind in ("TEST", "MSDS")
        ):
            status = "PENDING_UPDATE"
        else:
            status = "VALID"
        material["library_status"] = status
        published = published_by_material.get(mid)
        # During renewal, keep showing the published expiry that reminders use.
        # Only when there has never been a published revision do we show a proposed date.
        displayed_reports = by_material.get((mid,published), {}) if published is not None else reports
        for kind,label in (("TEST","rohs"),("MSDS","msds")):
            last=displayed_reports.get(kind)
            material[label+"_expires"]=effective_expiry(last) if last else None
            material[label+"_expiry_revision"]=last["report_revision"] if last else None
        material["report_status"] = library_report_status(material, today)
        material["link_blocked_expired"] = material["report_status"]=="已过期" or any(
            expires and expires<today for expires in due.values())
        material["report_numbers"] = numbers.get(mid,[])
    return materials


def _label_pattern(label):
    if not label.isascii():
        return re.escape(label)
    return r"(?<![\w-])" + re.escape(label) + r"(?![\w-])"


_LABELS = {
    key: re.compile("|".join(sorted((_label_pattern(label) for label in (key, chinese, *aliases)), key=len, reverse=True)), re.I)
    for key, chinese, aliases in ROHS_ITEMS
}
_RESULT = re.compile(r"\s*[:=：]?\s*(N\.?D\.?|NA|--|Not Detected|未[检檢]出|Negative|[阴陰]性|\d+(?:\.\d+)?)\s*(ppm|mg\s*/\s*kg)?\s*", re.I)


def _text_rows(text):
    for line in unicodedata.normalize("NFKC", text).splitlines():
        # A conservative row grammar avoids guessing from a limit, a method
        # reference, another specimen's reading, or an unsupported unit.
        if len(line) > 300:
            continue
        labels = [(key, pattern.search(line)) for key, pattern in _LABELS.items()]
        labels = [(key, match) for key, match in labels if match]
        if len(labels) != 1:
            continue
        key, match = labels[0]
        if not re.fullmatch(r"\s*(?:\d{1,2}[.)]?\s+)?", line[:match.start()]):
            continue
        result = _RESULT.fullmatch(line[match.end():])
        if not result:
            continue
        source, unit = result.groups()
        if rohs_not_detected(key,source):
            value = "Negative" if source.casefold() in ("negative","阴性","陰性") else "ND"
        elif source.upper() in ("NA","--"):
            value="NA"
        elif unit and source[0].isdigit() and float(source) <= 1_000_000:
            value = float(source)
        else:
            continue
        yield key, value, unit, source


_TABLE_LABELS = {
    _normalize(label): key
    for key, chinese, aliases in ROHS_ITEMS
    for name in (chinese, *aliases)
    for code in ((key, key + "s") if key in ("PBB", "PBDE") else (key, "Cr(VI)") if key == "Cr6+" else (key,))
    for label in (name, code, f"{name} ({code})")
}
_CHINESE_TABLE_NAMES = {
    _normalize(name): key for key, chinese, aliases in ROHS_ITEMS
    for name in (chinese, *aliases) if re.search(r"[\u3400-\u9fff]", name)
}

_BROMINATED_GROUP_NAMES = {
    "PBB": re.compile(r"polybrominated\s*biphenyls?|polybromobiphenyls?|\bpbbs?\b|多溴[联聯]苯",re.I),
    "PBDE": re.compile(r"polybrominated\s*diphenyl\s*ethers?|polybromodiphenyl\s*ethers?|\bpbdes?\b|多溴二苯醚",re.I),
}
_GROUP_QUALIFIERS = re.compile(r"(?:[\s()/,:;\-Σ]|sum\s*(?:of)?|total|合[计計]|[总總][量和])*",re.I)


def printed_group_key(label):
    """Recognize an entire group name cell, leaving congener and combined labels unclassified."""
    text=unicodedata.normalize("NFKC",label).strip()
    for key,names in _BROMINATED_GROUP_NAMES.items():
        remainder,count=names.subn(" ",text)
        if count and _GROUP_QUALIFIERS.fullmatch(remainder):
            return key
    return None


_PHTHALATE_CAS = {"DBP":"84-74-2", "DIBP":"84-69-5", "DEHP":"117-81-7", "BBP":"85-68-7"}


def table_reading_key(label):
    # Some CTI labels include a CAS suffix in the same cell. Both identifiers
    # must agree, including on bilingual rows. Never infer a key from CAS alone.
    match = re.fullmatch(r"(.+?)\s*[\[(]?\s*CAS\s*(?:No\.?|#)?\s*:?\s*(\d+-\d+-\d)\s*[\])]?\s*",
                         unicodedata.normalize("NFKC",label),re.I|re.S)
    if match:
        key = _table_label(match[1])
        return key if _PHTHALATE_CAS.get(key)==match[2] else None
    return _table_label(label)


def _table_label(label):
    text = _normalize(label)
    if text in _TABLE_LABELS:
        return _TABLE_LABELS[text]
    # A bilingual cell names one analyte only if both complete names agree.
    for chinese, key in _CHINESE_TABLE_NAMES.items():
        if text.startswith(chinese):
            translation = text[len(chinese):].lstrip("/:")
        elif text.endswith(chinese):
            translation = text[:-len(chinese)].rstrip("/:")
        else:
            continue
        if translation.isascii() and _TABLE_LABELS.get(translation) == key:
            return key
    return printed_group_key(label)


def _table_readings(tables):
    candidates, specimens, ambiguous = {}, set(), False
    for format_name, page, (columns, page_specimens, page_ambiguous) in tables:
        specimens.update((format_name, item) for item in page_specimens)
        ambiguous |= page_ambiguous
        for label, value, specimen, *fields in columns:
            key = table_reading_key(label)
            if key:
                if (key=="Cr6+" and len(fields)==2 and value is None and rohs_not_detected(key,fields[1])
                        and re.fullmatch(r"[µμu]g\s*/\s*cm(?:²|\^?2)",fields[0] or "",re.I)):
                    value="ND"
                candidates.setdefault(key, []).append((value, page, specimen, fields))
    if ambiguous or len(specimens) > 1:
        return {}, {}, "报告含多个样品或无法确认适用的结果列，请按原件逐项核对。"
    readings, notes = {}, {}
    for key, results in candidates.items():
        if any(type(r[0]) in (int,float) or rohs_not_detected(key,r[0]) for r in results):
            results=[r for r in results if len(r[3])!=2 or r[3][1]!="--" or r[0] not in (None,"NA")]
        value, page, specimen, fields = results[0]
        origin = dict(zip(("unit","raw"),fields))
        mixed_units=key=="Cr6+" and len({"g/cm" in _normalize(r[3][0] or "") for r in results if r[3]})>1
        if mixed_units or len({"ND" if rohs_not_detected(key,result[0]) else result[0] for result in results}) > 1:
            notes[key] = {"page":page,"sample":specimen,"note": "原件同一项目出现不同结果，请核对测试方法及适用样品。"}
        elif value is None:
            notes[key] = {**origin, "page": page, "sample": specimen, "note": "原件单位或结果形式不适合直接比较。"}
        else:
            readings[key] = {**origin, "value": value, "source": "TABLE", "page": page, "sample": specimen}
    return readings, notes, None


def _compare(original):
    """Read supplier PDFs in a short-lived local process with a bounded output."""
    process = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--read-rohs"],
        input=original, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12, check=False,
    )
    if process.returncode or not process.stdout or len(process.stdout) > 16_384:
        return {"warning": "未能完成原件的本地识别，请打开原件人工核对。"}
    detected = json.loads(process.stdout)
    if not isinstance(detected, dict):
        return {}
    return detected


class PDFValidationUnavailable(RuntimeError):
    """The worker could not complete validation; the original has not been accepted."""


def _pdf_check_output(original, operation):
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), operation],
            input=original, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=20 if sys.platform=="win32" else 12, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PDFValidationUnavailable("PDF 校验服务暂时繁忙，本次未保存，请稍后重试。") from exc
    if result.returncode==3:
        raise PDFValidationUnavailable("服务器缺少读取此类 PDF 的组件，请联系系统管理员。")
    return result.stdout.strip() if result.returncode == 0 else b""


def validate_pdf(original):
    """Reject a fake PDF header or unreadable upload in a bounded worker."""
    return _pdf_check_output(original, "--validate-pdf") == b"OK"


def document_page_count(original):
    result = _pdf_check_output(original, "--count-pages")
    if not result.isdigit() or len(result)>8 or int(result)<1:
        raise ValueError("无法核实报告页数，请先核对 RoHS 原件")
    return int(result)


def _selected_sample(original, sample):
    from supplier_draft import extract_draft

    draft = extract_draft(original, "TEST")
    if sample not in draft.get("samples", []):
        return {"warning":"无法在原件定位供应商确认的样品，请人工核对。"}
    readings, notes = {}, {}
    for key in ROHS_KEYS:
        matches = [r for r in draft.get("records", []) if r.get("sample")==sample and r.get("key")==key]
        if not matches:
            continue
        first = matches[0]
        origin = {"sample":sample, "page":first.get("page"), "unit":first.get("unit"), "raw":first.get("raw")}
        if any(row.get("issue") or row.get("value") is None for row in matches):
            notes[key] = {**origin, "note":"该样品的原文单位或读数需要人工核对。"}
        elif ((key=="Cr6+" and len({"g/cm" in _normalize(r.get("unit") or "") for r in matches})>1)
              or len({"ND" if rohs_not_detected(key,row["value"]) else row["value"] for row in matches}) != 1):
            notes[key] = {**origin, "note":"该样品含多个不同读数，请人工核对。"}
        else:
            readings[key] = {**origin, "value":first["value"], "source":"TABLE"}
    return {"readings":readings, "notes":notes, "warning":draft.get("warning")}


def compare_report(db, report_id):
    from core import one, require
    from material_policy import required_results

    report = one(db, """select e.id,e.kind,e.number,e.values_json,e.revision,m.revision as current_revision,
                    m.class,s.sample from evidence e join material m on m.id=e.material
                    left join evidence_sample s on s.evidence_id=e.id where e.id=?""", report_id)
    require(report and report["kind"] == "TEST", "RoHS 报告不存在")
    entered = {test_key(key): value for key, value in json.loads(report["values_json"] or "{}").items()}
    original = evidence_bytes(db, report_id)
    try:
        result = _selected_sample(original,report["sample"]) if report["sample"] else _compare(original)
    except subprocess.TimeoutExpired:
        result = {"warning": "本地识别达到时间上限，请打开原件人工核对。"}
    except (OSError, ValueError):
        result = {"warning": "未能完成原件的本地识别，请打开原件人工核对。"}
    detected = result.get("readings", {})
    notes = result.get("notes", {})
    current = report["revision"] == report["current_revision"]
    required = required_results(report["class"]) if current else None
    read_warning = result.get("warning") or None
    comparisons = []
    for key, label, _ in ROHS_ITEMS:
        reading = detected.get(key, notes.get(key, {}))
        actual, filled, source = reading.get("value"), entered.get(key), reading.get("source")
        both_nd = rohs_not_detected(key,actual) and rohs_not_detected(key,filled)
        outcome = "缺少填报" if filled is None else "人工核对" if actual is None else "一致" if actual == filled or both_nd else "有差异"
        if key=="Cr6+" and filled is not None:
            if actual=="NA":
                outcome="人工核对"
            entered_area="g/cm" in _normalize(str(filled))
            source_area=any("g/cm" in _normalize(str(v)) for v in (reading.get("unit"),actual,reading.get("raw")))
            if entered_area!=source_area or (entered_area and not both_nd):
                outcome="人工核对面积单位和原件"
        if filled is None and required is not None and key not in required:
            outcome = "选测未填"
        comparisons.append({
            "key":key, "substance": f"{label} ({key})", "report_value": actual, "filled_value": filled,
            "comparison": outcome, "read_source": source, "read_page": reading.get("page"),
            "read_unit":reading.get("unit"), "raw_value":reading.get("raw"),
            "read_sample": reading.get("sample") or report["sample"], "read_note": reading.get("note") or read_warning,
        })
    return {"id": report_id, "number": report["number"], "records": comparisons,
            "recognized": len(detected),
            "sample":report["sample"], "read_warning": read_warning,
            "source_sha": hashlib.sha256(original).hexdigest()}


def _image_only_page(page):
    """Recognize simple image-only pages without parsing their content streams."""
    resources = page.get("/Resources")
    if resources is None:
        return False
    resources = resources.get_object()
    if not isinstance(resources, dict) or any(key in resources for key in ("/Font", "/Pattern")):
        return False
    images = resources.get("/XObject")
    if images is None:
        return False
    objects = images.get_object()
    if not isinstance(objects, dict) or not objects:
        return False
    for ref in objects.values():
        entry = ref.get_object()
        if not isinstance(entry, dict) or entry.get("/Subtype") != "/Image":
            return False
    return True


def _read_pdf(validate=False, count_pages=False):
    # Keep malformed or high-compression uploads out of the application worker.
    if sys.platform != "win32":
        import resource
        memory = 768 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
        file_size = 16 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_size, file_size))
    from pypdf import PdfReader
    from pypdf.constants import UserAccessPermissions

    original = sys.stdin.buffer.read(MAX_REPORT_BYTES + 1)
    if len(original) > MAX_REPORT_BYTES:
        return
    pdf = PdfReader(BytesIO(original), strict=False)
    if pdf.is_encrypted and not pdf.decrypt(""):
        return
    if not len(pdf.pages):
        return
    if count_pages:
        print(len(pdf.pages))
        return
    if validate:
        print("OK")
        return
    if pdf.is_encrypted and not (pdf.user_access_permissions & UserAccessPermissions.EXTRACT):
        print(json.dumps({"warning": "PDF 禁止提取文字，已保留原件，请打开原件人工核对。"}))
        return
    if len(pdf.pages) > 60:
        return
    text, sparse_pages, tables = {}, [], []
    sample_markers = False
    size = 0
    for index, page in enumerate(pdf.pages, start=1):
        if _image_only_page(page):
            sparse_pages.append(index)
            continue
        part = page.extract_text() or ""
        if re.search(r"\b(?:sample|specimen)\s*(?:id|no\.?|#|:|\d)|样品\s*(?:号|编号|\d)",part,re.I):
            sample_markers = True
        size += len(part)
        if size > 500_000:
            return
        row_count = 0
        for key, value, unit, raw in _text_rows(part):
            text.setdefault(key, []).append((value, index, unit, raw))
            row_count += 1
        if has_sgs_table_heading(part):
            layout = page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or ""
            columns, specimens, ambiguous = sgs_table(layout, include_units=True)
            tables.append(("SGS", index, (columns, specimens, ambiguous or not specimens)))
        elif has_cti_table_heading(part):
            layout = page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or ""
            columns, specimens, ambiguous = cti_table(layout, include_units=True)
            tables.append(("CTI", index, (columns, specimens, ambiguous or not specimens)))
        if sum(ch.isalnum() for ch in part) < 60 and not row_count:
            sparse_pages.append(index)
    if tables:
        readings, notes, warning = _table_readings(tables)
    elif sample_markers:
        readings, notes, warning = {}, {}, "原件含样品标记，请对照原件确认对应的样品和检测值。"
    else:
        readings, notes, warning = {}, {}, None
        for key, found in text.items():
            if any(type(r[0]) in (int,float) or rohs_not_detected(key,r[0]) for r in found):
                found=[r for r in found if r[3]!="--"]
            value, page, unit, raw = found[0]
            if len({r[0] for r in found}) != 1:
                notes[key] = {"page":page, "note":"原件有多个读数，请确认样品和适用读数。"}
                continue
            readings[key] = {"source":"TEXT", "value":value, "unit":unit, "raw":raw, "page":page}
    if sparse_pages:
        scan = "第 " + "、".join(map(str,sparse_pages)) + " 页文字不足，请打开原件人工核对。"
        warning = " ".join(filter(None, [warning,scan]))
    print(json.dumps({"readings":readings, "notes":notes, "warning":warning}, ensure_ascii=True))


if __name__ == "__main__" and sys.argv[1:] in (["--read-rohs"], ["--validate-pdf"], ["--count-pages"]):
    from pypdf.errors import DependencyError
    try:
        _read_pdf(validate=sys.argv[1] == "--validate-pdf", count_pages=sys.argv[1] == "--count-pages")
    except DependencyError:
        raise SystemExit(3) from None
