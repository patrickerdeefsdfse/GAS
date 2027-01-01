"""Controlled A18 standard, including section 4.1 as issued in the signed-off DOCX."""
from decimal import Decimal
from functools import lru_cache
import hashlib
import io
import json
import os
from pathlib import Path
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

import a17_policy

DOCUMENT_CODE = "M-3-WI-QA-019"
VERSION = "A18"
ISSUED_ON = "2026-11-16"
SHA256 = "56da24240dc04d9c2bd34d66cd73b9b629e0b94f24068494603bff599c82364c"
ANCHOR = f"{DOCUMENT_CODE} {VERSION}《物料环保认证规范》，{ISSUED_ON} 发行，4.1 表一；适用报告和核对依据见 4.2–4.7、6.2、7。"
CONTROLLED_VERSIONS = frozenset((a17_policy.VERSION, VERSION))
PIGMENT = "塑料中的颜料/油墨/涂层"
APPLICATIONS = ("普通", "包装", "电池", PIGMENT)
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_ROHS_NUMBER = {"cd": 1, "cr6+": 2, "hg": 3, "pb": 4, "pbb": 5, "pbde": 6}
_ROHS_NUMBER.update({"铅":4,"镉":1,"六价铬":2,"汞":3,"lead":4,"cadmium":1,"mercury":3,"hexavalentchromium":2})
_BY_NAME = {"dehp":"117-81-7","dbp":"84-74-2","bbp":"85-68-7","dibp":"84-69-5",
            "cl":"7782-50-5","br":"7726-95-6","f":"7782-41-4"}
_ELEMENT_CAS={"7439-92-1":"pb","7440-43-9":"cd","7439-97-6":"hg"}
_ELEMENT_GROUP_CAS={"7440-38-2":27,"7440-02-0":64,"7440-36-0":73,"7440-41-7":74}


def reference_path():
    return Path(os.environ.get("ENV_A18_REFERENCE") or Path(__file__).parent/"references"/"standard-a18.docx")


def _normalize(value):
    return "".join(unicodedata.normalize("NFKC", value or "").casefold().split())


@lru_cache(maxsize=2)
def _catalog(path, size, modified):
    # Read only the verified, installed corporate standard. Supplier documents never enter this parser.
    content=Path(path).read_bytes()
    if hashlib.sha256(content).hexdigest()!=SHA256:
        raise ValueError("A18 规范原件校验失败")
    with zipfile.ZipFile(io.BytesIO(content)) as doc:
        root=ET.fromstring(doc.read("word/document.xml"))
    table=next(t for t in root.iter(_W+"tbl") if "表一、禁止或限制使用的有害物质" in
               "".join(t0.text or "" for t0 in t.find(_W+"tr").iter(_W+"t")))
    rows=[]
    previous={}
    for tr in table.findall(_W+"tr")[2:]:
        grid={}
        column=0
        for cell in tr.findall(_W+"tc"):
            props=cell.find(_W+"tcPr")
            span=props.find(_W+"gridSpan") if props is not None else None
            width=int(span.get(_W+"val")) if span is not None else 1
            merge=props.find(_W+"vMerge") if props is not None else None
            value=" ".join(filter(None,("".join(t.text or "" for t in p.iter(_W+"t")).strip()
                                       for p in cell.findall(_W+"p"))))
            if merge is not None and merge.get(_W+"val","continue")=="continue":
                value=previous[column]
            for n in range(column,column+width):
                grid[n]=value
            column+=width
        previous=grid
        number=int(grid[0])
        name=grid[7]
        requirement=grid[9]
        simple=re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*ppm\s*",requirement,re.I)
        kind="numeric" if simple else "nd" if requirement.strip().upper()=="ND" else (
            "banned" if _normalize(requirement) in ("禁用forbidden","禁用","forbidden") else "review")
        cas=list(dict.fromkeys(re.findall(r"\b\d{2,7}-\d{2}-\d\b",grid[8])))
        # Table 1 item 7 gives these three both a universal concentration ceiling and a
        # separate intentional-addition condition. Retain both, without parsing 25 g as ppm.
        phthalate_limit=100 if number==7 and cas in (["117-81-7"],["84-74-2"],["85-68-7"]) else None
        rows.append({"number":number,"substance":name,"cas":cas,
                     "limit_text":requirement,"scope":grid[10],"reference":f"{DOCUMENT_CODE} A18 §4.1 表一第{number}项",
                     "ppm":float(simple[1]) if simple else None,"kind":kind,"screen_ppm":phthalate_limit})
    if {r["number"] for r in rows}!=set(range(1,199)):
        raise ValueError("A18 表一目录不完整")
    return tuple(rows)


