"""Report references in an item export must stay tied to the selected evidence."""
from contextlib import closing

from core import connect, initialize
from dossier_evidence import dossier_reports
from test_workflows import DatabaseCase


class DossierEvidenceTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        self.db.execute("insert into material(id,state,revision) values('A','DRAFT',2),('B','PUBLISHED',1)")

    def report(self, kind, number, issued="2026-01-02", *, material="A", revision=1):
        return self.db.execute(
            """insert into evidence(material,revision,kind,number,issued,filename,sha,values_json)
               values(?,?,?,?,?,'shared.pdf','same-pdf','{}')""",
            (material, revision, kind, number, issued),
        ).lastrowid

    def test_each_kind_uses_the_same_revision_and_latest_issue_date_then_id(self):
        for kind in ("TEST", "MSDS", "REACH", "HALOGEN"):
            self.report(kind, "initial")
            self.report(kind, kind + "-002")
            self.report(kind, "older", "2025-12-01")
            self.report(kind, "unpublished", "2026-02-01", revision=2)
        reports = dossier_reports(self.db, "A", 1)
        self.assertEqual(set(reports), {"TEST", "MSDS", "REACH", "HALOGEN"})
        for kind, report in reports.items():
            self.assertEqual((report["number"], report["issued"]), (kind + "-002", "2026-01-02"))

    def test_shared_pdf_report_number_and_other_samples_do_not_mix_clauses(self):
        selected = self.report("TEST", "0000123")
        self.db.execute("insert into evidence_sample values(?,'01')", (selected,))
        self.db.execute("insert into evidence_exemption values(?,'Pb','6(c)','铜合金')", (selected,))
        self.db.execute("insert into evidence_exemption values(?,'Cd','8(b)','电触点')", (selected,))
        for eid in (self.report("TEST", "0000123", material="B"),
                    self.report("TEST", "0000123", revision=2),
                    self.report("TEST", "previous", "2025-08-02")):
            self.db.execute("insert into evidence_sample values(?,'02')", (eid,))
            self.db.execute("insert into evidence_exemption values(?,'Pb','other','其他样品')", (eid,))
        report = dossier_reports(self.db, "A", 1)["TEST"]
        self.assertEqual(report["id"], selected)
        self.assertEqual(report["exemption_clauses"], "Cd 8(b) 电触点\nPb 6(c) 铜合金")

    def test_missing_reports_and_exemptions_stay_blank(self):
        old = self.report("TEST", "old")
        self.db.execute("insert into evidence_exemption values(?,'Pb','6(c)','铜合金')", (old,))
        self.report("TEST", "new", "2026-04-01")
        self.report("REACH", "draft", revision=2)
        reports = dossier_reports(self.db, "A", 1)
        self.assertEqual(set(reports), {"TEST"})
        self.assertIsNone(reports["TEST"].get("exemption_clauses"))
        self.assertEqual(dossier_reports(self.db, "B", 1), {})
