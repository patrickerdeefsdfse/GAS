"""Reviewing MSDS is local, role restricted and separate from certification."""
import base64
import hashlib
from contextlib import closing
from unittest.mock import patch

from core import connect, one
import test_packet
from test_workflows import MATERIAL, WorkbenchCase


class MsdsRoutesTest(WorkbenchCase):
    def test_current_original_only_and_confirmation_does_not_publish(self):
        packet = test_packet.PacketTests.packet(self)
        self.act("material_packet", packet, "vendor")
        original = next(row for row in packet["reports"] if row["kind"] == "MSDS")
        digest = hashlib.sha256(base64.b64decode(original["data"])).hexdigest()
        archive = self.get("/api/material", {"material": MATERIAL}).get_json()
        report = next(row for row in archive["reports"] if row["kind"] == "MSDS")
        rohs = next(row for row in archive["reports"] if row["kind"] == "TEST")
        route = "/api/msds-review/" + str(report["id"])
        confirm = route + "/acknowledge"
        self.post(route, {}, "vendor", 403)
        self.post(confirm, {}, "vendor", 403)
        self.post("/api/msds-review/" + str(rohs["id"]), {}, status=400)
        self.post(confirm, {"review_token": "a"*64}, status=400)
        self.post(confirm, {"review_token": "坏"*64}, status=400)
        with patch("msds_review.review_msds", return_value={"source_sha":digest, "records":[]}) as analyze:
            self.assertNotIn("review_token", self.post(route, {}).get_json())
            analyze.return_value = {"source_sha":digest, "records":[{"name":"QA fixture"}]}
            result = self.post(route, {}).get_json()
            self.assertFalse(result["acknowledged"])
            token = result["review_token"]
            for _ in range(2):
                self.assertTrue(self.post(confirm, {"review_token": token}).get_json()["acknowledged"])
            self.assertTrue(self.post(route, {}).get_json()["acknowledged"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select state from material where id=?", MATERIAL)["state"], "REVIEW")
            self.assertEqual(one(db, "select count(*) as n from msds_review_ack")["n"], 1)
            self.assertEqual(one(db, "select count(*) as n from audit where action=?", "已核对 MSDS 原件")["n"], 1)
