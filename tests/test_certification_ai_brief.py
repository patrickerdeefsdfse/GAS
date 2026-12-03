from contextlib import closing
from unittest.mock import patch

from ai_review import AIUnavailable
from certification_brief import get_brief, summarize
from core import connect
from prompt_templates import ENGINEER_VERSION, engineer_report_guidance
from test_workflows import WorkbenchCase


class CertificationBriefTest(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.task = self.setup_material()
        self.review = dict(task_id=self.task, decision_token="round-one", can_approve=True,
                           material_count=1, materials=[], review_points=[], summary="报告异常",
                           blocking_reasons=["端子镀层的 RoHS 报告已过期"])

    def test_summary_quotes_matched_evidence_only(self):
        def good(prompt, validate):
            self.assertIn(engineer_report_guidance(),prompt)
            self.assertIn("端子镀层的 RoHS 报告已过期", prompt)
            return validate({"decision":"hold","highlights":[1]})

        with patch("certification_brief.request_certification_brief", side_effect=good):
            self.assertEqual(summarize(self.review), "建议暂缓通过。端子镀层的 RoHS 报告已过期。")
        for answer in ({"decision":"pass","highlights":[1]}, {"decision":"hold","highlights":[2]},
                       {"decision":"hold","highlights":[99]}):
            with self.subTest(answer=answer), patch("certification_brief.request_certification_brief",
                    side_effect=lambda prompt, validate: validate(answer)), self.assertRaises(ValueError):
                summarize(self.review)

    def test_reuses_success_and_failure_only_for_the_same_evidence(self):
        def call():
            with closing(connect(self.database)) as db, db:
                db.execute("begin immediate")
                return get_brief(db,self.database,self.review)
        with patch("certification_brief.credential_state", return_value=("UNVERIFIED",1)), \
                patch("certification_brief.summarize", side_effect=["暂缓通过。报告已过期。", AIUnavailable()]) as model:
            with closing(connect(self.database)) as db,db:
                db.execute("insert into certification_ai_brief(task_id,basis,state,text,lease,retry_at) values(?,?,?,?,?,?)",
                           (self.task,"round-one","ready","旧版摘要","old",0))
            before = call()
            self.assertEqual(before["status"],"ready")
            self.assertEqual(before["basis"],"round-one")
            self.assertNotEqual(before["text"],"旧版摘要")
            with closing(connect(self.database)) as db:
                stored=db.execute("select basis from certification_ai_brief where task_id=?",(self.task,)).fetchone()
                self.assertIn(ENGINEER_VERSION,stored["basis"])
            self.assertEqual(call(),before)
            self.review["decision_token"] = "new-evidence"
            self.assertEqual(call(),dict(status="unavailable",basis="new-evidence",text=""))
            self.assertEqual(call()["status"],"unavailable")
            self.assertEqual(model.call_count,2)

    def test_pending_can_only_be_read_by_staff(self):
        self.post("/api/reviews/ai-brief", {"task":self.task,"basis":"anything"}, user="vendor", status=403)
        self.post("/api/reviews/ai-brief", {"task":self.task,"basis":"anything"}, status=409)
        self.post("/api/reviews/ai-brief", {"task":-1,"basis":"anything"}, status=400)
        self.post("/api/reviews/ai-brief", {"task":self.task+1,"basis":"anything"}, status=404)
        with closing(connect(self.database)) as db,db:
            db.execute("update task set kind='环保调查' where id=?",(self.task,))
        self.post("/api/reviews/ai-brief", {"task":self.task,"basis":"anything"}, status=400)
