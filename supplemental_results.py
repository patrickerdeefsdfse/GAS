import json
import re
from decimal import Decimal
from collections import defaultdict
from unicodedata import normalize
from pathlib import Path
from core import require

CATALOG = json.loads(Path(__file__).with_name("supplemental_catalog.json").read_text(encoding="utf8"))
KEYS = {kind: {r["key"] for r in rows} for kind,rows in CATALOG.items()}

def values_for(kind, raw):
    from workflow import readings
    require(kind in KEYS and isinstance(raw, dict) and raw.keys()<=KEYS[kind], "请使用该报告清单中的检测项目")
    return readings(raw, "test", allow_blank=True)


def use_notes_for(kind, raw, values=None):
    """Drafts can have unfilled readings. Saved explanations belong to a measured row."""
    require(kind=="REACH" and isinstance(raw,dict) and raw.keys()<=KEYS["REACH"],
            "用途备注仅适用于当前 REACH SVHC 检测清单中的项目")
    notes={}
    for key,text in raw.items():
        require(isinstance(text,str) and len(text)<=500 and
                all(c.isprintable() or c in "\t\n\r" or c=="\u3000" for c in text),
                f"{key} 备注应为不超过 500 字的文字")
        if text.strip():
            require(values is None or key in values,f"请先填写 {key} 的检测结果，再填写用途备注")
            notes[key]=text.strip()
    return notes


def read_use_notes(db, evidence_id):
    from core import one
    row=one(db,"select use_notes from evidence_reach_use where evidence_id=?",evidence_id)
    return json.loads(row["use_notes"]) if row else {}


def attach_use_notes(db, reports):
    from core import rows
    reach={r["id"]:r for r in reports if r["kind"]=="REACH"}
    ids=list(reach)
    for index in range(0,len(ids),400):
        batch=ids[index:index+400]
        marks=",".join("?" for _ in batch)
        for row in rows(db,f"select evidence_id,use_notes from evidence_reach_use where evidence_id in ({marks})",*batch):
            reach[row["evidence_id"]]["use_notes"]=json.loads(row["use_notes"])


def save_use_notes(db, evidence_id, notes):
    from core import js
    db.execute("""insert into evidence_reach_use(evidence_id,use_notes) values(?,?)
        on conflict(evidence_id) do update set use_notes=excluded.use_notes""", (evidence_id,js(notes)))


def require_use_notes(db, report):
    """Apply only to the currently selected REACH report at supplier submission."""
    values=json.loads(report["values_json"] or "{}")
    notes=read_use_notes(db,report["id"])
    missing=[]
    for key,value in values.items():
        # values_for has already normalized quantitative entries to ppm and left ND/NA as strings.
        if key not in KEYS["REACH"] or not isinstance(value,(float,int)) or value<=1000:
            continue
        text=notes.get(key,"")
        if not any(c.isalpha() for c in text) or text.upper() in {"ND","NA","N/A","无","不适用"}:
            missing.append(key)
    require(not missing,"REACH SVHC 超过 0.1%（1000 ppm），请逐项备注超出原因和物质具体用途："+"、".join(missing))


_CAS = re.compile(r"(?<!\d)\d{2,7}-\d\d-\d(?!\d)")
_CAS_DASHES = str.maketrans("‐‑–－","----")
_PPM = re.compile(r"\b(?:mg\s*/\s*kg|ppm)\b", re.I)
MASS_PERCENT = re.compile(r"(?:wt\.?\s*%|(?:mass|weight)\s*%|(?:w/w|m/m)\s*%|%\s*(?:\(\s*(?:w/w|m/m)\s*\)|w/w|m/m|by\s+(?:weight|mass))|质量(?:百分比|分数)\s*[%％]?|重量百分比)",re.I)
_HEADER_UNIT = re.compile(r"\s*(?:\(([^()]+(?:\([^()]*\))?)\)|\[([^\[\]]+)\])\s*$")
_INLINE_READING = re.compile(r"([\d.,]+|N\.?D\.?|N\.?A\.?|N/A|未检出|未檢出)\s*(\D.*)",re.I)
_MULTI = "报告含多个样品或样品归属不明确，请对照原件填写"
_CONFLICT = "同一项目有不同读数或单位，请对照原件填写"


