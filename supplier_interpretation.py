"""Evidence-bound readings and preliminary results from the supplier's selected report sample."""
import hashlib
import hmac
import json
import re
from decimal import Decimal
from functools import lru_cache

from core import COMPANY, one, require
from prompt_templates import SUPPLIER_VERSION
from reports import ROHS_KEYS


KINDS = {"TEST", "HALOGEN", "REACH"}
MAX_SIGNED = 1_500_000
_MASS = re.compile(r"ppm|mg\s*/\s*kg", re.I)
_NUMBER = re.compile(r"(\d+(?:\.\d+)?|\.\d+)\s*(.*)",re.I)
_EXEMPTION = re.compile(r"(?<![\w.])\d{1,2}\s*(?:\(\s*[a-z0-9iv]+\s*\)|-[a-z])(?:[-(][a-z0-9iv]+\)?)?(?!\w)",re.I)
_UNCLAIMED = re.compile(r"\bno exemptions?\b|\bnot exempt|\bnot (?:applicable|applied|claimed)\b|exemptions?\s*[:：]\s*(?:none|n/a)|无豁免|不适用豁免|未(?:引用|申请|使用)豁免",re.I)


def _conclusion_pattern(chinese, english):
    # A complete verdict may have one equivalent translation in either order.
    def form(first, second):
        return rf"{first}(?:(?:\s+|\s*[/／]\s*){second}|\s*[(（]\s*{second}\s*[)）])?"
    return re.compile(form(chinese,english)+"|"+form(english,chinese))


_CONCLUSIONS={
    "pass":_conclusion_pattern(r"(?:符合|合格)",r"(?:pass|passed|compliant)"),
    "fail":_conclusion_pattern(r"(?:不符合(?:要求|标准|規定|规定)?|不合格|未通过|未通過)",
                               r"(?:fail(?:ed)?|not\s+(?:compliant|pass(?:ed)?)|non[- ]compliant|n\.?g\.?)"),
}


def report_conclusion_status(text):
    literal=str(text or "").strip().casefold()
    # A note reference does not turn a negative result into an ambiguous one.
    # Keep mixed verdicts and conditional passes out of both definite classes.
    if re.fullmatch(r"(?:fail(?:ed)?|n\.?g\.?|不合格|不符合(?:要求)?)\s*[(（]\s*"
                    r"(?:see\s+notes?|详见备注|见备注|备注|见注|注)\s*[\d.]*\s*[)）]",literal):
        return "fail"
    return next((status for status,pattern in _CONCLUSIONS.items() if pattern.fullmatch(literal)),None)


def non_detect_marker(raw, key=None):
    token = str(raw or "").strip().upper().replace(" ", "")
    if key=="Cr6+":
        token=re.sub(r"^(N\.?D\.?)▼$",r"\1",token)
    if key=="Cr6+" and token in {"NEGATIVE","阴性","陰性"}:
        return "Negative"
    if token in {"ND","N.D.","N.D","NOTDETECTED","未检出","未檢出","<MDL","<LOQ","<LOD"}:
        return "ND"
    if token in {"NA","N.A.","N/A","NOTTESTED","NOTAPPLICABLE","未测","未检测","不适用","未檢測"}:
        return "NA"
    return None