def catalogue(path=None):
    source=Path(path) if path is not None else reference_path()
    stat=source.stat()
    return _catalog(str(source.resolve()),stat.st_size,stat.st_mtime_ns)


@lru_cache(maxsize=2)
def _cas_catalog(path,size,modified):
    index={}
    for row in _catalog(path,size,modified):
        identifiers=set(row["cas"])
        identifiers.update(cas for cas,key in _ELEMENT_CAS.items() if _ROHS_NUMBER[key]==row["number"])
        identifiers.update(cas for cas,number in _ELEMENT_GROUP_CAS.items() if number==row["number"])
        for cas in identifiers:
            index.setdefault(cas,[]).append(row)
    return index


def _product_limits(matches):
    # The controlled catalogue remains intact. Exclude only the dedicated
    # Cr(VI) row; a joint scope (e.g. textiles and coatings) still applies.
    return [{**r,"cas":list(r["cas"])} for r in matches
            if not (r["number"]==2 and _normalize(r["scope"])=="皮革leather")]


def scope_limits(name="", cas=""):
    """Look up company product limits, with no unit or CAS guesses."""
    key=_normalize(name)
    key={"pbbs":"pbb","pbdes":"pbde","cr(vi)":"cr6+","crvi":"cr6+","cl+br":"氯+溴",
         "多环芳烃":"pahs","多环芳香烃":"pahs","多氯联苯":"pcbs","聚溴联苯":"pbb",
         "多溴联苯":"pbb","多溴二苯醚":"pbde","多溴联苯醚":"pbde"}.get(key,key)
    identifier=(cas or "").strip() or _BY_NAME.get(key)
    if identifier:
        source=reference_path()
        stat=source.stat()
        rows=_cas_catalog(str(source.resolve()),stat.st_size,stat.st_mtime_ns).get(identifier,[])
        return _product_limits(rows)
    number=_ROHS_NUMBER.get(key)
    if not identifier and not key:
        return []
    matches=[]
    for row in catalogue():
        title=_normalize(row["substance"])
        if number is not None:
            if number==row["number"] and (number<5 or f"({key}s)" in title):
                matches.append(row)
        elif key and len(key)>=2 and (key==title or (
                    re.search(r"[\u4e00-\u9fff]",key) and key==re.split(r"[a-z(（]",title)[0]) or
                    re.search(r"(?<![a-z0-9])"+re.escape(key)+r"(?![a-z0-9])",title)):
            matches.append(row)
    return _product_limits(matches)