def _name(text):
    return re.sub(r"\s+", "", normalize("NFKC", text).strip().casefold())


def cas_for_lookup(cas):
    """Normalize typographic hyphens for lookup only, retaining the printed CAS in evidence."""
    return cas.translate(_CAS_DASHES) if cas else cas


def _index(kind):
    names, numbers = defaultdict(set), defaultdict(set)
    for item in CATALOG[kind]:
        for name in [item["zh"], item["en"]]:
            if name:
                names[_name(name)].add(item["key"])
        for number in _CAS.findall(item["cas"]):
            numbers[number].add(item["key"])
        if kind == "HALOGEN":
            key,zh,en=item["key"],item["zh"],item["en"]
            for name in (key,f"{en} ({key})",f"{zh} ({key})"):
                names[_name(name)].add(key)
            # Both halves of a bilingual cell must name this same element.
            for other in (key,en,f"{en} ({key})"):
                for sep in ("","/"):
                    names[_name(zh+sep+other)].add(key)
                    names[_name(other+sep+zh)].add(key)
    return names, numbers


_INDEX = {kind:_index(kind) for kind in CATALOG}

def assay_value(raw,unit):
    from supplier_interpretation import non_detect_marker
    unit=normalize("NFKC",unit).strip()
    percent=MASS_PERCENT.fullmatch(unit)
    value=None
    if percent or _PPM.fullmatch(unit):
        token=normalize("NFKC",raw).strip()
        if marker:=non_detect_marker(token):
            value=marker
        elif re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d{1,7})(?:\.\d{1,12})?|\.\d{1,12}",token):
            ppm=Decimal(token.replace(",",""))*(10000 if percent else 1)
            if ppm<=1_000_000:
                value=float(ppm)
    return {"value":value,"unit":"ppm" if percent else unit,**({"source_unit":unit} if percent else {})}


def _column(label):
    match=_HEADER_UNIT.search(label)
    unit=""
    if match:
        printed=(match[1] or match[2]).strip()
        if _PPM.fullmatch(printed) or MASS_PERCENT.fullmatch(printed):
            label,unit=label[:match.start()].strip(),printed
    # Bilingual headings must agree. In particular, "限值 Result" is never a reading.
    pair=re.fullmatch(r"([\u3400-\u9fff]+)\s*/?\s*([A-Za-z][A-Za-z ().]*)",label)
    if not pair:
        pair=re.fullmatch(r"([A-Za-z][A-Za-z ().]*?)\s*/?\s*([\u3400-\u9fff]+)",label)
    if pair and any(role.fullmatch(pair[1]) and role.fullmatch(pair[2]) for role in _HEADER_ROLES):
        label=pair[1]
    return label,unit


def split_assay_reading(raw,unit):
    """Accept a unit printed with the result only if it agrees with any separate unit."""
    inline=_INLINE_READING.fullmatch(raw)
    if not inline or not (_PPM.fullmatch(inline[2]) or MASS_PERCENT.fullmatch(inline[2])):
        return raw,unit
    if unit and not ((_PPM.fullmatch(unit) and _PPM.fullmatch(inline[2])) or
                     (MASS_PERCENT.fullmatch(unit) and MASS_PERCENT.fullmatch(inline[2]))):
        return raw,""
    return inline[1],inline[2]


