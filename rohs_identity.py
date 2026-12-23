"""Report-specific identity for comparing RoHS originals without changing archived submissions."""
from collections import OrderedDict
import json
import re
import threading
import time
from unicodedata import normalize

from core import one, require
from files import evidence_bytes
from workflow import get_material

LABELS = {
    "supplier_name": r"供应商(?:名称)?|委托(?:单位|方|人)|送样单位|送检单位|申请(?:单位|公司|人)|客户名称|supplier(?: name)?|applicant(?: name)?|client(?: name)?|customer(?: name)?|submitted by|company name",
    "sample_name": r"样品(?:名称|描述|品名)|送检样品|产品名称|sample (?:name|description)|name of (?:the )?sample|test item description|product name",
    "material_name": r"(?:原)?材料名称|原料名称|(?:raw )?material name",
    "sample_model": r"(?:样品|产品)?(?:规格[ /]*)?型号(?:规格)?|(?:sample |product )?model(?: no\.?| number| name)?|part (?:no\.?|number)|type designation",
}
_LINES = {name: re.compile(r"^\s*(?:"+label+r")\s*(?::\s*|\s{2,})(.+?)\s*$", re.I)
          for name,label in LABELS.items()}
COVER_INSTRUCTION = (
    " fields 另取以下封面字段，按原文逐字转写，不翻译，不可推测。"
    "supplier_name 是报告供应商名称，未单列时可取委托方、申请公司或客户单位，绝不能用检测机构、联系人或地址代替。"
    "sample_name 是测试样品名称或产品名称，material_name 是原材料名称，sample_model 是型号或规格。"
    "样品编号、报告号均不是名称或型号。多个样品不能确定对应关系时，仅填共同字段，其余返回 null。"
)


def clean(value):
    if not isinstance(value,str):
        return ""
    text = " ".join(value.split()).strip(" :：")
    if (not text or len(text)>250 or not text.isprintable()
            or text.casefold() in {"na","n/a","none","null","unknown","—","-","未注明","未提供","无","/"}):
        return ""
    return text


def cover_fields(data, page=1):
    return {key:dict(value=value,page=page,raw=value) for key in LABELS if (value:=clean(data.get(key)))}


def text_identity(pages):
    options = {key:set() for key in LABELS}
    for page,_,layout in pages:
        if page!=1:
            continue
        for line in normalize("NFKC",layout).splitlines():
            for key,pattern in _LINES.items():
                match=pattern.match(line)
                if match and (value:=clean(re.split(r"\s{3,}",match[1])[0])):
                    options[key].add(value)
    return cover_fields({key:next(iter(values)) for key,values in options.items() if len(values)==1})


def values(fields):
    return {k:v for k in LABELS if isinstance(fields.get(k),dict) and (v:=clean(fields[k].get("value")))}


# Only cache names, never documents. Ownership and the selected sample are rechecked on every call.
_cache = OrderedDict()
_lock = threading.Lock()


def read_identity(db, user, report_id):
    import report_vision as vision
    from supplier_draft import extract_draft
    from ai_review import AIUnavailable
    report=one(db,"""select e.material,e.sha,r.summary_json,s.sample from evidence e
        left join supplier_report_reading r on r.evidence_id=e.id
        left join evidence_sample s on s.evidence_id=e.id
        where e.id=? and e.kind='TEST' and not exists
        (select 1 from discarded_material_revision d where d.material=e.material and d.revision=e.revision)""",report_id)
    require(report,"报告不存在或无权限")
    material=get_material(db,report["material"],user)
    summary=json.loads(report["summary_json"] or "{}")
    if summary.get("source_sha")!=report["sha"]:
        summary={}
    sample=report["sample"] or summary.get("sample","")
    multi=len(summary.get("available_samples",[]))>1
    saved=values(summary.get("fields",{}))
    if not multi and complete(saved):
        return saved
    key=(material["supplier"],report["sha"],sample,multi,tuple(sorted(saved.items())))
    with _lock:
        hit=_cache.get(key)
        if hit and hit[0]>time.monotonic():
            _cache.move_to_end(key)
            return dict(hit[1])
    raw=evidence_bytes(db,report_id)
    db.commit()  # No open DB transaction during CPU work or a model call.
    draft=extract_draft(raw,"TEST")
    found=values(draft.get("fields",{}))
    multi=multi or len(draft.get("samples",[]))>1
    if multi:
        found={k:v for k,v in found.items() if k=="supplier_name"}
    found.update(saved)
    if (not complete(found) or multi) and draft.get("vision_page_allowed") and vision.configured() and vision.auto_approved("TEST"):
        try:
            read=vision.read_identity_cover(raw,sample)
        except (AIUnavailable,ValueError):
            read={}
        found={**read,**found}
    with _lock:
        _cache[key]=(time.monotonic()+(1800 if complete(found) else 60),dict(found))
        if len(_cache)>256:
            _cache.popitem(last=False)
    return found


def complete(fields):
    return "supplier_name" in fields and any(key in fields for key in ("sample_name","material_name","sample_model"))
