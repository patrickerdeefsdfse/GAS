"""Local MSDS checks of manufacturer model and disclosed ingredient data only."""
import re

from msds_review import _extract, _normalized

_BULLET = r"[\s•·●▪*\uf0b7]*"
_MODEL = (r"(?:(?:材料|均[质質]|原料|产品|產品|样品|樣品|厂家|廠家)?(?:规格[ /]*)?型[号號](?:规格)?"
          r"|(?:物料|物品|产品|產品)[编編][号號码碼]|产品标记"
          r"|(?:sample\s*|product\s*|material\s*|manufacturer(?:'s)?\s*)?model(?:\s*(?:no\.?|number|name|code))?"
          r"|(?:product|part|item|material)\s*(?:no\.?|number|code|identification)|no\.?\s*items?|type\s+designation)")
# Repeated Chinese/English field titles are common. Keep the entire value, including
# spaces and grade suffixes. Never search the report for a substring of the declared model.
_MODEL_LINE = re.compile(rf"^{_BULLET}(?:\d{{1,2}}[.、)]\s*)?{_MODEL}"
                         rf"(?:\s*[/（(]?\s*{_MODEL}\s*[）)]?)?"
                         rf"(?:\s*:\s*|\s+){_BULLET}(.+)$",re.I)
_EXTRA_SECTION = re.compile(r"^(?:(?:section\s*)?\d{1,2}\s*[.:、)\-]?\s*|[一二三四五六七八九十]+、\s*)?"
                            r"(?:主要成[份分]表|hazardous\s+ingredients\b|composition\b\s*,\s*information\s+on\s+ingredients)",re.I)
_COMPONENTS = re.compile(r"均质材料(?:名称|中的含量)|\bcomposing\b.*\belement\s+name\b.*\bcas\b",re.I)
_GRADE = r"[A-Z]{1,8}-\d{1,6}[A-Z]?"
_PRODUCT_GRADE = re.compile(rf"^{_BULLET}(?:产品名称\s*|產品名稱\s*)?(?:product\s*name|item)"
                            rf"{_BULLET}:?{_BULLET}({_GRADE})$", re.I)
_QUALIFIED = re.compile(rf"^({_GRADE})\s+\(({_GRADE})\)$",re.I)


def model_key(value):
    text=_normalized(value or "").casefold().strip()
    # A series caption can follow an explicit grade. Do not strip real suffixes.
    if re.search(r"[0-9]",text):
        text=re.sub(r"(?:\s*系列|\s+series)$","",text)
    return re.sub(r"[\s()-]","",text)


def same_grade(left,right):
    """Only a short, letter-only extension of a complete numeric grade is optional."""
    a,b=sorted((model_key(left),model_key(right)),key=len)
    if not a or a in ("/","na","n/a","无","未知","未提供"):
        return False
    if a==b:
        return True
    return (len(a)>=5 and a[-1].isdigit() and bool(re.search("[a-z]",a))
            and len(re.findall("[0-9]",a))>=3 and b.startswith(a)
            and bool(re.fullmatch("[a-z]{1,2}",b[len(a):])))


def _extract_fields(pages):
    models, grades, critical, ingredients = set(), set(), set(), []
    components = False
    for page, text in pages:
        lines = []
        for line in _normalized(text).splitlines():
            line = line.strip()
            if len(line)<=1000:
                if (match := _MODEL_LINE.fullmatch(line)) and not re.fullmatch(_MODEL,match[1],re.I):
                    models.add(match[1])
                    critical.add(page)
                if grade := _PRODUCT_GRADE.fullmatch(line):
                    grades.add(model_key(grade[1]))
                    critical.add(page)
                if _EXTRA_SECTION.match(line) and not re.search(r"\bCAS\b",line,re.I):
                    line = "3. Composition / Information on Ingredients"
                if _COMPONENTS.search(line):
                    components = True
            lines.append(line)
        ingredients.append((page,"\n".join(lines)))
    records = _extract(ingredients)
    critical.update(row["page"] for row in records)
    unique = {model_key(v) for v in models}
    model = next(iter(unique)) if len(unique)==1 else ""
    # A declared grade may precede the model, e.g. "CEM-1 KB-5150".
    # Only match when both full identifiers are explicitly printed.
    qualified = ""
    primary = model
    if model and len(grades)==1:
        qualified = next(iter(grades))+model
    elif model and not grades and len(models)==1 and (parts:=_QUALIFIED.fullmatch(next(iter(models)))):
        primary = model_key(parts[1])
        qualified = model_key(parts[2]+parts[1])
    return dict(model=model,qualified=qualified,primary=primary,ambiguous=len(unique)>1,components=components,records=records),critical


