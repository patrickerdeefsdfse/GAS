"""Read document dates from SDS text or a labelled image transcription.

Revision and preparation dates can help the supplier find the right page.
They are never evidence of an effective date on their own.
"""
from datetime import date, datetime
import re
from unicodedata import normalize
from zoneinfo import ZoneInfo

from report_cti import _SYMBOL_BYTES


_KINDS = {
    "effective": r"effective\s*date|date\s*effective|date\s*of\s*effect|valid\s*from|生效日(?:期)?|实施日期|實施日期|有效期自",
    "issue": (r"date\s*(?:of\s*(?:issue|issuance|publication|release|report)|issued)|"
              r"(?:issue|issued|issuance|publication|release|report)\s*date|issued\s*on|"
              r"签发日期|簽發日期|出具日期|报告日期|報告日期|发[布行]日期|發[布行]日期|颁布日期"),
    "revision": (r"(?:revision|revised|revise|update|last\s*revision)\s*date|date\s*of\s*(?:revision|update)|"
                 r"修[订訂定改](?:版)?日期|更新日期|改版日期"),
    "preparation": (r"date\s*(?:of\s*preparation|prepared|form\s*completed)|(?:preparation|prepared|creation)\s*date|"
                    r"prepared\s*on|制表日期|製表日期|编[制写]日期|編[製寫]日期|填[表写]日期|制定日期"),
}
_LABEL = re.compile("|".join(f"(?P<{kind}>{pattern})" for kind, pattern in _KINDS.items()), re.I)
_FORMER = re.compile(r"(?:previous|prior|old|first|initial|superseded|original|replaces|旧|舊|原|首次|前次|上次|上版|上一版)\s*$", re.I)
_MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
_STAMP = re.compile(
    r"(?P<ymd>\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}(?:\s*日)?)|"
    r"(?P<short>\d{1,2}\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{4})|"
    rf"(?P<english>{_MONTH}[ -]+\d{{1,2}},?[ -]+\d{{4}}|\d{{1,2}}[ -]+{_MONTH},?[ -]+\d{{4}})", re.I)
_ZONE = ZoneInfo("Asia/Shanghai")


def _clean(text):
    value = normalize("NFKC", text.translate(_SYMBOL_BYTES)).strip()
    return re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", value)


def _value(match):
    try:
        if match.lastgroup == "english":
            raw = re.sub(r"\s+", " ", re.sub(r"[,\.]", "", match[0]).replace("-", " "))
            for fmt in ("%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y"):
                try:
                    return datetime.strptime(raw, fmt).date()
                except ValueError:
                    pass
            return None
        a,b,c = map(int, re.findall(r"\d+", match[0]))
        if match.lastgroup == "ymd":
            return date(a,b,c)
        # Both US and European formats occur. Do not guess which month is meant.
        if a > 12 or a == b:
            return date(c,b,a)
        if b > 12:
            return date(c,a,b)
    except ValueError:
        return None


def _field(label, raw, page, today):
    stamp = _STAMP.fullmatch(raw.rstrip(".。"))
    value = _value(stamp) if stamp else None
    if not value or value > today:
        return None
    return dict(value=value.isoformat(), raw=stamp[0], label=label[0], basis=label.lastgroup, page=page)


def transcribed_date(label, raw, page):
    """Vision must provide the exact label as well as the date."""
    label = _LABEL.fullmatch(_clean(label).strip(" :"))
    if label and (field := _field(label, _clean(raw), page, datetime.now(_ZONE).date())):
        return {"issued" if label.lastgroup in ("effective","issue") else "date_candidate": field}
    return {}


def read_dates(pages):
    """Prefer explicit effective dates. Never pick one of conflicting dates."""
    today = datetime.now(_ZONE).date()
    matches = {kind:{} for kind in _KINDS}
    for page,_,layout in pages:
        lines = [_clean(line) for line in layout.splitlines() if line.strip()]
        for index,line in enumerate(lines):
            for label in _LABEL.finditer(line):
                prefix = line[:label.start()]
                if prefix and (not re.search(r"\s{2}$|[|;·•●■、]\s*$", prefix) or _FORMER.search(prefix)):
                    continue
                tail = line[label.end():]
                if tail and not re.match(r"[\s:·•]", tail):
                    continue
                tail = tail.lstrip(" \t:·•")
                if not tail and index+1 < len(lines):
                    tail = lines[index+1]
                stamp = _STAMP.match(tail)
                if not stamp or re.match(r"[\w/-]|\.\d", tail[stamp.end():]):
                    continue
                field = _field(label, stamp[0], page, today)
                # An unreadable or ambiguous explicit date also prevents falling
                # back to a potentially different date in the same document.
                matches[label.lastgroup].setdefault(field["value"] if field else None, field)
    for kind, options in matches.items():
        if options:
            if len(options) != 1 or None in options:
                return {"msds_date_conflict": True}
            name = "issued" if kind in ("effective","issue") else "date_candidate"
            return {name:next(iter(options.values()))}
    return {}
