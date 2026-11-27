import unittest
from datetime import date, timedelta

from reports import effective_expiry, max_expiry
import test_packet
from test_workflows import WorkbenchCase


class ReportTermTests(unittest.TestCase):
    def test_laboratory_reports_have_an_inclusive_year(self):
        for kind in ("TEST", "HALOGEN", "REACH"):
            with self.subTest(kind=kind):
                self.assertEqual(max_expiry(kind, "2025-12-25"), "2026-12-24")
                self.assertEqual(max_expiry(kind, "2024-02-29"), "2025-02-28")
                self.assertEqual(max_expiry(kind, "2023-03-01"), "2024-02-29")
                self.assertEqual(effective_expiry({"kind":kind, "issued":"2025-12-25",
                                                  "expires":"2026-03-03"}), "2026-03-03")
        self.assertEqual(max_expiry("MSDS", "2024-02-29"), "2029-02-28")


class SubmissionTermTests(WorkbenchCase):
    def test_expired_optional_report_rejected_without_creating_packet(self):
        packet = test_packet.PacketTests.packet(self)
        prior = packet["reports"][-1]
        expired = {**prior, "kind":"HALOGEN", "number":"EXPIRED-HALOGEN", "values":{},
                   "issued":(date.today()-timedelta(days=500)).isoformat(), "expires":None}
        packet["reports"].append(expired)
        self.act("material_packet", packet, "vendor", 400)
        self.assertFalse(test_packet.PacketTests.archive(self)["reports"])
        expired.update(issued=date.today().isoformat(), conclusion="Pass")
        self.assertEqual(self.act("material_packet", packet, "vendor")["state"], "REVIEW")
        result = next(r for r in test_packet.PacketTests.archive(self)["reports"] if r["kind"]=="HALOGEN")
        self.assertEqual(result["effective_expires"], max_expiry("HALOGEN", expired["issued"]))
        self.assertEqual(result["conclusion"], "Pass")
