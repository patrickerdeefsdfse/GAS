"""Archived distributor applications can arrive without a SyncPartSupplierRel."""
import json
from contextlib import closing
from datetime import date
from unittest.mock import patch

import erp_account_dispatch as gate
import erp_flow_retry as retry
import test_erp_flow_retry as fixture
from core import connect, initialize, one, rows
from erp_legacy_source import LEGACY_IDENTITIES, MANUFACTURER_LABEL, MODEL_LABEL
from test_erp_flow_retry import AUTO
from test_erp_legacy_source import ITEM, MF, SOURCE, SUP
from test_workflows import DatabaseCase


class SyncFlowDistributionTests(DatabaseCase):
    send = fixture.FlowRetryTests.send
    detail = fixture.FlowRetryTests.detail
    count = fixture.FlowRetryTests.count

    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))

    def masters(self, suppliers=(SUP,), models=(MF,)):
        self.assertEqual(self.send("syncsupplier", "vendors", *suppliers), 1)
        self.assertEqual(self.send("syncpart", "part", ITEM), 1)
        self.assertEqual(self.send("syncpartmpnrel", "models", *models), 1)

    def references(self, kind):
        with self.db:
            records = rows(self.db, "select payload from erp_reference where kind=? order by record_key", kind)
            return [json.loads(r["payload"]) for r in records]

    def assert_no_distribution(self):
        self.assertFalse(self.references("sources"))
        self.assertFalse(self.references(LEGACY_IDENTITIES))
        for table in ("relation", "task", "notice", "erp_v2_cert_request"):
            self.assertEqual(self.count(table), 0, table)

    def test_five_distributors_share_canonical_model_and_retransmits_keep_each_task(self):
        # Each local ID except the last also happens to be another supplier's CODE.
        vendors = [dict(SUP, CODE=f"01000{i}", ID=f"01000{i+1}", NAME=f"合成分销商{i}") for i in range(5)]
        self.masters(suppliers=vendors)
        batch = [dict(AUTO, SUPPLIER=v["CODE"], MPN_MODEL_ID=v["ID"]) for v in vendors]
        self.assertEqual(self.send("syncflow", "batch", *batch), 1)
        first = self.detail("batch")["rows"]
        self.assertEqual([r["status"] for r in first], ["APPLIED"] * 5)
        self.assertEqual(self.send("syncflow", "batch", *batch), 1)
        corrected = [dict(r, MPN_MODEL_ID=MF["MPN_MODEL_ID"]) for r in batch]
        self.assertEqual(self.send("syncflow", "batch", *corrected), 1)
        replay = self.detail("batch")["rows"]
        self.assertEqual([r["status"] for r in replay], ["SKIPPED"] * 5)
        self.assertEqual([r["task_id"] for r in replay], [r["task_id"] for r in first])
        with self.db:
            raw = one(self.db, "select raw_payload from erp_legacy_message where kind='syncflow' order by id limit 1")
            self.assertEqual(json.loads(raw["raw_payload"])["REQUESTS"], batch)
            expected = [dict(item=ITEM["CODE"], supplier=v["CODE"], brand=MANUFACTURER_LABEL+MF["MPN_CODE"],
                             mpn=MF["MPN_MODEL_NAME"]+" · "+MODEL_LABEL+MF["MPN_MODEL_ID"]) for v in vendors]
            self.assertEqual(rows(self.db, """select item,supplier,brand,mpn from relation
                                              where active=1 order by supplier"""), expected)
            self.assertEqual(rows(self.db, "select item,supplier,brand,mpn from task order by supplier"), expected)
            self.assertEqual(rows(self.db, "select id from task order by supplier"), [{"id": r["task_id"]} for r in first])
        sources = self.references("sources")
        self.assertEqual({s["supplier"]: s["details"]["supplier_id"] for s in sources},
                         {v["CODE"]: v["ID"] for v in vendors})
        for source in sources:
            d = source["details"]
            self.assertEqual((d["item_id"], d["manufacturer_id"], d["model_id"], d["model_name"]),
                             (ITEM["ID"], MF["MPN_ID"], MF["MPN_MODEL_ID"], MF["MPN_MODEL_NAME"]))
        self.assertEqual([r["model_id"] for r in self.references(LEGACY_IDENTITIES)], [MF["MPN_MODEL_ID"]] * 5)
        self.assertEqual(self.count("erp_v2_cert_request"), 5)
        self.assertEqual(self.count("notice"), 5)

    def test_explicit_canonical_model_can_be_disabled_by_later_supplier_sync(self):
        self.masters()
        request = dict(AUTO, ID="job-1", MPN_MODEL_ID=MF["MPN_MODEL_ID"])
        self.assertEqual(self.send("syncflow", "canonical", request), 1)
        self.assertEqual(self.send("syncpartsupplierrel", "off", dict(SOURCE, SUPPLIER_STATUS="0")), 1)
        self.assertNotEqual(self.send("syncflow", "next", dict(AUTO, ID="job-2")), 1)
        self.assertEqual(rows(self.db, "select active from relation"), [{"active": 0}])
        self.assertEqual(self.count("task"), 1)
        self.assertEqual(self.count("erp_v2_cert_request"), 1)

    def test_account_gate_holds_automatic_but_manual_still_issues_immediately(self):
        other = dict(SUP, CODE="S-2", ID="00022")
        self.masters(suppliers=(SUP, other))
        gate.enable(self.db, date.today())
        manual = dict(AUTO, TYPE="0", SUPPLIER=other["CODE"], MPN_MODEL_ID=other["ID"])
        self.assertEqual(self.send("syncflow", "mixed", AUTO, manual), 1)
        self.assertEqual(gate.release(self.db), 0)
        with self.db:
            auto, direct = rows(self.db, "select supplier,reason,account_hold,issued,due from task order by supplier")
            self.assertEqual(auto, dict(supplier=SUP["CODE"], reason="ERP 自动发起物料认证",
                                       account_hold=1, issued=None, due=None))
            self.assertEqual((direct["supplier"], direct["reason"], direct["account_hold"]),
                             (other["CODE"], "ERP 手工发起物料认证", 0))
            self.assertTrue(direct["issued"] and direct["due"])
        self.assertEqual(self.count("notice"), 1)
        self.assertEqual(self.count("relation"), 2)

    def test_missing_or_conflicting_identity_never_creates_a_source(self):
        self.masters()
        for field, value in (("SUPPLIER", SUP["ID"]), ("PART_ID", ""), ("PART_ID", "wrong"),
                             ("MPN_ID", ""), ("MPN_ID", "wrong"), ("MPN", "wrong"),
                             ("MPN_MODEL", ""), ("MPN_MODEL", "M1-extra"), ("MPN_MODEL_ID", "")):
            with self.subTest(field=field, value=value):
                self.assertEqual(self.send("syncflow", field+"-"+value, {**AUTO, field: value}), 0)
        other = dict(MF, MPN_MODEL_ID="008", MPN_MODEL_NAME="M2")
        self.assertEqual(self.send("syncpartmpnrel", "other", other), 1)
        self.assertEqual(self.send("syncflow", "collision", dict(AUTO, MPN_MODEL_ID="008")), 0)
        self.assert_no_distribution()

    def test_inactive_supplier_cannot_gain_a_source(self):
        self.masters(suppliers=(dict(SUP, STATUS="0"),))
        self.assertNotEqual(self.send("syncflow", "inactive", AUTO), 1)
        self.assert_no_distribution()

    def test_disabled_or_ambiguous_master_cannot_authorize_a_source(self):
        self.masters(models=(dict(MF, MPN_ENABLE="0"),))
        self.assertEqual(self.send("syncflow", "disabled", AUTO), 0)
        self.assertEqual(self.send("syncpartmpnrel", "ambiguous", MF, dict(MF, MPN_MODEL_ID="008")), 1)
        self.assertEqual(self.send("syncflow", "ambiguous", AUTO), 0)
        self.assert_no_distribution()

    def test_disabled_source_is_never_reactivated_or_replaced(self):
        self.masters()
        self.assertEqual(self.send("syncpartsupplierrel", "off", dict(SOURCE, SUPPLIER_STATUS="0")), 1)
        original = self.references("sources")
        self.assertNotEqual(self.send("syncflow", "request", AUTO, dict(AUTO, TYPE="0")), 1)
        self.assertEqual(self.references("sources"), original)
        self.assertEqual(rows(self.db, "select active from relation"), [{"active": 0}])
        self.assertEqual(self.count("task"), 0)
        self.assertEqual(self.count("notice"), 0)

    def test_late_master_cannot_bypass_pending_stop_on_first_receipt_or_retry(self):
        retry.configure(self.db, True)
        self.assertEqual(self.send("syncflow", "early", AUTO), 0)
        self.assertEqual(self.send("syncpartsupplierrel", "stop", dict(SOURCE, SUPPLIER_STATUS="0")), 0)
        self.masters()
        self.assertIn("停用", self.detail("early")["rows"][0]["auto_retry_reason"])
        self.assertEqual(retry.run(self.db, apply=True)["manual"], 1)
        self.assertEqual(self.send("syncflow", "again", AUTO), 0)
        self.assert_no_distribution()
        self.assertEqual(self.send("syncpartsupplierrel", "stop", SOURCE), 1)
        self.assertEqual(self.send("syncflow", "again", AUTO), 1)
        self.assertEqual(self.count("task"), 1)

    def test_unnamed_application_requires_single_unnamed_master_and_local_id(self):
        blank = dict(MF, MPN_MODEL_NAME="")
        self.masters(models=(blank,))
        request = dict(AUTO, MPN_MODEL="")
        self.assertEqual(self.send("syncflow", "missing", dict(request, MPN_MODEL_ID="")), 0)
        self.assert_no_distribution()
        self.assertEqual(self.send("syncflow", "single", request), 1)
        self.assertEqual(one(self.db, "select mpn from task")["mpn"], MODEL_LABEL+MF["MPN_MODEL_ID"])
        self.assertEqual(self.references("sources")[0]["details"]["model_id"], MF["MPN_MODEL_ID"])

    def test_two_unnamed_masters_remain_pending(self):
        blank = dict(MF, MPN_MODEL_NAME="")
        self.masters(models=(blank, dict(blank, MPN_MODEL_ID="008")))
        self.assertEqual(self.send("syncflow", "ambiguous", dict(AUTO, MPN_MODEL="")), 0)
        self.assert_no_distribution()

    def test_late_masters_plan_is_read_only_and_retry_creates_source_atomically(self):
        retry.configure(self.db, True)
        self.assertEqual(self.send("syncflow", "late", AUTO, AUTO, dict(AUTO, TYPE="0")), 0)
        self.masters()
        plan = retry.run(self.db)
        self.assertEqual((plan["ready"], plan["manual"]), (2, 1))
        detail = self.detail("late")
        self.assertEqual([r["auto_retry"] for r in detail["rows"]], ["ready", "ready", "manual"])
        self.assertEqual(detail["pending"], 3)
        self.assert_no_distribution()
        with patch.object(retry, "audit", side_effect=RuntimeError("rollback")):
            self.assertEqual(retry.run(self.db, apply=True)["errors"], 2)
        self.assert_no_distribution()
        result = retry.run(self.db, apply=True)
        self.assertEqual((result["applied"], result["skipped"], result["errors"]), (1, 1, 0))
        detail = self.detail("late")
        self.assertEqual([r["status"] for r in detail["rows"]], ["APPLIED", "SKIPPED", "PENDING"])
        self.assertEqual(self.references("sources")[0]["details"]["model_id"], MF["MPN_MODEL_ID"])
        self.assertEqual(retry.run(self.db, apply=True)["ready"], 0)
        for table in ("relation", "task", "notice", "erp_v2_cert_request"):
            self.assertEqual(self.count(table), 1, table)
