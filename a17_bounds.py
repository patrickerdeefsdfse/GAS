"""Compare a documented upper bound for an ND result without changing the supplier's reading."""
from collections import OrderedDict
from decimal import Decimal, InvalidOperation
from threading import Lock
import unicodedata

from a18_policy import CONTROLLED_VERSIONS, VERSION as A18_VERSION, applications_for, applies_to
from reports import ROHS_KEYS, rohs_not_detected, test_key


_unit_cache = OrderedDict()
_unit_lock = Lock()


def _readings(values):
    result = {}
    for name, value in values.items():
        key = test_key(name)
        if key in result and result[key] != value:
            result[key] = None
        else:
            result[key] = value
    return result


def nd_substances(values):
    readings = _readings(values)
    return [key for key in ROHS_KEYS if str(readings.get(key)).strip().upper() == "ND"]


def _unit_kind(unit):
    token = "".join(unicodedata.normalize("NFKC", str(unit or "")).casefold().split())
    if token in ("µg/cm2", "μg/cm2", "ug/cm2", "μg/cm^2", "ug/cm^2"):
        return "area"
    if token in ("ppm", "mg/kg"):
        return "ppm"
    return "unknown"


def _original_cr6_unit(draft, selected):
    samples = draft.get("samples") or []
    if not selected and len(samples)>1:
        return "unknown"
    sample = selected or (samples[0] if samples else None)
    readings = [r for r in draft.get("records",[]) if r.get("key")=="Cr6+" and
                (r.get("sample") or None)==sample]
    if not readings or any(r.get("issue") or not rohs_not_detected("Cr6+",r.get("value")) for r in readings):
        return "unknown"
    units = {_unit_kind(r.get("unit")) for r in readings}
    if len(units)==1:
        return units.pop()
    return "conflict" if "ppm" in units and "area" in units else "unknown"


def cr6_nd_unit(db, report, values):
    """Only a unit-bound declaration or a matching row in the original can identify the ND unit."""
    chromium = str(_readings(values).get("Cr6+") or "").strip()
    if not rohs_not_detected("Cr6+", chromium):
        return None
    if len(parts := chromium.rsplit(None,1))==2 and _unit_kind(parts[1])!="unknown":
        return _unit_kind(parts[1])
    if not report.get("id") or not report.get("sha"):
        return "unknown"
    sample_row = db.execute("select sample from evidence_sample where evidence_id=?", (report["id"],)).fetchone()
    sample = sample_row[0] if sample_row else None
    key = (report["sha"],sample)
    with _unit_lock:
        if key in _unit_cache:
            _unit_cache.move_to_end(key)
            return _unit_cache[key]
    from files import evidence_bytes
    from supplier_draft import extract_draft
    try:
        draft = extract_draft(evidence_bytes(db,report["id"]),"TEST")
        unit = _original_cr6_unit(draft,sample) if draft.get("source_sha")==report["sha"] else "unknown"
    except (OSError, ValueError):
        return "unknown"
    with _unit_lock:
        _unit_cache[key] = unit
        if len(_unit_cache)>256:
            _unit_cache.popitem(last=False)
    return unit


def nd_applications(rules, category, values, chromium_unit):
    observed = set(nd_substances(values))
    readings = _readings(values)
    if any(s=="公司" and v==A18_VERSION for s,v,_,_ in rules):
        observed.update(key for key,val in readings.items() if rohs_not_detected(key,val))
    if chromium_unit:
        observed.add("Cr6+")
    by_application, notes = {}, {}
    uses=applications_for(category) if any(s=="公司" and v==A18_VERSION for s,v,_,_ in rules) else ("普通","包装","电池")
    for usage in uses:
        eligible = {test_key(name) for source,version,_,rule in rules if
                    source=="公司" and version in CONTROLLED_VERSIONS and rule["path"]=="test" and
                    rule["op"] in ("<","<=") and applies_to(version,rule,category,usage) and
                    (version!=A18_VERSION or not all(rohs_not_detected(k,readings.get(k)) for k in rule["substances"]))
                    for name in rule["substances"]}
        keys = eligible & observed
        notes[usage] = []
        if "Cr6+" in keys and chromium_unit in ("area","conflict"):
            keys.remove("Cr6+")
            message = ("六价铬原件按面积计量（µg/cm²）" if chromium_unit=="area" else
                       "六价铬原件对应测项的单位不一致")
            notes[usage].append(message+"。本用途的质量限值需要有 mg/kg 或 ppm 依据的适用报告。")
        by_application[usage] = [key for key in ROHS_KEYS if key in keys]
    return by_application, notes


