"""Conservative, local-only A18 screen of one submitted homogeneous material revision."""
from collections import OrderedDict
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from unicodedata import normalize


def _numbered_page(text, index, total):
    # Accept bilingual headers such as “第 1 页，共 8 页” and “Page No. 1 of 8”.
    # Every explicit page/total pair, including duplicated headers, must agree.
    pairs = re.findall(r"(?:\bPage(?:\s+No\.?)?\s*:?\s*|第\s*|[页頁][码碼]\s*:\s*)"
                       r"(\d+)\s*(?:of|/|[页頁]\s*[,/]?\s*(?:总|總)?共)\s*(\d+)",
                       normalize("NFKC",text),re.I)
    return bool(pairs) and all((int(a),int(b))==(index,total) for a,b in pairs)


def _accredited(text):
    # Normalize full-width type, preserving the two required identifiers and
    # their alphanumeric boundaries even in a Chinese sentence.
    clean = normalize("NFKC",text)
    return bool(re.search(r"(?<![a-z0-9_])ISO\s*/\s*IEC\s*17025(?![a-z0-9_])",clean,re.I)
                and re.search(r"(?<![a-z0-9_])CNAS\s*L\s*\d{3,8}(?![a-z0-9_])",clean,re.I)
                and not re.search(r"not\s+(?:\w+\s+){0,3}accredited|unaccredited|accreditation\s+(?:suspended|expired|withdrawn)|"
                                  r"(?:未|不|无|非)[^\n。；;]{0,30}(?:认可|認可|CNAS|17025)|"
                                  r"(?:暂停|撤销|中止|超出|不在).{0,10}(?:认可|認可)|(?:认可|認可).{0,8}(?:失效|过期|暂停|撤销)",
                                  clean,re.I))


def _read_pdf(kind):
    """Extract only the evidence needed here, in a resource-limited process."""
    if sys.platform != "win32":
        import resource
        resource.setrlimit(resource.RLIMIT_AS, (384*1024**2,)*2)
        resource.setrlimit(resource.RLIMIT_CPU, (9,9))
    from files import MAX_REPORT_BYTES
    from pypdf import PdfReader
    from reports import _image_only_page
    from rohs_identity import text_identity

    original = sys.stdin.buffer.read(MAX_REPORT_BYTES+1)
    if len(original)>MAX_REPORT_BYTES:
        return
    pdf = PdfReader(BytesIO(original),strict=True)
    if pdf.is_encrypted or not 1<=len(pdf.pages)<=60:
        return
    pages = []
    size = 0
    for i,page in enumerate(pdf.pages,1):
        if kind!="MSDS" and (_image_only_page(page) or page.get("/Annots") or list(page.cropbox)!=list(page.mediabox)):
            return
        text = page.extract_text(extraction_mode="layout",layout_mode_space_vertically=False) or ""
        size += len(text)
        if size>500000:
            return
        if kind!="MSDS" and (not text.strip() or "\ufffd" in text or not _numbered_page(text,i,len(pdf.pages))):
            return
        pages.append((i,text,text))
    if kind=="MSDS":
        from msds_screen import extract
        result = extract(original,[(i,text) for i,text,_ in pages])
    else:
        text = "\n".join(p[1] for p in pages)
        result = dict(identity=text_identity(pages),pages=len(pages),accredited=_accredited(text))
    print(json.dumps(result,ensure_ascii=True))


if __name__=="__main__" and sys.argv[1:] in (["--read","MSDS"],["--read","TEST"]):
    _read_pdf(sys.argv[2])
    sys.exit(0)


import a17_policy
import a18_policy
import flow_review
import flow_review_archive
from certification_screen import _reading_issue, _sources, exact_ppm
from core import COMPANY, Problem, checked_reports, material_rules, one, require, rows, rule_detail, standards_for
from engineer_report import _unit, review_report
from files import evidence_bytes
from reports import ROHS_KEYS, rohs_not_detected, test_key
from supplier_interpretation import report_conclusion_status
import workflow


ACTOR = "GPM自动审核"
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()
_PDF_SLOTS = threading.BoundedSemaphore(2)


class _NeedsPreview(Exception):
    """Retry outside the writer transaction with the exact current originals."""


