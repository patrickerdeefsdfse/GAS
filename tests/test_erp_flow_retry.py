"""Exercise late delivery with real ERP envelopes, receipts, task and notice writes."""
import json
from contextlib import closing
from unittest.mock import patch

import erp_flow_retry as retry
from core import connect,initialize,one
from erp_legacy import console,receive,receipt
from test_erp_legacy_source import USER,SUP,ITEM,MF,SOURCE,FLOW
from test_workflows import DatabaseCase


AUTO={**FLOW,"ID":FLOW["PART_ID"],"MPN_ID":MF["MPN_ID"],"MPN_MODEL_ID":SUP["ID"]}


class FlowRetryTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=self.enterContext(closing(connect(self.database)))

    def send(self,kind,mid,*records):
        raw=json.dumps({"MESSAGE_HEADER":{"MESSAGE_ID":mid},"REQUESTS":records}).encode()
        with self.db:
            self.db.execute("begin immediate")
            receive(self.db,kind,raw,None,USER)
            return receipt(self.db,{"API_NAME":kind,"MESSAGE_ID":mid})["DATA"]["TOTAL_STATUS"]

    def masters(self):
        for kind,record in (("syncsupplier",SUP),("syncpart",ITEM),
                            ("syncpartmpnrel",MF),("syncpartsupplierrel",SOURCE)):
            self.assertEqual(self.send(kind,"masters",record),1)

    def detail(self,mid):
        with self.db:
            record=one(self.db,"select digest from erp_legacy_message where kind='syncflow' and message_id=? order by id desc limit 1",mid)
            return console(self.db,dict(record,kind="syncflow",message_id=mid))["message"]

    def count(self,table):
        with self.db:
            return one(self.db,"select count(*) n from "+table)["n"]

    def run_job(self,**kwargs):
        self.db.commit()
        return retry.run(self.db,apply=True,**kwargs)

    def test_delayed_data_across_tables_duplicate_rows_and_repeat(self):
        retry.configure(self.db,True)
        self.assertEqual(self.send("syncflow","f",AUTO,AUTO,dict(AUTO,TYPE=1)),0)
        self.assertEqual(self.run_job()["waiting"],3)
        self.assertIn("料号",self.detail("f")["rows"][0]["auto_retry_reason"])
        self.masters()
        self.assertEqual(retry.run(self.db)["ready"],3)
        self.assertTrue(self.detail("f")["auto_retry_eligible"])
        self.assertEqual(self.detail("f")["rows"][0]["auto_retry"],"ready")
        self.assertEqual(self.count("task"),0)
        result=self.run_job()
        self.assertEqual((result["applied"],result["skipped"],result["errors"]),(1,2,0))
        detail=self.detail("f")
        self.assertEqual((detail["applied"],detail["pending"],detail["failed"]),(3,0,0))
        self.assertEqual([r["auto_retry"] for r in detail["rows"]],["applied","skipped","skipped"])
        self.assertEqual(self.send("syncflow","f",AUTO,AUTO,dict(AUTO,TYPE=1)),1)
        self.assertEqual(self.run_job()["checked"],0)
        self.assertEqual([self.count(t) for t in ("task","notice","erp_v2_cert_request")],[1,1,1])
        with self.db:
            task=one(self.db,"select * from task")
            self.assertEqual({r["task_id"] for r in detail["rows"]},{task["id"]})
            source=one(self.db,"select item,supplier,brand,mpn from relation")
            self.assertEqual({k:task[k] for k in source},source)
            self.assertEqual((task["item"],task["supplier"]),(ITEM["CODE"],SUP["CODE"]))
            self.assertIn(SOURCE["MPN_MODEL_ID"],task["mpn"])
            self.assertEqual(one(self.db,"select count(*) n from audit where action='ERP 认证申请自动复核'")["n"],3)

    def test_no_backlog_no_manual_and_only_latest_revision(self):
        self.send("syncflow","history",AUTO)
        self.assertFalse(self.run_job()["enabled"])
        original=retry.configure(self.db,True)
        self.send("syncflow","history",dict(AUTO,REMARK1="updated"))
        self.send("syncflow","a",AUTO)
        self.send("syncflow","a",dict(AUTO,TYPE=0))
        self.send("syncflow","mixed",dict(AUTO,TYPE="0"),dict(AUTO,TYPE="1"))
        self.assertEqual(retry.configure(self.db,True)["after_id"],original["after_id"])
        self.masters()
        self.assertFalse(self.detail("history")["auto_retry_eligible"])
        data=self.run_job()
        self.assertEqual((data["manual"],data["applied"],data["errors"]),(2,1,0))
        self.assertEqual(self.detail("a")["pending"],1)
        self.assertEqual(self.detail("history")["pending"],1)
        self.assertEqual(self.detail("mixed")["pending"],1)
        self.assertEqual(self.detail("mixed")["rows"][0]["auto_retry"],"manual")
        self.assertEqual(self.count("task"),1)

    def test_recheck_after_competing_writes(self):
        retry.configure(self.db,True)
        self.send("syncflow","a",AUTO)
        self.masters()
        attempt=retry._apply_one
        def disable(db,*args):
            with db:
                db.execute("update relation set active=0")
            return attempt(db,*args)
        with patch.object(retry,"_apply_one",side_effect=disable):
            self.assertEqual(self.run_job()["changed"],1)
        self.assertEqual(self.run_job()["manual"],1)
        self.assertEqual(self.count("task"),0)
        with self.db:
            self.db.execute("update relation set active=1,exempt='免认证'")
        self.assertEqual(self.run_job()["manual"],1)
        with self.db:
            self.db.execute("update relation set exempt=''")
            self.db.execute("insert into qa_fixture_source(item,supplier) values(?,?)",(ITEM["CODE"],SUP["CODE"]))
        self.assertEqual(self.run_job()["manual"],1)
        self.assertEqual(self.count("notice"),0)

    def test_task_completed_while_waiting_is_not_reopened(self):
        retry.configure(self.db,True)
        self.send("syncflow","f",AUTO)
        self.masters()
        with self.db:
            task=self.db.execute("""insert into task(item,supplier,kind,brand,mpn,state,reason,issued,due)
                select item,supplier,'首次认证',brand,mpn,'CLOSED','人工补发','2026-01-01','2026-01-16' from relation""").lastrowid
            self.db.execute("insert into task_final_material_checks(task_id,result,structure,closed_at) values(?,'{}','{}',?)",
                            (task,retry.utc_now()))
        stats=self.run_job()
        self.assertEqual((stats["skipped"],stats["applied"]),(1,0))
        self.assertEqual(self.count("task"),1)
        self.assertEqual(self.detail("f")["rows"][0]["task_id"],task)
        self.assertEqual(self.count("notice"),0)

    def test_timer_failure_rolls_back_then_recovers_and_obeys_limit(self):
        retry.configure(self.db,True)
        self.send("syncflow","a",AUTO,AUTO,AUTO)
        self.masters()
        with patch.object(retry,"audit",side_effect=RuntimeError("test")):
            self.assertEqual(self.run_job()["errors"],3)
        self.assertEqual([self.count(t) for t in ("task","notice","erp_v2_cert_request")],[0,0,0])
        self.assertEqual(self.detail("a")["pending"],3)
        self.assertEqual(self.run_job(limit=1)["applied"],1)
        self.assertEqual(self.run_job(limit=1)["skipped"],1)
        self.assertEqual(self.detail("a")["pending"],1)
        self.assertEqual(self.run_job(limit=1)["skipped"],1)
        self.assertEqual(self.run_job(limit=1)["checked"],0)
        self.assertEqual(self.count("task"),1)

    def test_superseded_after_planning_and_pause(self):
        retry.configure(self.db,True)
        self.send("syncflow","x",AUTO)
        self.masters()
        original=retry._apply_one
        def update(db,*args):
            self.send("syncflow","x",dict(AUTO,PART="MISSING"))
            return original(db,*args)
        with patch.object(retry,"_apply_one",side_effect=update):
            self.assertEqual(self.run_job()["changed"],1)
        self.assertEqual(self.count("task"),0)
        retry.configure(self.db,False)
        self.assertFalse(self.run_job()["enabled"])
        retry.configure(self.db,True)
        self.assertFalse(self.detail("x")["auto_retry_eligible"])
        self.assertEqual(self.run_job()["checked"],0)

    def test_damaged_receipt_is_not_replayed(self):
        retry.configure(self.db,True)
        self.send("syncflow","bad",AUTO)
        self.send("syncflow","good",dict(AUTO,TYPE="0"))
        self.masters()
        with self.db:
            self.db.execute("update erp_legacy_message set digest='changed' where message_id='bad'")
        result=self.run_job()
        self.assertEqual((result["errors"],result["manual"]),(1,1))
        self.assertEqual(self.count("task"),0)

    def test_two_workers_and_newer_pending_application_share_task(self):
        retry.configure(self.db,True)
        self.send("syncflow","a",AUTO)
        self.masters()
        self.assertEqual(self.send("syncflow","b",dict(AUTO,ID="independent")),1)
        with self.db:
            cfg=retry.policy(self.db)
            work,_=retry._plan(self.db,cfg,retry.Counter(),50)
        self.assertEqual(len(work),1)
        self.assertEqual(retry._apply_one(self.db,*work[0]),"skipped")
        self.assertEqual(retry._apply_one(self.db,*work[0]),"changed")
        self.assertEqual(self.count("task"),1)
        self.assertEqual(self.count("notice"),1)

    def test_updated_master_for_nonbusiness_supplier_is_held(self):
        retry.configure(self.db,True)
        self.send("syncflow","a",AUTO)
        self.masters()
        with self.db:
            self.db.execute("update supplier_master set source='内部测试'")
        self.assertEqual(self.run_job()["manual"],1)
        self.assertEqual(self.count("task"),0)

    def test_staff_only_delivery_hints_for_live_and_legacy_receipts(self):
        self.masters()
        self.assertEqual(self.send("syncflow","real",AUTO,AUTO),1)
        with self.db:
            raw=one(self.db,"select result from erp_legacy_message where kind='syncflow'")["result"]
            before=json.loads(raw)
            task=before["rows"][0]["task_id"]
            self.assertEqual(before["rows"][1]["task_id"],task)
            self.assertNotIn("delivery_hint",raw)
            self.db.execute("update notice set status='已关闭邮件推送' where kind='任务下发'")
            public=receipt(self.db,{"API_NAME":"syncflow","MESSAGE_ID":"real"})["DATA"]
            self.assertNotIn("task_id",json.dumps(public))
        info=self.detail("real")["rows"][0]["delivery_hint"]
        self.assertIn("未开通供应商账号",info)
        self.assertIn("已关闭邮件推送",info)
        with self.db:
            native=one(self.db,"select * from erp_v2_cert_request")
            old="legacy-flow-"+retry.reference_key([AUTO["ID"],AUTO["PART"],AUTO["SUPPLIER"],AUTO["MPN"],MF["MPN_MODEL_ID"]])
            self.db.execute("update erp_v2_cert_request set request_id=? where request_id=?",(old,native["request_id"]))
            for row in before["rows"]:
                del row["task_id"]
            self.db.execute("update erp_legacy_message set result=? where kind='syncflow'",(json.dumps(before),))
        self.assertEqual(self.detail("real")["rows"][0]["task_id"],task)
        self.assertEqual(self.count("task"),1)