def assay_row(kind, name, cas, raw, unit, sample, page):
    names, numbers = _INDEX[kind]
    matched = []
    if name and (keys := names.get(_name(name))):
        matched.append(keys)
    elif kind=="HALOGEN" and name and name.strip() not in ("","-","–","—","/"):
        # A single printed CAS cannot turn a combined or contradictory name
        # such as Cl+Br into the measurement of one element.
        return None
    if cas:
        matched.extend(numbers.get(number,set()) for number in _CAS.findall(cas_for_lookup(cas)))
    # Every identified name/CAS must independently refer to the same catalogue item.
    if not matched or any(len(keys)!=1 for keys in matched) or len(set.union(*matched))!=1:
        return None
    key=next(iter(matched[0]))
    reading=assay_value(raw,unit)
    return dict(key=key,raw=raw,sample=sample,page=page,cas=cas,**reading,
                issue="" if reading["value"] is not None else "请核对单位、限定符或检测结果")


def assess_rows(records, multiple=False):
    copies=[]
    unique=set()
    for row in records:
        marker=(row["key"],row["sample"],row["raw"],row["unit"],row["page"],row.get("issue"),row.get("value"))
        if marker not in unique:
            copies.append(row.copy())
            unique.add(marker)
    multiple=multiple or len({row["sample"] for row in copies})>1
    by_key=defaultdict(set)
    for row in copies:
        by_key[row["key"]].add((row["value"],row["issue"],"" if row["value"] is not None else row["raw"]))
    for row in copies:
        if multiple or len(by_key[row["key"]])>1:
            row.update(value=None,issue=_MULTI if multiple else _CONFLICT)
    return copies


_RESULT = re.compile(r"(?:(?:test(?:ing)?|measured)\s+)?result(?:\(s\)|s)?|检测结果|檢測結果|實測結果|测试结果|測試結果|实测值|结果|結果",re.I)
_ITEM = re.compile(r"(?:test(?:ed)?\s*)?item(?:\(s\)|s)?|(?:substance|chemical)(?:\s*name)?|analyte|物质(?:名称)?|物質(?:名稱)?|测试项目|測試項目|检测项目|檢測項目|项目|項目",re.I)
_UNIT = re.compile(r"unit(?:s|\(s\))?|单位|單位",re.I)
_LIMIT = re.compile(r"limit(?:s|\(s\))?|限值",re.I)
_MDL = re.compile(r"mdl|loq|检出限|方法检出限|檢出限|方法檢出限",re.I)
_HEADER_ROLES = (_ITEM,_RESULT,_UNIT,_LIMIT,_MDL)
_SAMPLE_CODE = r"(?:[A-Z]|SN)-?\d{1,3}(?:-[A-Z])?|\d{3}"
_SAMPLE = re.compile(rf"(?:sample|样品)(?:\s*(?:no\.?|id|编号))?\s*[:：#]?\s*({_SAMPLE_CODE}|[a-z]*\d+[a-z]*|[a-z])",re.I)


def ambiguous_samples(samples, records):
    # A cover identifier alone cannot assign an unnamed result on another page.
    allowed=set(samples) or {""}
    return len(allowed)>1 or any((row.get("sample") or "") not in allowed for row in records)


