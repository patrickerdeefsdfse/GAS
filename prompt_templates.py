"""Role-specific instructions from the approved report templates."""
import re
from functools import lru_cache
from pathlib import Path

PROMPTS = Path(__file__).with_name("prompts")
SUPPLIER_VERSION = "V1.5"
ENGINEER_VERSION = "V1.4"


@lru_cache(maxsize=2)
def _system_section(filename):
    source = (PROMPTS / filename).read_text(encoding="utf-8-sig")
    match = re.search(
        r"^## [^\n]*系统提示词（SYSTEM[^\n]*\n\s*```text\n(.*?)^```\s*$",
        source, re.MULTILINE | re.DOTALL,
    )
    if not match:
        raise ValueError(f"Missing SYSTEM section in {filename}")
    return match.group(1).strip()


def _hard_rules(section, numbers):
    part = re.search(r"^【[^\n]*硬规则[^\n]*】\n(.*?)(?:^【|\Z)",
                     section, re.MULTILINE | re.DOTALL)
    if not part:
        raise ValueError("Missing numbered report rules")
    rules = {int(n): text for n, text in re.findall(r"^(\d+)\. (.+)$", part[1], re.MULTILINE)}
    return "\n".join(rules[n] for n in numbers)


_READINGS = (
    "RoHS 原文明示 ND、N.D.、Not Detected 或未检出，表示在该检测条件下未检出，单项符合。"
    "仅六价铬 Cr6+ 的定性结果 Negative 或阴性同样符合。保留原始读数，不写成零。"
    "NA、未测、空白、无法辨认和带比较符的数值分别记录。缺页不能补成 ND 或 NA。"
)


def supplier_report_guidance(kind):
    section = _system_section("supplier-report-v1.5.md")
    # Each call reads a page with its own response schema. Full-form examples
    # and batch decision instructions do not belong in that page's evidence.
    rules = [1, 2, 3, 4, 6, 11, 13, 19, 35, 36]
    if kind == "REACH":
        rules.extend([21, 22])
    return "\n".join((
        f"供应商报告识别与填报提示词模板 {SUPPLIER_VERSION}",
        _hard_rules(section, rules), _READINGS,
        "按当前请求指定的报告类型、页码和 JSON 字段返回可见原文。"
        "多样品结果按各自的行、列保留；不得拼接不同样品或擅选最高值。"
        "只提取本次表单支持的数据；有效期、规范判断和用户已有值由系统处理。",
    ))


def engineer_report_guidance(kind=None):
    section = _system_section("engineer-report-v1.4.md")
    checks = re.findall(r"^第[一二三四五六]关｜(.+)$", section, re.MULTILINE)
    if len(checks) != 6:
        raise ValueError("Engineer report template must specify the six review checks")
    return "\n".join((
        f"麦格米特环保工程师审核供应商报告提示词模板 {ENGINEER_VERSION}",
        "审核项目：" + "、".join(checks),
        _hard_rules(section, [1, 2, 6, 8, 9, 10, 13, 16, 19, 22, 30, 37, 41]),
        _READINGS,
        "仅使用本次请求所给事实；未提供的检测值、报告内容或机构核验结果不能推断。"
        "按当前请求规定的字段给出辅助意见，保留系统判定和工程师签核。",
    ))