def observations(payload, page):
    """Read only short quotations explicitly tied to an exemption or an extra assay."""
    result = []
    if not isinstance(payload, list):
        return result
    for item in payload[:500]:
        if not isinstance(item, dict):
            continue
        def text(key, limit=180):
            value = item.get(key)
            return value.strip() if isinstance(value,str) and len(value)<=limit and value.isprintable() else ""
        quote = text("quote", 400)
        sample = text("sample", 32)
        if not quote:
            continue
        if item.get("type") == "exemption":
            code = text("code", 40)
            if code and _EXEMPTION.fullmatch(code) and code.casefold() in quote.casefold() and re.search(r"exempt|豁免",quote,re.I) and not _UNCLAIMED.search(quote):
                keys=[k for k in ROHS_KEYS if re.search(r'(?<![A-Za-z])'+re.escape(k)+r'(?![A-Za-z])',quote,re.I)]
                key=keys[0] if len(keys)==1 else None
                result.append(dict(type="exemption",key=key,code=code,quote=quote,page=page,sample=sample))
        elif item.get("type") == "assay":
            name,cas,raw,unit = (text(k) for k in ("name","cas","raw","unit"))
            if not name or not raw or not (raw in quote and (name.casefold() in quote.casefold() or cas and cas in quote)):
                continue
            from supplemental_results import assay_value
            result.append(dict(type="assay",key=name,cas=cas,raw=raw,**assay_value(raw,unit),sample=sample,page=page,quote=quote))
    return result


def document_exemptions(pages):
    result=[]
    for page,_,layout in pages:
        for line in layout.splitlines():
            line=line.strip()
            if len(line)>400 or not re.search(r"exempt|豁免",line,re.I) or _UNCLAIMED.search(line):
                continue
            for match in _EXEMPTION.finditer(line):
                result.extend(observations([dict(type="exemption",code=match[0],quote=line)],page))
    return result


def _amount(raw, unit, source_unit=None):
    from supplemental_results import MASS_PERCENT
    if not isinstance(raw, (str,int,float)):
        return None
    match = _NUMBER.fullmatch(str(raw).strip())
    if not match:
        return None
    dims = lambda s: "mass" if _MASS.fullmatch(s) else "area" if re.fullmatch(r"[µμu]g\s*/\s*cm(?:²|\^?2)",s,re.I) else ""
    amount_unit=match[2] or source_unit or unit
    if MASS_PERCENT.fullmatch(amount_unit):
        return Decimal(match[1])*10000 if dims(unit)=="mass" else None
    if not dims(unit) or dims(amount_unit)!=dims(unit):
        return None
    return Decimal(match[1])


def _has_bound(row):
    return row.get("mdl_raw") is not None and str(row["mdl_raw"]).strip() not in ("","-","—","/")


def _bound(row):
    text=re.sub(r"\s*\((?:MDL|LOD|LOQ)\)\s*$","",str(row.get("mdl_raw") or ""),flags=re.I)
    return _amount(text,row.get("unit") or "",row.get("source_unit"))


def detection_issues(kind, readings, category=None):
    """Check printed ND bounds against A18, without turning ND into a measured zero.

    A standalone material has no guaranteed end use. Check the company's applicable
    numeric rules and combined limits, leaving ambiguous readings for the reviewer.
    """
    from a18_policy import applications_for, applies_to, screening_rules
    from reports import rohs_not_detected, test_key
    from rohs_qualifiers import metal_area_negative
    amounts, bounds, issues={},set(),[]
    for row in readings:
        key=test_key(row.get("key") or "")
        value=row.get("value")
        unit=row.get("unit") or ""
        if type(value) in (int,float) and _MASS.fullmatch(unit):
            amounts[key]=Decimal(str(value))
            continue
        if not _has_bound(row) or not (rohs_not_detected(key,value) or non_detect_marker(value,key)=="ND"):
            continue
        if kind=="TEST" and metal_area_negative(row,category,value):
            continue
        bound=_bound(row)
        if bound is None or bound<=0 or not _MASS.fullmatch(unit):
            issues.append(f"{key} 的检出限或计量单位需核实")
            continue
        bounds.add(key)
        amounts[key]=bound
        printed=_amount(row.get("limit_raw"),unit,row.get("source_unit"))
        if printed is not None and bound>=printed:
            issues.append(f"{key} 的检出限达到或高于报告限值")
    if not bounds:
        return issues
    rules=[]
    if kind=="TEST":
        for rule in screening_rules():
            if rule["ppm"] is not None and (not category or any(
                    applies_to("A18",rule,category,use) for use in applications_for(category))):
                rules.append((rule["substances"],rule["ppm"],rule["scope"]))
    elif kind=="HALOGEN":
        # A18 §4.1 item 71 requires declaration of the fluorine source above 50 ppm.
        rules.append((["F"],50,"氟来源申报"))
        for name in ("Cl","Br","Cl+Br"):
            try:
                limits=_limits(name,"")
            except (OSError, ValueError):
                return [*issues,"无法读取 A18 受控目录，无卤检出限需人工核实"]
            for limit in limits:
                if limit.get("ppm") is not None:
                    rules.append((name.split("+"),limit["ppm"],"无卤"))
    for keys,limit,scope in rules:
        if bounds.intersection(keys) and sum(amounts.get(key,0) for key in keys)>=Decimal(str(limit)):
            issues.append(f"{scope} {' + '.join(keys)} 的检出限或合计上界达到或高于 {limit:g} ppm，需核实")
    return list(dict.fromkeys(issues))