def composition_checks(composition, category, application, evidence, material, revision, proofs=None):
    """Screen reported composition by exact CAS; scope-specific requirements need a signed applicability decision."""
    results=[]
    for cas,amount in composition.items():
        matched=scope_limits(cas=cas)
        if not matched or float(amount)<=0:
            continue
        amount=float(amount)
        substance=matched[0]["substance"].split(" ")[0]
        ceilings=[r["ppm"] if r["kind"]=="numeric" else r["screen_ppm"] for r in matched]
        strictest=min((n for n in ceilings if n is not None),default=None)
        candidates=[r for r in matched if r["kind"]!="numeric" or amount>r["ppm"]]
        if not candidates:
            continue
        # CAS for an element is not interchangeable with a compound's concentration.
        # Only an exact element can use the element-specific scope selected by the engineer.
        element=_ELEMENT_CAS.get(cas)
        if element and application=="包装":
            continue  # The four-metal sum is checked as a single requirement below.
        rule=None
        if element and application:
            symbol={"cd":"Cd","hg":"Hg","pb":"Pb"}[element]
            rule=next((r for r in company_standard()["rules"] if r["substances"]==[symbol] and
                       applies_to(VERSION,r,category,application)),None)
        def universal(r):
            return _normalize(r["scope"])=="所有材料allmaterials"
        def exceeds(r):
            ceiling=r["ppm"] if r["ppm"] is not None else r["screen_ppm"]
            return r["kind"] in ("nd","banned") or ceiling is not None and amount>ceiling
        # The issued table uses the same CAS for elemental phosphorus and the red
        # allotrope. Composition with only that CAS cannot establish the allotrope.
        uncertain_identity=cas=="7723-14-0"
        irrevocable=not uncertain_identity and any(universal(r) and exceeds(r) for r in matched)
        op="复核适用范围"
        limit=strictest
        text="请核对该 CAS 对应的适用范围、限值及例外。"
        required=[]
        if rule:
            op,limit=rule["op"],rule["ppm"]
            verdict="FAIL" if op in ("ND","禁用") or amount>limit else "PASS"
            text=f"所选管控范围：{application} / {category}。"
        elif irrevocable:
            verdict="FAIL"
            text="成分申报值触及对所有材料适用的管控要求。"
        else:
            for row in candidates:
                raw="|".join((VERSION,cas,str(amount),category,application or "",row["reference"],row["substance"],row["scope"],row["limit_text"]))
                key=hashlib.sha256(raw.encode()).hexdigest()
                if any(x["key"]==key for x in required):
                    continue
                required.append({"key":key,"cas":cas,"name":row["substance"].split(" ")[0],"ppm":amount,"scope":row["scope"],
                                 "reference":row["reference"],"requirement":row["limit_text"],
                                 "other_scope":len(candidates)==len(matched) and
                                               _normalize(row["scope"]).startswith(("其它材料","其他材料")),
                                 "outside_allowed":not universal(row) or row["screen_ppm"] is not None or uncertain_identity,
                                 "exceeds":exceeds(row)})
            resolved=bool(application and proofs and all(x["key"] in proofs for x in required))
            verdict="PASS" if resolved else "PENDING"
            if resolved:
                text="审核员已对每个适用范围记录结论及证据，可在本次复核依据中查看。"
        results.append({"source":"公司","version":VERSION,"path":"composition","op":op,"limit":limit,
                        "measured":float(amount),"substances":[f"{substance} ({cas})"],"material":material,
                        "revision":revision,"evidence":evidence.get("id"),"report":evidence.get("number"),
                        "sha":evidence.get("sha"),"verdict":verdict,"missing":[],"qualifiers":{},"anchor":ANCHOR,
                        "reference":matched[0]["reference"],"note":text,"required_scopes":required,
                        "scope_limits":[{"scope":r["scope"],"requirement":r["limit_text"]} for r in matched]})
    if application=="包装":
        declared=sum(Decimal(str(composition.get(cas,0))) for cas in _ELEMENT_CAS)
        if declared>50:
            results.append({"source":"公司","version":VERSION,"path":"composition","op":"<=","limit":50,
                            "measured":float(declared),"substances":["Cd + Hg + Pb（已申报元素合计）"],
                            "material":material,"revision":revision,"evidence":evidence.get("id"),
                            "report":evidence.get("number"),"sha":evidence.get("sha"),"verdict":"FAIL",
                            "missing":[],"qualifiers":{},"anchor":ANCHOR,"reference":"A18 §4.1 表一第1–4项",
                            "note":"已申报元素的合计即超过包装四重金属 50 ppm 限值。"})
    return results


def required_scopes(rows):
    return [scope for row in rows for scope in row.get("required_scopes",[])]


def check_scope_proofs(payload, required, reports, read_pages):
    from core import require
    require(isinstance(payload,dict),"请逐条填写成分适用范围复核")
    entries={r["key"]:r for r in required}
    require(not set(payload)-entries.keys(),"成分或适用范围已经变化，请刷新后重新核对")
    result={}
    page_counts={}
    for key,row in entries.items():
        proof=payload.get(key)
        hint=f"{row['name']}（{row['cas']}），{row['reference']}"
        require(isinstance(proof,dict),f"请逐条复核适用范围并记录证据：{hint}")
        decision=proof.get("decision")
        require(decision in ("适用且符合","不适用","适用且不符合"),f"请选择管控范围结论：{hint}")
        require(decision!="适用且不符合",f"适用条款不符合，不能通过：{hint}")
        require(decision!="适用且符合" or not row["exceeds"],f"成分含量触及本条要求，适用时不能确认符合：{hint}")
        require(decision!="不适用" or row["outside_allowed"],f"此要求适用于所有材料，请核对适用依据：{hint}")
        source=proof.get("source")
        require(source in ("MSDS","TEST","受控记录"),f"请为该条款选择证据来源：{hint}")
        if source=="受控记录":
            ref=proof.get("record")
            require(isinstance(ref,str) and 0<len(ref.strip())<=150 and ref.strip().isprintable(),f"请填写对应受控记录编号：{hint}")
            detail={"record":ref.strip()}
        else:
            page=proof.get("page")
            if source not in page_counts:
                page_counts[source]=read_pages(reports[source]["id"])
            require(type(page) is int and page_counts[source] is not None and 1<=page<=page_counts[source],
                    f"请填写该原件真实页码；原件页码无法核实时可引用受控记录：{hint}")
            detail={"page":page,"sha":reports[source]["sha"]}
        result[key]={"decision":decision,"source":source,**detail}
    for fallback in (r for r in required if r["other_scope"]):
        family=[r for r in required if r["cas"]==fallback["cas"] and r["reference"]==fallback["reference"]]
        if len(family)>1:
            require(any(result[r["key"]]["decision"]=="适用且符合" for r in family),
                    f"本条含兜底的其他材料范围，不能全部选为不适用：{fallback['reference']} / {fallback['cas']}")
    return result


