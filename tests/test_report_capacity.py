import unittest
from unittest.mock import Mock, patch

from report_capacity import ReportCapacity


class CapacityTests(unittest.TestCase):
    def test_tenant_minute_limit_does_not_block_polling_or_other_companies(self):
        capacity=ReportCapacity()
        user=dict(role="supplier",supplier="QA-A",name="A")
        with patch("report_capacity.time.monotonic",return_value=1) as clock:
            for _ in range(capacity.MINUTE["report_identity"]):
                self.assertTrue(capacity.allow("report_identity",user))
            self.assertFalse(capacity.allow("report_identity",{**user,"name":"B"}))
            self.assertTrue(capacity.allow("report_identity",{**user,"supplier":"QA-B"}))
            self.assertTrue(capacity.allow("report_job",user))
            clock.return_value=61
            self.assertTrue(capacity.allow("report_identity",user))

    def test_advice_reused_only_with_same_evidence_and_actor(self):
        capacity=ReportCapacity()
        generate=Mock(return_value={"checks":["A"]})
        for actor,basis,page in [("A","x",1),("A","x",1),("B","x",1),("A","y",1),("A","x",2)]:
            capacity.advice(actor,basis,{"page":page},generate)
        self.assertEqual(generate.call_count,4)
