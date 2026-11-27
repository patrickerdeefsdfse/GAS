"""PDF review must not hold the application writer lock while reading a report."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from core import one
from test_workflows import HEADERS, WorkbenchCase


class ReviewRuntimeTest(WorkbenchCase):
    def test_pdf_review_does_not_block_an_unrelated_write(self):
        review = self.app.test_client()
        other = self.app.test_client()
        for client in (review, other):
            with client.session_transaction() as session:
                session.update(name="review",credential_version=1)

        scanning, complete = Event(), Event()

        def compare(db, report_id):
            self.assertTrue(one(db,"select 1"))
            scanning.set()
            self.assertTrue(complete.wait(10),"测试未释放报告识别")
            return {"id":report_id,"recognized":0,"records":[]}

        with patch("reports.compare_report",side_effect=compare), ThreadPoolExecutor(2) as pool:
            review_result = pool.submit(review.post,"/api/report-review/1",json={},headers=HEADERS)
            try:
                self.assertTrue(scanning.wait(5))
                writer = pool.submit(other.post,"/api/action/item",json={"item":"QA-CONCURRENT","description":"测试"},
                                     headers=HEADERS)
                self.assertEqual(writer.result(timeout=4).status_code,200)
            finally:
                complete.set()
            self.assertEqual(review_result.result(timeout=5).status_code,200)
