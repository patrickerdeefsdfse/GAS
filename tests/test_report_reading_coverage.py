import json
from contextlib import closing
from unittest.mock import patch

from core import connect
from monitoring import report_reading_coverage
from reports import ROHS_KEYS
from supplemental_results import KEYS
from test_workflows import WorkbenchCase


class ReportReadingCoverageTests(WorkbenchCase):
    url = "/api/monitoring/ai-usage?view=report-coverage"

    def save(self, db, kind="TEST", issuer="SGS", readings=None, sample="", **extra):
        evidence = db.execute("insert into evidence(kind,sha) values(?,'test-digest')", (kind,)).lastrowid
        if sample:
            db.execute("insert into evidence_sample(evidence_id,sample) values(?,?)", (evidence, sample))
        summary = dict(kind=kind, source_sha="test-digest", sample=sample, fields={"issuer": {"value": issuer}})
        if readings is not None:
            summary["readings"] = readings
        summary.update(extra)
        db.execute("""insert into supplier_report_reading(evidence_id,summary_json,supplier_note)
                      values(?,?,'private-note')""", (evidence, json.dumps(summary)))
        return evidence

    def test_coverage_counts_saved_selected_samples_and_never_exposes_report_text(self):
        self.get(self.url, user="vendor", status=403)
        self.assertEqual(self.get(self.url).get_json()["groups"], [])
        panel = [dict(key=k, value="ND", unit="mg/kg", sample="A") for k in ROHS_KEYS]
        panel[0].update(value=0)
        panel[3].update(value="Negative", unit="µg/cm²")
        with closing(connect(self.database)) as db, db:
            self.save(db, sample="A", readings=panel)
            self.save(db, issuer="通标", sample="A", readings=panel + [panel[0]])
            self.save(db, sample="B", readings=panel)
            self.save(db, issuer="cti lab", readings=[
                dict(key="Pb", value="NA", unit="ppm"), dict(key="Cd", value=1, unit="ppm", issue="conflict"),
                dict(key="Hg", value=False, unit="ppm"), dict(key="BBP", value=-1, unit="ppm"),
                dict(key="DBP", value="ND", unit="ppm"), dict(key="DEHP", value=10, unit="?")],
                preliminary={"reasons": [dict(key="DBP", reason="unverified_bound")]})
            self.save(db, issuer="华测", readings=panel, sample="A", source_sha="different")
            self.save(db, "HALOGEN", "private-lab", [dict(key="Cl", value=0, unit="ppm")])
            self.save(db, "HALOGEN", "private-lab", readings_by_sample={"A": panel})
            self.save(db, "REACH", "SGS", [dict(key=next(iter(KEYS["REACH"])), value="ND", unit="ppm")])
            manual = self.save(db, "REACH", "")
            db.execute("insert into report_metadata(evidence_id,issuer,conclusion) values(?,'华测','')", (manual,))
            # An uploaded document without a saved reading is outside this snapshot.
            db.execute("insert into evidence(kind,sha) values('TEST','private-sha')")
        data = self.get(self.url).get_json()
        self.assertFalse(data["truncated"])
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn("digest", json.dumps(data))
        self.assertEqual({(g["kind"], g["issuer_group"]): (g["saved"], g["without_readings"], g["rohs_complete"])
                          for g in data["groups"]}, {
            # The stale digest invalidates both the issuer and the readings in that summary.
            ("TEST", "SGS"): (3, 1, 1), ("TEST", "CTI"): (1, 1, 0), ("TEST", "OTHER"): (1, 1, 0),
            ("HALOGEN", "OTHER"): (2, 1, None),
            ("REACH", "SGS"): (1, 0, None), ("REACH", "CTI"): (1, 1, None)})

    def test_snapshot_limits_and_damaged_legacy_data(self):
        with closing(connect(self.database)) as db, db:
            self.save(db, issuer="SGS")
            damaged = self.save(db, issuer="CTI")
            db.execute("update supplier_report_reading set summary_json='{' where evidence_id=?", (damaged,))
            for option in ("_REPORT_LIMIT", "_SUMMARY_CHAR_LIMIT"):
                with self.subTest(option=option), patch("monitoring." + option, 1):
                    data = report_reading_coverage(db)
                    self.assertTrue(data["truncated"])
                    self.assertEqual(data["groups"], [dict(kind="TEST", issuer_group="OTHER", saved=1,
                                                          without_readings=1, rohs_complete=0)])
