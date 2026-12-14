import json
import os
from contextlib import closing
from unittest.mock import patch

from app import app_for
from core import connect
from test_workflows import WorkbenchCase


class LegacyIntakeTest(WorkbenchCase):
    def setUp(self):
        mode = patch.dict(os.environ, {"ENV_ERP_V1_AUTH":"direct"})
        mode.start()
        self.addCleanup(mode.stop)
        super().setUp()
        self.machine = self.app.test_client(use_cookies=False)

    def send(self, action, raw):
        return self.machine.post("/SyncService/"+action, data=raw, content_type="application/json")

    def test_braced_guid_header_roundtrips_and_deduplicates(self):
        guid="{496F39A1-3E3B-4A2F-AC35-F5E11F34EE06}"
        body={"REQUESTS":[{"ID":"external","CODE":"QA-GUID","NAME":"测试","STATUS":"1"}]}
        for _ in range(2):
            response=self.machine.post("/SyncService/SyncSupplier",json=body,headers={"MESSAGE_HEADER":guid})
            self.assertEqual((response.status_code,response.json["STATUSCODE"]),(200,200))
        messages=self.get("/api/erp-console/legacy").json["messages"]
        self.assertEqual([r["message_id"] for r in messages],[guid])
        invalid=self.machine.post("/SyncService/SyncSupplier",json=body,headers={"MESSAGE_HEADER":"{bad json"})
        self.assertEqual((invalid.status_code,invalid.json["MESSAGE"]),(500,"MESSAGE_HEADER 格式无效"))

    def test_legacy_vendor_alias_replay_changed_payload_and_original_access(self):
        record = {"ID":"external","CODE":"QA-ABC","NAME":"测试供方","ADDRESS":"","STATUS":"1","NEW_COLUMN":"待使用"}
        envelope = {"MESSAGE_HEADER":{"MESSAGE_ID":"QA-LEG-1"},"REQUESTS":[record]}
        raw = json.dumps(envelope, ensure_ascii=False, indent=1).encode()
        accepted = self.send("SyncSupplier", raw)
        self.assertEqual(accepted.status_code,200)
        self.assertEqual(accepted.json,{"STATUSCODE":200,"MESSAGE":"请求成功","DATA":""})
        self.assertNotIn("Set-Cookie",accepted.headers)
        self.assertTrue(accepted.headers["X-Request-ID"])
        alias = self.machine.post("/api/erp/v1/batches/suppliers", json=envelope)
        self.assertEqual(alias.json, accepted.json)
        console = "/api/erp-console/legacy"
        self.assertEqual(len(self.get(console).json["messages"]), 1)
        entry = self.get(console).json["messages"][0]
        query = {k:entry[k] for k in ("kind","message_id","digest")}
        self.assertEqual(self.get(console,{**query,"download":"1"}).data,raw)
        self.assertEqual(self.machine.get(console, query_string={**query,"download":"1"}).status_code,401)
        self.get(console,user="vendor",status=403)
        record["NAME"] = "变更后的测试供方"
        self.assertEqual(self.send("SyncSupplier",json.dumps(envelope)).status_code,200)
        self.assertEqual(len(self.get(console).json["messages"]),2)
        results = self.send("GetSyncResult",json.dumps({"API_NAME":"SyncSupplier","MESSAGE_ID":"QA-LEG-1"}))
        self.assertEqual(results.json["DATA"]["TOTAL_STATUS"],1)
        self.assertEqual(results.json["DATA"]["ITEMS"],[{"ID":None,"STATUS":1,"ERROR":""}])
        self.assertNotIn("NEW_COLUMN",results.get_data(as_text=True))
        native = self.machine.get("/api/erp/v1/reference/suppliers?code=QA-ABC")
        self.assertEqual(native.json["DATA"]["record"]["name"],"变更后的测试供方")

    def test_all_ingress_routes_accept_without_message_id_and_pending_are_distinct(self):
        samples = {
            "SyncPart":{"CODE":"QA-I","NAME":"synthetic","STATUS":"2"},
            "SyncPartMpnRel":{"PART_CODE":"QA-I","MPN_CODE":"QA-M","MPN_NAME":"synthetic maker","MPN_ENABLE":"1"},
            "SyncPartSupplierRel":{"PART":"QA-I","MPN":"QA-M"},
            "SyncBom":{"PARENT_PART":"QA-I","ITEMS":[{"PART":"QA-P", "NUM":"1.05","REPLACE":["QA-F"]}]},
            "SyncFlow":{"ID":"QA-F","PART":"QA-I","OWNER":""},
            "SyncPartCategory":{"NAME":"synthetic"},
            "SyncUser":{"ACCOUNT":"synthetic"}
        }
        for kind, record in samples.items():
            with self.subTest(kind=kind):
                raw=json.dumps({"REQUESTS":[record]})
                current=self.send(kind,raw)
                self.assertEqual(current.status_code,200,current.json)
                from erp_legacy import payload_from
                message_id="GAS-"+payload_from(raw.encode())[2]
                self.assertEqual(current.json["DATA"], "")
                self.assertEqual(current.json,self.send(kind,raw).json)
                status = self.send("GetSyncResult",json.dumps({"API_NAME":kind,"MESSAGE_ID":message_id})).json["DATA"]["TOTAL_STATUS"]
                self.assertEqual(status,1 if kind in ("SyncPart","SyncPartMpnRel") else 0)
        self.assertEqual(len(self.get("/api/erp-console/legacy").json["messages"]),len(samples))
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select count(*) from task").fetchone()[0],0)
            self.assertIsNone(db.execute("select 1 from account where name='synthetic'").fetchone())

    def test_bad_payload_and_read_only_when_direct_is_off(self):
        self.assertEqual(self.send("SyncSupplier",b'{"REQUESTS":[],"REQUESTS":[]}').status_code,500)
        self.assertEqual(self.send("SyncSupplier",b'{"REQUESTS":[],"bad":1e999}').status_code,500)
        self.assertEqual(self.send("not-an-endpoint",b'{"REQUESTS":[]}').status_code,404)
        with patch.dict(os.environ, {"ENV_ERP_V1_AUTH":"session"}):
            current=app_for(self.database).test_client(use_cookies=False)
        self.assertEqual(current.post("/SyncService/SyncSupplier",json={"REQUESTS":[]}).status_code,404)
        self.assertEqual(self.machine.get("/SyncService/SyncSupplier").status_code,405)

    def test_batch_limit_preserves_archived_retry_and_full_receipt(self):
        from erp_legacy import SYNC_ROWS
        self.assertEqual(SYNC_ROWS,1000)
        message={"MESSAGE_HEADER":{"MESSAGE_ID":"BOUNDARY"},"REQUESTS":[{"NAME":"historic"}]*SYNC_ROWS}
        raw=json.dumps(message)
        query=json.dumps({"API_NAME":"SyncPartCategory","MESSAGE_ID":"BOUNDARY"})
        self.assertEqual(self.send("SyncPartCategory",raw).status_code,200)
        receipt=self.send("GetSyncResult",query).json
        self.assertEqual(receipt["DATA"]["TOTAL_STATUS"],0)
        self.assertEqual(len(receipt["DATA"]["ITEMS"]),SYNC_ROWS)
        with patch("erp_legacy.SYNC_ROWS",SYNC_ROWS-1):
            self.assertEqual(self.send("SyncPartCategory",raw).status_code,200)
            self.assertEqual(self.send("GetSyncResult",query).json,receipt)
        message["REQUESTS"].append({"NAME":"new"})
        rejected=self.send("SyncPartCategory",json.dumps(message))
        self.assertEqual(rejected.status_code,500)
        self.assertIn("1000",rejected.json["MESSAGE"])
        self.assertEqual(self.send("GetSyncResult",query).json,receipt)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select count(*) from erp_legacy_message").fetchone()[0],1)

    def test_bad_supplier_row_does_not_rollback_good_row_or_hide_permanent_error(self):
        envelope = {"MESSAGE_HEADER": {"MESSAGE_ID": "QA-PARTIAL-1"}, "REQUESTS": [
            {"CODE": "QA-BAD", "NAME": "Invalid ERP status", "STATUS": "9"},
            {"CODE": "QA-GOOD", "NAME": "Confirmed ERP supplier", "STATUS": "1"},
        ]}
        self.assertEqual(self.send("SyncSupplier", json.dumps(envelope)).status_code, 200)
        query = {"API_NAME":"SyncSupplier", "MESSAGE_ID":"QA-PARTIAL-1"}
        data = self.send("GetSyncResult", json.dumps(query)).json["DATA"]
        self.assertEqual(data["TOTAL_STATUS"], 2)
        self.assertEqual([r["STATUS"] for r in data["ITEMS"]], [2, 1])
        self.assertNotIn("Invalid ERP status", json.dumps(data))
        with closing(connect(self.database)) as db:
            self.assertIsNone(db.execute("select code from supplier_master where code=?", ("QA-BAD",)).fetchone())
            self.assertIsNotNone(db.execute("select code from supplier_master where code=?", ("QA-GOOD",)).fetchone())

    def test_staff_can_review_legacy_bom_and_flow_without_activating_them(self):
        def submit(action, records):
            body = json.dumps({"REQUESTS": records})
            self.assertEqual(self.send(action, body).status_code, 200)
            entry = self.get("/api/erp-console/legacy").json["messages"][0]
            return {**{k: entry[k] for k in ("kind", "message_id", "digest")}, "preview": "1"}

        submit("SyncPart", [{"CODE": "QA-004", "NAME": "Parent", "STATUS": "2"}])
        submit("SyncSupplier", [{"CODE": "QA-DEAD", "NAME": "Vendor", "STATUS": "0"}])
        flow = {"PART": "QA-004", "SUPPLIER": "QA-DEAD", "MPN": "Test maker", "MPN_MODEL_ID": "00012"}
        query = submit("SyncFlow", [flow, {**flow, "PART": "QA-MISSING"}, flow])
        console = "/api/erp-console/legacy"
        found = self.get(console, query).json["preview"]["rows"]
        self.assertEqual([row["references"] for row in found],
                         ["供应商已停用", "料号尚未同步、供应商已停用", "供应商已停用"])
        self.assertEqual(found[2]["duplicate_of"], 1)
        self.assertEqual(found[2]["model_id"], "00012")
        self.get(console, query, user="vendor", status=403)
        self.assertEqual(self.machine.get(console, query_string=query).status_code, 401)

        children = [{"PART": f"QA-C{i:03}", "NUM": "0.002", "REPLACE": ["QA-R001, QA-R002", "QA-R001"]}
                    for i in range(51)]
        children[0]["PART_ID"] = "QA-R001"
        children[1]["PART_ID"] = children[2]["PART_ID"] = "QA-R002"
        children[50]["REPLACE"].append("QA-UNMAPPED")
        query = submit("SyncBom", [{"PARENT_PART": "QA-004", "PARENT_PART_ID": "00004", "ITEMS": children}])
        parent = self.get(console, query).json["preview"]["rows"][0]
        self.assertEqual((parent["references"], parent["child_count"], parent["item_id"]), ("已找到主数据", 51, "00004"))
        first = self.get(console, {**query, "parent": 1}).json["preview"]
        second = self.get(console, {**query, "parent": 1, "page": 2}).json["preview"]
        self.assertTrue(first["has_more"])
        self.assertEqual(second["total"], 51)
        self.assertEqual(second["rows"][0]["item"], "QA-C050")
        self.assertEqual(second["rows"][0]["quantity"], "0.002")
        self.assertEqual(second["rows"][0]["unit"], "")
        self.assertEqual(second["rows"][0]["replacement_list"], ["QA-R001", "QA-R002", "QA-UNMAPPED"])
        self.assertEqual(second["rows"][0]["replacement_matches"], ["QA-R001 → QA-C000"])
        self.assertEqual(second["rows"][0]["replacement_unresolved"],
                         ["QA-R002（报文中料号冲突）", "QA-UNMAPPED（无对应料号）"])
        self.get(console, {**query, "parent": 0}, status=400)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select count(*) from task").fetchone()[0], 0)
            self.assertEqual(db.execute("select count(*) from bom").fetchone()[0], 0)