_METALS=("金属","不锈钢","焊料","焊锡","无铅焊料")
_POLYMERS=("塑胶","橡胶","油漆油墨","塑胶/油墨等")
_OTHER=("玻璃","陶瓷","玻璃陶瓷","纸类","木材","胶水","胶粘剂","泡棉","皮革","PCB")
_PLATING="表面金属镀层"
_KNOWN=(*_METALS,*_POLYMERS,*_OTHER,_PLATING)
_FOUR_METAL_PANEL=("金属","不锈钢",_PLATING)
ORGANIC_TESTS=("PBB","PBDE","DEHP","DBP","BBP","DIBP")


def allows_four_metal_panel(category):
    """Section 4.5. Unknown categories and solders cannot waive the six organic results."""
    return a17_policy._key(category) in _FOUR_METAL_PANEL


def applications_for(category):
    return APPLICATIONS if a17_policy._key(category) in _POLYMERS else APPLICATIONS[:3]


def company_standard():
    result=[]
    def add(scope,application,materials,substances,limit,row,op="<="):
        result.append({"scope":scope,"path":"test","substances":list(substances),"op":op,"ppm":limit,
                       "reference":f"{DOCUMENT_CODE} A18 §4.1 表一第{row}项","application":application,
                       "materials":list(materials)})
    add("包装 · 四种重金属合计","包装",(),("Cd","Cr6+","Hg","Pb"),50,"1–4")
    add("电池","电池",(),("Cd",),20,1)
    add("电池","电池",(),("Hg",),None,3,"ND")
    add("电池","电池",(),("Pb",),40,4)
    for group,classes,cd,pb in (("焊锡、金属",_METALS,20,500),("塑料、橡胶、油墨、涂料",_POLYMERS,5,90),
                                ("其他材料",_OTHER,70,500)):
        add(group,"普通",classes,("Cd",),cd,1)
        add(group,"普通",classes,("Pb",),pb,4)
    for chemical,row in (("Cd",1),("Cr6+",2),("Pb",4)):
        add("金属涂层及电镀层","普通",(_PLATING,),(chemical,),None,row,"禁用")
    add("皮革","普通",("皮革",),("Cr6+",),3,2)
    add("其他材料","普通",tuple(m for m in _KNOWN if m not in ("皮革",_PLATING)),("Cr6+",),500,2)
    add("其他材料","普通",_KNOWN,("Hg",),100,3)
    add(PIGMENT,PIGMENT,_POLYMERS,("Cr6+",),None,2,"禁用")
    # Section 4.5 specifies which tests are needed. Ordinary metal generally supplies four,
    # solder and non-metallic materials including glass and ceramics supply the full panel.
    full_panel=tuple(m for m in _KNOWN if not allows_four_metal_panel(m))
    for name,row in (("PBB",5),("PBDE",6)):
        add("需提供完整 RoHS 报告的材料","普通",full_panel,(name,),None,row,"ND")
    for name in ("DEHP","DBP","BBP","DIBP"):
        add("需提供完整 RoHS 报告的材料","普通",full_panel,(name,),100,7)
    return {"customer":"公司","version":VERSION,"anchor":ANCHOR,"rules":result}


def screening_rules():
    """Include only in-scope rules, even when the material class is not yet known."""
    return [rule for rule in company_standard()["rules"] if a17_policy.in_product_scope(rule)]


