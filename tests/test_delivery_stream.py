"""Regression checks for disk-backed delivery, failures and concurrent writers."""
import io
import hashlib
import json
import os
import stat
import tempfile
import threading
import zipfile
from pathlib import Path
from unittest.mock import patch

from test_workflows import BOM, ITEM, WorkbenchCase


class DeliveryStreamTest(WorkbenchCase):
    def prepare_delivery(self):
        self.setup_material()
        self.publish()
        self.act("link", self.link(), "vendor")
        self.standard()
        self.template("公司")
        return {**BOM, "customers": ["公司"], "preview": False}

    def temporary_files(self, opened, factory):
        def create(*args, **kwargs):
            stream = factory(*args, **kwargs)
            opened.append(stream)
            return stream
        return create

    def test_late_report_loss_returns_gap_and_closes_archive(self):
        payload = self.prepare_delivery()
        opened = []
        factory = tempfile.TemporaryFile
        with patch("delivery.tempfile.TemporaryFile", side_effect=self.temporary_files(opened, factory)), \
                patch("delivery.evidence_bytes", side_effect=ValueError("报告原件缺失，请联系管理员恢复")):
            response = self.post("/api/delivery", payload, status=409)
        self.assertFalse(response.get_json()["ready"])
        self.assertTrue(any("原件缺失" in g["issue"] for g in response.get_json()["gaps"]))
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].closed)

    def test_employee_delivery_downloads_are_individual_and_keep_gaps(self):
        payload = dict(self.prepare_delivery(), download="files")
        root = Path(os.environ["ENV_ATTACHMENT_DIR"]).parent/"direct"
        with patch.dict(os.environ, ENV_EXPORT_DIR=str(root)):
            preview=self.post("/api/delivery",{**payload,"preview":True}).get_json()
            self.assertTrue(preview["ready"])
            self.assertFalse(root.exists())
            with patch("delivery.evidence_bytes", side_effect=ValueError("原件缺失")):
                self.post("/api/delivery", payload, status=409)
                self.assertFalse(list(root.rglob("index.json")))
                draft=self.post("/api/delivery",{**payload,"mode":"working"}).get_json()
                self.assertGreater(draft["warnings"],0)
                self.assertTrue(any("资料缺口" in f["name"] for f in draft["files"]))
            result=self.post("/api/delivery",payload).get_json()
            self.assertEqual(result["warnings"],0)
            files={}
            for f in result["files"]:
                self.assertNotIn("/",f["name"])
                with self.get(f["url"]) as reply:
                    self.assertNotEqual(reply.mimetype,"application/zip")
                    self.assertEqual(len(reply.data),f["size"])
                    files[f["name"]]=reply.data
            manifest=json.loads(files["交付索引.json"])
            self.assertEqual(len(manifest[0]["reports"]),2)
            for entry in manifest[0]["reports"]:
                original=files[entry["path"]]
                self.assertTrue(original.startswith(b"%PDF"))
                self.assertEqual(hashlib.sha256(original).hexdigest(),entry["sha256"])

    def test_success_streams_real_disk_file_and_closes_on_response_close(self):
        payload = self.prepare_delivery()
        opened = []
        on_disk = []
        factory = tempfile.TemporaryFile

        def create(*args, **kwargs):
            stream = factory(*args, **kwargs)
            opened.append(stream)
            on_disk.append(stat.S_ISREG(os.fstat(stream.fileno()).st_mode))
            return stream

        with patch("delivery.tempfile.TemporaryFile", side_effect=create):
            response = self.post("/api/delivery", payload)
        try:
            self.assertEqual(response.mimetype, "application/zip")
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                manifest = json.loads(archive.read("交付索引.json"))
                self.assertEqual(manifest[0]["customer"], "公司")
                self.assertEqual(len(manifest[0]["reports"]), 2)
                self.assertIsNone(archive.testzip())
        finally:
            response.close()
        self.assertEqual(on_disk, [True])
        self.assertTrue(opened[0].closed)

    def test_archive_write_failure_closes_file(self):
        payload = self.prepare_delivery()
        opened = []
        factory = tempfile.TemporaryFile
        with patch("delivery.tempfile.TemporaryFile", side_effect=self.temporary_files(opened, factory)), \
                patch("delivery.zipfile.ZipFile", side_effect=OSError("synthetic disk failure")):
            response = self.post("/api/delivery", payload, status=500)
            self.assertIn("request_id", response.get_json())
            self.assertNotIn("synthetic disk failure", response.get_json()["error"])
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].closed)

    def test_packing_delivery_does_not_block_other_business_write(self):
        payload = self.prepare_delivery()
        archive_started = threading.Event()
        release_archive = threading.Event()
        writer_done = threading.Event()
        failures = []
        responses = []
        factory = tempfile.TemporaryFile

        def create(*args, **kwargs):
            archive_started.set()
            if not release_archive.wait(15):
                raise TimeoutError("test did not release archive")
            return factory(*args, **kwargs)

        def export():
            try:
                response = self.post("/api/delivery", payload)
                responses.append(response)
                self.assertTrue(response.data.startswith(b"PK"))
            except BaseException as exc:
                failures.append(exc)

        def write():
            try:
                self.act("item", {"item": ITEM + "-PARALLEL", "description": "parallel write"}, "erp")
            except BaseException as exc:
                failures.append(exc)
            finally:
                writer_done.set()

        exporter = threading.Thread(target=export)
        writer = threading.Thread(target=write)
        with patch("delivery.tempfile.TemporaryFile", side_effect=create):
            exporter.start()
            try:
                self.assertTrue(archive_started.wait(10), "archive did not start")
                writer.start()
                self.assertTrue(writer_done.wait(5), "archive held the global business writer lock")
            finally:
                release_archive.set()
                exporter.join(15)
                if writer.ident is not None:
                    writer.join(15)
                for response in responses:
                    response.close()
        self.assertFalse(exporter.is_alive())
        self.assertFalse(writer.is_alive())
        self.assertEqual(failures, [])
