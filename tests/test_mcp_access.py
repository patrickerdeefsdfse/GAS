"""Exercise the IAM-to-DSH credential boundary and normal workflow reads."""
import json
import time
from contextlib import closing

from core import connect, one
from iam_auth import bind_employee
from flask import session
from test_workflows import WorkbenchCase


class MCPAccessTests(WorkbenchCase):
    def iam(self, name):
        client=self.app.test_client()
        with self.app.test_request_context():
            bind_employee(self.database,name)
            signed=dict(session)
        with client.session_transaction() as state:
            state.update(signed)
        return client

    def issue(self, client, operation="issue"):
        return client.post("/api/mcp/credential",json={"operation":operation},headers={"X-Workbench":"1"})

    def rpc(self, token, method="ping", params=None, **headers):
        return self.app.test_client().post("/mcp",json={"jsonrpc":"2.0","id":9,"method":method,"params":params or {}},
            headers={"Authorization":"Bearer "+token,"Accept":"application/json, text/event-stream",**headers})

    def test_iam_issuance_isolated_revoke_rotate_and_audit(self):
        employee=self.iam("mcp-test")
        other=self.iam("mcp-colleague")
        for user in ("vendor","review","erp"):
            self.get("/api/mcp/platform",user=user,status=403)
            self.post("/api/mcp/credential",{"operation":"issue"},user,403)
        self.assertTrue(employee.get("/api/overview").get_json()["user"]["mcp_platform"])
        catalog=employee.get("/api/mcp/platform").get_json()
        self.assertIn("YOUR_MCP_TOKEN",catalog["dsh_config"])
        self.assertEqual(catalog["endpoint"],"https://gpm.megmeet.com/mcp")
        self.assertIn("url: "+catalog["endpoint"],catalog["dsh_config"])
        issued=self.issue(employee)
        self.assertEqual(issued.status_code,200)
        token=issued.get_json()["token"]
        self.assertNotIn(token,employee.get("/api/mcp/platform").get_data(as_text=True))
        self.assertIsNone(other.get("/api/mcp/platform").get_json()["credential"])
        self.issue(other,"revoke")
        task=self.make_order()
        res=self.rpc(token,"tools/call",{"name":"env_task_status","arguments":{"task_id":task}})
        self.assertEqual(res.status_code,200)
        result=res.get_json()["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["id"],task)
        ok_id=res.headers["X-Request-ID"]
        with closing(connect(self.database)) as db:
            record=one(db,"select actor,detail from audit where action='MCP 工具调用'")
            self.assertEqual(record["actor"],"iam:mcp-test")
            self.assertEqual(set(json.loads(record["detail"])),{"tool","success","request_id"})
            self.assertNotEqual(one(db,"select digest from mcp_employee_credential")["digest"],token)
        missing=self.rpc(token,"tools/call",{"name":"env_task_status","arguments":{"task_id":task+1000}})
        self.assertEqual(missing.status_code,200)
        self.assertTrue(missing.get_json()["result"]["isError"])
        bad_id=missing.headers["X-Request-ID"]
        requests=self.get("/api/monitoring",{"kind":"requests","status":"error"}).get_json()["records"]
        failed=next(row for row in requests if row["request_id"]==bad_id)
        self.assertEqual((failed["actor"],failed["status"],failed["outcome"]),("iam:mcp-test",200,"异常"))
        self.assertNotIn(ok_id,{row["request_id"] for row in requests})
        audit_errors=self.get("/api/monitoring",{"kind":"audit","status":"error"}).get_json()["records"]
        self.assertIn({"tool":"env_task_status","success":False,"request_id":bad_id},[row["detail"] for row in audit_errors])
        self.assertNotIn(ok_id,{row["detail"].get("request_id") for row in audit_errors})
        self.assertEqual(self.rpc(token,Origin="https://unexpected.invalid").status_code,403)
        self.assertEqual(self.rpc(token,Origin="https://gpm.megmeet.com").status_code,200)
        self.assertEqual(self.rpc(token,Origin="https://gas.megmeet.com").status_code,403)
        self.assertEqual(employee.post("/mcp",json={}).status_code,401)
        rotated=self.issue(employee).get_json()["token"]
        self.assertEqual(self.rpc(token).status_code,401)
        self.assertEqual(self.rpc(rotated).status_code,200)
        self.issue(employee,"revoke")
        self.assertEqual(self.rpc(rotated).status_code,401)

    def test_account_guard_expiry_and_wrong_scope(self):
        employee=self.iam("mcp-identity")
        token=self.issue(employee).get_json()["token"]
        self.assertEqual(self.rpc(token,**{"MCP-Protocol-Version":"invalid"}).status_code,400)
        self.assertEqual(self.app.test_client().get("/api/mcp/platform",headers={"Authorization":"Bearer "+token}).status_code,401)
        for statement,restore in [
            ("update mcp_employee_credential set expires_epoch=1","update mcp_employee_credential set expires_epoch="+str(int(time.time()+500))),
            ("update account set enabled=0 where name='iam:mcp-identity'","update account set enabled=1 where name='iam:mcp-identity'"),
            ("update account set credential_version=2 where name='iam:mcp-identity'","update account set credential_version=1 where name='iam:mcp-identity'")]:
            with closing(connect(self.database)) as db,db:
                db.execute(statement)
            self.assertEqual(self.rpc(token).status_code,401)
            with closing(connect(self.database)) as db,db:
                db.execute(restore)
