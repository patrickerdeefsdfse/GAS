"""Reviewed numeric screens and evidence requirements of M-3-WI-QA-019 A17.

An employee confirms the application separately from the supplier's base material.
Only rules with a known application and an unambiguous reporting basis can match.
"""
import unicodedata


DOCUMENT_CODE = "M-3-WI-QA-019"
VERSION = "A17"
ISSUED_ON = "2025-06-20"
SHA256 = "8056bdc5c1062305e76f0debae39fd8f7b6d828040d6783bfa930aca079e224e"
ANCHOR = f"{DOCUMENT_CODE} {VERSION}《物料环保认证规范》，{ISSUED_ON} 发行，第8–9页表一，材料申报及人工核对见第8–22页。"

_ALIASES = {
    "metal":"金属", "金属材料":"金属", "stainless":"不锈钢", "solder":"焊料",
    "plastic":"塑胶", "塑料":"塑胶", "pvc":"塑胶", "聚氯乙烯":"塑胶", "rubber":"橡胶",
    "paper":"纸类", "纸":"纸类", "纸材":"纸类", "wood":"木材", "glue":"胶水",
    "adhesive":"胶粘剂", "foam":"泡棉", "glass":"玻璃", "ceramic":"陶瓷",
    "glass-ceramic":"玻璃陶瓷", "metal plating":"表面金属镀层", "金属镀层":"表面金属镀层",
    "leather":"皮革", "lead-free solder":"无铅焊料",
}
_GLASS = ("玻璃", "陶瓷", "玻璃陶瓷")
_ORDINARY_OTHER = (*_GLASS, "纸类", "木材", "胶水", "胶粘剂", "泡棉", "皮革")
_POLYMERS = ("塑胶", "橡胶", "油漆油墨", "塑胶/油墨等")
_METALS = ("金属", "不锈钢", "焊料", "焊锡", "无铅焊料")
_PLATING = "表面金属镀层"
_KNOWN = (*_ORDINARY_OTHER, *_POLYMERS, *_METALS, _PLATING)

_COMMON_REVIEW = (
    "第6、8–9、17–18页：按实际使用位置核实是否为包装、电池、金属镀层或皮肤可接触部件。"
    "包装须核实 Cd、Cr6+、Hg、Pb 合计 80 ppm、附录一所列及其他适用邻苯合计 100 ppm，以及包装禁用 PFAS；"
    "电池须核实 Cd 20、Hg 5、Pb 100 ppm。记录用途及对应报告，不能仅凭材质排除这些要求。",
    "第7–9、18、22页：核对表一的适用范围及书面客户要求。Pb 在焊锡和金属为 500 ppm、在塑料、橡胶、涂料、墨水和涂层为 90 ppm；"
    "Cd 在无铅焊料、塑料、橡胶、涂料、墨水和涂层为 20 ppm，其他材料为 70 ppm。注明 H01/H02 等客户条款的适用依据。",
    "第8–14页表一：按用途核查全部适用限用及禁用项目。PBB、PBDE 的表列值各 100 ppm，"
    "六溴联苯和十溴二苯醚另有禁用要求，指定五类 PBDE 合计 10 ppm。四项 RoHS 邻苯的表列值各 300 ppm；"
    "表一与附录一中的 DBP、BBP 的 CAS 记载不一致，须对照报告的物质名称与编号。记录适用依据和证据页。",
    "第14–18页：另有书面无卤要求时核对 Cl 700 ppm、Br 700 ppm、二者合计 1050 ppm。"
    "核实 REACH 资料，SVHC 超过 0.1% 需申报并经批准；氟元素达到 50 mg/kg 时申报具体含氟物质。"
    "涉及豁免时核对 RoHS 或车载 ELV 条款、期限、变更计划及适用批准。",
    "第17–22页：核对材料类别应交的报告或声明、必要的镍释放、PAHs、VOC 等专项资料。"
    "MCD 和测试报告应对应本供应商、实际均质样品及最终物理形态。核实第三方实验室 ISO/IEC 17025 认可、"
    "RoHS 报告一年有效、原件可追溯；对 ND 核实方法检出限，对 NA 记录不适用依据。",
)