def _preliminary(kind, readings, fields, incomplete, exemptions, extras=()):
    reasons = []
    known_failure = False
    conditional = False
    observed=set()
    for row in readings:
        key,value,unit = row["key"],row.get("value"),row.get("unit") or ""
        if kind=="TEST" and key in ("PBB","PBDE","DEHP","BBP","DBP","DIBP") and not row.get("issue") and value=="NA" and row.get("raw")=="--":
            observed.add(key)
            continue
        if row.get("issue") or value in (None,"NA"):
            reasons.append({"reason":"unresolved","key":key,"page":row.get("page")})
            continue
        observed.add(key)
        if kind=="REACH" and _MASS.fullmatch(unit) and isinstance(value,(int,float)) and value>1000:
            known_failure=True
            reasons.append({"reason":"svhc_above_threshold","key":key,"value":value,"limit":"1000","page":row.get("page")})
        limit = _amount(row.get("limit_raw"),unit,row.get("source_unit"))
        if value=="ND" or (kind=="TEST" and key=="Cr6+" and value=="Negative"):
            marker=str(row.get("raw") or "").upper().replace(" ","")
            qualified=marker in {"<LOQ","<MDL","<LOD"}
            if qualified or _has_bound(row):
                mdl = _bound(row)
                if (qualified and limit is None) or mdl is None or mdl<=0:
                    reasons.append({"reason":"unverified_bound","key":key,"page":row.get("page")})
                elif limit is not None and mdl>=limit:
                    reasons.append({"reason":"loq_above_limit" if marker=="<LOQ" and mdl>limit else "detection_limit",
                                    "key":key,"page":row.get("page")})
            if kind=="HALOGEN" and limit is None:
                reasons.append({"reason":"no_report_limit","key":key,"page":row.get("page")})
            continue
        if limit is None:
            reasons.append({"reason":"no_report_limit","key":key,"page":row.get("page")})
            continue
        if isinstance(value,(float,int)) and (Decimal(str(value))>=limit if kind=="TEST" else Decimal(str(value))>limit):
            linked_claim=any(a.get("key")==key for a in exemptions)
            conditional = conditional or linked_claim
            known_failure = known_failure or not linked_claim
            reasons.append({"reason":"at_limit","key":key,"value":value,"limit":str(limit),"page":row.get("page")})
    if kind=="TEST" and (missing:=[key for key in ROHS_KEYS if key not in observed]):
        reasons.append({"reason":"incomplete_panel","keys":missing})
    if incomplete or not readings:
        reasons.append({"reason":"incomplete_source"})
    if kind=="REACH":
        # Individual matches cannot establish that a whole version of the Candidate List was screened.
        reasons.append({"reason":"check_svhc_coverage"})
        for item in extras:
            if isinstance(item.get("value"),(float,int)) and item["value"]>1000 and _MASS.fullmatch(item.get("unit") or ""):
                reasons.append({"reason":"unmatched_above_threshold","key":item["key"],"value":item["value"],
                                "page":item.get("page"),"cas":item.get("cas")})
    status = "fail" if known_failure else "conditional" if conditional else "pending" if reasons else "pass"
    if kind=="HALOGEN":
        from supplemental_results import CATALOG
        missing=[r["key"] for r in CATALOG[kind] if r["key"] not in observed]
        if missing:
            reasons.append({"reason":"partial_assays","keys":missing})
    conclusion=report_conclusion_status(fields.get("conclusion",{}).get("value"))
    negative=conclusion=="fail"
    positive=conclusion=="pass"
    if (negative and status in ("pass","conditional")) or (positive and status=="fail"):
        reasons.append(dict(reason="conclusion_conflict",page=fields["conclusion"].get("page")))
        if negative:
            status="pending"
    return dict(status=status,reasons=reasons)


