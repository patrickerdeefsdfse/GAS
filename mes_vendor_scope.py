"""Keep the formal vendor directory consistent for distributor operations."""
import re

_PERSON = re.compile(r"[一-鿿]{2,4}(?:[0-9]+|[（(][一-鿿]{1,4}[）)])?")
_BUSINESS = re.compile(r"公司|厂|店|商行|集团|中心|银行|商贸|科技|电子|电器|五金|电气|材料|实业|合作社|门市|经营部|事务所|研究院|工作室")


def formal_vendor(code, name):
    """Call only with the enabled master, retaining significant leading zeros."""
    code, name = str(code or "").strip(), str(name or "").strip()
    if not code or not name or code.upper().startswith(("31", "QA-")):
        return False
    if code.startswith("9") and code != "902762":
        return False
    return not (code.startswith("00") and _PERSON.fullmatch(name) and not _BUSINESS.search(name))