def _key(category):
    name = unicodedata.normalize("NFKC", category or "").strip().casefold()
    return _ALIASES.get(name, name)


def is_metal_plating(category):
    return _key(category)==_PLATING


def review_requirements(category):
    """Human review prompts for this revision; the caller stores the review decision."""
    key = _key(category)
    prompts = list(_COMMON_REVIEW)
    if key in _GLASS:
        prompts.insert(0, "第18页表格：玻璃、陶瓷须核对 RoHS 十项并取得 REACH 资料。")
    elif key == _PLATING:
        prompts.insert(0, "第8页表一第2项：金属镀层六价铬须核对 0.1 µg/cm²（阴性）和原件方法；不能换算为 ppm。")
    elif key not in _KNOWN:
        prompts.insert(0, "当前类别不足以确定 A17 限值；请补充均质材料类别、实际用途和适用条款，必要时修正类别后重新审核。")
    return prompts


def company_standard():
    """Return an independent payload for the existing versioned standard publisher."""
    rules = []

    def add(scope, application, materials, substances, ppm, row, *, page=8, manual=False):
        rules.append({"scope": scope, "path": "test", "substances": list(substances),
                      "op": "<=", "ppm": ppm, "reference": f"{DOCUMENT_CODE} {VERSION} 第{page}页表一第{row}项",
                      "application": application, "materials": list(materials), "manual": manual})

    # Explicit use takes precedence over "all other materials"; raw class never
    # decides whether a piece of paper, plastic or metal counts as packaging.
    add("包装 · 四种重金属合计", "包装", (), ("Cd", "Cr6+", "Hg", "Pb"), 80, "1–4")
    for substance, limit, row in (("Cd",20,1), ("Hg",5,3), ("Pb",100,4)):
        add("电池", "电池", (), (substance,), limit, row)
    add("普通 · 其他材料（镉）", "普通", (*_ORDINARY_OTHER,"金属","不锈钢"), ("Cd",), 70, 1)
    add("普通 · 皮革", "普通", ("皮革",), ("Cr6+",), 3, 2)
    add("普通 · 非皮革、非金属镀层", "普通", tuple(m for m in _KNOWN if m not in ("皮革",_PLATING)),
        ("Cr6+",), 700, 2)
    add("普通 · 其他材料（汞）", "普通", _KNOWN, ("Hg",), 100, 3)
    add("普通 · 其他材料（铅）", "普通", _ORDINARY_OTHER, ("Pb",), 700, 4)

    # Preserve the text and authority for conditional H02 rows. The actual
    # customer applicability is checked against the written requirement (§3.10,
    # §4.6, §7.2); the base material or customer's free-text name cannot prove it.
    add("H02 · 无铅焊料、塑料、橡胶、涂料、墨水、涂层", "普通", ("无铅焊料",*_POLYMERS),
        ("Cd",), 20, 1, manual=True)
    add("H02 · 焊锡、金属", "普通", _METALS, ("Pb",), 500, 4, manual=True)
    add("H02 · 塑料、橡胶、涂料、墨水、涂层", "普通", _POLYMERS, ("Pb",), 90, 4, manual=True)
    for substance, limit, row, page in (("PBB",100,5,8), ("PBDE",100,6,8), ("DEHP",300,7,9),
                                        ("DBP",300,8,9), ("BBP",300,9,9), ("DIBP",300,10,9)):
        add("核对 H02 适用范围及组分", "全部", (), (substance,), limit, row, page=page, manual=True)
    return {"customer": "公司", "version": VERSION, "anchor": ANCHOR, "rules": rules}


def in_product_scope(rule):
    """Filter company assessments without changing the signed A17/A18 publications.

    The product line has no leather applications. Keep every shared rule, including
    packaging and the other materials' chromium limits, even for unclassified input.
    """
    return rule.get("materials") != ["皮革"]


def applies_to(rule, category, application):
    """Match an A17 rule only; keep existing customer and other-version logic separate."""
    if application not in ("普通", "包装", "电池") or rule.get("manual") or not in_product_scope(rule):
        return False
    if rule.get("application") not in (application, "全部"):
        return False
    materials = rule.get("materials")
    return isinstance(materials, list) and (not materials or _key(category) in materials)