def applies_to(version,rule,category,application):
    if version==a17_policy.VERSION:
        return a17_policy.applies_to(rule,category,application)
    if version!=VERSION or application not in APPLICATIONS or not a17_policy.in_product_scope(rule):
        return False
    category=a17_policy._key(category)
    category={"pcb":"PCB","pcb板":"PCB","印制电路板":"PCB"}.get(category,category)
    if application==PIGMENT:
        if category not in _POLYMERS:
            return False
        if rule["application"]=="普通" and rule["substances"]!=["Cr6+"]:
            application="普通"
    return rule["application"]==application and (not rule["materials"] or category in rule["materials"])


def review_requirements(version,category):
    if version==a17_policy.VERSION:
        return a17_policy.review_requirements(category)
    return ["4.1 表一：按实测和成分核对适用物质、范围和单位。多种限值先按最严筛选，超出时根据实际材料或用途选择适用范围并记录依据。",
            "电池、包装、金属镀层和塑料中的颜料/油墨/涂层有单独要求。物料认证第一阶段将 RoHS 十项中的 ND 及六价铬的 Negative 作为未检出，单项符合。禁用、不得有意添加和面积计量的实测值仍需按适用条款核对。",
            "4.2–4.5：书面无卤要求适用时核查 Cl、Br 及合计；按材料风险核查 REACH、SVHC 披露及其他专项报告或声明。",
            "6.2、7：确认报告对应所供样品、出具时间、实验室资质和客户要求。豁免须有对应的有效条款及证据，注明报告页码。"]


def documented_exemptions(db,report,category,customer):
    if not report.get("id") or not customer:
        return {}
    from core import COMPANY
    from material_policy import accepted_snapshot, describe_review_choice, exemption_register
    from files import stored_file_bytes
    internal=customer==COMPANY
    company_scopes={"","所有","全部","所有客户","全部客户",COMPANY}
    approvals={}
    for claim in exemption_register(db,report["id"]):
        if not accepted_snapshot(claim,category):
            continue
        scope=(claim["customer"] or "").strip()
        if (scope not in company_scopes if internal else claim["customer"]!=customer):
            continue
        # A signed internal applicability decision may use the controlled clause itself.
        # Named customers still require their own approval and readable evidence file.
        if bool(claim["basis_sha"])!=bool(claim["basis_filename"]) or (not internal and not claim["basis_sha"]):
            continue
        try:
            describe_review_choice(db,report["id"],claim["substance"],claim,category,recorded=not internal)
            action=claim["review_action"]
            if not action["can_accept"] or (internal and (action["customer"] or "").strip() not in company_scopes):
                continue
            if claim["basis_sha"]:
                stored_file_bytes(db,claim["basis_sha"])
        except (ValueError,OSError):
            continue
        expires=min(filter(None,(claim["expires"],action["basis_expires"],action["clause_expires"])),default="")
        approval={"code":claim["code"],"customer":claim["customer"],"expires":expires,
                                      "reviewer":claim["approved_by"],"basis_sha":claim["basis_sha"]}
        if internal:
            approval.update(rationale=claim["rationale"],current_rationale=action["rationale"])
        approvals[claim["substance"]]=approval
    return approvals


