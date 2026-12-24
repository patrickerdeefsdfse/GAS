"""End-to-end automatic applications with gated timing and preserved ERP receipts."""
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from unittest.mock import patch

import erp_account_dispatch as gate
from core import Problem, audit, connect, control, initialize, one, receive
from portal import task_list,task_for,task_flow_events
from test_erp_flow_retry import AUTO
import test_erp_flow_retry as fixture
from test_erp_legacy_source import SUP,VENDOR
from test_workflows import DatabaseCase


def today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()


class AccountDispatchTests(DatabaseCase):
    masters=fixture.FlowRetryTests.masters
    send=fixture.FlowRetryTests.send
    detail=fixture.FlowRetryTests.detail
    count=fixture.FlowRetryTests.count

    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=self.enterContext(closing(connect(self.database)))
        self.masters()

    def task(self):
        with self.db:
            return one(self.db,"select t.*,n.flow_no from task t join task_flow_number n on n.task_id=t.id")

    def account(self,active=1):
        with self.db:
            self.db.execute("insert into account(name,role,supplier,salt,digest,enabled) values(?,?,?,?,?,?)",
                            ("partner","supplier",SUP["CODE"],b"s",b"d",active))

    def test_activation_release_preserves_number_revalidates_and_notifies_once(self):
        db=self.db
        gate.enable(db,today())
        self.assertEqual(self.send("syncflow","auto",AUTO),1)
        self.assertEqual(self.send("syncflow","again",AUTO),1)
        self.assertEqual(self.count("task"),1)
        item=self.task()
        self.assertTrue(item["account_hold"])
        self.assertFalse(item["issued"] or item["due"])
        self.assertEqual(self.count("notice"),0)
        self.assertTrue(self.detail("auto")["rows"][0]["account_hold"])
        with db:
            self.assertEqual(task_list(db,SUP["CODE"]),[])
            self.assertIsNone(task_for(db,item["id"],VENDOR))
            self.assertTrue(control(db,SUP["CODE"],"purchase")["allowed"])
            self.assertEqual(task_flow_events(db,task_list(db)[0])[0]["result"],"暂未计时")
            with self.assertRaises(Problem):
                receive(db,item["id"],SUP["CODE"])
        self.assertEqual(gate.release(db),0)
        self.account()
        self.assertEqual(gate.release(db),0)
        with db:
            audit(db,"partner","供应商邮箱激活",{})
            db.execute("update relation set active=0")
        self.assertEqual(gate.release(db),0)
        with db:
            db.execute("update relation set active=1,exempt='免认证'")
        self.assertEqual(gate.release(db),0)
        with db:
            db.execute("update relation set exempt=''")
            db.execute("update sla set days=9 where kind='首次认证'")
            db.execute("insert into contact(supplier,name,email) values(?,?,?)",(SUP["CODE"],"用户","qa@example.com"))
        with patch.object(gate,"notify",side_effect=RuntimeError), self.assertRaises(RuntimeError):
            gate.release(db)
        self.assertTrue(self.task()["account_hold"])
        self.assertEqual(gate.release(db),1)
        self.assertEqual(gate.release(db),0)
        t=self.task()
        self.assertEqual((t["account_hold"],t["flow_no"],t["issued"],t["due"]),
                         (0,item["flow_no"],today().isoformat(),(today()+timedelta(days=9)).isoformat()))
        with db:
            self.assertEqual(len(task_list(db,SUP["CODE"])),1)
            self.assertEqual(one(db,"select status from notice")["status"],"待投递")
            receive(db,item["id"],SUP["CODE"])
        self.assertEqual(self.count("notice"),1)

    def test_unnotified_current_batch_only(self):
        db=self.db
        self.send("syncflow","old",AUTO)
        t=self.task()
        self.assertEqual(gate.enable(db,datetime.fromisoformat(t["issued"]).date()),1)
        self.assertEqual(gate.enable(db,today()),0)
        self.account(0)
        with db:
            db.execute("insert into supplier_login_device values('1','partner','2020-01-01','','')")
            self.assertEqual(one(db,"select status from notice")["status"],"暂存待激活")
        self.assertEqual(gate.release(db),0)
        with db:
            db.execute("update account set enabled=1 where name='partner'")
        self.assertEqual(gate.release(db),1)
        with db:
            self.assertEqual(one(db,"select status from notice")["status"],"缺联系人")
        self.assertEqual(self.task()["flow_no"],t["flow_no"])

    def test_already_delivered_untouched(self):
        self.send("syncflow","issued",AUTO)
        original=self.task()
        with self.db:
            self.db.execute("update notice set status='已投递',recipient='qa@example.com'")
        self.assertEqual(gate.enable(self.db,datetime.fromisoformat(original["issued"]).date()),0)
        self.assertEqual(self.task(),original)

    def test_manual_still_immediate(self):
        gate.enable(self.db,today())
        self.send("syncflow","manual",dict(AUTO,TYPE="0"))
        self.assertFalse(self.task()["account_hold"])
        self.assertTrue(self.task()["due"])