def _document(db, report, *, cache_only, release_preview=False):
    # checked_reports already revalidated the bytes. Keep only bounded structured results,
    # so the locked recheck does not need to start another PDF reader.
    key = (report["kind"],report["sha"])
    with _CACHE_LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    if cache_only:
        raise _NeedsPreview
    original=evidence_bytes(db,report["id"])
    # Only the scheduled worker owns this read transaction. The publish pass
    # always rechecks everything under the write lock, without any subprocess.
    if release_preview:
        db.rollback()
    if not _PDF_SLOTS.acquire(timeout=1):
        raise _NeedsPreview
    try:
        process = subprocess.run([sys.executable,str(Path(__file__).resolve()),"--read",report["kind"]],
                                 input=original,stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL,timeout=12,check=False)
        require(not process.returncode and 0<len(process.stdout)<=131072,
                "MSDS 原件未能安全读取，请核对型号和成分表" if report["kind"]=="MSDS" else
                report["kind"]+" 原件页码、完整性或文字层需人工核实")
        result=json.loads(process.stdout)
    finally:
        _PDF_SLOTS.release()
    with _CACHE_LOCK:
        _CACHE[key] = result
        if len(_CACHE)>64:
            _CACHE.popitem(last=False)
    return result


def _name(value):
    return re.sub(r"[\s()\-‐‑–—]","",normalize("NFKC",value or "").casefold())


def _identity(m, fields, kind):
    from msds_screen import same_grade
    for key, label, wanted in (("supplier_name","均质供应商",m["maker"]),("sample_model","型号",m["model"]),
                               ("sample_name","名称",m["name"])):
        value = fields.get(key) or (fields.get("material_name") if key=="sample_name" else None) or {}
        actual=value.get("value")
        same=same_grade(actual,wanted) if key=="sample_model" else _name(actual)==_name(wanted)
        require(_name(wanted) and same and value.get("page")==1,kind+" 的"+label+"缺失或与填报不一致")
    if fields.get("material_name"):
        require(_name(fields["material_name"]["value"])==_name(m["name"]),kind+" 原材料名称需核实")


def _mass_ppm(content):
    """Only exact, mass-based quantities. Never infer a value from a range or threshold."""
    text = normalize("NFKC",content or "").strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(wt\.?\s*%|%\s*(?:wt|w\s*/\s*w|m\s*/\s*m|\([wm]\s*/\s*[wm]\))?|ppm|mg\s*/\s*kg)",text,re.I)
    if not match:
        return None
    unit = re.sub(r"[\s()]","",match[2]).casefold()
    if unit not in ("wt%","wt.%","%","%wt","%w/w","%m/m","ppm","mg/kg"):
        return None
    value = Decimal(match[1]) * (10000 if "%" in unit else 1)
    return value if 0 < value <= 1000000 else None


def _mass_bounds(content):
    """A closed interval is evidence for a declaration, never a substitute for one."""
    exact=_mass_ppm(content)
    if exact is not None:
        return exact,exact
    from msds_review import _normalized
    text=_normalized(content or "").strip()
    if len(text)>60:
        return None
    ends=re.split(r"\s*(?:-|~|至|到|\bto\b)\s*",text,flags=re.I)
    if len(ends)!=2:
        return None
    first,last=ends
    match=re.fullmatch(r"(\d{1,7}(?:\.\d{1,8})?)\s*([^\d]+)",last)
    if not match:
        return None
    scale=match[2]
    if re.fullmatch(r"\d{1,7}(?:\.\d{1,8})?",first):
        first+=scale
    if ("%" in first)!=("%" in last):
        return None
    lo,hi=_mass_ppm(first),_mass_ppm(last)
    if lo is None and re.fullmatch(r"0+(?:\.0+)?\s*"+re.escape(scale),first,re.I):
        lo=Decimal(0)
    if lo is None or hi is None or hi<lo:
        return None
    return lo,hi


def _percent(ppm):
    return format((ppm/10000).normalize(),"f")+"%"


def _check_concentrations(records,composition):
    # Report a concrete discrepancy even if another row has a missing CAS.
    compared=set()
    for row in records:
        cas=row.get("cas")
        if cas not in composition or row.get("issues") or row.get("component_table") or row.get("component"):
            continue
        if cas in compared:
            raise Problem("MSDS 成分 CAS 重复，请核对 "+cas+" 的各项配比")
        compared.add(cas)
        basis=row.get("mass_basis") or row.get("bilingual_percent")
        require(basis and not row.get("non_mass_basis"),"MSDS 中 CAS "+cas+" 的含量单位或计量基准需核实")
        bounds=_mass_bounds(row.get("content"))
        require(bounds,"MSDS 中 CAS "+cas+" 的含量带限定符或单位不明确，请核对原件")
        lo,hi=bounds
        value=Decimal(str(composition[cas]["ppm"]))
        if not lo<=value<=hi:
            reported=_percent(lo) if lo==hi else _percent(lo)+"～"+_percent(hi)
            raise Problem(f"MSDS 中 CAS {cas} 的含量为 {reported}，申报 {_percent(value)}，请核对配比")


