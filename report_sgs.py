"""Read uniquely identified results from the SGS RoHS table layout."""

import re
import unicodedata


_HEADING_PREFIX = r"Test Item\(s\)\s+(?:Limit\s+)?Unit\(s\)\s+MDL"
_HEADING = re.compile(rf"{_HEADING_PREFIX}\s+(A\d+(?:\s+A\d+)*)", re.I)
_NUMBER = r"\d+(?:\.\d+)?"
_LIMIT = re.compile(rf"(?:{_NUMBER}|[-–—])")


def has_sgs_table_heading(text):
    return re.search(_HEADING_PREFIX, text, flags=re.I) is not None


def sgs_table(layout, *, include_units=False):
    rows, specimens = [], set()
    specimen = None
    has_limit = False
    ambiguous = False
    for raw in unicodedata.normalize("NFKC", layout).splitlines():
        line = raw.strip()
        if line.lower().startswith("test item(s)"):
            specimen = None
            heading = _HEADING.fullmatch(line)
            if heading:
                has_limit = bool(re.search(r"\bLimit\b",line,re.I))
                names = heading[1].upper().split()
                specimens.update(names)
                if len(names) == 1:
                    specimen = names[0]
                else:
                    ambiguous = True
            elif has_sgs_table_heading(line):
                ambiguous = True
            continue
        if not specimen:
            continue
        columns = re.split(r"\s{2,}", line)
        if len(columns) != (5 if has_limit else 4):
            # On continued pages a congener abbreviation can wrap below its row.
            if line and not re.fullmatch(r"\([A-Za-z][A-Za-z0-9-]*\)", line):
                specimen = None
            continue
        if has_limit:
            label, limit, unit, mdl, value = columns
        else:
            label, unit, mdl, value = columns
            limit = "-"
        if not (_LIMIT.fullmatch(limit) and _LIMIT.fullmatch(mdl)):
            specimen = None
            continue
        parsed = None
        if re.fullmatch(r"(?:mg\s*/\s*kg|ppm)", unit, re.I):
            if value=="--":
                parsed = "NA"
            elif value.upper() in ("ND", "NA"):
                parsed = value.upper()
            elif re.fullmatch(_NUMBER, value) and float(value) <= 1_000_000:
                parsed = float(value)
        row = (label, parsed, specimen)
        rows.append((*row, unit, value) if include_units else row)
    return rows, specimens, ambiguous
