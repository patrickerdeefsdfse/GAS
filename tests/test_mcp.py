"""Exercise the EW/DSH stdio process against a real, authenticated loopback HTTP server."""
import json
import os
import secrets
import subprocess
import sys
import threading
from contextlib import closing
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from werkzeug.serving import make_server

from test_workflows import BOM, CAS, ITEM, MATERIAL, WorkbenchCase
from app import account
from core import connect


class McpIntegrationTest(WorkbenchCase):
    def test_readonly_tools_through_stdio_and_http(self):
        self.setup_material()
        self.publish()
        self.act("link", self.link(), "vendor")
        self.standard()
        self.standard(customer="合成客户", limit=200)
        password = secrets.token_urlsafe(32)
        with closing(connect(self.database)) as db, db:
            account(db, "mcp-reader", password, "reader")

        server = make_server("127.0.0.1", 0, self.app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        env = dict(os.environ, ENV_WORKBENCH_USER="mcp-reader", ENV_WORKBENCH_PASSWORD=password,
                   ENV_WORKBENCH_URL=f"http://127.0.0.1:{server.server_port}", NO_PROXY="127.0.0.1")
        requests = [
            ("initialize", {"protocolVersion": "2025-06-18"}),
            ("tools/list", {}),
            ("tools/call", {"name": "env_item_lookup", "arguments": {"item": ITEM}}),
            ("tools/call", {"name": "env_material_archive", "arguments": {"material": MATERIAL}}),
            ("tools/call", {"name": "env_cas_impact", "arguments": {"q": CAS}}),
            ("tools/call", {"name": "env_item_judge", "arguments": {"item": ITEM, "customer": "合成客户"}}),
            ("tools/call", {"name": "env_material_archive", "arguments": {"material": "missing"}}),
            ("tools/call", {"name": "env_item_judge", "arguments": {"item": ITEM}}),
        ]
        payload = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n"
                          for i, (method, params) in enumerate(requests))
        adapter = Path(__file__).resolve().parents[1] / "mcp_adapter.py"
        process = subprocess.run([sys.executable, str(adapter)], input=payload, env=env, text=True,
                                 encoding="utf-8", capture_output=True, check=True, timeout=25)
        answers = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual([r["id"] for r in answers], list(range(len(requests))))
        self.assertEqual(answers[0]["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({t["name"] for t in answers[1]["result"]["tools"]},
                         {"env_item_lookup", "env_material_archive", "env_cas_impact", "env_item_judge"})

        found = []
        for response in answers[2:6]:
            self.assertFalse(response["result"]["isError"])
            found.append(json.loads(response["result"]["content"][0]["text"]))
        item, archive, impact, judgement = found
        self.assertEqual(item["links"][0]["material"], MATERIAL)
        self.assertEqual({r["kind"] for r in archive["reports"]}, {"MSDS", "TEST"})
        self.assertEqual((impact[0]["item"], impact[0]["bom"]), (ITEM, BOM["bom"]))
        self.assertEqual(judgement["verdict"], "FAIL")
        self.assertEqual({(r["source"], r["limit"], r["verdict"]) for r in judgement["details"]},
                         {("公司", 700, "PASS"), ("合成客户", 200, "FAIL")})
        self.assertTrue(answers[6]["result"]["isError"])
        self.assertEqual(answers[7]["error"]["code"], -32602)
        # Use the same reader credential directly against the business API.
        # Removing writes from tools/list alone would not prevent a direct POST.
        http = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
        base = env["ENV_WORKBENCH_URL"]
        headers = {"Content-Type": "application/json", "X-Workbench": "1"}
        login = json.dumps({"name":"mcp-reader","password":password}).encode()
        with http.open(Request(base + "/api/login", login, headers), timeout=4) as response:
            self.assertEqual(response.status, 200)
        attempt = json.dumps({"item": "FORBIDDEN-WRITE", "description": "read-only test"}).encode()
        with self.assertRaises(HTTPError) as denied:
            http.open(Request(base + "/api/action/item", attempt, headers), timeout=4)
        with denied.exception as rejection:
            self.assertIn(rejection.code, (400, 403))
            self.assertIn("权限", json.load(rejection)["error"])
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select count(*) from assessment").fetchone()[0], 0)
            self.assertIsNone(db.execute("select code from item where code='FORBIDDEN-WRITE'").fetchone())