def _msds(db,m,report,composition,*,cache_only,release_preview=False,rohs_model=None):
    from msds_screen import matches_name, model_key, same_grade
    from substances import with_aliases
    source = _document(db,report,cache_only=cache_only,release_preview=release_preview)
    # Both this check and the independent RoHS check compare against the same
    # submitted homogeneous grade. A finished part's MPN is not that grade.
    require(not source["components"] or source["model"] and source["records"],
            "MSDS 按部件列出成分，需核对本次均质材料对应的型号和配方")
    require(not source["ambiguous"],"MSDS 标明多个不同型号，请核对本次材料对应的成分表")
    require(source["model"] and source["model"] not in ("/","na","n/a","无","未知","未提供"),
            "MSDS 未识别到明确的厂家型号，请对照均质型号和 RoHS 报告")
    declared_model=model_key(m["model"])
    grades=[v for v in (source["model"],source["qualified"]) if v]
    require(any(same_grade(declared_model,g) for g in grades),
            "MSDS 厂家型号与均质型号无法对应，请核对规格和系列")
    require(not source.get("obscured"),"MSDS 型号或成分所在页可能存在遮挡，请核对原件")
    records = source["records"]
    _check_concentrations(records,composition)
    if rohs_model:
        printed=grades+[source.get("primary")]
        require(any(same_grade(rohs_model,g) for g in printed),"MSDS 与 RoHS 标明的厂家型号不同，请核对材料规格")
    require(not any(row.get("issues") for row in records),"MSDS 成分表有未能配对的 CAS、物质名称或含量")
    require(0<len(records)<100 and len(records)==len(composition),"MSDS 成分明细不完整或条数不一致")
    labels = {r["cas"]:r for r in with_aliases(db,[dict(row) for row in composition.values()])}
    seen = set()
    for row in records:
        cas = row["cas"]
        require(not row["component_table"] and not row.get("component"),"MSDS 按部件列出成分，需核对本次材料配方")
        require(workflow.cas_ok(cas) and cas not in seen and cas in composition,"MSDS 成分 CAS 缺失、重复或不一致")
        seen.add(cas)
        require(matches_name(row["name"],labels[cas]),"MSDS 物质名称与 CAS "+cas+" 的物质库名称或别名不一致")



def _verification_hold(db,report,auth):
    """Only display vetted status text, never issuer messages, URLs or reviewer notes."""
    base = "RoHS 尚未与机构原件核验一致"
    status = auth["status"]
    if status=="NOT_CHECKED":
        job = one(db, """select j.state,j.outcome from supplier_issuer_target t
                      join supplier_issuer_job j on j.supplier=t.supplier and j.sha=t.sha
                      where t.evidence_id=? and t.sha=?""", report["id"],report["sha"])
        if job and job["state"] in ("QUEUED","RUNNING"):
            status = "RETRY" if job["state"]=="QUEUED" and job["outcome"] else job["state"]
    elif status=="UNVERIFIABLE" and not auth.get("manual_version") and not auth.get("comparison_version"):
        lookup = one(db, """select status from evidence_issuer_lookup where evidence_id=? and sha=?
                         order by attempt desc limit 1""",report["id"],report["sha"])
        if lookup:
            status = lookup["status"]
    if status=="MANUAL":
        from issuer_preview import MANUAL
        from report_authenticity import _PREVIEW_NOTES
        note=auth.get("note")
        if note in MANUAL.values() or note in _PREVIEW_NOTES.values():
            return base+"。"+note
    detail = {
        "QUEUED":"扫码验真已排队", "RUNNING":"扫码验真中", "RETRY":"等待自动重试",
        "NOT_CHECKED":"尚无核验记录，请核对原件", "NO_CODE":"未识别到二维码，无法自动下载机构原档。无二维码，需人工核验",
        "UNSUPPORTED":"暂不支持该机构自动核验，请人工核对", "MULTIPLE":"发现多个查询码，请人工确认归属",
        "MANUAL":"需人工核对机构记录", "UNAVAILABLE":"暂未取得机构原件，请重试扫码或人工核验",
        "UNVERIFIABLE":"未取得可核对的机构原件", "DIFFERENT":"与机构记录存在差异，请人工复核",
        "ISSUER_MATCH":"回执一致，仍需比对机构原件", "AWAITING_COMPARISON":"已取得机构原件，待完成比对",
    }.get(status)
    return base+"，"+detail if detail else base