def _visible(page):
    """A logo or a link is fine. Text hidden behind artwork cannot be verified."""
    import pymupdf as fitz
    events = page.get_bboxlog()
    boxes = [fitz.Rect(box) for kind,box in events if kind=="fill-image"]
    fills = [(index,fitz.Rect(box)) for index,(kind,box) in enumerate(events) if kind in ("fill-path","fill-shade")]
    boxes.extend(a.rect for a in page.annots())
    boxes.extend(a.rect for a in page.widgets())
    if len(boxes)>128 or len(events)>10000 or len(fills)>1000:
        return False
    bounds = page.rect * page.derotation_matrix
    spans = page.get_texttrace()
    if not spans or len(spans)>5000:
        return False
    for span in spans:
        area = fitz.Rect(span["bbox"])
        if area.is_empty or not any(not chr(c[0]).isspace() for c in span["chars"]):
            continue
        if (span["type"]==3 or span["opacity"]<0.9 or not bounds.contains(area)
                or any(area.intersects(box) for box in boxes)):
            return False
        # Adjacent table fills, cell rules and hyperlink underlines can touch
        # an edge of a line box. Still flag a bar across the text itself.
        for index,box in fills:
            if index>span["seqno"] and area.intersects(box):
                overlap=box & area
                if (min(overlap.width,overlap.height)>0.5 or
                        area.y0+area.height*0.15<overlap.y0<area.y1-area.height*0.15):
                    return False
    return True


def extract(original,pages):
    import pymupdf as fitz

    fields,critical = _extract_fields(pages)
    if fields["model"] and fields["records"]:
        with fitz.open(stream=original,filetype="pdf") as pdf:
            fields["obscured"] = (pdf.is_repaired or pdf.needs_pass or len(pdf)!=len(pages)
                                  or any(not _visible(pdf[i-1]) for i in sorted(critical)))
    return fields


def _chemical_key(text):
    # Preserve charge, stereochemistry, numbers and punctuation in substance names.
    return re.sub(r"\s+","",_normalized(text).casefold())


# Descriptions used on validated supplier forms. These are confined to
# the named CAS in an MSDS row. They are not catalogue aliases or a way to
# assign a CAS to a row without one. Keep context-dependent phrases paired.
_FORM_LABELS = {
    "65997-17-3": ("玻璃纤维布","glass fabric","glass cloth","玻璃纖維布"),
    "9004-34-6": ("木浆纸","漂白木浆纸","insulated kraft","bleached insulated kraft","cellulose paper"),
    "26265-08-7": ("溴化环氧树脂(反應型阻燃劑)","溴化环氧树脂(反应型阻燃剂)","环氧树脂Epoxy resin"),
    "7440-50-8": ("铜箔","銅箔","copper foil"),
    "9003-35-4": ("酚醛树脂",),
    "1309-42-8": ("magnesium dihydroxide",),
    "64-19-7": ("CH3COOH",),
    "6046-93-1": ("Cu(CH3COO)2·H2O/乙酸铜","Cu(CH3COO)2·H2O/乙酸铜一水合物"),
    "7732-18-5": ("The high score analyzes purity water/高分析纯度水","纯水","纯净水","purified water"),
    "119-61-9": ("Photoinitiators光引发剂",),
    "1317-80-2": ("钛白粉","Tale 钛白粉"),
    "14807-96-6": ("滑石粉","Talcum powder"),
    "28961-43-5": ("Epoxy acrylateresin丙烯酸树脂",),
}


def matches_name(text,declared):
    from substances import CATALOG_IDENTIFIER
    if not text or "\ufffd" in text:
        return False
    names = [declared.get(k) for k in ("name","name_zh","name_en")] + declared.get("aliases",[])
    names = {_chemical_key(s.removesuffix(" [CAS "+declared["cas"]+"]")) for s in names
             if s and not CATALOG_IDENTIFIER.fullmatch(s) and not s.startswith(("待核对 CAS ","PubChem CAS "))}
    if names:
        names.update(_chemical_key(s) for s in _FORM_LABELS.get(declared["cas"],()))
    key = _chemical_key(text)
    if key and key in names:
        return True
    # A bilingual label must agree in both languages, not just contain a matching word.
    for name in names:
        if not key.startswith(name):
            continue
        rest = key[len(name):]
        if rest.startswith("(") and rest.endswith(")"):
            rest = rest[1:-1]
        elif rest.startswith("/"):
            rest = rest[1:]
        if rest in names and bool(re.search("[\u3400-\u9fff]",name))!=bool(re.search("[\u3400-\u9fff]",rest)):
            return True
    return False
