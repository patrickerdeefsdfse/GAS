"""Browser FormData imports on the same site and the approved HTTPS upload origin."""
import json
from contextlib import closing
from io import BytesIO

from openpyxl import Workbook

from core import connect
from test_customer_template_headers import workbook
from test_workflows import HEADERS, WorkbenchCase


READY = "/api/uploads/ready"
CSV = "/api/admin/chemical_import"
PREVIEW = "/api/templates/preview-headers"
COMPONENTS = "/api/material-intake/components"
STAGE = "/api/material-intake/pdf"
HOST = "https://gpm.megmeet.com"
UI = HOST + ":7443"
MARKER = {"__gpm_file__": 0}
TSD = b"%TSD-Header-###%not-to-be-returned"


def components():
    book = Workbook()
    book.active.append(["CAS No.", "质量百分比（%）", "其他成分备注", "其他成分名称（选填）"])
    book.active.append(["/", 0.25, "合成测试", "测试成分"])
    book.active["B2"].number_format = "0%"
    book.active.append(["/", 75, "第二项备注"])
    out = BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


class UploadGatewayTest(WorkbenchCase):
    def upload(self, url, raw, filename, *, payload=None, query=None, user="review", headers=HEADERS):
        data = {"file": (BytesIO(raw), filename)}
        if payload is not None:
            data["payload"] = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        # Source size is supplied before gateway processing and can exceed actual bytes.
        metadata = {"filename": filename, "size": str(len(raw) + 512)} if query is None else query
        client = self.clients[user] if user else self.app.test_client()
        return client.post(url, data=data, headers=headers, query_string=metadata)

    def test_only_approved_cross_origin_uploads_pass_preflight(self):
        client = self.app.test_client()
        ready = client.get(READY, base_url=HOST, headers={"Origin": UI})
        self.assertEqual(ready.status_code, 200)
        self.assertEqual(ready.json, {"upload": "gpm-multipart-v1"})
        self.assertEqual(ready.headers.get("Access-Control-Allow-Origin"), UI)
        incoming = {"Origin": UI, "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "x-workbench"}
        for url in (CSV, PREVIEW, COMPONENTS, STAGE, "/api/admin/announcement", "/api/action/template"):
            with self.subTest(url=url):
                res = client.options(url, base_url=HOST, headers=incoming)
                self.assertEqual(res.status_code, 204)
                self.assertEqual(res.headers.get("Access-Control-Allow-Origin"), UI)
                self.assertEqual(res.headers.get("Access-Control-Allow-Credentials"), "true")
                self.assertEqual(res.headers.get("Access-Control-Allow-Methods"), "POST")
                self.assertIn("x-workbench", res.headers.get("Access-Control-Allow-Headers", "").lower())
        for url, host, extra in (
            (CSV, HOST, {"Origin": "https://gpm.megmeet.com.example.org:7443"}),
            (PREVIEW, HOST, {"Origin": "http://gpm.megmeet.com:7443"}),
            (CSV, HOST, {"Access-Control-Request-Method": "DELETE"}),
            (CSV, HOST, {"Access-Control-Request-Headers": "x-workbench, authorization"}),
            (CSV, HOST, {"Access-Control-Request-Headers": "content-type"}),
            (PREVIEW, "https://other.example.org", {}),
            ("/api/admin/user_role", HOST, {}),
            ("/api/login", HOST, {}),
            ("/api/overview", HOST, {}),
        ):
            with self.subTest(url=url, host=host, extra=extra):
                res = client.options(url, base_url=host, headers={**incoming, **extra})
                self.assertNotEqual(res.status_code, 204)
                self.assertNotIn("Access-Control-Allow-Origin", res.headers)
        unauth = client.post(CSV, base_url=HOST, headers={**HEADERS, "Origin": UI},
                             data={"file": (BytesIO(TSD), "test.csv")})
        self.assertEqual(unauth.status_code, 401)
        self.assertEqual(unauth.headers.get("Access-Control-Allow-Origin"), UI)
        self.assertNotIn("company_encrypted_upload", str(unauth.json))
        legacy = client.post(CSV, base_url=HOST, headers={**HEADERS, "Origin": UI}, json={"csv": "ignored"})
        self.assertNotIn("Access-Control-Allow-Origin", legacy.headers)

    def test_reviewer_preview_and_supplier_components_use_real_workbooks(self):
        name = "客户样表.xlsx"
        payload = {"filename": name, "sheet": "交付清单", "data": MARKER}
        preview = self.upload(PREVIEW, workbook(), name, payload=payload)
        self.assertEqual(preview.status_code, 200, preview.json)
        self.assertEqual(preview.json["row"], 2)
        self.assertEqual([v["field"] for v in preview.json["columns"]], ["item", "cas", "", "verdict"])
        self.assertNotIn("示例内容不返回", str(preview.json))
        result = self.upload(COMPONENTS, components(), "成分表.xlsx", user="vendor", payload={"data": MARKER})
        self.assertEqual(result.status_code, 200, result.json)
        self.assertEqual([(r["cas"], float(r["percent"]), r["remark"]) for r in result.json["rows"]],
                         [("/", 25, "合成测试"), ("/", 75, "第二项备注")])
        self.assertEqual(result.json["rows"][0]["name"], "测试成分")
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select count(*) from template").fetchone()[0], 0)

    def test_rejects_mismatched_metadata_bad_payloads_and_unauthorized_users(self):
        raw, name = workbook(), "样表.xlsx"
        payload = {"data": MARKER, "filename": name}
        for user, headers, status in (("vendor", HEADERS, 403), ("erp", HEADERS, 403),
                                      (None, HEADERS, 401), ("review", {}, 403)):
            with self.subTest(user=user, status=status):
                self.assertEqual(self.upload(PREVIEW, raw, name, payload=payload, user=user,
                                             headers=headers).status_code, status)
        for query in ({"filename": "其他.xlsx", "size": "45"}, {"filename": name}, {"size": "45"},
                      {"filename": name, "size": "0"}, {"filename": name, "size": ["45", "50"]}):
            with self.subTest(query=query):
                self.assertEqual(self.upload(PREVIEW, raw, name, payload=payload, query=query).status_code, 400)
        for bad in (None, "{", "[]", {**payload, "data": "inline"}, {**payload, "data": {"__gpm_file__": 1}},
                    {**payload, "data": {"__gpm_file__": False}}, {**payload, "data": {"__gpm_file__": 0.0}},
                    {**payload, "data": {"__gpm_file__": 0, "extra": 1}}, {**payload, "filename": "错误.xlsx"}):
            with self.subTest(payload=bad):
                self.assertEqual(self.upload(PREVIEW, raw, name, payload=bad).status_code, 400)

    def test_tsd_returns_safe_error_before_import_or_staging(self):
        def counts():
            with closing(connect(self.database)) as db:
                return [db.execute("select count(*) from " + name).fetchone()[0]
                        for name in ("chemical", "template", "material_staged_pdf", "announcement", "audit")]
        before = counts()
        for url, name, user, payload in (
            (CSV, "物质.csv", "review", None),
            (STAGE, "报告.pdf", "vendor", None),
            (PREVIEW, "样表.xlsx", "review", {"filename": "样表.xlsx", "data": MARKER}),
            (COMPONENTS, "成分.xlsx", "vendor", {"data": MARKER}),
        ):
            with self.subTest(url=url):
                res = self.upload(url, TSD, name, user=user, payload=payload)
                self.assertEqual(res.status_code, 422, res.json)
                self.assertEqual(res.json["code"], "company_encrypted_upload")
                self.assertNotIn("not-to-be-returned", str(res.json))
        # A later encrypted file must prevent the first one from being applied on its own.
        multiple = self.clients["review"].post("/api/admin/announcement", headers=HEADERS,
            data={"file": [(BytesIO(b"first"), "one.txt"), (BytesIO(TSD), "two.txt")]},
            query_string={"filename": ["one.txt", "two.txt"], "size": ["5", str(len(TSD))]})
        self.assertEqual(multiple.status_code, 422)
        self.assertEqual(multiple.json["code"], "company_encrypted_upload")
        self.assertEqual(counts(), before)