def _reading_hold(result):
    # Show only known field names. Remarks and OCR text may be sensitive.
    if not result.get("has_reading"):
        return "RoHS 报告暂未识别到检测数据，请核对原件"
    if result.get("negative_conclusion"):
        return "RoHS 报告有不符合结论，请核对原件"
    if result.get("blockers"):
        return "RoHS 报告有效期、读数或机构核验有待处理项，请查看报告审核详情"
    missing=[key for key in ROHS_KEYS if key in result.get("missing_items",())]
    if missing:
        return "RoHS 缺少填报结果，请补齐 "+"、".join(missing)
    if result.get("differences"):
        labels=set(ROHS_KEYS)|{"报告编号","签发日期","检测机构","样品名称","报告自身结论","检出限","样品型号"}
        items=[]
        for finding in result["differences"]:
            key=finding.get("field")
            if key in labels:
                reason="原文待核对" if finding.get("unconfirmed") else "与填报不同"
                items.append(key+reason)
        return "RoHS "+"、".join(dict.fromkeys(items)) if items else "RoHS 报告与填报信息需逐项核对"
    if result.get("standard_alerts") and (result.get("needs_note") or result.get("remarks")):
        return "RoHS 检测项目有适用范围或限值提示，请核对对应条款"
    if result.get("remarks"):
        return "RoHS 报告有检测备注或供应商说明，请核对说明内容"
    if result.get("needs_note") or result.get("missing_items"):
        return "RoHS 初筛有待确认项目，请在测试结果中逐项核对"
    return ""


def _test(db,m,report,result,*,cache_only,release_preview=False):
    from rohs_qualifiers import effective_rows, metal_area_negative, paired_dash
    # This branch checks the supplier's readings independently of the issuer lookup.
    original = _sources(db,[report["id"]])[report["id"]]
    require(not original["claimed"],"涉及豁免条款，须人工核实")
    hold = _reading_hold(result)
    require(not hold,hold)
    issue = _reading_issue(original,result)
    require(not issue,issue)
    summary = json.loads(original["summary_json"])
    require(not summary.get("additional_readings") and len(summary.get("available_samples") or [])<=1,
            "多样品或附加检测项需人工核对")
    fields = summary["fields"]
    _identity(m,fields,"RoHS 识别")
    require(_name(fields["issuer"]["value"]) and _name(fields["issuer"]["value"])!=_name(m["maker"]),
            "检测机构与制造商相同或无法辨别，需人工核实")
    # RoHS has no overall result input on the supplier form. The original must explicitly pass.
    require(report_conclusion_status(fields.get("conclusion",{}).get("value"))=="pass"
            and (not result["conclusion"] or report_conclusion_status(result["conclusion"])=="pass"),
            "RoHS 报告结论不完整或不一致")
    document = _document(db,report,cache_only=cache_only,release_preview=release_preview)
    require(summary["page_count"]==document["pages"],"RoHS 识别页数与原件不一致")
    require(document["accredited"],"未能从报告确认实验室认可标识")
    _identity(m,document["identity"],"RoHS 原件")
    require(all(0<f["page"]<=document["pages"] for f in fields.values()),"RoHS 原件字段页码需核实")
    values = json.loads(report["values_json"])
    readings=effective_rows(summary["readings"])
    require(set(values)==set(ROHS_KEYS) and len(readings)==len(ROHS_KEYS),"RoHS 十项未完整对应")
    for reading in readings:
        key = test_key(reading["key"])
        if paired_dash(reading,values[key]) or metal_area_negative(reading,m["class"],values[key]):
            continue
        require(reading["page"]<=document["pages"] and _unit(reading.get("unit"))=="ppm"
                and _unit(reading.get("source_unit") or reading["unit"])=="ppm","RoHS 结果页码或单位不明确")
        raw = str(reading["raw"] if reading.get("raw") is not None else "").strip()
        if rohs_not_detected(key,values[key]):
            require(rohs_not_detected(key,raw),"RoHS 未检出原文需核实")
        else:
            require(exact_ppm(raw)==Decimal(str(values[key])),
                    "RoHS 原始读数与填报不符或有未确认限定符")
    return values


