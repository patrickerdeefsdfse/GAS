import json
from contextlib import closing

from core import Problem, connect, initialize, one, rows
from erp import receive_batch
from erp_legacy import receive
from erp_reference import reference_record
from replay_pending_erp import candidates, retry
from test_erp_legacy_source import FLOW, ITEM, MF, SOURCE, SUP, USER
from test_workflows import DatabaseCase
from workflow import apply


class LegacyPushTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        self.db.execute("begin immediate")

    def send(self, kind, message, records):
        raw = json.dumps({"REQUESTS": records}, ensure_ascii=False).encode("utf-8")
        self.assertEqual(receive(self.db, kind, raw, message, USER),
                         {"STATUSCODE": 200, "MESSAGE": "请求成功", "DATA": ""})
        return one(self.db, """select * from erp_legacy_message where kind=? and message_id=?
                                order by id desc limit 1""", kind, message)

    def test_single_archive_audit_for_1000_items_and_manual_and_native_audits_survive(self):
        records = [{"CODE": f"00{n:04}", "NAME": f"物料{n}", "ID": n} for n in range(1000)]
        archive = self.send("syncpart", "large", records)
        result = json.loads(archive["result"])
        self.assertEqual(json.loads(archive["raw_payload"])["REQUESTS"], records)
        self.assertEqual((result["applied"], result["pending"], result["failed"]), (1000, 0, 0))
        self.assertEqual([r["row"] for r in result["rows"]], list(range(1, 1001)))
        self.send("syncpart", "large", records)
        audits = rows(self.db, "select action,detail from audit where actor=?", USER["name"])
        self.assertEqual([a["action"] for a in audits], ["ERP 旧协议接收"])
        self.assertEqual(json.loads(audits[0]["detail"])["digest"], archive["digest"])
        apply(self.db, "item", {"item":"000001", "description":"人工更正"}, USER)
        receive_batch(self.db, "items", {"batch_id":"native", "records":[{"item":"001", "description":"另一个物料"}]}, USER)
        self.assertEqual(one(self.db, "select count(*) n from audit where action='item'")["n"], 2)

    def test_numeric_technical_ids_only_and_org_conflicts_survive_missing_values(self):
        archive = self.send("syncpart","numeric",[
            {**ITEM,"CODE":"0007","ID":12,"REV":0,"STATUS":2},
            {**ITEM,"CODE":7}, {**ITEM,"ID":True}, {**ITEM,"ID":1.5}])
        self.assertEqual([r["status"] for r in json.loads(archive["result"])["rows"]],
                         ["APPLIED","ERROR","ERROR","ERROR"])
        self.send("syncpart","no-org",[{**ITEM,"CODE":"0007","COMPANY":None,"ID":12}])
        archive = self.send("syncpart","other-org",[{**ITEM,"CODE":"0007","COMPANY":"乙","ID":12}])
        self.assertEqual(json.loads(archive["result"])["pending"], 1)
        details = reference_record(self.db,"items",{"item":"0007"})["record"]["details"]
        self.assertEqual([details[k] for k in ("erp_id","revision","status_code","organization")], ["12","0","2","甲"])
        self.send("syncpart","part", [ITEM])
        maker = {**MF,"MPN_MODEL_CODE":"M-A","MPN_ID":1,"MPN_MODEL_ID":2,"COMPANY":"甲"}
        self.send("syncpartmpnrel","model", [maker])
        self.send("syncpartmpnrel","model-empty", [{**maker,"MPN_ID":None,"MPN_MODEL_ID":None,"COMPANY":None}])
        for key, other in (("COMPANY","乙"),("MPN_ID",3),("MPN_MODEL_ID",4)):
            archive = self.send("syncpartmpnrel","disagree-"+key, [{**maker,key:other}])
            self.assertEqual(json.loads(archive["result"])["pending"],1)

    def test_latest_only_replay_dependencies_and_task_idempotence(self):
        old = self.send("syncflow","event", [FLOW])
        batch = self.send("syncflow","event", [FLOW,"invalid record"])
        self.assertEqual(json.loads(batch["result"])["pending"],1)
        self.assertEqual(json.loads(batch["result"])["failed"],1)
        self.send("syncpartcategory","unmapped",[{}])
        tasks_before = one(self.db,"select count(*) n from task")
        self.assertEqual([b["id"] for b in candidates(self.db)], [batch["id"]])
        self.assertEqual(one(self.db,"select count(*) n from task"), tasks_before)
        with self.assertRaisesRegex(Problem,"更新版本"):
            retry(self.db, old["id"], "tester")
        for kind, record in (("syncsupplier",SUP),("syncpart",ITEM),("syncpartmpnrel",MF),("syncpartsupplierrel",SOURCE)):
            self.assertEqual(json.loads(self.send(kind,"dependency",[record])["result"])["applied"],1)
        outcome = retry(self.db,batch["id"],"tester")
        self.assertEqual([outcome[k] for k in ("retried","pending","failed","applied")], [1,0,1,1])
        self.assertEqual(retry(self.db,batch["id"],"tester")["retried"],0)
        self.assertEqual(candidates(self.db),[])
        self.assertEqual(one(self.db,"select count(*) n from task")["n"],1)
        after = one(self.db,"select * from erp_legacy_message where id=?",batch["id"])
        self.assertEqual((batch["raw_payload"],batch["digest"]),(after["raw_payload"],after["digest"]))
        self.assertEqual(json.loads(after["result"])["rows"][1], json.loads(batch["result"])["rows"][1])