def validate_nd_bounds(payload, raw_test_values, *, page_count=None, chromium_unit=None):
    if not isinstance(payload, dict):
        raise ValueError("请按检测项目填写 ND 的检出限和原件页码")
    readings = _readings(raw_test_values)
    result = {}
    for key, proof in payload.items():
        if key not in ROHS_KEYS or not rohs_not_detected(key,readings.get(key)):
            raise ValueError("检出限只能用于原报告标为 ND 的对应项目")
        if not isinstance(proof, dict):
            raise ValueError("请填写 ND 项目的检出限和原件页码")
        unit = proof.get("unit")
        if unit is not None and _unit_kind(unit)!="ppm":
            raise ValueError("用于质量限值的检出限单位必须是 ppm 或 mg/kg")
        if key=="Cr6+":
            if chromium_unit in ("area","conflict"):
                raise ValueError("六价铬原件的面积单位或冲突单位不能用于 ppm 限值")
            if chromium_unit=="unknown" and unit is None:
                raise ValueError("请先对照原件确认六价铬检出限单位是 ppm 或 mg/kg")
        page = proof.get("page")
        if type(page) is not int or page<1 or page_count is not None and page>page_count:
            raise ValueError("ND 检出限依据页码超出报告范围")
        try:
            ppm = Decimal(str(proof.get("ppm")))
        except InvalidOperation:
            raise ValueError("ND 检出限须为以 ppm 表示的正数") from None
        if not ppm.is_finite() or not 0<ppm<=1_000_000 or not float(ppm)>0:
            raise ValueError("ND 检出限须大于 0 且不超过 1000000 ppm")
        result[key] = {"ppm":str(ppm), "page":page}
        if key=="Cr6+" and unit is not None:
            result[key]["unit"] = "ppm"
    return result


def same_stored_bound(previous, supplied):
    """A browser may serialize the same original ppm value as a JSON number or string."""
    if not isinstance(previous,dict) or not isinstance(supplied,dict):
        return False
    if set(previous)!=set(supplied) or set(supplied)-{"page","ppm","unit"} or previous.get("unit")!=supplied.get("unit"):
        return False
    if type(supplied.get("page")) is not int or previous.get("page")!=supplied["page"]:
        return False
    try:
        return Decimal(str(previous.get("ppm")))==Decimal(str(supplied.get("ppm")))
    except InvalidOperation:
        return False


def resolve_a17_nd(details, raw_test_values, bounds, *, chromium_unit=None):
    readings = _readings(raw_test_values)
    for row in details:
        if (row["source"]!="公司" or row["version"] not in CONTROLLED_VERSIONS or row["path"]!="test"
                or row["op"] not in ("<","<=") or row["verdict"]!="PENDING"):
            continue
        known = Decimal(0)
        upper = Decimal(0)
        used = {}
        unresolved = []
        for substance in row["substances"]:
            key = test_key(substance)
            raw = readings.get(key)
            is_nd = rohs_not_detected(key,raw) if row["version"]==A18_VERSION else str(raw).strip().upper()=="ND"
            if is_nd and key in bounds:
                if key=="Cr6+" and (chromium_unit in ("area","conflict") or
                                     chromium_unit=="unknown" and bounds[key].get("unit")!="ppm"):
                    unresolved.append(substance)
                    continue
                used[key] = bounds[key]
                upper += Decimal(str(bounds[key]["ppm"]))
                continue
            try:
                measured = Decimal(str(raw))
            except InvalidOperation:
                measured = None
            if measured is not None and measured.is_finite() and 0<=measured<=1_000_000:
                known += measured
            else:
                unresolved.append(substance)
        threshold = Decimal(str(row["limit"]))
        if known>threshold or known==threshold and row["op"]=="<":
            row["verdict"] = "FAIL"
        if used:
            row["nd_bounds"] = used
        if unresolved or not used:
            continue
        upper += known
        row["upper_bound_ppm"] = float(upper)
        if row["version"]==A18_VERSION and any(Decimal(str(proof["ppm"]))>=threshold for proof in used.values()):
            row["note"]="原件标为 ND，但方法检出限达到或超过适用限值；请补充检出限更低的检测依据。"
            continue
        if upper<threshold or upper==threshold and row["op"]=="<=":
            row["verdict"] = "PASS"
            row["missing"] = []
    return details