def supported_category(category):
    return a17_policy._key(category) in ("金属","不锈钢","玻璃","陶瓷","玻璃陶瓷","塑胶","橡胶","纸类","木材")


def category_reason(category):
    key = a17_policy._key(category)
    if key == "表面金属镀层":
        return "金属镀层须核实单独取样和六价铬检测单位，不可直接折算为 ppm"
    if key in ("胶粘剂","胶水"):
        return "胶粘剂须核实固化状态和实际使用形态是否与送检样品一致"
    if key in ("油漆油墨","塑胶/油墨等"):
        return "油漆油墨须核实涂层单独取样和最终测试形态"
    return "请人工核对材料类别、实际用途和适用条款"


def _screen(db,m,holds,*,cache_only,release_preview=False):
    mid,rev = m["id"],m["revision"]
    workflow.material_basics(m)
    require(not one(db,"select 1 from gate where supplier=? and frozen=1",m["supplier"])
            and not one(db,"select 1 from supplier_master where code=? and active=0",m["supplier"]),
            "供应商已冻结或停用")
    require(not one(db,"select 1 from flow_rectification where subject='material' and ref=?",flow_review.subject(m)[1]),
            "本轮涉及整改，需人工核实")
    rules,versions,gaps = standards_for(db,COMPANY)
    require(not gaps and versions=={COMPANY:"A18"} and [r[3] for r in rules]==a18_policy.company_standard()["rules"],
            "公司 A18 受控判据不完整")
    # Paper and wood still pass every A18 use, including the combined packaging limit.
    if not supported_category(m["class"]):
        holds.append(category_reason(m["class"]))
    event = one(db,"""select * from flow_review_archive where subject='material' and ref=? and supplier=?
                      order by id desc limit 1""",mid,m["supplier"])
    require(event,"本轮没有供应商送审归档，请人工核对原件和填报内容")
    submitted = flow_review_archive._verified(event)["snapshot"]["materials"][mid]
    require(event["action"]=="submit" and event["revision"]==rev and submitted["state"]=="REVIEW",
            "本轮供应商送审归档缺失")
    current = flow_review_archive._contents(db,m)["materials"][mid]
    for key in ("id","name","maker","model","class","revision","supplier","composition","attachments","surveys"):
        require(current[key]==submitted[key],"送审后的材料或附件已变化")
    require(set(current["reports"])==set(submitted["reports"]) and {"TEST","MSDS"}<=set(current["reports"]),
            "本轮报告或申报内容已变更")
    if current["surveys"] or len(current["reports"])!=2 or not all(f["slot"]=="primary" for f in current["attachments"]):
        holds.append("补充报告、专项要求或报告缺件须人工核实")
    for kind,record in current["reports"].items():
        require(all(record.get(k)==submitted["reports"][kind].get(k)
                    for k in ("id","sha","number","issued","expires","values_json","issuer","conclusion","sample","exemptions")),
                "本轮报告或申报内容已变更")
    reports,issues = checked_reports(db,mid,rev,{})
    require(not issues,"；".join(issues))
    result = review_report(db,reports["TEST"],date.today().isoformat())
    auth = result["third_party"]
    if auth["status"] not in ("IDENTICAL","STAMP_VERIFIED","PREVIEW_MATCH") or auth["pending"] or auth["blocking"]:
        holds.append(_verification_hold(db,reports["TEST"],auth))
    for kind,record in current["reports"].items():
        if kind in ("HALOGEN","REACH"):
            from report_authenticity import verification_result
            if verification_result(db,record).get("reason_code")=="NO_CODE":
                holds.append(("卤素" if kind=="HALOGEN" else kind)+" 无二维码，需人工核验，无法自动下载机构原档")
    workflow.check_optional_reports(db,mid,rev)
    composition = {row["cas"]:row for row in rows(db,"""select c.cas,c.ppm,k.name,l.name_zh,l.name_en
                   from composition c join chemical k on k.cas=c.cas left join chemical_labels l on l.cas=c.cas
                   where c.material=? and c.revision=?""",mid,rev)}
    if "/" in composition:
        holds.append("成分中有 CAS 填写为 / 的其他物质，需人工核实物质身份")
    if any(not workflow.cas_ok(cas) for cas in composition if cas!="/"):
        holds.append("申报的 CAS 格式或校验位有误，请核对成分表")
    if not composition or any(not r["ppm"] or r["ppm"]<0 for r in composition.values()):
        holds.append("申报成分缺失或含量未填写为正数")
    else:
        total=sum(Decimal(str(r["ppm"])) for r in composition.values())
        if total!=1000000:
            holds.append("申报成分含量合计 "+_percent(total)+"，请核对至 100%")
    def compare_msds():
        source=_sources(db,[reports["TEST"]["id"]])[reports["TEST"]["id"]]
        summary=json.loads(source["summary_json"] or "{}")
        model=((summary.get("fields") or {}).get("sample_model") or {}).get("value")
        _msds(db,m,reports["MSDS"],composition,cache_only=cache_only,
              release_preview=release_preview,rohs_model=model)

    for check in (
        lambda: _test(db,m,reports["TEST"],result,cache_only=cache_only,release_preview=release_preview),
        compare_msds,
        lambda: _limits(m,rules,reports,composition,db=db),
    ):
        try:
            check()
        except Problem as exc:
            holds.append(str(exc))
        except (ValueError,TypeError,KeyError,AttributeError,InvalidOperation,OSError,subprocess.TimeoutExpired):
            holds.append("原件或识别数据无法完整核实")
    return {k:v["id"] for k,v in reports.items()}