@lru_cache(maxsize=2048)
def _limits(key, cas):
    from a18_policy import scope_limits
    from supplemental_results import cas_for_lookup
    return scope_limits(name=key,cas=cas_for_lookup(cas))


def _spec(readings,extras,exemptions,version):
    hits = []
    declarations = [dict(type="exemption",key=e["code"],substance=e.get("key"),sample=e.get("sample",""),
                         page=e["page"],quote=e["quote"]) for e in exemptions]
    if version!="A18":
        return {"standard":version,"section":None,"status":"unavailable","items_checked":0,"hits":declarations}
    checked = 0
    # Apply the signed A18 catalogue's combined limit only to measured, same-sample
    # Cl and Br. ND is not a numerical zero and different samples are never summed.
    combined=[]
    by_sample={}
    for row in readings:
        if row.get("key") in ("Cl","Br"):
            by_sample.setdefault(row.get("sample") or "",[]).append(row)
    for pair in by_sample.values():
        if (len(pair)==2 and {r["key"] for r in pair}=={"Cl","Br"} and all(
                not r.get("issue") and type(r.get("value")) in (int,float) and r["value"]>=0
                and _MASS.fullmatch(r.get("unit") or "") for r in pair)):
            combined.append(dict(key="Cl+Br",unit="ppm",page=pair[0].get("page"),
                                 value=float(sum(Decimal(str(r["value"])) for r in pair))))
    for row in [*readings,*extras,*combined]:
        value,unit=row.get("value"),row.get("unit") or ""
        if row.get("issue") or value in (None,"NA"):
            continue
        try:
            rules=_limits(row["key"],row.get("cas") or "")
        except (OSError,ValueError):
            return {"standard":"A18","section":"4.1","status":"unavailable","items_checked":0,
                    "hits":declarations}
        if not rules:
            continue
        checked+=1
        if not isinstance(value,(float,int)) or value<=0 or not _MASS.fullmatch(unit):
            continue
        def threshold(rule):
            return rule.get("ppm") if rule.get("ppm") is not None else rule.get("screen_ppm")
        limits = [r for r in rules if threshold(r) is not None]
        prohibited = [r for r in rules if r["kind"] in {"banned","nd"}]
        manual = [r for r in rules if r["kind"]=="review"]
        def unqualified(rule):
            words=rule.get("scope","").casefold().strip()
            return words in ("所有","全部","所有用途","所有应用","所有材料","all materials","all applications") or bool(re.fullmatch(r"(其它材料|所有材料|其他材料)\s*all materials",words))
        if prohibited:
            trigger = prohibited[0]
            tag = "pending_scope" if len(rules)>1 or not unqualified(trigger) else ("banned" if trigger["kind"]=="banned" else "over_limit")
        elif limits and any(Decimal(str(value))>Decimal(str(threshold(r))) for r in limits):
            trigger = min(limits,key=lambda r:Decimal(str(threshold(r))))
            # A18 item 7 has a universal ceiling and a separate intentional-addition rule.
            tag = "pending_scope" if len(rules)>1 or not unqualified(trigger) else "over_limit"
        elif manual:
            # Positive detections can require a declaration or a scope decision even below
            # the ceiling. They are not themselves evidence of a failed measurement.
            trigger,tag = manual[0],"pending_scope"
        else:
            continue
        hits.append(dict(type=tag,key=row["key"],value=value,unit=unit,page=row.get("page"),limit=threshold(trigger),limit_text=trigger["limit_text"],
                         scope=trigger.get("scope",""),reference=trigger.get("reference","4.1")))
    hits.extend(declarations)
    from a18_policy import SHA256,ISSUED_ON
    return {"standard":"A18","source_sha":SHA256,"issued_on":ISSUED_ON,"section":"4.1",
            "status":"attention" if hits else "checked" if checked else "unassessed","items_checked":checked,"hits":hits}


