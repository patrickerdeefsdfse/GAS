"""Reconcile synthetic MES site evidence against real, isolated ERP projections."""
import json
from contextlib import closing

import test_erp_flow_retry as fixture
from core import connect, initialize, one, rows
from erp_legacy_source import LEGACY_IDENTITIES
from mes_vendor_reader import VendorReadError, VendorSites, VendorSnapshot
from mes_vendor_sync import StopIndex, reconcile
from test_erp_legacy_source import ITEM, MF, SOURCE, SUP
from test_workflows import DatabaseCase
from workflow import apply


KEY = (ITEM["CODE"], MF["MPN_CODE"], MF["MPN_MODEL_NAME"], SUP["NAME"])
ON = VendorSites(enabled={("101", "A")}, rows=1)
OFF = VendorSites(disabled={("101", "A")}, rows=1)


def snapshot(sites=ON, *, key=KEY, other=None):
    groups = {key: sites} if sites else {}
    groups.update(other or {})
    return VendorSnapshot(SUP["CODE"], sum(s.rows for s in groups.values()), groups, "a" * 64)


class MesVendorSyncTests(DatabaseCase):
    send = fixture.FlowRetryTests.send
    count = fixture.FlowRetryTests.count

    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        self.assertEqual(self.send("syncsupplier", "vendors", SUP), 1)
        self.assertEqual(self.send("syncpart", "item", dict(ITEM, STATUS="1")), 1)
        self.assertEqual(self.send("syncpartmpnrel", "model", MF), 1)

    def sync(self, evidence, **kwargs):
        counts = reconcile(self.db, evidence, apply=True, **kwargs)
        for table in ("task", "notice", "erp_v2_cert_request", "order_line", "event"):
            self.assertEqual(self.count(table), 0, table)
        return counts

    def relations(self):
        with self.db:
            return rows(self.db, "select * from relation order by item,supplier,brand,mpn")

    def reference(self, kind):
        with self.db:
            return json.loads(one(self.db, "select payload from erp_reference where kind=?", kind)["payload"])

    def test_business_master_can_receive_mes_before_real_erp_sync_without_inventing_ids(self):
        from mes_vendor_sync import due_suppliers
        code="530014"
        evidence=VendorSnapshot(code,1,{(*KEY[:3],"旧厂名"):ON},"b"*64)
        with self.db as db:
            db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                          values(?,'补录厂商','原地址','业务补录','',1)""",(code,))
            self.assertIn(code,due_suppliers(db))
            self.assertEqual(due_suppliers(db,[code]),[code])
        self.assertEqual(self.sync(evidence)["added"],1)
        self.assertEqual(self.sync(evidence),{"rows":1})
        self.assertEqual(self.relations()[0]["supplier"],code)
        self.assertNotIn("supplier_id",self.reference("sources")["details"])
        self.assertEqual(one(self.db,"select count(*) n from erp_reference where kind='suppliers'")["n"],1)
        self.db.commit()
        self.assertEqual(self.send("syncsupplier","confirmed",dict(CODE=code,NAME="已更名",STATUS="0",ID="0099")),1)
        with self.db as db:
            master=one(db,"select name,address,source,active from supplier_master where code=?",code)
            self.assertEqual(master,dict(name="已更名",address="原地址",source="ERP",active=0))
            self.assertNotIn(code,due_suppliers(db))
            with self.assertRaises(VendorReadError):
                due_suppliers(db,[code])
        with self.assertRaises(VendorReadError):
            reconcile(self.db,evidence,apply=True)
        self.db.rollback()
        self.assertEqual(self.count("notice"),0)
        self.assertEqual(self.count("task"),0)

    def test_supplement_does_not_weaken_erp_validation_or_frozen_vendor_rule(self):
        from mes_vendor_sync import due_suppliers
        with self.db as db:
            db.execute("delete from erp_reference where kind='suppliers'")
        with self.assertRaises(VendorReadError):
            reconcile(self.db,snapshot(),apply=True)
        self.db.rollback()
        with self.db as db:
            db.execute("update supplier_master set source='业务补录'")
            db.execute("insert into gate(supplier,frozen) values(?,1)",(SUP["CODE"],))
            self.assertNotIn(SUP["CODE"],due_suppliers(db))
        with self.assertRaises(VendorReadError):
            reconcile(self.db,snapshot(),apply=True)
        self.db.rollback()
        self.assertFalse(self.relations())

    def test_preview_add_repeat_and_empty_snapshot_never_remove_or_issue_tasks(self):
        mixed = snapshot(VendorSites(enabled={("101", "A")}, disabled={("381", "B")}, rows=3))
        self.assertEqual(reconcile(self.db, mixed), {"rows": 3, "added": 1})
        for table in ("relation", "mes_vendor_link", "mes_vendor_sync_state"):
            self.assertEqual(self.count(table), 0, table)
        self.assertEqual(self.sync(mixed), {"rows": 3, "added": 1})
        original, = self.relations()
        self.assertEqual((original["item"], original["supplier"], original["active"]),
                         (ITEM["CODE"], SUP["CODE"], 1))
        self.assertEqual(self.reference(LEGACY_IDENTITIES)["model_id"], MF["MPN_MODEL_ID"])
        self.assertEqual(self.reference("sources")["details"]["supplier_id"], SUP["ID"])
        self.assertEqual(self.sync(mixed), {"rows": 3})
        self.assertEqual(self.sync(snapshot(None)), {"rows": 0, "pending": 1})
        self.assertEqual(self.relations(), [original])
        self.assertEqual(self.count("mes_vendor_link"), 1)
        with self.db:
            state = one(self.db, "select * from mes_vendor_sync_state where supplier=?", SUP["CODE"])
            self.assertEqual((state["status"], state["row_count"], state["disabled"], state["pending"]),
                             ("success", 0, 0, 1))
            self.assertTrue(state["success_at"])
            self.assertEqual(one(self.db, "select count(*) n from audit where action='MES分销关系同步'")["n"], 1)
            log=rows(self.db,"select action,detail from audit where actor='mes-vendor-sync'")
            self.assertEqual(len(log),1)
            detail=json.loads(log[0]["detail"])
            self.assertEqual(detail["snapshot"],mixed.digest)
            self.assertEqual(detail["action"],"added")
            for field in ("item","supplier","mpn","brand","active","exempt"):
                self.assertEqual(detail[field],original[field])

    def test_only_explicit_disabled_evidence_can_stop_and_active_can_resume(self):
        self.assertEqual(self.sync(snapshot(OFF)), {"rows": 1})
        self.assertFalse(self.relations())
        self.assertEqual(self.sync(snapshot())["added"], 1)
        original, = self.relations()
        self.assertEqual(self.sync(snapshot(OFF)), {"rows": 1, "disabled": 1})
        self.assertEqual(self.relations(), [dict(original, active=0)])
        self.assertFalse(self.reference("sources")["active"])
        self.assertEqual(self.sync(snapshot(OFF)), {"rows": 1})
        self.assertEqual(self.sync(snapshot()), {"rows": 1, "resumed": 1})
        self.assertEqual(self.relations(), [original])
        self.assertTrue(self.reference("sources")["active"])
        self.assertEqual(self.count("mes_vendor_link"), 1)

    def test_supplier_code_wins_over_all_company_spellings_but_locations_are_required(self):
        different = (*KEY[:3], "另一家合成公司")
        self.assertEqual(self.sync(snapshot(key=different))["added"],1)
        self.assertEqual(self.sync(snapshot(OFF,other={different:ON})),{"rows":2})
        self.assertEqual(self.sync(snapshot(VendorSites(disabled={("","")},rows=1)))["pending"],1)
        self.assertEqual(self.relations()[0]["active"],1)
        self.assertEqual(self.sync(snapshot(OFF,key=different))["disabled"],1)
        self.assertEqual(self.sync(snapshot(key=(*KEY[:3],"")))["resumed"],1)
        self.assertEqual(self.count("relation"),1)

    def test_existing_erp_relation_is_never_owned_or_disabled_by_mes(self):
        self.assertEqual(self.send("syncpartsupplierrel", "original", SOURCE), 1)
        original, source = self.relations(), self.reference("sources")
        self.assertEqual(self.sync(snapshot()), {"rows": 1})
        self.assertEqual(self.sync(snapshot(OFF))["pending"], 1)
        self.assertEqual(self.relations(), original)
        self.assertEqual(self.reference("sources"), source)
        self.assertEqual(self.count("mes_vendor_link"), 0)

    def test_erp_takeover_and_new_stop_are_respected_even_with_cached_stop_index(self):
        cache = StopIndex()
        self.assertEqual(self.sync(snapshot(), stop_index=cache)["added"], 1)
        self.assertEqual(self.send("syncpartsupplierrel", "takeover", SOURCE), 1)
        self.assertEqual(self.count("mes_vendor_link"), 0)
        self.assertEqual(self.sync(snapshot(OFF), stop_index=cache)["pending"], 1)
        self.assertEqual(self.send("syncpartsupplierrel", "stop", dict(SOURCE, SUPPLIER_STATUS="0")), 1)
        self.assertEqual(self.sync(snapshot(), stop_index=cache)["pending"], 1)
        self.assertEqual(self.relations()[0]["active"], 0)
        self.assertIn((ITEM["CODE"], SUP["CODE"], MF["MPN_CODE"]), cache.stops)

    def test_employee_reaffirmation_removes_permission_to_change_the_relation(self):
        self.sync(snapshot())
        original, = self.relations()
        with self.db:
            apply(self.db, "relation", dict(original, active=True), {"role": "reviewer", "name": "测试员"})
        self.assertEqual(self.count("mes_vendor_link"), 0)
        self.assertEqual(self.sync(snapshot(OFF))["pending"], 1)
        self.assertEqual(self.relations(), [original])

    def test_frozen_supplier_rejected_without_writes(self):
        with self.db:
            self.db.execute("insert into gate(supplier,frozen) values(?,1)", (SUP["CODE"],))
        with self.assertRaises(VendorReadError):
            reconcile(self.db, snapshot(), apply=True)
        for table in ("relation", "mes_vendor_link", "mes_vendor_sync_state", "task", "notice"):
            self.assertEqual(self.count(table), 0, table)

    def test_mismatched_or_missing_masters_wait_while_valid_rows_apply(self):
        others = {("UNKNOWN", *KEY[1:]): ON, (KEY[0], "OTHER", *KEY[2:]): ON,
                  (*KEY[:2], "OTHER", KEY[3]): ON, (*KEY[:2], "", KEY[3]): ON}
        self.assertEqual(self.sync(snapshot(other=others)), {"rows": 5, "added": 1, "pending": 4})
        self.assertEqual(self.count("relation"), 1)
        self.assertEqual(self.count("mes_vendor_link"), 1)

    def test_distinct_models_share_vendor_and_keep_independent_status(self):
        second = dict(MF, MPN_MODEL_ID="008", MPN_MODEL_NAME="M2")
        self.assertEqual(self.send("syncpartmpnrel", "more", second), 1)
        another = (*KEY[:2], second["MPN_MODEL_NAME"], KEY[3])
        self.assertEqual(self.sync(snapshot(other={another: ON})), {"rows": 2, "added": 2})
        self.assertEqual(self.sync(snapshot(other={another: OFF})), {"rows": 2, "disabled": 1})
        self.assertEqual([r["active"] for r in self.relations()], [1, 0])
        self.assertEqual(self.count("mes_vendor_link"), 2)

    def test_duplicate_ids_share_one_source_and_flow_with_known_model(self):
        from erp_legacy_source import flow_supply
        newer=dict(MF,MPN_MODEL_ID="008",UPDATE_TIME="2017-01-04 11:41:24")
        self.assertEqual(self.send("syncpartmpnrel","more",newer),1)
        self.assertEqual(self.sync(snapshot()), {"rows":1,"added":1})
        self.assertEqual(self.sync(snapshot()), {"rows":1})
        self.assertEqual(self.count("relation"),1)
        source=self.reference("sources")
        self.assertEqual(source["details"]["model_id"],"008")
        for mid in ("007","008","local",""):
            native,rel,ref=flow_supply(self.db,dict(SOURCE,MPN_MODEL_ID=mid))
            self.assertEqual(ref["model_id"],"008")
            self.assertEqual(rel["mpn"],source["mpn"])
            self.assertEqual(native["supplier"],SUP["CODE"])
        self.assertEqual(self.sync(snapshot(OFF))["disabled"],1)
        self.assertEqual(self.sync(snapshot())["resumed"],1)

    def test_unnamed_duplicates_require_a_single_maker_identity_and_no_named_variants(self):
        from erp_legacy_source import flow_supply
        from vendor_identity import choose_model
        for mid in ("011","012"):
            self.assertEqual(self.send("syncpartmpnrel","twin"+mid,
                dict(MF,MPN_CODE="hardware",MPN_ID="018",MPN_MODEL_ID=mid,MPN_MODEL_NAME="")),1)
        snap=snapshot(key=(KEY[0],"hardware","/",KEY[3]))
        self.assertEqual(self.sync(snap),{"rows":1,"added":1})
        self.assertEqual(self.sync(snap),{"rows":1})
        for mid in ("011","012"):
            native,rel,ref=flow_supply(self.db,dict(SOURCE,MPN="hardware",MPN_ID="018",MPN_MODEL_ID=mid,MPN_MODEL=""))
            self.assertEqual(ref["model_id"],"012")
        sample=dict(item="A",part_id="1",manufacturer_id="1",manufacturer_code="X",model_id="1",active=True)
        self.assertIsNone(choose_model([sample,dict(sample,model_id="2",model_name="A")],""))
        self.assertIsNone(choose_model([sample,dict(sample,model_id="2",active=False)],""))

    def test_same_name_different_manufacturer_id_is_not_an_alias(self):
        self.assertEqual(self.send("syncpartmpnrel","more",dict(MF,MPN_MODEL_ID="008",MPN_ID="other")),1)
        self.assertEqual(self.sync(snapshot()),{"rows":1,"pending":1})
        self.assertFalse(self.relations())

    def test_unique_mes_variant_uses_erp_master_and_retains_original_for_stop(self):
        key=(*KEY[:2],"M1-X","different")
        self.assertEqual(self.sync(snapshot(key=key))["added"],1)
        source=self.reference("sources")["details"]
        self.assertEqual(source["model_name"],MF["MPN_MODEL_NAME"])
        self.assertTrue(source["remark2"].endswith("M1-X"))
        self.assertEqual(self.sync(snapshot(key=key)),{"rows":1})
        self.assertEqual(self.sync(snapshot(OFF,key=key))["disabled"],1)
        self.assertEqual(self.sync(snapshot(key=key))["resumed"],1)
        self.assertEqual(self.count("relation"),1)

    def test_multiple_real_variants_are_never_guessed(self):
        self.assertEqual(self.send("syncpartmpnrel","more",dict(MF,MPN_MODEL_ID="008",MPN_MODEL_NAME="M2")),1)
        self.assertEqual(self.sync(snapshot(key=(*KEY[:2],"M3","different")))["pending"],1)
        self.assertFalse(self.relations())

    def test_status_two_is_a_match_but_cannot_issue_until_reactivated(self):
        from erp_manual_batch import check
        self.assertEqual(self.send("syncpart","stop",dict(ITEM,STATUS="2")),1)
        self.assertEqual(self.sync(snapshot())["held"],1)
        self.assertEqual(self.relations()[0]["active"],0)
        self.assertIn("状态为 2",check(self.db,dict(item=KEY[0],supplier=SUP["CODE"],brand="",mpn="",reason="试验")))
        self.assertEqual(self.sync(snapshot())["held"],0)
        self.assertEqual(self.send("syncpart","resume",dict(ITEM,STATUS="1")),1)
        self.assertEqual(self.sync(snapshot())["resumed"],1)
        self.assertEqual(self.relations()[0]["active"],1)

    def test_stopped_model_cannot_authorize_active_supplier_link(self):
        self.assertEqual(self.send("syncpartmpnrel","stop",dict(MF,MPN_ENABLE="0")),1)
        self.assertEqual(self.sync(snapshot())["held"],1)
        self.assertEqual(self.relations()[0]["active"],0)
        self.assertEqual(self.sync(snapshot())["added"],0)
        self.assertEqual(self.send("syncpartmpnrel","resume",MF),1)
        self.assertEqual(self.sync(snapshot())["resumed"],1)

    def test_disabled_part_blocks_new_relationship(self):
        self.assertEqual(self.send("syncpart", "disabled", dict(ITEM, STATUS="0")), 1)
        self.assertEqual(self.sync(snapshot()), {"rows": 1, "pending": 1})
        self.assertFalse(self.relations())

    def test_unmapped_erp_stop_blocks_matching_mes_addition(self):
        self.assertEqual(self.send("syncpartsupplierrel", "unresolved",
                                   dict(SOURCE, SUPPLIER_STATUS="0", MPN_MODEL_ID="", MPN_MODEL="")), 0)
        self.assertEqual(self.sync(snapshot()), {"rows": 1, "pending": 1})
        self.assertFalse(self.relations())