def _limits(m,rules,reports,composition,*,db=None):
    from rohs_qualifiers import verified_qualifiers
    mid,rev = m["id"],m["revision"]
    values = json.loads(reports["TEST"]["values_json"])
    confirmed=verified_qualifiers(db,reports["TEST"],values,m["class"]) if db is not None else ()
    # Even where A18 only requires four metals, never ignore a problematic voluntary result.
    for _,_,_,rule in rules:
        if rule["substances"][0] in ("PBB","PBDE","DEHP","DBP","BBP","DIBP"):
            require(rule_detail(rule,values,reports["TEST"],accept_rohs_nd=True,confirmed=confirmed)["verdict"]=="PASS",
                    "RoHS 十项中存在超限或需核实的读数："+rule["substances"][0])
    # A standalone material has no guaranteed end use. All candidate A18 uses must pass.
    for use in a18_policy.applications_for(m["class"]):
        details = material_rules(rules,m["class"],{"test":values,"composition":{k:v["ppm"] for k,v in composition.items()}},
                                 {"test":reports["TEST"],"composition":reports["MSDS"]},mid,rev,a17_application=use,
                                 confirmed=confirmed)
        require(details and all(row["verdict"]=="PASS" and not row.get("required_scopes") for row in details),
                "A18 检测或成分判据未全部符合，需核对"+use+"用途")


def review_material(db, material_id, *, apply=False, release_preview=False):
    """The applying caller holds the application write lock. Never approve against a prior preview."""
    m = one(db,"select * from material where id=? and state='REVIEW'",material_id)
    if not m:
        return dict(status="SKIPPED",reasons=["材料不在待审核状态"])
    stage = flow_review.stage(db,m)
    if not stage or not stage["round_token"] or stage["started_at"] is not None:
        return dict(status="SKIPPED",reasons=["送审轮次不存在或已有员工开始审核"])
    holds = []
    try:
        evidence = _screen(db,m,holds,cache_only=apply,release_preview=release_preview and not apply)
    except _NeedsPreview:
        if not holds:
            return dict(status="SKIPPED",reasons=["当前原件尚未完成预读，等待下轮复核"])
    except Problem as exc:
        holds.append(str(exc))
    except (ValueError,TypeError,KeyError,AttributeError,InvalidOperation,OSError,subprocess.TimeoutExpired):
        holds.append("原件或识别数据无法完整核实")
    if holds:
        return dict(status="MANUAL",reasons=list(dict.fromkeys(holds)))
    if not apply:
        return dict(status="ELIGIBLE",reasons=[])
    db.execute("savepoint material_auto_publish")
    try:
        moved = db.execute("""update flow_review_stage set reviewer=? where subject=? and ref=? and round_token=?
                               and started_at is null""",(ACTOR,*flow_review.subject(m),stage["round_token"]))
        require(moved.rowcount==1,"送审批次已变化")
        workflow.apply(db,"approve",dict(material=material_id,revision=m["revision"],expected_round=stage["round_token"],
                       automatic=True,policy="A18",evidence=evidence,previous_reviewer=stage["reviewer"]),
                       dict(role="reviewer",name=ACTOR,supplier=""))
    except Exception as exc:
        db.execute("rollback to savepoint material_auto_publish")
        if isinstance(exc,Problem):
            return dict(status="MANUAL",reasons=[str(exc)])
        raise
    finally:
        db.execute("release savepoint material_auto_publish")
    return dict(status="PUBLISHED",reasons=[])
