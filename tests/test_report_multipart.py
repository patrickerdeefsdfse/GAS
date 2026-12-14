"""Supplier uploads at the gateway's delivery boundary, using isolated storage."""
import base64
import hashlib
import json
import os
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from pypdf import PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions

from core import connect, one
from files import MAX_REPORT_BYTES
from test_supplier_draft import HEAD, VALUES, text_pdf
from test_workflows import HEADERS, SUPPLIER, WorkbenchCase


PREVIEW = "/api/supplier/report-draft"
STAGE = "/api/material-intake/pdf"
NAME = "检测报告 A+B & 50% #1.pdf"


class MultipartReportTests(WorkbenchCase):
    def upload(self, path, content, *, metadata=None, name=NAME, declared_size=None, role="vendor",
               headers=HEADERS, status=200):
        # size is the file before forwarding, content is what the application received.
        query = urlencode({"filename": name, "size": len(content) if declared_size is None else declared_size})
        form = {"file": (BytesIO(content), name, "application/pdf")}
        if metadata is not None:
            form["metadata"] = json.dumps(metadata)
        client = self.clients[role] if role else self.app.test_client()
        response = client.post(path + "?" + query, data=form, headers=headers, content_type="multipart/form-data")
        response.request.environ["wsgi.input"].close()
        self.assertEqual(response.status_code, status, response.get_json(silent=True))
        return response

    def assert_preview_did_not_store_pdf(self):
        with closing(connect(self.database)) as db:
            for table in ("material_staged_pdf", "material", "evidence"):
                self.assertEqual(one(db, "select count(*) as n from "+table)["n"], 0, table)
        self.assertFalse(list(Path(os.environ["ENV_ATTACHMENT_DIR"]).rglob("*.pdf")))

    def test_access_is_rechecked_after_upload_validation_outside_write_lock(self):
        from files import store_file
        def disable_during_upload(db, data):
            with closing(connect(self.database,timeout=1)) as other:
                other.execute("begin immediate")
                other.execute("update account set enabled=0 where name='vendor'")
                other.commit()
            return store_file(db,data)

        with patch("material_intake.store_file",side_effect=disable_during_upload):
            self.upload(STAGE,text_pdf([HEAD]),status=401)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) as n from material_staged_pdf")["n"],0)

    def test_readable_forwarded_pdf_preview_save_and_reopen_same_bytes(self):
        pdf = text_pdf([HEAD, VALUES])
        digest = hashlib.sha256(pdf).hexdigest()
        original_size = len(pdf) + 4096
        preview = self.upload(PREVIEW, pdf, metadata={"kind":"TEST"}, declared_size=original_size).json
        self.assertEqual(preview["source_sha"], digest)
        self.assertEqual([(r["sample"],r["value"]) for r in preview["records"]], [("A1",300),("A2",12)])
        self.assert_preview_did_not_store_pdf()

        staged = self.upload(STAGE, pdf, declared_size=original_size).json
        self.assertEqual(staged, {"filename":NAME, "sha":digest})
        packet = {"request_id":"gateway-save", "material":"", "name":"网关演练", "class":"金属",
                  "model":"QA", "maker":"测试厂商", "supplier":SUPPLIER, "submit":False, "reports":[],
                  "components":[], "draft_fields":{}, "draft_uploads":[{"kind":"TEST","staged_pdf":staged}]}
        material = self.act("material_packet", packet, "vendor")["material"]
        file = self.get("/api/material", {"material":material}, "vendor").json["draft_files"]["TEST"]
        self.assertEqual((file["filename"],file["sha"]), (NAME,digest))
        self.assertEqual(self.get("/api/material-draft-file",
                                  {"material":material,"kind":"TEST","sha":digest},"vendor").data,pdf)
        stored = {"kind":"TEST","draft_material":material,"draft_sha":digest}
        self.assertEqual(self.post(PREVIEW,stored,"vendor").json["records"], preview["records"])
        self.post(PREVIEW,stored,"other",400)
        encoded = base64.b64encode(pdf).decode()
        self.assertEqual(self.post(PREVIEW,{"kind":"TEST","data":encoded},"vendor").json["records"],preview["records"])
        self.assertEqual(self.post(STAGE,{"filename":NAME,"data":encoded},"vendor").json,staged)

    def test_ciphertext_response_is_traceable_and_is_never_saved_or_sent_to_model(self):
        protected = b"Company-protected attachment fixture, not a readable PDF."
        with (patch("report_vision.extract_vision") as manual,
              patch("report_vision.extract_automatically") as automatic):
            for path,meta in ((PREVIEW,{"kind":"TEST"}),(STAGE,None)):
                response = self.upload(path,protected,metadata=meta,status=400)
                self.assertIn("解密",response.json["error"])
                self.assertRegex(response.headers["X-Request-ID"],r"^[a-f0-9]{32}$")
                self.assertEqual(response.json["request_id"],response.headers["X-Request-ID"])
            manual.assert_not_called()
            automatic.assert_not_called()
        self.assert_preview_did_not_store_pdf()

    def test_valid_pdf_with_internal_copy_restriction_can_still_be_saved(self):
        pdf=PdfWriter()
        pdf.append(PdfReader(BytesIO(text_pdf([HEAD,VALUES]))))
        pdf.encrypt("",owner_password="fixture-owner",permissions_flag=UserAccessPermissions.PRINT)
        output=BytesIO()
        pdf.write(output)
        original=output.getvalue()
        with (patch.dict(os.environ,{"ENV_REPORT_VISION_ENABLED":"1","ENV_REPORT_VISION_AUTO_ENABLED":"1"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test")):
            preview=self.upload(PREVIEW,original,metadata={"kind":"TEST"}).json
        self.assertEqual(preview["read_status"],"TEXT_RESTRICTED")
        self.assertTrue(preview["vision"]["auto_approved"])
        self.assertEqual(preview["records"],[])
        self.assert_preview_did_not_store_pdf()
        self.assertEqual(self.upload(STAGE,original).json["sha"],hashlib.sha256(original).hexdigest())

    def test_file_size_body_metadata_and_access_checks(self):
        pdf = text_pdf([HEAD, VALUES])
        self.upload(PREVIEW,pdf,metadata={"kind":"TEST"},headers={},status=403)
        self.upload(PREVIEW,pdf,metadata={"kind":"TEST"},role=None,status=401)
        self.upload(PREVIEW,pdf,metadata={"kind":"TEST"},role="erp",status=403)
        self.upload("/api/action/composition",pdf,status=403)
        self.upload(PREVIEW,pdf,metadata=["TEST"],status=400)
        self.upload(PREVIEW,pdf,metadata={"kind":"TEST","evidence_id":1},status=400)
        self.upload(STAGE,pdf,name="报告.txt",status=400)
        self.upload(STAGE,pdf,declared_size="wrong",status=400)
        oversize = pdf + bytes(MAX_REPORT_BYTES+1-len(pdf))
        self.upload(STAGE,oversize,declared_size=100,status=400)
        self.assert_preview_did_not_store_pdf()

    def test_both_model_modes_receive_only_the_confirmed_pdf(self):
        pdf=text_pdf([])
        with (patch.dict("os.environ",{"ENV_REPORT_VISION_ENABLED":"1","ENV_REPORT_VISION_AUTO_ENABLED":"1"}),
              patch("report_vision._credential",return_value="tk-synthetic-only-for-test"),
              patch("report_vision.extract_vision", return_value={"records":[],"fields":{}}) as single,
              patch("report_vision.extract_automatically",return_value={"records":[],"fields":{}}) as multi):
            preview=self.upload(PREVIEW,pdf,metadata={"kind":"MSDS"}).json
            self.assertTrue(preview["vision"]["auto_approved"])
            meta={"kind":"MSDS","mode":"vision","confirmed":True,"page":1,"vision_token":preview["vision"]["token"]}
            self.upload(PREVIEW,text_pdf(["Different bytes"]),metadata=meta,status=400)
            single.assert_not_called()
            self.upload(PREVIEW,pdf,metadata=meta)
            single.assert_called_once_with(pdf,"MSDS",1)
            self.upload(PREVIEW,pdf,metadata={**meta,"mode":"vision_auto"})
            self.assertEqual(multi.call_args.args[:2],(pdf,"MSDS"))
        self.assert_preview_did_not_store_pdf()