def _remark(hits, en=False):
    if not hits:
        return None
    parts=[]
    for hit in hits:
        key=hit["key"]
        text=(f"Claimed exemption {key}, applicability unconfirmed" if en else f"报告声明豁免 {key}，适用性待核") if hit["type"]=="exemption" else (
            f"{key} {hit['value']:g} {hit['unit']} ("+({"banned":"restricted substance detected","over_limit":"above company limit","pending_scope":"scope to verify"} if en else
            {"banned":"检出禁用物质","over_limit":"超过公司限值","pending_scope":"适用范围待核"})[hit["type"]]+")")
        if hit.get("limit_text"):
            display=hit["limit_text"]
            if en and not display.isascii():
                display=f"{hit['limit']:g} ppm" if hit.get("limit") is not None else "section 4.1"
            text+=f" / {display}"
        if hit.get("page"):
            text+=f" p.{hit['page']}" if en else f" 第{hit['page']}页"
        parts.append(text)
    # The details retain every finding even when the one-line note has to be shortened.
    selected=[]
    for part in parts:
        if sum(map(len,selected))+len(selected)+len(part)>110:
            break
        selected.append(part)
    if not selected:
        selected=[parts[0][:104]+"…"]
    omitted=len(parts)-len(selected)
    return ("; " if en else "；").join(selected)+((f" (+{omitted})" if en else f" 等{len(parts)}项") if omitted else "")


def _coverage(draft):
    """Only a server-side, complete pass can supply evidence for automatic approval."""
    count=draft.get("page_count")
    if type(count) is not int or not 1<=count<=1000:
        return dict(page_count=None,completed_pages=[],whole_report=False,
                    unread_pages=draft.get("model_failed_pages") or [],text_completed_pages=[])
    expected=set(range(1,count+1))
    def pages(field):
        return {p for p in draft.get(field) or [] if type(p) is int and p in expected}
    text=pages("text_completed_pages")
    # A partial model run must not silently use the preflight text pass to
    # fill pages the model never processed or could not read.
    visual="model_completed_pages" in draft or draft.get("model_pages") or draft.get("model_failed_pages")
    complete=pages("model_completed_pages") if visual else text
    complete=complete-pages("model_failed_pages")-pages("model_unrendered_pages")
    unread=sorted(expected-complete)
    whole=not unread and draft.get("read_source") not in ("vision","merge")
    return dict(page_count=count,completed_pages=sorted(complete),whole_report=whole,
                unread_pages=unread,text_completed_pages=sorted(text))


def _summary(draft,kind,sample,version):
    records=[{**{k:r.get(k) for k in ("key","raw","value","unit","source_unit","page","sample","issue","cas","limit_raw","mdl_raw")},
              **({"read_source":"MODEL"} if r.get("read_source")=="MODEL" else {})}
             for r in draft.get("records",[]) if r.get("sample","")==sample]
    observations=draft.get("observations",[])
    extras=[r for r in observations if r["type"]=="assay" and r.get("sample","")==sample]
    claims=[r for r in observations if r["type"]=="exemption" and (not r.get("sample") or r["sample"]==sample)]
    applicable_claims=[e for e in claims if e.get("sample")==sample or len(draft.get("samples",[]))<=1]
    fields={k:{name:v[name] for name in ("value","page") if name in v} for k,v in draft.get("fields",{}).items()
            if k in ("number","issued","expires","issuer","conclusion","supplier_name","sample_name","material_name","sample_model") and isinstance(v,dict)}
    coverage=_coverage(draft)
    incomplete=bool(coverage["unread_pages"] or draft.get("supplemental_ambiguous"))
    spec=_spec(records,extras,claims,version)
    return dict(version=SUPPLIER_VERSION.removeprefix("V"),source_sha=draft["source_sha"],kind=kind,sample=sample,available_samples=draft.get("samples",[]),fields=fields,
                **coverage,
                readings=records,additional_readings=extras,conclusion_raw=fields.get("conclusion",{}).get("value"),
                preliminary=_preliminary(kind,records,fields,incomplete,applicable_claims,extras),spec_check=spec,
                remark_text=_remark(spec["hits"]),remark_en=_remark(spec["hits"],True))