def _company_scope_issue(db, report, category, material_id, revision, chemical, approval, use_names):
    """Check measurable material conditions or an exact documented use; never infer an end use from a part number."""
    from core import one
    from rohs_catalog import catalog_reference, normalize_code
    material=one(db,"""select m.id,m.name,m.model,m.revision from evidence e join material m on m.id=e.material
                    where e.id=? and e.kind='TEST' and e.revision=m.revision and m.state='PUBLISHED'
                    and m.class=? and m.id=? and m.revision=?""",report["id"],category,material_id,revision)
    if not material:
        return "当前均质材料版本与已审核的报告不符"
    code=normalize_code(approval["code"])
    uses={_normalize(value) for value in use_names if value}
    if any(_normalize(special) in uses for special in APPLICATIONS if special!="普通"):
        return "当前使用位置须按 A18 特殊用途要求单独判断"
    def declared_scope(reason):
        match=re.fullmatch(r"(?:仅适用于|只适用于|适用于|适用用途[：:]|适用位置[：:])\s*(.+?)[。.]?",reason.strip())
        return _normalize(match[1]) if match else None
    signed_use=declared_scope(approval["rationale"])
    current_use=declared_scope(approval["current_rationale"])
    if any(scope not in uses for scope in (signed_use,current_use) if scope):
        return "本物料的使用位置与已核定的用途不一致"
    if chemical=="Pb" and code in ("6(b)","6(c)","7(a)"):
        from core import material_key
        from reports import test_key
        labels=" ".join((category,material["name"] or "",material["model"] or ""))
        if material_key(category) not in {material_key(c) for c in _METALS}:
            return "材料类别不符合该合金或焊料条款"
        if code=="7(a)":
            actual_use=" ".join(use_names)
            if (re.search(r"第\s*24\s*(?:条|项)|(?:point|entry|exemption)\s*24\b",actual_use,re.I)
                    or re.search(r"盘式|平面阵列|discoid|planar.array",actual_use,re.I)
                    and re.search(r"陶瓷电容|陶瓷多层电容|多层陶瓷电容|ceramic.*capacitor|mlcc",actual_use,re.I)):
                return "当前使用位置涉及 7(a) 已排除的附件第 24 项"
            solder=material_key(category)=="solder" or re.search(r"焊料|焊膏|锡膏|焊锡|锡焊丝|\bsolder\b",labels,re.I)
            if not solder or re.search(r"solder\s*(?:mask|resist)|lead[- ]?free|无铅|阻焊",labels,re.I):
                return "材料资料未标明属于高温型含铅焊料"
            low,high,requirement=850_000,1_000_000,"焊料含铅至少 85%"
        elif code=="6(b)":
            if not re.search(r"铝合金|\balumin(?:i)?um alloy\b",labels,re.I):
                return "材料资料未标明属于铝合金"
            low,high,requirement=0,4_000,"铝合金中铅不超过 0.4%"
        else:
            if not re.search(r"铜合金|黄铜|青铜|\b(?:copper alloy|brass|bronze)\b",labels,re.I):
                return "材料资料未标明属于铜合金"
            low,high,requirement=0,40_000,"铜合金中铅不超过 4%"
        lead=[v for k,v in json.loads(report["values_json"] or "{}").items() if test_key(k)=="Pb"]
        declared=one(db,"select ppm from composition where material=? and revision=? and cas=?",
                     material["id"],material["revision"],"7439-92-1")
        readings=lead+([declared["ppm"]] if declared else [])
        if not lead or any(not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?",str(value))
                           or not low<=Decimal(str(value))<=high for value in readings):
            return "现有铅读数未能证明"+requirement
        return ""
    reference=catalog_reference(chemical,code)
    if reference and (code.startswith("7(a)-") or re.search(r"\d\s*(?:%|wt%|mg|[μµu]g|[μµu]m|[vVwW]|℃|lm)",reference["summary_zh"],re.I)):
        return "该条款含专门的数值或工艺条件，需有相应证据"
    # A recorded use is affirmative evidence; copying the catalogue title or
    # declaring only 'ordinary' does not establish a particular device or process.
    if (signed_use and signed_use==current_use and signed_use in uses and
            (not reference or signed_use not in {_normalize(n) for n in APPLICATIONS})):
        return ""
    return "尚无证据表明本物料的使用位置符合该条款的适用范围"


def apply_documented_exemptions(db,details,report,category,application,customer,*,use_paths=()):
    """Reuse an approved exception only for its own A18 rule, report and applicable material use."""
    from core import COMPANY
    if application!="普通" or not any(row["verdict"]=="FAIL" for row in details):
        return
    approvals=documented_exemptions(db,report,category,customer)
    scope_issues={}
    for row in details:
        if (row["source"]!="公司" or row["version"]!=VERSION or row["verdict"]!="FAIL" or
                row["op"]!="<=" or len(row["substances"])!=1):
            continue
        chemical=row["substances"][0]
        if row["path"]=="composition":
            match=re.search(r"\((\d{2,7}-\d{2}-\d)\)$",chemical)
            symbol=_ELEMENT_CAS.get(match[1]) if match else None
            chemical={"cd":"Cd","hg":"Hg","pb":"Pb"}.get(symbol)
        claim=approvals.get(chemical)
        if claim:
            if customer==COMPANY:
                key=(row["material"],row["revision"],chemical)
                if key not in scope_issues:
                    scope_issues[key]="未找到该材料本次使用位置"
                    for names in use_paths:
                        reason=_company_scope_issue(db,report,category,*key,claim,names)
                        scope_issues[key]=reason
                        if reason:
                            break
                if scope_issues[key]:
                    row["exemption_issue"]=f"{chemical} {claim['code']} 未沿用：{scope_issues[key]}。"
                    continue
            row.update(verdict="PASS",without_exemption="FAIL",exemption={**claim,"substance":chemical,"evidence_id":report["id"]})
