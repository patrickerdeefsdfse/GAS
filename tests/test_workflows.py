"""HTTP acceptance tests for the eleven workbench requirements, using synthetic data."""
import base64
import hashlib
import io
import json
import os
import secrets
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, quote, urlencode, urlsplit
from uuid import uuid4

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import account, app_for
from auth_sessions import new_session
from core import connect


ITEM = "TEST-P1"
MATERIAL = "TEST-M1"
SUPPLIER = "合成供应商 A"
CAS = "7439-92-1"
BOM = {"project": "合成项目", "bom": "TEST-BOM"}
RELATION = {"item": ITEM, "supplier": SUPPLIER, "brand": "合成品牌", "mpn": "TEST-MPN"}
ORDER = {**RELATION, "event_id": "PO-E1", "order_no": "PO-TEST", "line": "1"}
HEADERS = {"X-Workbench": "1"}


def sign_in_fixture(client, database, name, auth_method="iam"):
    with closing(connect(database)) as db, db:
        db.execute("begin immediate")
        account_version = db.execute("select credential_version from account where name=?", (name,)).fetchone()[0]
        token = new_session(db, name)
    with client.session_transaction() as state:
        state.update(name=name, credential_version=account_version, auth_method=auth_method, sid=token)
        state.permanent = True


def pdf_fixture(number):
    """One-page PDF with a visible SYNTHETIC TEST label; no external attachments."""
    stream = f"BT /F1 12 Tf 30 120 Td (SYNTHETIC TEST {number}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n"%len(stream) + stream + b"\nendstream",
    ]
    out = io.BytesIO(b"%PDF-1.4\n")
    out.seek(0, io.SEEK_END)
    offsets = []
    for idx, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{idx} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = out.tell()
    out.write(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return out.getvalue()


def future_clock(days):
    target = date.today() + timedelta(days=days)

    class Clock(date):
        @classmethod
        def today(cls):
            return target
    return Clock


class DatabaseCase(unittest.TestCase):
    def upload_test_weight(self, task_id, client=None, **kwargs):
        """Use the supplier's real multipart route for the required scale photo."""
        from PIL import Image, ImageDraw
        if client is None:
            client = self.clients["vendor"]
        stream = io.BytesIO()
        with Image.new("RGB", (320, 200), "white") as image:
            ImageDraw.Draw(image).text((16, 60), f"TEST SCALE {task_id} (g)", fill="black")
            image.save(stream, "PNG")
        size = stream.tell()
        stream.seek(0)
        filename = "scale-test.png"
        response = client.post(f"/api/tasks/{task_id}/weighing-photo", headers=HEADERS,
                               query_string={"filename": filename, "size": size},
                               data={"file": (stream, filename)}, **kwargs)
        self.assertEqual(response.status_code, 200, response.get_json(silent=True))
        self.assertIn("weighing_photo", response.get_json())

    def isolated_postgres(self, dsn):
        import psycopg
        from psycopg import sql

        target = urlsplit(dsn)
        self.assertIn(target.scheme, ("postgres", "postgresql"))
        name = "env_test_" + uuid4().hex
        schema = sql.Identifier(name)
        with psycopg.connect(dsn) as db:
            db.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        params = dict(parse_qsl(target.query))
        params["options"] = (params.get("options", "") + " -c search_path=" + name).strip()
        # Preserve the three slashes in PostgreSQL Unix-socket DSNs.
        isolated_url = dsn.partition("?")[0] + "?" + urlencode(params, quote_via=quote)
        def remove_schema():
            from database import close_pools
            close_pools(isolated_url)
            with psycopg.connect(dsn) as db:
                db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
        self.addCleanup(remove_schema)
        return isolated_url

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        dsn = os.environ.get("ENV_TEST_DATABASE_URL")
        path = self.isolated_postgres(dsn) if dsn else Path(temp.name)/"acceptance.sqlite"
        self.database = path
        env = patch.dict(os.environ, {
            "ENV_ATTACHMENT_DIR": str(Path(temp.name)/"attachments"),
            "ENV_ROHS_JOB_DIR": str(Path(temp.name)/"rohs-processing"),
            "ENV_SECRET_FILE": str(Path(temp.name)/"session.key"),
        })
        env.start()
        self.addCleanup(env.stop)

class WorkbenchCase(DatabaseCase):
    def claim_basis(self):
        file=self.post("/api/material-intake/pdf",{"filename":"claim-basis.pdf",
            "data":base64.b64encode(pdf_fixture("CLAIM-BASIS")).decode()},"review").get_json()
        return {"basis":file,"rationale":"合成适用性及用途依据","expires":date.today().isoformat(),
                "customer":"合成客户","customer_acceptance":"待确认"}

    def setUp(self):
        super().setUp()
        self.app = app_for(self.database)
        self.app.config["TESTING"] = True
        secret = secrets.token_urlsafe(18)
        users = {
            "review": ("reviewer", ""),
            "vendor": ("supplier", SUPPLIER),
            "other": ("supplier", "合成供应商 B"),
            "erp": ("integration", ""),
        }
        with closing(connect(self.database)) as db, db:
            for name, (role, supplier) in users.items():
                account(db, name, secret, role, supplier)
        self.clients = {}
        for name in users:
            self.clients[name] = self.app.test_client()
            self.post("/api/login", {"name": name, "password": secret}, name)

    def post(self, url, data, user="review", status=200):
        response = self.clients[user].post(url, json=data, headers=HEADERS)
        self.assertEqual(response.status_code, status, response.get_json(silent=True))
        return response

    def act(self, action, data, user="review", status=200):
        return self.post("/api/action/" + action, data, user, status).get_json()

    def get(self, url, query=None, user="review", status=200):
        response = self.clients[user].get(url, query_string=query)
        self.assertEqual(response.status_code, status, response.get_json(silent=True))
        return response

    def confirm_task_materials(self, task, customer="公司", reviewer="review"):
        stage=self.post("/api/reviews/start",{"task_id":task},reviewer).get_json()
        from urllib.parse import urlencode
        path=f"/api/tasks/{task}/material-checks?"+urlencode({"customer":customer})
        for row in self.get(path,user=reviewer).get_json()["materials"]:
            self.post(path,{"material":row["material"],"basis":row["basis"],"decision":"确认",
                            "expected_round":stage["round_token"]},reviewer)

    def make_order(self):
        self.act("item", {"item": ITEM, "description": "=SYNTHETIC ITEM"}, "erp")
        self.act("relation", {**RELATION, "active": True}, "erp")
        self.act("bom", {**BOM, "item": ITEM}, "erp")
        return self.act("order", ORDER, "erp")["task"]

    def standard(self, customer="公司", limit=700, path="test", substances=None, version="TEST1"):
        names = substances or (["Pb"] if path=="test" else [CAS])
        self.act("standard", {
            "customer": customer, "version": version, "anchor": "仅供测试 §3",
            "rules": [{"scope": "*", "path": path, "op": "<=", "ppm": limit, "substances": names}],
        })

    def setup_material(self):
        task = self.make_order()
        self.act("receive", {"task": task}, "vendor")
        self.act("chemical", {"cas": CAS, "name": "测试铅", "aliases": ["Lead"]})
        self.act("material", {"material": MATERIAL, "name": "合成材料", "class": "metal",
                             "model": "TEST-ALLOY", "maker": "合成厂家", "supplier": SUPPLIER}, "vendor")
        return task

    def upload(self, kind, number, values=None, life=30):
        payload = {
            "material": MATERIAL, "kind": kind, "number": number, "filename": number+".pdf",
            "data": base64.b64encode(pdf_fixture(number)).decode("ascii"),
            "issued": date.today().isoformat(), "expires": (date.today()+timedelta(days=life)).isoformat(),
            "values": values or {},
        }
        return self.act("evidence", payload, "vendor")["id"]

    def publish(self, rev=1, lead=300, life=30):
        self.act("composition", {"material": MATERIAL, "cas": CAS, "ppm": lead}, "vendor")
        self.act("composition", {"material": MATERIAL, "cas": "/", "ppm": 1_000_000-lead}, "vendor")
        self.act("surveys", {"material": MATERIAL, "names": ["HF", "REACH"]}, "vendor")
        self.upload("MSDS", f"MSDS-{rev}")
        report = self.upload("TEST", f"TEST-{rev}", {"Pb": lead}, life)
        self.act("submit", {"material": MATERIAL}, "vendor")
        self.act("approve", {"material": MATERIAL})
        return report

    def link(self, path=None, weight=100, unit="mg", quantity=1):
        return {"item": ITEM, "material": MATERIAL, "path": path or [], "quantity": quantity,
                "weight": weight, "unit": unit}

    def judge(self, customer="公司"):
        return self.get("/api/judge", {"item": ITEM, "customer": customer}).get_json()

    def template(self, customer, surveys=None):
        self.act("template", {
            "customer": customer, "version": "T1", "surveys": surveys or [],
            "mapping": {"物料": "item", "说明": "description", "重量": "grams", "检测报告": "report"},
        })


class WorkflowTest(WorkbenchCase):
    def test_material_survey_draft_revision_and_read_only_history(self):
        self.setup_material()
        material = {"material": MATERIAL}
        draft = {**material, "revision": 1, "previous_names": []}
        def selection(user="vendor"):
            return self.get("/api/material", material, user).get_json()["surveys"]
        self.assertEqual(selection(), [])
        self.act("surveys", {**draft, "names": ["HF", "PFAS"]}, "vendor")
        self.assertEqual(selection(), [{"revision":1,"name":"HF"},{"revision":1,"name":"PFAS"}])
        overview=self.get("/api/overview", user="vendor").get_json()["materials"][0]
        self.assertEqual(set(overview["surveys"]), {"HF","PFAS"})
        self.get("/api/material", material, "other", 400)
        self.act("surveys", {**draft, "names":[]}, "other", 400)
        self.act("surveys", {**draft, "names":[]}, "erp", 400)
        self.act("surveys", {**draft, "names":["REACH"]}, "vendor", 400)
        current={**draft,"previous_names":["PFAS","HF"]}
        self.act("surveys", {**current,"names":["未登记"]}, "vendor", 400)
        self.assertEqual(len(selection()), 2)
        self.act("surveys", {**current,"names":[]}, "vendor")
        self.assertEqual(selection(), [])
        self.act("surveys", {**material,"names":["REACH"]}, "vendor")  # Existing clients omit revision.
        self.act("composition", {**material,"cas":"/","ppm":1_000_000}, "vendor")
        self.upload("TEST","SURVEY-TEST",{"Pb":10})
        self.upload("MSDS","SURVEY-MSDS")
        self.act("submit", material, "vendor")
        self.act("surveys", {**material,"names":[]}, "vendor", 400)
        self.act("approve", material)
        self.act("surveys", {**material,"names":[]}, "vendor", 400)
        self.act("revise", {**material,"revision":1,"report_kind":"MSDS"}, "vendor")
        self.act("surveys", {**draft,"names":[]}, "vendor", 400)
        self.act("surveys", {**material,"revision":2,"previous_names":["REACH"],"names":["POPs"]}, "vendor")
        self.assertEqual(selection("review"), [{"revision":1,"name":"REACH"},{"revision":2,"name":"POPs"}])

    def test_order_filters_exact_source_and_suppresses_replays(self):
        task = self.make_order()
        self.assertEqual(self.act("order", ORDER, "erp")["task"], task)
        self.assertEqual(self.act("order", {**ORDER, "event_id": "PO-REPLAY"}, "erp")["task"], task)
        self.act("order", {**ORDER, "brand": "其他"}, "erp", 400)
        missing = {**ORDER, "event_id": "NO-TRADE", "line": "2", "mpn": "UNUSED"}
        self.assertEqual(self.act("order", missing, "erp")["status"], "SKIPPED")
        self.act("relation", {**RELATION, "active": True, "exempt": "审核员豁免"})
        exempt = self.act("order", {**ORDER, "event_id": "EXEMPT", "line": "3"}, "erp")
        self.assertEqual(exempt["reason"], "审核员豁免")
        tasks = self.get("/api/overview").get_json()["tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["brand"], RELATION["brand"])

    def test_receipt_sla_freeze_scoped_exception_and_expiry(self):
        self.act("sla", {"kind": "首次认证", "days": 2})
        task = self.make_order()
        receipt = self.act("receive", {"task": task}, "vendor")
        self.assertEqual(receipt["due"], (date.today()+timedelta(days=2)).isoformat())
        args = {"supplier": SUPPLIER}
        self.act("freeze", {**args, "frozen": True, "reason": "资料待核查"})
        self.assertFalse(self.post("/api/control/promise", args, "erp", 409).get_json()["allowed"])
        self.act("freeze", {**args, "frozen": False, "reason": "已核查"})
        self.assertTrue(self.post("/api/control/promise", args, "erp").get_json()["allowed"])
        until = (date.today()+timedelta(days=3)).isoformat()
        with patch("core.date", future_clock(3)):
            self.assertEqual(self.post("/api/control/purchase", args, "erp", 409).get_json()["overdue"][0]["id"], task)
            self.assertEqual(self.act("receive", {"task": task}, "vendor")["due"], receipt["due"])
            self.act("exception", {**args, "until": until, "action": "purchase", "reason": "限时放行"})
            self.assertTrue(self.post("/api/control/purchase", args, "erp").get_json()["allowed"])
            self.post("/api/control/promise", args, "erp", 409)
        with patch("core.date", future_clock(4)):
            self.post("/api/control/purchase", args, "erp", 409)

    def test_supplier_and_report_scope(self):
        task = self.setup_material()
        self.act("receive", {"task": task}, "other", 400)
        report = self.publish()
        self.get("/api/material", {"material": MATERIAL}, "other", 400)
        self.get(f"/api/evidence/{report}", user="other", status=400)
        self.assertEqual(self.get(f"/api/evidence/{report}", user="vendor").data, pdf_fixture("TEST-1"))
        self.assertEqual(self.get("/api/overview", user="other").get_json()["materials"], [])
        self.act("approve", {"material": MATERIAL}, "vendor", 400)
        self.act("link", self.link(), "other", 400)

    def test_test_path_composition_path_strict_customer_and_snapshot(self):
        self.setup_material()
        self.publish()
        self.act("link", self.link(), "vendor")
        self.assertEqual(self.judge()["verdict"], "PENDING")
        self.standard()
        self.standard("测试LG", limit=200, path="composition")
        base = self.act("evaluate", {"item": ITEM, "customer": "公司"})
        customer = self.judge("测试LG")
        self.assertEqual(base["verdict"], "PASS")
        self.assertEqual(customer["verdict"], "FAIL")
        self.assertEqual({(d["path"], d["measured"], d["limit"], d["verdict"]) for d in customer["details"]},
                         {("test", 300, 700, "PASS"), ("composition", 300, 200, "FAIL")})
        self.assertEqual(self.judge("未知客户")["verdict"], "PENDING")
        self.standard(limit=100, version="TEST2")
        self.assertEqual(self.judge()["verdict"], "FAIL")
        historic = self.get(f"/api/assessment/{base['assessment']}").get_json()
        self.assertEqual((historic["verdict"], historic["versions"]["公司"]), ("PASS", "TEST1"))

    def test_missing_measurement_and_expiry_block_judgement_and_delivery(self):
        self.setup_material()
        self.publish(life=1)
        self.act("link", self.link(), "vendor")
        self.standard(substances=["Pb", "Cd", "Hg", "Cr6"])
        row = self.judge()["details"][0]
        self.assertEqual(row["verdict"], "PENDING")
        self.assertIsNone(row["measured"])
        self.assertEqual(set(row["missing"]), {"Cd", "Hg", "Cr6"})
        self.standard(version="TEST2")
        self.template("公司")
        with patch("core.date", future_clock(2)):
            self.assertEqual(self.judge()["verdict"], "PENDING")
            refused = self.post("/api/delivery", {**BOM, "customers": ["公司"], "preview": False}, status=409)
            self.assertFalse(refused.get_json()["ready"])

    def test_weight_rollup_cas_reverse_and_batch_export(self):
        self.setup_material()
        self.publish()
        self.act("link", self.link(), "vendor")
        path = [{"name": "装配", "qty": 2}, {"name": "子件", "qty": 3}]
        self.act("link", self.link(path, 1, "g", 2), "vendor")
        tree = self.get("/api/item", {"item": ITEM}).get_json()
        self.assertAlmostEqual(tree["total_g"], 12.1)
        self.assertEqual(tree["groups"]["装配 / 子件"], 12)
        self.assertAlmostEqual(sum(r["percent"] for r in tree["links"]), 100, places=3)
        for key in (CAS, "lead", "测试铅"):
            matches = self.get("/api/cas", {"q": key}).get_json()
            self.assertEqual(len(matches), 1)
            self.assertEqual([matches[0][k] for k in ("material","item","project","bom")],
                             [MATERIAL, ITEM, BOM["project"], BOM["bom"]])
        exported = self.get("/api/cas", {"q": CAS, "export": "1"})
        sheet = load_workbook(io.BytesIO(exported.data)).active
        self.assertEqual(sheet.cell(2,1).value, CAS)
        for customer in ("公司","客户乙"):
            self.standard(customer)
            self.template(customer, ["HF"])
        query = {**BOM, "customers": ["客户乙","公司"]}
        self.assertTrue(self.post("/api/delivery", {**query,"preview":True}).get_json()["ready"])
        result = self.post("/api/delivery", {**query,"preview":False})
        self.assertEqual(result.mimetype, "application/zip")
        with zipfile.ZipFile(io.BytesIO(result.data)) as z:
            index = json.loads(z.read("交付索引.json"))
            self.assertEqual([p["customer"] for p in index], query["customers"])
            for entry in index:
                self.assertEqual(entry["version"], "T1")
                folder = entry["folder"]
                book = load_workbook(io.BytesIO(z.read(folder+"资料清单.xlsx")))
                records = list(book.active.values)
                self.assertEqual(len(records), 3)
                column = records[0].index("说明")
                self.assertEqual(book.active.cell(2, column+1).data_type, "s")
                self.assertEqual(records[1][column], "=SYNTHETIC ITEM")
                self.assertEqual(len(entry["reports"]), 2)
                for ref in entry["reports"]:
                    doc = z.read(folder+ref["path"])
                    self.assertEqual(doc, pdf_fixture(ref["number"]))
                    self.assertEqual(hashlib.sha256(doc).hexdigest(), ref["sha256"])
                    self.assertEqual(ref["material"], MATERIAL)

    def test_change_recertification_preserves_history_and_blocks_old_evidence(self):
        task = self.setup_material()
        old_id = self.publish()
        self.act("link", self.link(), "vendor")
        self.standard()
        self.act("close", {"task": task})
        event = {"event_id":"CHANGE-1", "item":ITEM, "reason":"更换配方",
                 "before":{"recipe":"A"}, "after":{"recipe":"B"}}
        changed = self.act("change", event, "erp")
        self.assertEqual(len(changed["tasks"]), 1)
        self.assertEqual(changed, self.act("change", event, "erp"))
        self.act("change", {**event, "after":{"recipe":"C"}}, "erp", 400)
        self.assertEqual(self.judge()["verdict"], "PENDING")
        self.act("receive", {"task": changed["tasks"][0]}, "vendor")
        self.act("link", self.link(), "vendor", 400)
        self.act("revise", {"material": MATERIAL}, "vendor")
        self.publish(rev=2, lead=210)
        self.assertEqual(self.judge()["verdict"], "PENDING")
        self.act("link", self.link(), "vendor")
        self.assertEqual(self.judge()["verdict"], "PASS")
        self.assertEqual(self.get(f"/api/evidence/{old_id}").data, pdf_fixture("TEST-1"))
        reports = self.get("/api/material", {"material": MATERIAL}).get_json()["reports"]
        self.assertEqual({r["revision"] for r in reports}, {1,2})

    def test_bom_change_rolls_back_failed_addition_then_allows_retry(self):
        self.make_order()
        extra = "TEST-P2"
        self.act("item", {"item": extra,"description":"合成备件"}, "erp")
        event = {**BOM, "type":"bom","before":[ITEM],"after":[extra],
                 "event_id":"BOM-SWITCH", "reason":"物料替换"}
        self.act("change", event, "erp", 400)
        view = self.get("/api/overview").get_json()
        self.assertEqual(len(view["tasks"]), 1)
        self.assertFalse(any(r["id"]==event["event_id"] for r in view["events"]))
        self.act("relation", {**RELATION,"item":extra,"active":True}, "erp")
        result = self.act("change", event, "erp")
        self.assertEqual(len(result["tasks"]), 2)
        self.assertEqual(self.act("change", event, "erp"), result)
        self.assertEqual(len(self.get("/api/overview").get_json()["tasks"]), 3)

    def test_lost_report_original_prevents_preview_and_download(self):
        self.setup_material()
        self.publish()
        self.act("link", self.link(), "vendor")
        self.standard()
        self.template("公司")
        originals = list(Path(os.environ["ENV_ATTACHMENT_DIR"]).rglob("*.pdf"))
        self.assertEqual(len(originals), 2)
        originals[0].unlink()
        for preview, status in [(True,200),(False,409)]:
            result = self.post("/api/delivery", {**BOM,"customers":["公司"],"preview":preview}, status=status)
            self.assertFalse(result.get_json()["ready"])
            self.assertTrue(any("原件" in gap["issue"] for gap in result.get_json()["gaps"]))

    def test_contacts_dispatch_and_survey_filter(self):
        self.act("sla", {"kind":"首次认证", "days":1})
        contact = {"supplier": SUPPLIER, "name":"合成测试联系人", "job":"质量", "phone":"555-0101",
                   "email":"initial@example.invalid"}
        self.act("contact", contact, "vendor")
        cid = self.get("/api/overview", user="vendor").get_json()["contacts"][0]["id"]
        self.act("contact", {**contact,"id":cid,"email":"updated@example.invalid"}, "vendor")
        self.setup_material()
        self.publish(life=1)
        self.act("link", self.link(), "vendor")
        with patch("core.date", future_clock(1)):
            self.act("remind", {})
            self.act("remind", {})
        notices = self.get("/api/overview").get_json()["notices"]
        self.assertEqual({n["recipient"] for n in notices}, {"updated@example.invalid"})
        self.assertEqual({n["kind"] for n in notices}, {"任务下发","认证催办","报告更新"})
        self.assertEqual(len({(n["kind"],n["ref"],n["recipient"]) for n in notices}), len(notices))
        self.act("survey_type", {"name":"客户专项调查"})
        self.standard()
        self.template("公司", ["HF","客户专项调查"])
        refusal = self.post("/api/delivery", {**BOM,"customers":["公司"],"preview":False}, status=409)
        self.assertTrue(any("客户专项调查" in g["issue"] for g in refusal.get_json()["gaps"]))
        self.act("remove_contact", {"supplier": SUPPLIER, "id":cid}, "vendor")
        self.assertEqual(self.get("/api/overview", user="vendor").get_json()["contacts"], [])
