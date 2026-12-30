"""Replay real compatibility envelopes in isolated SQLite / PostgreSQL databases."""
import json
from contextlib import closing
from unittest.mock import patch

import auto_retry_erp
import erp_legacy_source
from auto_retry_erp import run
from core import Problem, connect, initialize, one, rows
from erp_legacy import receive, receipt
from erp_legacy_bom import EVENT_KIND, PROJECT, OWNER_KIND, reference, _combine, digest
from erp_record_details import store_reference
from repair_bom_quantities import run as repair_quantities
from test_workflows import DatabaseCase


ERP = {"name": "erp-retry-fixture", "role": "integration"}
SUPPLIER = {"CODE": "S-1", "ID": "00011", "NAME": "合成供应商", "STATUS": "1"}
SOURCE = {"ID": "101", "PART": "C", "PART_ID": "id-C", "MPN": "MF-1",
          "MPN_MODEL_ID": "007", "MPN_MODEL": "M1", "SUPPLIER": SUPPLIER["CODE"],
          "SUPPLIER_STATUS": "1", "Deault_STATUS": "1"}
FLOW = {"ID": "102", "PART": "C", "PART_ID": "id-C", "MPN": "MF-1",
        "MPN_MODEL_ID": "007", "MPN_MODEL": "M1", "SUPPLIER": SUPPLIER["CODE"], "TYPE": "1"}


def bom(parent, child="C", job="100"):
    return {"ID": job, "PARENT_PART": parent, "PARENT_PART_ID": "id-" + parent,
            "ITEMS": [{"PART": child, "PART_ID": "id-" + child, "NUM": "2.5"}]}


class AutoRetryTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))

    def send(self, kind, message, *records):
        raw = json.dumps({"MESSAGE_HEADER": {"MESSAGE_ID": message}, "REQUESTS": records}).encode()
        with self.db:
            receive(self.db, kind, raw, None, ERP)
            return receipt(self.db, {"API_NAME": kind, "MESSAGE_ID": message})["DATA"]

    def items(self, *codes):
        result = self.send("syncpart", "items-" + "-".join(codes),
                           *({"CODE": c, "ID": "id-" + c, "NAME": "合成物料"} for c in codes))
        self.assertEqual(result["TOTAL_STATUS"], 1)

    def result(self, mid):
        return json.loads(one(self.db, "select result from erp_legacy_message where message_id=? order by id desc limit 1",
                              mid)["result"])

    def retry(self, **options):
        self.db.commit()
        return run(self.db, **options)

    def assert_no_dispatch(self):
        for table in ("task", "notice", "order_line", "erp_v2_cert_request"):
            self.assertEqual(one(self.db, f"select count(*) n from {table}")["n"], 0, table)

    def test_mixed_batch_preserves_receipt_and_raw_payload(self):
        self.items("P0", "A")
        records = (bom("P0", "A"), bom("P1"), bom("P2"), "bad row")
        self.send("syncbom", "mixed", *records)
        before = self.result("mixed")
        self.assertEqual([r["status"] for r in before["rows"]], ["APPLIED", "PENDING", "PENDING", "ERROR"])
        archive = "select id,raw_payload,digest,received_at from erp_legacy_message where message_id='mixed'"
        original = one(self.db, archive)
        self.assertEqual(self.retry(apply=True)["applied"], 0)
        self.items("P1", "C")
        self.assertEqual(self.retry()["ready"], 1)
        self.assertEqual(self.result("mixed"), before)
        self.assertIsNone(reference(self.db, "bom", (PROJECT, "P1")))
        self.assertEqual(self.retry(apply=True)["applied"], 1)
        after = self.result("mixed")
        self.assertEqual((after["applied"], after["pending"], after["failed"]), (2, 1, 1))
        for i in (0, 3):
            self.assertEqual(after["rows"][i], before["rows"][i])
        self.assertEqual(after["rows"][1]["row"], 2)
        self.assertEqual(after["rows"][1]["status"], "APPLIED")
        self.assertEqual(after["rows"][2]["status"], "PENDING")
        self.assertEqual(one(self.db, archive), original)
        self.assertEqual(self.retry(apply=True)["applied"], 0)
        self.assertEqual(reference(self.db, "bom", (PROJECT, "P1"))["source_version"], 1)
        self.assert_no_dispatch()

    def test_replay_waits_for_the_exact_code_and_only_creates_that_distributor_source(self):
        self.items("C")
        self.send("syncsupplier","supplier",SUPPLIER)
        code=SUPPLIER["ID"]
        self.send("syncpartsupplierrel","pending-source",{**SOURCE,"SUPPLIER":code})
        self.send("syncflow","pending-flow",{**FLOW,"SUPPLIER":code})
        self.assertEqual(self.retry(apply=True)["applied"],0)
        self.assertEqual(rows(self.db,"select supplier from relation"),[])
        self.send("syncsupplier","matching-code",{**SUPPLIER,"CODE":code,"ID":"00022"})
        self.assertEqual(self.retry(apply=True)["applied"],1)
        self.assertEqual(rows(self.db,"select supplier from relation"),[{"supplier":code}])
        self.assertEqual(self.result("pending-flow")["pending"],1)
        self.assert_no_dispatch()

    def test_duplicate_sources_resolve_once_and_never_send_pending_flow(self):
        self.send("syncsupplier", "supplier", SUPPLIER)
        self.send("syncpartsupplierrel", "source", SOURCE, SOURCE)
        self.send("syncflow", "flow", FLOW)
        self.items("C")
        self.assertEqual(self.retry()["applied"], 0)
        out = self.retry(apply=True)
        self.assertEqual((out["applied"], out["skipped"]), (1, 1))
        self.assertEqual(self.result("source")["pending"], 0)
        self.assertEqual([r["status"] for r in self.result("source")["rows"]], ["SKIPPED", "APPLIED"])
        self.assertEqual(rows(self.db, "select item,supplier,active from relation"),
                         [{"item": "C", "supplier": "S-1", "active": 1}])
        out = self.retry(apply=True)
        self.assertEqual((out["applied"], out["flow_ready"]), (0, 1))
        self.assertEqual(self.result("flow")["pending"], 1)
        self.assert_no_dispatch()

    def test_sources_only_ignores_other_payloads_and_preserves_hourly_work(self):
        self.send("syncsupplier", "sup", SUPPLIER)
        self.send("syncpartsupplierrel", "source", SOURCE, {**SOURCE, "REMARK1": "another org"})
        self.send("syncbom", "bom", bom("P"))
        self.send("syncflow", "flow", FLOW)
        self.items("P", "C")
        other = [self.result(mid) for mid in ("bom", "flow")]
        checked = auto_retry_erp._checked
        with patch("auto_retry_erp._checked", wraps=checked) as decoded:
            preview = self.retry(sources_only=True)
            self.assertEqual((preview["checked"], preview["ready"], preview["applied"]), (2,2,0))
            self.assertEqual(self.result("source")["pending"], 2)
            out = self.retry(sources_only=True, apply=True)
            self.assertEqual((out["applied"], out["skipped"], out["errors"]), (1,1,0))
            self.assertEqual(self.retry(sources_only=True, apply=True)["checked"], 0)
            self.assertEqual({c.args[0]["kind"] for c in decoded.call_args_list}, {"syncpartsupplierrel"})
        self.assertEqual([self.result(mid) for mid in ("bom", "flow")], other)
        self.assertIsNone(reference(self.db, "bom", (PROJECT, "P")))
        full = self.retry(apply=True)
        self.assertEqual((full["checked"], full["applied"], full["flow_ready"]), (2,1,1))
        self.assert_no_dispatch()

    def test_sources_only_checks_all_conflicts_and_versions_before_limiting(self):
        self.send("syncpartsupplierrel", "first", SOURCE)
        self.send("syncpartsupplierrel", "revised", {**SOURCE, "PART":"A", "PART_ID":"id-A"})
        self.send("syncpartsupplierrel", "revised", {**SOURCE, "PART":"B", "PART_ID":"id-B"})
        self.send("syncpartsupplierrel", "last", {**SOURCE, "SUPPLIER_STATUS":"0"})
        self.send("syncsupplier", "sup", SUPPLIER)
        self.items("A", "B", "C")
        out = self.retry(sources_only=True, apply=True, limit=1)
        self.assertEqual((out["checked"], out["applied"], out["conflicts"]), (3,1,1))
        self.assertEqual(rows(self.db, "select item from relation"), [{"item":"B"}])
        self.assertEqual(self.result("first")["pending"], 1)
        self.assert_no_dispatch()

    def test_hourly_worker_winning_race_leaves_only_one_source_and_audit(self):
        self.send("syncpartsupplierrel", "source", SOURCE)
        self.send("syncsupplier", "sup", SUPPLIER)
        self.items("C")
        attempt = auto_retry_erp._attempt
        def hourly_first(db, *args):
            with patch("auto_retry_erp._attempt", attempt):
                self.assertEqual(run(db, apply=True)["applied"], 1)
            return attempt(db, *args)
        with patch("auto_retry_erp._attempt", side_effect=hourly_first):
            out = self.retry(sources_only=True, apply=True)
        self.assertEqual((out["ready"], out["applied"], out["errors"]), (1,0,0))
        self.assertEqual(self.result("source")["pending"], 0)
        self.assertEqual(one(self.db, "select count(*) n from relation")["n"], 1)
        self.assertEqual(one(self.db, "select count(*) n from audit where action='ERP 待处理行重试'")["n"], 1)
        self.assert_no_dispatch()

    def test_newer_versions_existing_relation_and_superseded_message_survive(self):
        self.send("syncsupplier", "sup", SUPPLIER)
        self.send("syncpartsupplierrel", "old-source", SOURCE)
        self.send("syncbom", "old-bom", bom("P"))
        self.send("syncbom", "superseded", bom("P1"))
        self.send("syncbom", "superseded", bom("P2"))
        self.items("P", "C", "A", "P1")
        self.send("syncbom", "new-bom", bom("P", "A", "103"))
        self.send("syncpartsupplierrel", "new-source", {**SOURCE, "ID": "105", "SUPPLIER_STATUS": "0"})
        saved = reference(self.db, "bom", (PROJECT, "P"))
        self.assertEqual(saved["items"], ["A"])
        self.assertEqual(self.retry(apply=True)["applied"], 0)
        self.assertEqual(reference(self.db, "bom", (PROJECT, "P")), saved)
        self.assertIsNone(reference(self.db, "bom", (PROJECT, "P1")))
        self.assertEqual(one(self.db, "select active from relation")["active"], 0)
        self.assert_no_dispatch()

    def test_repeated_flows_share_source_reads_but_never_approve_or_dispatch(self):
        self.send("syncflow","f1",*[{**FLOW,"ID":str(i)} for i in range(12)])
        self.send("syncflow","f2",{**FLOW,"ID":"14","MPN_MODEL_ID":"008"})
        self.items("C")
        with patch("erp_legacy_source.identify_supplier",wraps=erp_legacy_source.identify_supplier) as identify:
            self.assertEqual(self.retry(apply=True)["flow_ready"],0)
            self.assertEqual(identify.call_count,1)
        self.send("syncsupplier","s",SUPPLIER)
        self.send("syncpartsupplierrel","r",SOURCE)
        with patch("erp_legacy_source.resolve_source",wraps=erp_legacy_source.resolve_source) as resolve:
            report=self.retry(apply=True)
        self.assertEqual(resolve.call_count,2)
        self.assertEqual((report["checked"],report["flow_ready"],report["held"]),(13,12,13))
        self.assert_no_dispatch()

    def test_ambiguous_snapshots_and_qa_inputs_stay_on_hold(self):
        self.send("syncbom", "a", bom("P", "C"))
        self.send("syncbom", "b", bom("P", "A", "100"))  # Same job, different content is ambiguous.
        alt = bom("P3")
        alt["ITEMS"][0]["REPLACE"] = ["id-QA-P"]
        self.send("syncbom", "test", bom("QA-P"), bom("P2", "QA-P"), alt)
        self.send("syncpartsupplierrel", "test-source", {**SOURCE, "PART": "QA-P", "PART_ID": "id-QA-P"})
        self.send("syncsupplier", "sup", SUPPLIER)
        self.items("P", "A", "C", "P2", "P3", "QA-P")
        self.assertEqual(self.retry(apply=True)["applied"], 0)
        self.assertEqual(one(self.db, "select count(*) n from bom")["n"], 0)
        self.assertEqual(one(self.db, "select count(*) n from relation")["n"], 0)
        self.assert_no_dispatch()

    def test_limit_advances_past_missing_rows_without_replaying_applied_ones(self):
        self.send("syncbom", "limit", bom("missing"), bom("P1"), bom("P2"))
        self.items("P1", "P2", "C")
        for left in (2, 1):
            self.assertEqual(self.retry(apply=True, limit=1)["applied"], 1)
            self.assertEqual(self.result("limit")["pending"], left)
        self.assertEqual(self.retry(apply=True, limit=1)["applied"], 0)
        self.assertEqual(one(self.db, "select count(*) n from erp_bom_snapshot")["n"], 2)
        self.assert_no_dispatch()

    def test_latest_numeric_job_wins_even_if_arrival_order_is_reversed(self):
        self.send("syncbom","newer",bom("P","NEW","110"))
        self.send("syncbom","late",bom("P","C","100"))
        self.items("P","C")
        self.assertEqual(self.retry(apply=True)["applied"],0)
        self.items("NEW")
        self.assertEqual(self.retry()["ready"],2)
        out=self.retry(apply=True)
        self.assertEqual((out["applied"],out["skipped"],out["errors"]),(1,1,0))
        self.assertEqual(self.result("newer")["rows"][0]["status"],"APPLIED")
        self.assertEqual(self.result("late")["rows"][0]["status"],"SKIPPED")
        self.assertEqual(reference(self.db,"bom",(PROJECT,"P"))["items"],["NEW"])
        self.assert_no_dispatch()

    def test_pending_newer_job_replaces_only_older_owned_snapshot(self):
        self.items("P","A")
        self.send("syncbom","first",bom("P","C","210"))
        self.send("syncbom","late",bom("P","A","209"))
        self.items("C")
        self.assertEqual(self.retry(apply=True)["applied"],1)
        self.assertEqual(reference(self.db,"bom",(PROJECT,"P"))["items"],["C"])
        self.send("syncbom","repeat",bom("P","A","208"))
        self.assertEqual(self.result("repeat")["rows"][0]["status"],"SKIPPED")
        self.assertEqual(reference(self.db,"bom",(PROJECT,"P"))["items"],["C"])
        self.assert_no_dispatch()

    def test_r31_reconciliation_preserves_the_receipt_and_clears_only_resolved_flags(self):
        self.items("P","A")
        data=bom("P","R31001")
        data["ITEMS"].append({"PART":"A","NUM":"1","REPLACE":"R31002"})
        self.send("syncbom","mixed",data)
        original=self.result("mixed")
        self.assertEqual(original["applied"],1)
        self.assertEqual(self.retry()["masters_ready"],0)
        self.items("R31001")
        self.assertEqual(self.retry()["masters_ready"],1)
        self.assertEqual(self.retry(apply=True)["masters_applied"],1)
        a,b=reference(self.db,"bom",(PROJECT,"P"))["components"]
        self.assertEqual(a["pending_replacements"],["R31002"])
        self.assertNotIn("pending_master",b)
        self.assertEqual(b["quantity"],"2.5")
        self.items("R31002")
        self.assertEqual(self.retry(apply=True)["masters_applied"],1)
        self.assertEqual(self.retry(apply=True)["masters_applied"],0)
        self.assertEqual(self.result("mixed"),original)
        self.assertEqual(one(self.db,"select count(*) n from bom")["n"],2)
        self.assertNotIn("pending_replacements",reference(self.db,"bom",(PROJECT,"P"))["components"][0])
        self.assert_no_dispatch()

    def test_id_only_r31_reconciliation_resolves_parent_and_holds_all_test_references(self):
        self.items("P","P2","P3","QA-X")
        valid=bom("P","R31001")
        parent=bom("QA-X","R31001")
        child=bom("P2","R31001")
        child["ITEMS"].append({"PART_ID":"id-QA-X","NUM":1})
        alternate=bom("P3","R31001")
        alternate["ITEMS"][0]["REPLACE"]="id-QA-X"
        for record in (valid,parent,child,alternate):
            record.pop("PARENT_PART")
        self.send("syncbom","only-id",valid,parent,child,alternate)
        self.assertEqual(self.result("only-id")["applied"],4)
        self.items("R31001")
        out=self.retry(apply=True)
        self.assertEqual((out["masters_applied"],out["errors"]),(1,0))
        self.assertEqual(rows(self.db,"select bom from bom where item='R31001'"),[{"bom":"P"}])
        self.assertNotIn("pending_master",reference(self.db,"bom",(PROJECT,"P"))["components"][0])
        self.assertEqual(self.retry(apply=True)["masters_applied"],0)

    def _old_max(self,job="100"):
        self.items("P","A")
        record=bom("P","A",job)
        if not job:
            record.pop("ID")
        record["ITEMS"]+=[{**record["ITEMS"][0],"NUM":"1"}]
        with (patch("erp_legacy_bom._combine",side_effect=lambda *args,**kw:_combine(*args,legacy_max=True)),
              patch("erp_legacy_bom._business_digest",side_effect=lambda d,c:digest([d,c]))):
            self.send("syncbom","old-max",record)
        with self.db:
            key=(PROJECT,"P")
            meta=reference(self.db,OWNER_KIND,key)
            meta.pop("sum_lines")
            store_reference(self.db,OWNER_KIND,key,meta)
            event_key=(*key,"JOB",job) if job else (*key,"CONTENT",meta["sha"])
            event=reference(self.db,EVENT_KIND,event_key)
            event.pop("sum_lines")
            store_reference(self.db,EVENT_KIND,event_key,event)
            self.assertEqual(reference(self.db,"bom",key)["components"][0]["quantity"],"2.5")
        return record

    def test_pre_upgrade_unnumbered_replay_never_overwrites_a_newer_snapshot(self):
        record=self._old_max(None)
        newer=bom("P","A","102")
        newer["ITEMS"][0]["NUM"]="10"
        self.send("syncbom","current",newer)
        self.send("syncbom","old-copy",record)
        self.assertEqual(self.result("old-copy")["rows"][0]["status"],"PENDING")
        record["ITEMS"][1]["UPDATE_TIME"]="2026-12-25"
        self.send("syncbom","timestamp-copy",record)
        self.assertEqual(self.result("timestamp-copy")["rows"][0]["status"],"PENDING")
        self.assertEqual(reference(self.db,"bom",(PROJECT,"P"))["components"][0]["quantity"],"10")

    def test_old_unnumbered_event_is_found_by_max_digest_even_after_unnumbered_revision(self):
        from erp import bom_record
        record=self._old_max(None)
        # Recreate the second unnumbered snapshot accepted before the upgrade.
        key=(PROJECT,"P")
        with self.db:
            newer=reference(self.db,"bom",key)
            newer.update(version="旧 ERP 接收修订 2",source_version=2)
            newer["components"][0]["quantity"]="10"
            bom_record(self.db,newer,ERP)
            meta=reference(self.db,OWNER_KIND,key)
            meta.update(sha=digest([newer["details"],newer["components"]]),native_version=2,
                        native_digest=one(self.db,"select digest from erp_bom_snapshot")["digest"])
            store_reference(self.db,OWNER_KIND,key,meta)
        self.send("syncbom","old-copy",record)
        self.assertEqual(self.result("old-copy")["rows"][0]["status"],"PENDING")
        for line in record["ITEMS"]:
            line["UPDATE_TIME"]="2026-12-25 12:34:56"
        self.send("syncbom","timestamp-copy",record)
        self.assertEqual(self.result("timestamp-copy")["rows"][0]["status"],"PENDING")
        self.assertEqual(reference(self.db,"bom",(PROJECT,"P"))["components"][0]["quantity"],"10")

    def test_old_numbered_event_rechecks_real_sum_not_just_max_on_replay(self):
        record=self._old_max("101")
        newer=bom("P","A","102")
        newer["ITEMS"][0]["NUM"]="10"
        self.send("syncbom","current",newer)
        self.send("syncbom","old-copy",record)
        self.assertEqual(self.result("old-copy")["rows"][0]["status"],"SKIPPED")
        record["ITEMS"][1]["NUM"]="2"
        self.send("syncbom","same-max-different-sum",record)
        self.assertEqual(self.result("same-max-different-sum")["rows"][0]["status"],"ERROR")
        record["ITEMS"].pop()
        self.send("syncbom","new-sum-equals-old-max",record)
        self.assertEqual(self.result("new-sum-equals-old-max")["rows"][0]["status"],"ERROR")
        self.assertEqual(reference(self.db,"bom",(PROJECT,"P"))["components"][0]["quantity"],"10")

    def test_historical_max_preview_and_repair_are_idempotent(self):
        record=self._old_max()
        self.assertEqual(repair_quantities(self.db,parent="P")["ready"],1)
        self.assertEqual(repair_quantities(self.db,parent="other")["checked"],0)
        with self.db:
            original=self.result("old-max")
            self.assertEqual(reference(self.db,"bom",(PROJECT,"P"))["components"][0]["quantity"],"2.5")
        self.assertEqual(repair_quantities(self.db,apply=True)["applied"],1)
        self.assertEqual(repair_quantities(self.db,apply=True)["ready"],0)
        self.send("syncbom","new-copy",record)
        self.assertEqual(self.result("new-copy")["rows"][0]["status"],"SKIPPED")
        self.assertEqual(self.result("old-max"),original)
        current=reference(self.db,"bom",(PROJECT,"P"))
        self.assertEqual((current["components"][0]["quantity"],current["source_version"]),("3.5",2))
        self.assert_no_dispatch()

    def test_historical_repair_rolls_back_on_audit_failure_and_honors_new_snapshot(self):
        self._old_max()
        with patch("repair_bom_quantities.audit",side_effect=RuntimeError("failure")):
            self.assertEqual(repair_quantities(self.db,apply=True)["errors"],1)
        with self.db:
            self.assertEqual(reference(self.db,"bom",(PROJECT,"P"))["source_version"],1)
        self.send("syncbom","new-job",bom("P","A","150"))
        self.assertEqual(repair_quantities(self.db,apply=True)["ready"],0)
        self.assertEqual(reference(self.db,"bom",(PROJECT,"P"))["components"][0]["quantity"],"2.5")

    def test_lookup_pages_do_not_merge_or_reorder_messages(self):
        parents = [f"PN-{n:02d}" for n in range(11)]
        for parent in parents:
            self.send("syncbom", parent, bom(parent))
        self.items("C", *parents[1:])
        with patch("auto_retry_erp._lookup_parts", wraps=auto_retry_erp._lookup_parts) as lookup:
            plan = self.retry()
        self.assertEqual(lookup.call_count, 2)
        self.assertEqual((plan["checked"], plan["ready"]), (11, 10))
        self.assertEqual(self.retry(apply=True, limit=1)["applied"], 1)
        self.assertEqual([self.result(p)["pending"] for p in parents], [1, 0] + [1] * 9)
        self.assert_no_dispatch()

    def test_source_copy_checks_expire_before_the_locked_write(self):
        copies = [{**SOURCE, "REMARK1": f"Org {i}"} for i in range(5)]
        self.send("syncpartsupplierrel", "copies", *copies)
        self.send("syncsupplier", "sup", SUPPLIER)
        self.items("C")
        write = auto_retry_erp._write

        def disable_before_write(db, *args):
            db.execute("update supplier_master set active=0 where code='S-1'")
            return write(db, *args)

        with (patch("auto_retry_erp._write", side_effect=disable_before_write),
              patch("auto_retry_erp._assessment", wraps=auto_retry_erp._assessment) as assess):
            report = self.retry(apply=True)
        self.assertEqual(assess.call_count, 2)  # One planning lookup and one fresh, locked lookup.
        self.assertEqual((report["ready"], report["applied"], report["held"], report["errors"]), (5, 0, 5, 0))
        self.assertEqual(one(self.db, "select count(*) n from relation")["n"], 0)
        self.assertEqual(self.result("copies")["pending"], 5)
        self.assert_no_dispatch()

    def test_invalid_limit_or_payload_digest_fails_closed(self):
        self.send("syncbom", "corrupt", bom("P"))
        self.items("P", "C")
        for limit in (-1, 0, 5001, True):
            with self.assertRaises(Problem):
                self.retry(apply=True, limit=limit)
        with self.assertRaises(Problem):
            self.retry(apply="false")
        with self.assertRaises(Problem):
            self.retry(sources_only="false")
        original = self.result("corrupt")
        self.db.execute("update erp_legacy_message set digest=? where message_id='corrupt'", ("0" * 64,))
        self.assertGreater(self.retry(apply=True)["errors"], 0)
        self.assertEqual(self.result("corrupt"), original)
        self.assertIsNone(reference(self.db, "bom", (PROJECT, "P")))
        self.assert_no_dispatch()

    def test_disabled_supplier_or_conflicting_source_status_never_auto_creates_relation(self):
        self.send("syncpartsupplierrel", "first", SOURCE)
        self.send("syncpartsupplierrel", "second", {**SOURCE, "SUPPLIER_STATUS": "0"})
        self.send("syncpartsupplierrel", "inactive", {**SOURCE, "SUPPLIER": "S-2"})
        self.items("C")
        self.send("syncsupplier", "sup", SUPPLIER, {**SUPPLIER, "CODE": "S-2", "ID": "12", "STATUS": "0"})
        self.assertEqual(self.retry(apply=True)["applied"], 0)
        self.assertEqual(one(self.db, "select count(*) n from relation")["n"], 0)
        for msg in ("first", "second", "inactive"):
            self.assertEqual(self.result(msg)["pending"], 1)
        self.assert_no_dispatch()

    def race(self, *messages, sources_only=False):
        # Deterministically inject real ERP envelopes after planning, before
        # the first write check. A cursor refresh must not inject them twice.
        original = auto_retry_erp._write
        delivered = False

        def raced(db, *args, **kwargs):
            nonlocal delivered
            if not delivered:
                delivered = True
                for kind, mid, record in messages:
                    raw = json.dumps({"REQUESTS": [record]}).encode()
                    receive(db, kind, raw, mid, ERP)
            return original(db, *args, **kwargs)

        with patch("auto_retry_erp._write", side_effect=raced):
            report = self.retry(apply=True, sources_only=sources_only)
        self.assertTrue(delivered)
        self.assertEqual(report["errors"], 0)
        return report

    def test_sources_only_arrivals_ignore_boms_but_stop_newer_source_conflicts(self):
        self.send("syncpartsupplierrel", "old", SOURCE)
        self.send("syncpartsupplierrel", "other", {**SOURCE, "PART":"A", "PART_ID":"id-A"})
        self.items("C", "A")
        self.send("syncsupplier", "sup", SUPPLIER)
        # A simultaneous BOM must not count against the fast worker's delta budget.
        with patch("auto_retry_erp.MAX_DELTA_BATCHES", 1):
            report = self.race(("syncbom", "bom", bom("not-yet-synced")),
                ("syncpartsupplierrel", "new", {**SOURCE, "SUPPLIER":"not-synced"}), sources_only=True)
        self.assertEqual((report["overrun"],report["changed_groups"],report["applied"]), (False,1,1))
        self.assertEqual(rows(self.db,"select item from relation"), [{"item":"A"}])
        for mid in ("old","new","bom"):
            self.assertEqual(self.result(mid)["pending"], 1)
        self.assert_no_dispatch()

    def test_newer_inbox_bom_only_blocks_its_own_parent_and_superseded_message(self):
        self.send("syncbom", "original", bom("P"))
        self.send("syncbom", "revised", bom("P2"))
        self.send("syncbom", "other", bom("P3"))
        self.items("P", "P2", "P3", "P4", "C", "A")
        report = self.race(("syncbom", "newest", bom("P", "A", "201")),
                           ("syncbom", "revised", bom("P4", "A", "202")))
        self.assertTrue(report["interrupted"])
        self.assertEqual(report["applied"], 1)
        self.assertEqual(reference(self.db, "bom", (PROJECT, "P"))["items"], ["A"])
        self.assertIsNone(reference(self.db, "bom", (PROJECT, "P2")))
        self.assertEqual(reference(self.db, "bom", (PROJECT, "P3"))["items"], ["C"])
        self.assertEqual(reference(self.db, "bom", (PROJECT, "P4"))["items"], ["A"])
        self.assertEqual(self.result("original")["pending"], 1)
        self.assertEqual(self.result("other")["pending"], 0)
        self.assert_no_dispatch()

    def test_unrelated_new_message_allows_progress_for_another_parent(self):
        self.send("syncbom", "old", bom("P"))
        self.items("P", "P2", "C")
        report = self.race(("syncbom", "fresh", bom("P2")))
        self.assertFalse(report["interrupted"])
        self.assertEqual(report["applied"], 1)
        self.assertEqual(self.result("old")["pending"], 0)
        self.assertEqual(self.result("fresh")["pending"], 0)
        self.assert_no_dispatch()

    def test_newer_pending_source_blocks_same_part_even_if_no_source_exists_yet(self):
        self.send("syncpartsupplierrel", "original", SOURCE)
        self.send("syncpartsupplierrel", "other", {**SOURCE, "PART": "A", "PART_ID": "id-A"})
        self.items("C", "A")
        self.send("syncsupplier", "sup", SUPPLIER)
        report = self.race(("syncpartsupplierrel", "new", {**SOURCE, "SUPPLIER": "not-synced"}))
        self.assertTrue(report["interrupted"])
        self.assertEqual(report["applied"], 1)
        self.assertEqual(self.result("new")["pending"], 1)
        self.assertEqual(self.result("original")["pending"], 1)
        self.assertEqual(rows(self.db, "select item from relation"), [{"item": "A"}])
        self.assert_no_dispatch()

    def test_duplicate_batches_rollback_together_if_audit_fails(self):
        self.send("syncpartsupplierrel", "batch-1", SOURCE)
        self.send("syncpartsupplierrel", "batch-2", SOURCE)
        self.send("syncsupplier", "sup", SUPPLIER)
        self.items("C")
        with patch("auto_retry_erp.audit", side_effect=[None, RuntimeError("sensitive diagnostic")]):
            report = self.retry(apply=True)
        self.assertEqual(report["errors"], 1)
        self.assertNotIn("sensitive diagnostic", str(report))
        self.assertEqual(one(self.db, "select count(*) n from relation")["n"], 0)
        self.assertEqual(one(self.db, "select count(*) n from erp_reference where kind='sources'")["n"], 0)
        for msg in ("batch-1", "batch-2"):
            self.assertEqual(self.result(msg)["pending"], 1)
        result = self.retry(apply=True)
        self.assertEqual((result["applied"], result["skipped"]), (1, 1))
        self.assertEqual(self.result("batch-1")["rows"][0]["status"], "SKIPPED")
        self.assertEqual(self.result("batch-2")["rows"][0]["status"], "APPLIED")
        self.assert_no_dispatch()

    def test_organization_remarks_are_not_supply_keys_but_originals_are_retained(self):
        for i in range(2):
            self.send("syncpartsupplierrel", f"org-{i}",
                      *({**SOURCE, "REMARK1": f"合成组织 {i}-{j}"} for j in range(3)))
        self.send("syncsupplier", "sup", SUPPLIER)
        self.items("C")
        archive = ("select id,digest,raw_payload from erp_legacy_message "
                   "where kind='syncpartsupplierrel' order by id")
        before = rows(self.db, archive)
        out = self.retry(apply=True, limit=1)
        self.assertEqual((out["applied"], out["skipped"], out["errors"]), (1, 5, 0))
        self.assertEqual(rows(self.db, archive), before)
        self.assertEqual(one(self.db, "select count(*) n from relation")["n"], 1)
        self.assertEqual([self.result(f"org-{i}")["pending"] for i in range(2)], [0, 0])
        self.assertEqual(self.result("org-1")["rows"][-1]["status"], "APPLIED")
        self.assertEqual(self.retry(apply=True)["applied"], 0)
        self.assert_no_dispatch()