def attach(draft,kind,secret,*,db=None):
    if kind not in KINDS or not draft.get("source_sha"):
        return
    from supplemental_results import ambiguous_samples
    version="A18" if db is None else (one(db,"select version from standard where customer=? and active=1",COMPANY) or {}).get("version")
    samples=draft.get("samples") or []
    unresolved_group=kind in ("HALOGEN","REACH") and (
        draft.get("supplemental_ambiguous") or ambiguous_samples(samples,draft.get("records",[])))
    if unresolved_group:
        draft["supplemental_ambiguous"]=True
    choices=[""] if unresolved_group else samples or [""]
    draft["interpretations"]={}
    for sample in choices:
        result=_summary(draft,kind,sample,version)
        limited={r["key"] for r in result["preliminary"]["reasons"]
                 if r["reason"] in ("unverified_bound","detection_limit","loq_above_limit")}
        for reading in draft.get("records",[]):
            if (reading.get("sample") or "")==sample:
                if reading.get("key") in limited:
                    reading["qualified_for_review"]=True
                else:
                    reading.pop("qualified_for_review",None)
        if unresolved_group:
            # These assays have no sample selector in the submission. Keep each column separately
            # for review and never save a synthetic mixture of readings as the chosen sample.
            row_samples={r.get("sample") or "" for r in draft.get("records",[])}
            result["readings_by_sample"]={s:[r for r in draft.get("records",[]) if (r.get("sample") or "")==s]
                                          for s in sorted(set(samples)|row_samples)}
            result["preliminary"]={"status":"pending","reasons":[{"reason":"unresolved"}]}
            result["readings"]=[]
            claims=[h for h in result["spec_check"]["hits"] if h["type"]=="exemption" and not h.get("sample")]
            result["spec_check"].update(status="attention" if claims else "unassessed",items_checked=0,hits=claims)
            result["remark_text"],result["remark_en"]=_remark(claims),_remark(claims,True)
        blob=json.dumps(result,ensure_ascii=False,separators=(",",":"),allow_nan=False)
        if len(blob)>MAX_SIGNED:
            continue
        signature=hmac.new(secret,b"supplier-reading-v1\0"+blob.encode(),hashlib.sha256).hexdigest()
        draft["interpretations"][sample]={"data":blob,"proof":signature}


def validate_envelope(envelope):
    require(isinstance(envelope,dict) and set(envelope)=={"data","proof"} and isinstance(envelope["data"],str)
            and len(envelope["data"])<=MAX_SIGNED and isinstance(envelope["proof"],str)
            and re.fullmatch(r"[a-f0-9]{64}",envelope["proof"]),"报告解读凭据无效，请重新识别当前报告")


def verify(envelope,secret):
    validate_envelope(envelope)
    expected=hmac.new(secret,b"supplier-reading-v1\0"+envelope["data"].encode(),hashlib.sha256).hexdigest()
    require(hmac.compare_digest(expected,envelope["proof"]),"报告解读凭据无效，请重新识别当前报告")
    return json.loads(envelope["data"])