def assay_table(kind,pages):
    from supplier_interpretation import observations
    records=[]; multiple=False; known_samples=set(); extras=[]
    for page,_,layout in pages:
        header=None
        page_sample=""
        for line in layout.splitlines():
            cells=[cell.strip() for cell in re.split(r"\s*\|\s*|\t+| {2,}",line.strip())]
            cells=[c for c in cells if c]
            if len(cells)<2:
                if re.search(r"^(?:regulatory (?:limits|requirements)|limits?|detection limits?|方法检出限|参考限值|限值|结论|conclusion)\s*[:：]?",line.strip(),re.I):
                    header=None
                if single:=re.fullmatch(r"(?:sample\s*(?:ID|No\.?)|样品编号)\s*[:：]\s*([A-Za-z\d_-]{1,32})",line.strip(),re.I):
                    page_sample=single[1];known_samples.add(page_sample)
                if re.search(r"(?:samples?|样品)(?:\s*(?:ids?|nos?\.?|编号))?\s*[:：]\s*[\w-]+\s*(?:,|、|/|&|\band\b)\s*[\w-]+",line,re.I):
                    multiple=True
                continue
            columns=[_column(normalize("NFKC",c)) for c in cells]
            labels=[name for name,unit in columns]
            ids=[i for i,c in enumerate(labels) if _ITEM.fullmatch(c)]
            numbers=[i for i,c in enumerate(labels) if re.fullmatch(r"CAS(?:\s*(?:No\.?|number|RN|号|號|编号|編號))?",c,re.I)]
            if ids or numbers:
                sample_col=next((i for i,c in enumerate(labels) if re.fullmatch(r"sample\s*(?:no\.?|id)|样品(?:编号|号)",c,re.I)),None)
                results=[i for i,c in enumerate(labels) if i!=sample_col and (_RESULT.fullmatch(c) or _SAMPLE.fullmatch(c) or re.fullmatch(_SAMPLE_CODE,c))]
                if sample_col is None and len(results)==1:
                    other=[c for i,c in enumerate(labels) if i not in (*ids,*numbers,*results)]
                    if any(re.search(r"sample|样品",c,re.I) for c in other):
                        multiple=True

                header=None
                if len(results)>1:
                    multiple=True
                units=[i for i,c in enumerate(labels) if _UNIT.fullmatch(c)]
                if len(results)==1 and len(ids)<=1 and len(numbers)<=1 and len(units)<=1:
                    column=results[0]
                    sample=_SAMPLE.fullmatch(labels[column])
                    sample=(sample[1] or "") if sample else labels[column] if not _RESULT.fullmatch(labels[column]) else ""
                    if sample: known_samples.add(sample)
                    header=(len(cells),ids,numbers,column,units[0] if units else None,
                            columns[column][1],sample or page_sample,sample_col,
                            next((i for i,c in enumerate(labels) if _LIMIT.fullmatch(c)),None),
                            next((i for i,c in enumerate(labels) if _MDL.fullmatch(c)),None),
                            [u for _,u in columns])
                continue
            if any(_RESULT.fullmatch(c) or re.fullmatch(r"(?:detection )?limit(?:s|\(s\))?|MDL|LOQ|参考限值|限值",c,re.I) for c in labels):
                header=None
            if not header:continue
            size,ids,numbers,column,unit_col,default_unit,sample,sample_col,limit_col,mdl_col,column_units=header
            if len(cells)!=size:continue
            if sample_col is not None:
                sample=cells[sample_col]
                known_samples.add(sample)
            unit=cells[unit_col] if unit_col is not None else default_unit
            raw,unit=split_assay_reading(cells[column],unit)
            if default_unit and bool(MASS_PERCENT.fullmatch(default_unit))!=bool(MASS_PERCENT.fullmatch(unit)):
                unit=""
            name=cells[ids[0]] if ids else ""
            cas=cells[numbers[0]] if numbers else ""
            if row:=assay_row(kind,name,cas,raw,unit,sample,page):
                for field,col in (("limit_raw",limit_col),("mdl_raw",mdl_col)):
                    value=cells[col] if col is not None else ""
                    row[field]=f"{value} {column_units[col]}" if value and column_units[col] and re.fullmatch(r"[\d.]+",value) else value
                records.append(row)
            elif name or cas:
                extras.extend(observations([dict(type="assay",name=name or cas,cas=cas,raw=raw,unit=unit,sample=sample,quote=line.strip())],page))
    multiple=multiple or ambiguous_samples(known_samples,records)
    return dict(records=assess_rows(records,multiple),samples=sorted(known_samples),supplemental_ambiguous=multiple,observations=extras,
                warning=_MULTI if multiple else "" if records else "未找到可逐项核对的检测结果，请按原件填写。")
