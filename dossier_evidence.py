"""Resolve report fields for a material revision selected by the product dossier."""

from core import latest, rows


def dossier_reports(db, material, revision):
    """Keep the workbook and original attachments on the same evidence records."""
    reports = latest(db, material, revision)
    rohs = reports.get("TEST")
    if rohs:
        # A PDF can cover several samples. Use the selected evidence ID and its
        # recorded clause text, never the file hash, report number or live catalog.
        claims = rows(db, """select substance,code,description from evidence_exemption
                             where evidence_id=? order by substance""", rohs["id"])
        if claims:
            rohs["exemption_clauses"] = "\n".join(
                f"{claim['substance']} {claim['code']} {claim['description']}".strip()
                for claim in claims
            )
    return reports
