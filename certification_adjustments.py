"""Explicit one-file corrections. Never infer an item from a description or another supplier."""
from hashlib import sha256


# Approved correction on line 125 of the 2026-12-28 list. Bind both the entire
# original file and the parsed line, item, distributor, brand and model.
_CORRECTIONS = {
    "bc8cc63425c00f429910ce21a86c8057e3dfe8d1298c5c2d8a2760ca74f7063c": {
        125: ("a3ce70540b0b82938585149b5f9ade902ec3276a1e9765aae1479c0eca22097e", "A21050008")
    }
}


def corrected_item(digest, row):
    expected = _CORRECTIONS.get(digest, {}).get(row["line"])
    if expected:
        key = "|".join(str(row[k]) for k in ("line", "item", "supplier", "brand", "mpn"))
        if sha256(key.encode()).hexdigest() == expected[0]:
            return expected[1]
    return row["item"]
