"""Verify protocol negotiation and public projections against the real workflow database."""
import json
from contextlib import closing
from unittest.mock import patch

from test_workflows import WorkbenchCase, ITEM, MATERIAL, ORDER, RELATION, SUPPLIER
from core import ReportChecks, connect, one
from files import stored_file_bytes
from mcp_platform import SUPPORTED_VERSIONS, catalogue, dispatch


class McpWorkflowTests(WorkbenchCase):
    employee = {"role": "reader", "name": "iam:synthetic"}

    def rpc(self, db, method, params=None, **overrides):
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}, **overrides}
        return dispatch(db, self.employee, payload)

    def call(self, db, name, args, success=True):
        response, http = self.rpc(db, "tools/call", {"name": name, "arguments": args})
        self.assertEqual(http, 200)
        self.assertIs(response["result"]["isError"], not success)
        raw = response["result"]["content"][0]["text"]
        return json.loads(raw) if success else raw

    def test_negotiation_notifications_and_roles(self):
        for version in (*SUPPORTED_VERSIONS, "another-version"):
            reply, code = self.rpc(None, "initialize", {"protocolVersion": version})
            self.assertEqual(code, 200)
            self.assertEqual(reply["result"]["protocolVersion"],
                             version if version in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0])
        listed, _ = self.rpc(None, "tools/list")
        self.assertEqual(listed["result"]["tools"], catalogue(self.employee))
        self.assertEqual(len(listed["result"]["tools"]), 4)
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in listed["result"]["tools"]))
        notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        self.assertEqual(dispatch(None, self.employee, notification), (None, 202))
        for role in ("supplier", "integration", "supplier_portal"):
            self.assertEqual(catalogue({"role": role}), [])
            self.assertEqual(dispatch(None, {"role": role}, notification)[1], 403)
        for payload in ([], {}, None, {"jsonrpc": "2.0", "id": None, "method": "ping"}):
            reply, code = dispatch(None, self.employee, payload)
            self.assertEqual(code, 400)
            self.assertEqual(reply["error"]["code"], -32600)
        self.assertEqual(self.rpc(None, "tools/call", {"name": ["bad"]})[0]["error"]["code"], -32602)

    def test_flow_and_certification_follow_erp_and_do_not_expose_evidence(self):
        task_id = self.setup_material()
        self.publish()
        self.act("link", self.link(), "vendor")
        self.standard()
        with closing(connect(self.database)) as db:
            task = self.call(db, "env_task_status", {"task_id": task_id})
            self.assertEqual(task["workflow_state"], "IN_PROGRESS")
            self.assertTrue(task["due"])
            material = self.call(db, "env_material_status", {"material": MATERIAL})
            self.assertEqual(material["report_counts"], {"msds": 1, "rohs": 1})
            self.assertEqual(set(material), {"id", "state", "revision", "report_counts"})
            public = self.call(db, "env_certification_status", RELATION)
            source = public["sources"][0]
            self.assertEqual(source["certification_state"], "NEEDS_REVIEW")
            self.assertEqual(source["task_id"], task_id)
            self.assertNotIn("values_json", json.dumps(public))
            self.assertNotIn("TEST-1.pdf", json.dumps(public))
            self.assertEqual(one(db, "select count(*) as n from assessment")["n"], 0)
        self.act("close", {"task": task_id})
        with closing(connect(self.database)) as db:
            public = self.call(db, "env_certification_status", {"item": ITEM, "supplier": SUPPLIER})
            self.assertEqual(public["sources"][0]["certification_state"], "CURRENT")
            self.assertEqual(public["sources"][0]["workflow_state"], "COMPLETED")
            self.assertNotIn("snapshot", json.dumps(public))

    def test_exact_task_lookup_pagination_input_validation(self):
        original = self.make_order()
        second = {**ORDER, "event_id":"SECOND-ORDER-EVENT", "order_no":"SECOND-ORDER"}
        self.assertEqual(self.act("order", second, "erp")["task"], original)
        with closing(connect(self.database)) as db, db:
            linked = self.call(db, "env_workflow_tasks", {"by":"order_no", "value":second["order_no"]})
            self.assertEqual([t["id"] for t in linked["tasks"]], [original])
            self.assertEqual(linked["tasks"][0]["order_no"], ORDER["order_no"])
            db.execute("insert into task(item,supplier,kind,state) values(?,?,'变更重认证','OPEN')", (ITEM,SUPPLIER))
            args = {"by": "item", "value": ITEM, "limit": 1}
            page = self.call(db, "env_workflow_tasks", args)
            self.assertEqual(page["tasks"][0]["id"], page["next_before_id"])
            last = self.call(db, "env_workflow_tasks", {**args, "before_id":page["next_before_id"]})
            self.assertLess(last["tasks"][0]["id"], page["next_before_id"])
            self.assertIsNone(last["next_before_id"])
            self.assertEqual(self.call(db, "env_workflow_tasks", {**args,"value":"%"})["tasks"], [])
            for bad in ({}, {"task_id":True}, {"task_id":-1}, {"task_id":1,"extra":"no"}):
                self.call(db, "env_task_status", bad, success=False)
            self.call(db, "env_material_status", {"material": "missing"}, success=False)

    def test_erp_projection_ignores_fixtures(self):
        self.make_order()
        with closing(connect(self.database)) as db,db:
            db.execute("insert into qa_fixture_source(item,supplier) values(?,?)",(ITEM,SUPPLIER))
            self.assertEqual(self.call(db,"env_certification_status",RELATION)["sources"],[])

    def test_original_checks_are_reused_by_digest_only_for_one_read(self):
        self.setup_material()
        self.publish()
        with closing(connect(self.database)) as db,db:
            eid = one(db,"select id from evidence where material=? limit 1",MATERIAL)["id"]
            second = db.execute("""insert into evidence(material,revision,kind,number,sha,data)
                                   select material,revision,kind,'COPY',sha,data from evidence where id=?""",(eid,)).lastrowid
            with patch("core.stored_file_bytes",wraps=stored_file_bytes) as verify:
                checks=ReportChecks()
                checks.verify(db,eid)
                checks.verify(db,second)
                self.assertEqual(verify.call_count,1)
                ReportChecks().verify(db,eid)
                self.assertEqual(verify.call_count,2)
                db.execute("update evidence set data=? where id=?",(b"changed",second))
                with self.assertRaises(ValueError):
                    checks.verify(db,second)
