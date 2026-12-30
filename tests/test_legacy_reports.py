import hashlib
import json
from contextlib import closing
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from test_workflows import WorkbenchCase, pdf_fixture
from database import connect
from deploy.import_legacy_reports import archive_schema, attach, import_catalog, source_sha


class LegacyReportTests(WorkbenchCase):
    identifier = "01234567-89ab-cdef-0123-456789abcdef"

    def test_candidate_filter_uses_exact_existing_code_without_converting_to_evidence(self):
        ident=self.identifier
        with closing(connect(self.database)) as db,db:
            db.execute("insert into item values('R30041127','接插件')")
            db.execute("""insert into legacy_report(id,category,owner_code,captured_at,source_json,filename)
                          values(?,'R','530063','2026-12-14','{}','R30041127成份组成表.pdf')""",(ident,))
        uri="/api/legacy-reports"
        report=self.get(uri,{"candidates":"yes","q":"r30041127"}).json
        self.assertEqual(report["total"],1)
        self.assertEqual(report["rows"][0]["parts"],[])
        self.assertEqual(report["rows"][0]["candidate_parts"],[dict(code="R30041127",name="接插件",supply_match=False)])
        with closing(connect(self.database)) as db,db:
            db.execute("insert into legacy_report_part values(?,'R30041127')",(ident,))
        self.assertEqual(self.get(uri,{"candidates":"yes"}).json["total"],0)
        self.get(uri,{"candidates":"yes"},user="vendor",status=403)

    def test_employee_column_filters_match_archived_source_before_paging(self):
        docs=[]
        details=[]
        for i in range(30):
            ident=f"01234567-89ab-cdef-0123-{i:012x}"
            docs.append({"report_id":ident,"report_category":"R" if i<29 else "HF",
                         "expiry_date":"2027-04-02T00:00:00","owner_code":"A-123","owner_name":"原厂名",
                         "associations":[{"part_code":"ABC-%_" if i==29 else "OTHER"}]})
            details.append({"report_id":ident,"report_code":"LAB-"+str(i),"report_sample_name":"样品"+str(i)})
        with closing(connect(self.database)) as db,db:
            archive_schema(db,self.database)
            import_catalog(db,{"format_version":1,"as_of_server_time":"2026-12-14","catalog":docs,"details":details})
        uri="/api/legacy-reports"
        filters={"owner":"原厂","category":"卤素","parts":"%_","report":"样品29","expiry":"27-04","original":"待回传"}
        result=self.get(uri,{"columns":json.dumps(filters),"q":"A-123","verified":"no"}).json
        self.assertEqual((result["total"],result["rows"][0]["category_label"]),(1,"卤素"))
        self.assertEqual(self.get(uri,{"columns":json.dumps({"category":"RoHS"}),"page":2}).json["total"],29)
        self.assertEqual(self.get(uri,{"columns":json.dumps({"category":"RoHS"}),"page":2}).json["rows"][0]["sample"],"样品25")
        self.assertEqual(self.get(uri,{"columns":json.dumps({**filters,"original":"可下载"})}).json["rows"],[])
        self.get(uri,{"columns":json.dumps({"other":"x"})},status=400)
        self.get(uri,{"columns":json.dumps(filters)},user="vendor",status=403)

    def test_existing_workspace_works_before_archive_schema_is_installed(self):
        with closing(connect(self.database)) as db, db:
            for table in ("legacy_report_part", "legacy_report", "legacy_report_blob"):
                db.execute("drop table "+table)
        self.assertEqual(self.clients["review"].get("/").status_code, 200)
        self.get("/api/overview", {"slim":"1"})
        self.get("/api/catalog/items")
        self.get("/api/overview", {"slim":"1"}, user="vendor")

    def test_archive_is_independent_and_only_verified_originals_can_be_downloaded(self):
        ident = self.identifier
        index = {"report_id":ident, "report_category":"R", "owner_code":"OLD-001",
                 "associations":[{"part_code":"LEGACY-001"}], "pdf_named":1}
        catalog = {"format_version":1, "as_of_server_time":"2026-12-11T12:50:59",
                   "catalog":[index], "details":[]}
        uri = "/api/legacy-reports"
        file_url = uri + "/" + ident + "/original"
        with closing(connect(self.database)) as db, db:
            archive_schema(db, self.database)
            self.assertEqual(import_catalog(db, catalog)["new_indexes"], 1)
            self.assertEqual(import_catalog(db, catalog)["new_indexes"], 0)
        self.assertEqual(self.get(uri, {"q":"legacy-001","verified":"no"}).json["total"], 1)
        self.assertEqual(self.get(uri, {"q":"%"}).json["total"], 0)
        self.get(file_url, status=404)
        self.get(uri, user="vendor", status=403)
        self.get(uri, user="erp", status=403)
        content = pdf_fixture("ARCHIVE-001")
        sha = hashlib.sha256(content).hexdigest()
        with TemporaryDirectory() as temp, closing(connect(self.database)) as db:
            file = Path(temp) / (ident + ".bin")
            file.write_bytes(content)
            seal = Path(temp) / (ident + ".txt")
            seal.write_text(f"SHA256 D:\\GPCM_DOC\\Document\\{ident}\n{sha}\n", encoding="utf-16")
            self.assertEqual(source_sha(seal, ident), sha)
            with self.assertRaises(ValueError), db:
                attach(db, file, "0"*64)
            self.get(file_url, status=404)
            with db:
                self.assertEqual(attach(db, file, sha), 1)
                self.assertEqual(attach(db, file, sha), 0)
            changed = deepcopy(catalog)
            changed["catalog"][0]["owner_code"] = "ANOTHER"
            with self.assertRaises(ValueError), db:
                import_catalog(db, changed)
        response = self.get(file_url)
        self.assertEqual(response.data, content)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertEqual(self.get(uri, {"verified":"yes"}).json["total"], 1)
        self.get(file_url, user="vendor", status=403)
