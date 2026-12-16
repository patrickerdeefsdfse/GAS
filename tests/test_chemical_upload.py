"""Synthetic CAS imports through the employee-only multipart endpoint."""
from contextlib import closing
from io import BytesIO

from test_workflows import WorkbenchCase, HEADERS
from core import connect

URL = "/api/admin/chemical_import"
ROW = "cas,name,source,source_ref\r\n7732-18-5,合成水样,PubChem,962\r\n"


class ChemicalUploadTest(WorkbenchCase):
    def upload(self, raw, filename="化学物质.csv", user="review", headers=HEADERS):
        response = self.clients[user].post(URL, headers=headers, data={"file": (BytesIO(raw), filename)},
                                           query_string={"filename": filename, "size": "1"})
        self.addCleanup(response.request.input_stream.close)
        return response

    def test_gateway_multipart_and_manual_text_share_import_and_audit(self):
        raw = ROW.encode("utf-8-sig")
        response = self.upload(raw, "批量.CSV")
        self.assertEqual(response.status_code, 200, response.json)
        self.assertEqual(response.json, {"inserted": 1, "existing": 0, "alias_conflicts": 0})
        self.assertEqual(self.post(URL, {"csv": ROW}).json["existing"], 1)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select name from chemical where cas='7732-18-5'").fetchone()[0], "合成水样")
            self.assertEqual(db.execute("select source_ref from chemical_source where cas='7732-18-5'").fetchone()[0], "962")
            self.assertEqual(db.execute("select count(*) from audit where action='导入CAS物质字典' and actor='review'").fetchone()[0], 2)

    def test_denies_other_roles_missing_csrf_and_other_admin_uploads(self):
        raw = ROW.encode()
        for user in ("vendor", "erp"):
            self.assertEqual(self.upload(raw, user=user).status_code, 403)
        self.assertEqual(self.upload(raw, headers={}).status_code, 403)
        self.assertEqual(self.app.test_client().post(URL, headers=HEADERS,
            data={"file": (BytesIO(raw), "test.csv")}).status_code, 401)
        unrelated = self.clients["review"].post("/api/admin/user_role", headers=HEADERS,
            data={"file": (BytesIO(raw), "test.csv")})
        self.assertEqual(unrelated.status_code, 403)

    def test_invalid_file_shape_size_and_malformed_rows_are_rejected_atomically(self):
        raw = ROW.encode()
        for label, body, name in (
            ("empty", b"", "test.csv"),
            ("extension", raw, "test.xlsx"),
            ("wrong encoding", b"\xff\xfe\x00", "test.csv"),
            ("nul", raw + b"\x00", "test.csv"),
            ("oversize", raw.ljust(2_000_001, b" "), "test.csv"),
            ("too many rows", b"cas,name\n" + b"7732-18-5,w\n" * 5001, "test.csv"),
            ("bad second row", raw + b"invalid,confidential,PubChem,123\n", "test.csv"),
        ):
            with self.subTest(label=label):
                response = self.upload(body, name)
                self.assertEqual(response.status_code, 400, response.json)
                self.assertNotIn("合成水样", str(response.json))
                self.assertNotIn("confidential", str(response.json))
        for data in (
            {"bad": (BytesIO(raw), "test.csv")},
            {"file": [(BytesIO(raw), "a.csv"), (BytesIO(raw), "b.csv")]},
            {"file": (BytesIO(raw), "test.csv"), "csv": ROW},
        ):
            self.assertEqual(self.clients["review"].post(URL, headers=HEADERS, data=data).status_code, 400)
        with closing(connect(self.database)) as db:
            self.assertIsNone(db.execute("select cas from chemical where cas='7732-18-5'").fetchone())
