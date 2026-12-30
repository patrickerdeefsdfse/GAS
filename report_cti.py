"""Read the CTI layout with one result column and explicit mass units."""

import re


_SYMBOL_BYTES = {0xF000 + low: low for low in range(0x20, 0x100)}
_COLUMNS = re.compile(r"\s{2,}")
_HEADER = ["tested item(s)", "result", "mdl", "limit"]
_HEADING = re.compile(
    r"limit\s*mdl\s*(?:result\s*)+tested item\(s\)|tested item\(s\)\s+(?:result\s+)+mdl\s+limit",
    re.IGNORECASE,
)
_SPECIMEN = re.compile(r"[0-9]{3}")
_MASS = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(?:mg\s*/\s*kg|ppm)", re.IGNORECASE)
_LABELS = {
    "lead (pb)": "Pb",
    "cadmium (cd)": "Cd",
    "mercury (hg)": "Hg",
    "hexavalent chromium (cr(vi))": "Cr6+",
    "polybrominated biphenyls (pbbs)": "PBB",
    "polybrominated diphenyl ethers (pbdes)": "PBDE",
    "dibutyl phthalate (dbp)": "DBP",
    "butyl benzyl phthalate (bbp)": "BBP",
    "di-(2-ethylhexyl) phthalate (dehp)": "DEHP",
    "diisobutyl phthalate (dibp)": "DIBP",
}


def _mass_result(result, detection_limit, limit):
    # A surface-method detection limit cannot support a mass-based value or ND.
    if not _MASS.fullmatch(detection_limit) or not _MASS.fullmatch(limit):
        return None
    if result=="--":
        return "NA"
    marker = result.replace(".", "").upper()
    if marker in ("ND", "NA"):
        return marker
    match = _MASS.fullmatch(result)
    if match and float(match[1]) <= 1_000_000:
        return float(match[1])
    return None


def has_cti_table_heading(text):
    """Check the plain extraction, which can reorder headings right to left."""
    return bool(_HEADING.search(text.translate(_SYMBOL_BYTES)))


def cti_table(layout, *, include_units=False):
    """Return (rows, specimen_ids, ambiguous) for recognized CTI tables."""
    rows = []
    specimen_ids = set()
    ambiguous = False
    result_column = None
    specimen = None
    # Some CTI layouts use an embedded Symbol font with Latin-1 glyph codes.
    # Recovery stays local to this table detector; it cannot enable generic reads.
    for line in layout.translate(_SYMBOL_BYTES).splitlines():
        if not line.strip():
            continue
        cells = _COLUMNS.split(line.strip())
        names = [cell.casefold() for cell in cells]
        if names[0] == _HEADER[0]:
            ambiguous |= result_column is not None
            result_column = None
            specimen = None
            if names == _HEADER:
                result_column = line.index(cells[1])
            elif "result" in names and "mdl" in names and "limit" in names:
                ambiguous = True
            continue
        if result_column is not None:
            offset = len(line) - len(line.lstrip())
            if len(cells) == 1 and _SPECIMEN.fullmatch(cells[0]) and abs(offset - result_column) <= 8:
                specimen = cells[0]
                specimen_ids.add(specimen)
            else:
                ambiguous = True
            result_column = None
            continue
        if names[0] == "sample/part description" or names[0].startswith("remark:"):
            specimen = None
        key = _LABELS.get(names[0])
        if not specimen or not key or len(cells) == 1:
            continue
        value = _mass_result(*cells[1:]) if len(cells) == 4 else None
        row = (key, value, specimen)
        if include_units:
            raw = cells[1] if len(cells) == 4 else None
            mass = re.search(r"mg\s*/\s*kg|ppm", raw or "", re.I)
            surface = (re.fullmatch(r"\d+(?:\.\d+)?\s*([μµu]g\s*/\s*cm(?:²|\^?2))(?:\s*\(LOQ\))?",cells[2],re.I)
                       if key=="Cr6+" and len(cells)==4 else None)
            row += (surface[1] if surface and not mass else mass[0] if mass else None, raw)
        rows.append(row)
    return rows, specimen_ids, ambiguous or result_column is not None


def cti_rows(layout):
    """Return (key, result, specimen) only inside unambiguous CTI tables."""
    rows, _, ambiguous = cti_table(layout)
    return [] if ambiguous else rows
