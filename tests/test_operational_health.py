"""Check that production configuration gaps appear in the employee dashboard."""
import os
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core import connect
from test_workflows import WorkbenchCase


class OperationalHealthTest(WorkbenchCase):
    def test_attachment_directory_must_be_readable_to_report_known_capacity(self):
        attachments = Path(os.environ["ENV_ATTACHMENT_DIR"])
        summary = self.get("/api/monitoring").get_json()["summary"]
        self.assertFalse(summary["attachments"]["available"])
        attachments.mkdir()
        self.assertTrue(self.get("/api/monitoring").get_json()["summary"]["attachments"]["available"])

    def test_notification_status_distinguishes_local_queue_from_configured_channel(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into notice(kind,ref,recipient,status) values('任务下发','1','example@example.test','待投递')")
        smtp_keys = {key: "" for key in os.environ if key.startswith("ENV_SMTP_")}
        with patch.dict(os.environ, smtp_keys), patch("notification_worker.smtplib.SMTP") as smtp:
            for settings, channel in [
                ({}, "UNCONFIGURED"),
                ({"ENV_SMTP_HOST":"smtp.example.test"}, "INVALID"),
                ({"ENV_SMTP_HOST":"smtp.example.test","ENV_SMTP_FROM":"sender@example.test"}, "CONFIGURED"),
            ]:
                with patch.dict(os.environ, settings):
                    summary = self.get("/api/monitoring").get_json()["summary"]["notifications"]
                self.assertEqual(summary, {"channel":channel, "counts":{"待投递":1}})
            smtp.assert_not_called()
