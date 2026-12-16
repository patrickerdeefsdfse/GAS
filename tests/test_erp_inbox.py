import json
from contextlib import closing
from unittest.mock import patch

from core import Problem,connect,initialize,one
from erp_legacy import console,receive
from replay_pending_erp import retry,retry_all
from test_erp_legacy_source import FLOW,ITEM,MF,SOURCE,SUP,USER
from test_workflows import DatabaseCase


class ErpInboxTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=self.enterContext(closing(connect(self.database)))

    def send(self,kind,mid,*records):
        with self.db:
            self.db.execute("begin immediate")
            raw=json.dumps({"REQUESTS":records}).encode()
            receive(self.db,kind,raw,mid,USER)
            return one(self.db,"select id from erp_legacy_message where kind=? and message_id=?",kind,mid)["id"]

    def test_paging_past_100_filters_calendar_and_global_summary(self):
        with self.db:
            self.db.executemany("""insert into erp_legacy_message
                (kind,message_id,digest,raw_payload,received_at,row_count,result) values (?,?,?,?,?,?,?)""",
                [("syncpart",f"ID-{n}",str(n),"{}","2026-12-09T16:00:00.000000+00:00",2,
                  json.dumps({"applied":2,"failed":0,"pending":0,"rows":[]})) for n in range(104)])
        message=self.send("syncpartsupplierrel","mixed_%",SOURCE,"invalid")
        with self.db:
            self.db.execute("update erp_legacy_message set received_at=? where id=?",
                            ("2026-12-09T15:59:59.999999+00:00",message))
            first=console(self.db,{})
            self.assertEqual((first["total"],len(first["messages"])),(105,50))
            last=console(self.db,{"page":"3"})
            self.assertEqual([r["message_id"] for r in last["messages"]],["ID-4","ID-3","ID-2","ID-1","ID-0"])
            for status in ["PENDING","ERROR"]:
                data=console(self.db,{"status":status,"method":"SyncPartSupplierRel","q":"_%","from":"2026-12-09","to":"2026-12-09"})
                self.assertEqual([r["message_id"] for r in data["messages"]],["mixed_%"])
                self.assertEqual(sum(r["batches"] for r in data["summary"]),105)
                self.assertEqual(sum(r["pending_batches"] for r in data["summary"]),1)
            self.assertEqual(console(self.db,{"from":"2026-12-10","status":"APPLIED"})["total"],104)
            self.assertEqual(console(self.db,{"batch_id":"ID-1"})["total"],1)
            self.assertEqual(console(self.db,{"q":"SyncPartSupplier"})["total"],1)
            for invalid in [{"limit":"101"},{"page":"-1"},{"from":"2026-12-12","to":"2026-12-11"},{"status":"bad"}]:
                with self.assertRaises(Problem):
                    console(self.db,invalid)

    def test_dry_run_and_ordered_replay_skip_failure_and_never_duplicate(self):
        broken=self.send("syncpartsupplierrel","broken",SOURCE)
        self.send("syncflow","flow",FLOW)
        self.send("syncpartsupplierrel","good",SOURCE)
        for kind,record in (("syncsupplier",SUP),("syncpart",ITEM),("syncpartmpnrel",MF)):
            self.send(kind,"seed",record)
        planned=retry_all(self.db,"tester",dry_run=True)
        self.assertEqual((planned["batches"],planned["plan"]["syncflow"]["pending_rows"]),(3,1))
        with self.db:
            self.assertEqual(one(self.db,"select count(*) n from task")["n"],0)
        def flaky(db,archive,actor,*,bulk):
            if archive==broken:
                db.execute("insert into item(code,description) values('ROLLBACK','fixture')")
                raise Problem("隔离测试错误")
            return retry(db,archive,actor,bulk=bulk)
        with patch("replay_pending_erp.retry",side_effect=flaky):
            result=retry_all(self.db,"tester",dry_run=False)
        self.assertEqual((result["applied_rows"],result["failed_batches"][0]["id"]),(2,broken))
        second=retry_all(self.db,"tester",dry_run=False)
        self.assertEqual((second["pending_rows"],second["applied_rows"]),(1,0))
        with self.db:
            self.assertFalse(one(self.db,"select 1 from item where code='ROLLBACK'"))
            self.assertEqual(one(self.db,"select count(*) n from task")["n"],1)

    def test_bulk_does_not_overwrite_newer_supply_relationship_from_different_message(self):
        self.send("syncpartsupplierrel","old",SOURCE)
        for kind,record in (("syncsupplier",SUP),("syncpart",ITEM),("syncpartmpnrel",MF)):
            self.send(kind,"seed",record)
        self.send("syncpartsupplierrel","new",{**SOURCE,"SUPPLIER_STATUS":"0"})
        result=retry_all(self.db,"tester",dry_run=False)
        self.assertEqual((result["pending_rows"],result["applied_rows"]),(1,0))
        with self.db:
            self.assertEqual(one(self.db,"select active from relation")["active"],0)

    def test_erp_retransmit_cannot_reenable_newer_disabled_source_or_issue_task(self):
        original=self.send("syncpartsupplierrel","older",SOURCE)
        for kind,record in (("syncsupplier",SUP),("syncpart",ITEM),("syncpartmpnrel",MF)):
            self.send(kind,"seed",record)
        self.send("syncpartsupplierrel","disable",{**SOURCE,"SUPPLIER_STATUS":"0"})
        for _ in range(2):
            self.assertEqual(self.send("syncpartsupplierrel","older",SOURCE),original)
        self.send("syncflow","after-replay",FLOW)
        with self.db:
            self.assertEqual(one(self.db,"select active from relation")["active"],0)
            old=json.loads(one(self.db,"select result from erp_legacy_message where id=?",original)["result"])
            self.assertEqual(old["pending"],1)
            self.assertIn("保留现状",old["rows"][0]["reason"])
            for table in ("task","notice"):
                self.assertEqual(one(self.db,f"select count(*) n from {table}")["n"],0)
        self.send("syncpartsupplierrel","real-update",SOURCE)
        with self.db:
            self.assertEqual(one(self.db,"select active from relation")["active"],1)

    def test_single_archive_replay_preserves_newer_enable_and_accepts_missing_model(self):
        second={**SOURCE,"MPN_MODEL_ID":"099","MPN_MODEL":"M2"}
        original=self.send("syncpartsupplierrel","older",{**SOURCE,"SUPPLIER_STATUS":"0"},second)
        for kind,record in (("syncsupplier",SUP),("syncpart",ITEM),("syncpartmpnrel",MF)):
            self.send(kind,"seed",record)
        self.send("syncpartsupplierrel","newer",SOURCE)
        with self.db:
            self.db.execute("begin immediate")
            before=one(self.db,"select raw_payload,digest from erp_legacy_message where id=?",original)
            outcome=retry(self.db,original,"tester")
            self.assertEqual((outcome["pending"],outcome["newly_applied"]),(1,1))
            self.assertEqual(retry(self.db,original,"tester")["newly_applied"],0)
            self.assertEqual(one(self.db,"select count(*) n from relation where active=1")["n"],2)
            self.assertEqual(one(self.db,"select raw_payload,digest from erp_legacy_message where id=?",original),before)

    def test_pending_newer_change_can_replace_older_status_once_dependency_arrives(self):
        self.send("syncsupplier","seed",SUP)
        self.send("syncpart","seed",ITEM)
        self.send("syncpartmpnrel","disabled",{**MF,"MPN_ENABLE":"0"})
        self.send("syncpartsupplierrel","initial",{**SOURCE,"SUPPLIER_STATUS":"0"})
        with patch("erp_legacy.utc_now",return_value="2099-10-01T12:00:00.000000+00:00"):
            enable=self.send("syncpartsupplierrel","enable",SOURCE)
        self.send("syncpartmpnrel","enabled",MF)
        with self.db:
            self.db.execute("begin immediate")
            self.assertEqual(retry(self.db,enable,"tester")["newly_applied"],1)
            self.assertEqual(one(self.db,"select active from relation")["active"],1)

    def test_repeated_unchanged_disable_still_supersedes_pending_enable(self):
        self.send("syncsupplier","seed",SUP)
        self.send("syncpart","seed",ITEM)
        self.send("syncpartmpnrel","disabled",{**MF,"MPN_ENABLE":"0"})
        disabled={**SOURCE,"SUPPLIER_STATUS":"0"}
        self.send("syncpartsupplierrel","initial",disabled)
        self.send("syncpartsupplierrel","enable",SOURCE)
        self.send("syncpartsupplierrel","still-disabled",disabled)
        self.send("syncpartmpnrel","enabled",MF)
        self.send("syncpartsupplierrel","enable",SOURCE)
        with self.db:
            self.assertEqual(one(self.db,"select active from relation")["active"],0)

    def test_previously_pending_source_rows_follow_their_original_batch_order(self):
        disabled={**SOURCE,"SUPPLIER_STATUS":"0"}
        mid=self.send("syncpartsupplierrel","multiple",SOURCE,disabled)
        self.send("syncsupplier","seed",SUP)
        self.send("syncpart","seed",ITEM)
        self.send("syncpartsupplierrel","multiple",SOURCE,disabled)
        with self.db:
            self.assertEqual(one(self.db,"select active from relation")["active"],0)
            self.assertEqual(json.loads(one(self.db,"select result from erp_legacy_message where id=?",mid)["result"])["pending"],0)

    def test_replaying_old_unmapped_masters_cannot_replace_more_recent_data(self):
        # Earlier mapping versions could retain unmapped master rows as pending.
        for kind,record,update in (("syncsupplier",SUP,{"STATUS":"0"}),("syncpart",ITEM,{"NAME":"新名称"}),
                                   ("syncpartmpnrel",MF,{"MPN_ENABLE":"0"})):
            original=self.send(kind,"original",record)
            with self.db:
                pending={"applied":0,"pending":1,"failed":0,"rows":[{"row":1,"status":"PENDING","reason":"未映射"}]}
                self.db.execute("update erp_legacy_message set result=? where id=?",(json.dumps(pending),original))
            self.send(kind,"latest",{**record,**update})
            self.send(kind,"original",record)
            with self.db:
                current=json.loads(one(self.db,"select result from erp_legacy_message where id=?",original)["result"])
                self.assertEqual(current["pending"],1)
        with self.db:
            self.assertEqual(one(self.db,"select active from supplier_master where code=?",SUP["CODE"])["active"],0)
            self.assertEqual(one(self.db,"select description from item where code=?",ITEM["CODE"])["description"],"新名称")
            maker=one(self.db,"select payload from erp_reference where kind='manufacturers'")
            self.assertFalse(json.loads(maker["payload"])["active"])
