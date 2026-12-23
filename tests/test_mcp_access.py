"""Exercise the IAM-to-DSH credential boundary and normal workflow reads."""
import json
import os
import time
from contextlib import closing
from unittest.mock import patch

from core import connect, one
from iam_auth import bind_employee
from iam_directory import synchronize
from mcp_platform import audit_target
from test_iam_directory import page, profile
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

    @patch.dict(os.environ,{"ENV_IAM_EXTERNAL_ORIGIN":"","ENV_IAM_PUBLIC_ORIGIN":"https://gpm.megmeet.com",
                            "ENV_GPM_SPLIT_PORTS":"0"})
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
            self.assertEqual(json.loads(record["detail"]),{"tool":"env_task_status","success":True,
                                                          "request_id":ok_id,"target":{"task_id":task}})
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
        self.assertIn({"tool":"env_task_status","success":False,"request_id":bad_id,
                       "target":{"task_id":task+1000}},[row["detail"] for row in audit_errors])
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

    def test_mcp_directory_refresh_revokes_once_and_reactivation_requires_reissue(self):
        name = "mcp-directory"
        token = self.issue(self.iam(name)).get_json()["token"]
        with closing(connect(self.database)) as db:
            def refresh(status, date="2026-05-01 12:00:00"):
                account = dict(profile(name,status=status),app_account__update_time=date)
                synchronize(db,lambda *args:page([account]))
                value = one(db,"select credential_version as v from account where name=?", "iam:"+name)["v"]
                db.commit()
                return value
            first = refresh(1)
            self.assertEqual(refresh(0,"2026-04-30 12:00:00"),first)
            self.assertEqual(self.rpc(token).status_code,200)
            self.assertEqual(refresh(2),first+1)
            self.assertEqual(self.rpc(token).status_code,401)
            self.assertEqual(refresh(2),first+1)
            self.assertEqual(refresh(1),first+1)
            self.assertEqual(self.rpc(token).status_code,401)
            fresh = self.issue(self.iam(name)).get_json()["token"]
            self.assertEqual(self.rpc(fresh).status_code,200)
            with db:
                db.execute("update iam_directory_account set status=0 where account_no=?", (name,))
            self.assertEqual(self.rpc(fresh).status_code,401)
            self.assertEqual(refresh(1),first+2)
            self.assertEqual(self.rpc(fresh).status_code,401)

    def test_employee_origin_and_independent_budgets(self):
        employee = self.iam("mcp-origin")
        token = self.issue(employee).get_json()["token"]
        expected = "https://gpm.megmeet.com:7443"
        with patch.dict(os.environ, {"ENV_IAM_PUBLIC_ORIGIN":"https://gpm.megmeet.com",
                                     "ENV_IAM_EXTERNAL_ORIGIN":"single:"+expected, "ENV_GPM_SPLIT_PORTS":"0"}):
            self.assertEqual(employee.get("/api/mcp/platform").get_json()["endpoint"],expected+"/mcp")
        with patch.dict(os.environ, {"ENV_IAM_PUBLIC_ORIGIN":"https://gpm.megmeet.com",
                                     "ENV_IAM_EXTERNAL_ORIGIN":"single:"+expected}):
            self.assertEqual(employee.get("/api/mcp/platform").get_json()["endpoint"],expected+"/mcp")
            self.assertEqual(self.rpc(token,Origin=expected).status_code,200)
            self.assertEqual(self.rpc(token,Origin="https://gpm.megmeet.com:7442").status_code,403)
        self.app.config["MCP_CERT_PER_EMPLOYEE_MINUTE"]=1
        params={"name":"env_certification_status","arguments":{"item":"P-1","supplier":"S-1"}}
        self.assertEqual(self.rpc(token,"tools/call",params).status_code,200)
        busy = self.rpc(token,"tools/call",params)
        self.assertEqual(busy.status_code,429)
        self.assertIn("Retry-After",busy.headers)
        self.assertEqual(self.rpc(token).status_code,200)
        other = self.issue(self.iam("mcp-next")).get_json()["token"]
        self.assertEqual(self.rpc(other,"tools/call",params).status_code,200)

    def test_audit_identifiers_only(self):
        self.assertEqual(audit_target("env_workflow_tasks",{"order_no":"PO-1","text":"ignored"}),{"order_no":"PO-1"})
        self.assertEqual(audit_target("env_material_status",{"material":"Bearer redacted"}),{})
        self.assertEqual(audit_target("env_task_status",{"task_id":"1"}),{})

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