def merge_supplemental_readings(kind,digest,prior,page,secret,db):
    """Reconcile evidence signed for this exact file before the supplier applies a page."""
    from report_vision import _merge_drafts
    require(kind in ("HALOGEN","REACH"),"报告类别无效")
    def reconstruct(envelope):
        s=verify(envelope,secret)
        require(s["source_sha"]==digest and s["kind"]==kind,"报告原件或样品已变更，请重新识别")
        groups=s.get("readings_by_sample")
        records=s.get("readings",[]) if groups is None else [r for group in groups.values() for r in group]
        exemptions=[dict(type="exemption",code=h["key"],key=h.get("substance"),sample=h.get("sample",""),
                         page=h["page"],quote=h["quote"]) for h in s["spec_check"]["hits"] if h["type"]=="exemption"]
        return dict(records=records,samples=s["available_samples"],fields=s["fields"],unread_pages=s.get("unread_pages",[]),
                    page_count=s.get("page_count"),completed_pages=s.get("completed_pages",[]),
                    supplemental_ambiguous=groups is not None,observations=[*s["additional_readings"],*exemptions])
    addition=reconstruct(page)
    previous=reconstruct(prior) if prior is not None else {}
    merged,_=_merge_drafts(previous,[addition],kind)
    counts={s["page_count"] for s in (previous,addition) if s.get("page_count")}
    require(len(counts)<=1,"同一报告的总页数不一致，请重新识别")
    merged.update(source_sha=digest,read_source="merge",page_count=next(iter(counts),None),
                  model_completed_pages=sorted(set(previous.get("completed_pages",[]))|set(addition["completed_pages"])))
    if not counts:
        merged["model_failed_pages"]=sorted(set(previous.get("unread_pages",[]))|set(addition["unread_pages"]))
    attach(merged,kind,secret,db=db)
    return merged


def check_source_expiry(evidence,summary):
    fields=summary.get("fields",{})
    earlier=fields.get("expires",{}).get("value")
    if earlier:
        require(evidence.get("expires") and evidence["expires"]<=earlier,"失效日期不能晚于报告原件注明的日期")


def save(db,evidence,note,envelope,verifier,*,sample="",submitted=False):
    require(isinstance(note,str) and len(note)<=2000 and all(c.isprintable() or c in "\n\r\t" for c in note),"报告解读备注最多 2000 字")
    current=read_saved(db,evidence["id"])
    if envelope is not None:
        require(callable(verifier),"请重新识别当前报告")
        summary=verifier(envelope)
        require(summary.get("source_sha")==evidence["sha"] and summary.get("kind")==evidence["kind"] and
                (summary["kind"]!="TEST" or summary.get("sample","")==sample),"报告原件或样品已变更，请重新识别")
        if submitted:
            check_source_expiry(evidence,summary)
        # Bind trustworthy model rows to this evidence. Copied revisions retain
        # their original evidence ID and won't inflate submission statistics.
        raw=envelope["data"]
        if summary["kind"]=="TEST" and any(row.get("read_source")=="MODEL" for row in summary.get("readings",[])):
            raw=json.dumps({**summary,"origin_evidence_id":evidence["id"]},ensure_ascii=False)
    elif current:
        raw=json.dumps({k:v for k,v in current.items() if k!="supplier_note"},ensure_ascii=False)
    elif note:
        raw=json.dumps({"source_sha":evidence["sha"],"kind":evidence["kind"],"sample":sample,"preliminary":{"status":"pending","reasons":[{"reason":"manual"}]}})
    else:
        return
    db.execute("""insert into supplier_report_reading(evidence_id,summary_json,supplier_note) values(?,?,?)
                  on conflict(evidence_id) do update set summary_json=excluded.summary_json,supplier_note=excluded.supplier_note""",
               (evidence["id"],raw,note.strip()))


def saved_summary(raw,note):
    return {**json.loads(raw),"supplier_note":note} if raw is not None else None


def read_saved(db,evidence_id):
    stored=one(db,"select summary_json,supplier_note from supplier_report_reading where evidence_id=?",evidence_id)
    return saved_summary(stored["summary_json"],stored["supplier_note"]) if stored else None
