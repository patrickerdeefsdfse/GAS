"""Exercise the read-only help API and its company vision gateway payload."""
import base64
import io
import json
from contextlib import closing, nullcontext
from unittest.mock import patch

from PIL import Image

import ai_review
from core import connect, rows
from test_workflows import HEADERS, WorkbenchCase


ROUTE = "/api/help/ask"
PRIVATE_QUESTION = "PRIVATE_TASK_999174"
PRIVATE_EXIF = "PRIVATE_IMAGE_OWNER_999174"
PRIVATE_VISION_REPLY = "PRIVATE_IMAGE_TEXT_999174"


def screenshot_data():
    image = Image.new("RGB", (460, 220), "#e9efe8")
    exif = image.getexif()
    exif[270] = PRIVATE_EXIF
    raw = io.BytesIO()
    image.save(raw, "JPEG", exif=exif)
    assert PRIVATE_EXIF.encode() in raw.getvalue()
    return "data:image/jpeg;base64," + base64.b64encode(raw.getvalue()).decode("ascii")


def completion(payload):
    body = {
        "model": ai_review.MODEL,
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload, ensure_ascii=False)}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
    }
    return nullcontext(io.BytesIO(json.dumps(body, ensure_ascii=False).encode("utf-8")))


class HelpVisionFlowTest(WorkbenchCase):
    def test_reviewed_supplier_screenshot_uses_private_role_scoped_vision_and_answer(self):
        image_data = screenshot_data()
        with patch("ai_review._bounded_file", return_value="tk-help-vision-fixture"), \
             patch("ai_review.build_opener") as transport:
            transport.return_value.open.side_effect = [
                completion({"matched": ["确认收到需求", "真伪核验", PRIVATE_VISION_REPLY, "确认收到需求", 17]}),
                completion({"answer": "从待办任务打开流程后点击确认收到需求。"}),
            ]
            response = self.post(ROUTE, {
                "question": PRIVATE_QUESTION + " 这个按钮是什么意思？", "image": image_data, "image_reviewed": True,
            }, "vendor")

        answer = response.get_json()
        self.assertEqual(answer["mode"], "model")
        self.assertEqual(answer["screenshot"], {"matched": ["确认收到需求"], "status": "recognized"})
        self.assertTrue(answer["references"])
        calls = transport.return_value.open.call_args_list
        self.assertEqual(len(calls), 2)
        requests = [call.args[0] for call in calls]
        self.assertTrue(all(request.full_url == ai_review.URL for request in requests))
        vision, text = [json.loads(request.data) for request in requests]
        for payload in (vision, text):
            self.assertNotIn("tools", payload)
            self.assertNotIn("functions", payload)
            self.assertNotIn(PRIVATE_QUESTION, json.dumps(payload, ensure_ascii=False))
        content = vision["messages"][0]["content"]
        self.assertEqual([part["type"] for part in content], ["text", "image_url"])
        self.assertIn("确认收到需求", content[0]["text"])
        self.assertNotIn("真伪核验", content[0]["text"])
        sanitized = content[1]["image_url"]["url"]
        self.assertTrue(sanitized.startswith("data:image/png;base64,"))
        raw = base64.b64decode(sanitized.split(",", 1)[1], validate=True)
        with Image.open(io.BytesIO(raw)) as opened:
            self.assertEqual((opened.format, opened.size), ("PNG", (460, 220)))
            self.assertFalse(opened.getexif())
        self.assertNotIn(PRIVATE_EXIF.encode(), raw)
        prompt = text["messages"][0]["content"]
        self.assertIsInstance(prompt, str)
        self.assertIn("确认收到需求", prompt)
        self.assertNotIn("真伪核验", prompt)
        self.assertNotIn(PRIVATE_VISION_REPLY, prompt)
        self.assertNotIn("image_url", text["messages"][0])

        with closing(connect(self.database)) as db:
            metadata = rows(db, """select feature,outcome,total_tokens from ai_call_usage
                                  join ai_provider_call on call_id=id where request_id=? order by id""",
                            response.headers["X-Request-ID"])
        self.assertEqual(metadata, [
            {"feature": "help_vision", "outcome": "SUCCESS", "total_tokens": 25},
            {"feature": "help", "outcome": "SUCCESS", "total_tokens": 25},
        ])

    def test_image_only_employee_help_does_not_edit_the_task_or_material(self):
        self.setup_material()

        def vision(_image, labels, validate):
            self.assertIn("真伪核验", labels)
            return validate({"matched": ["真伪核验"]})

        def guide(prompt, validate):
            self.assertIn("真伪核验", prompt)
            self.assertIn("只提供问答", prompt)
            return validate({"answer": "在均质库打开档案，再选择报告的真伪核验。"})

        def records():
            with closing(connect(self.database)) as db:
                return [rows(db,"select * from " + name + " order by id") for name in ("task", "material", "evidence")]

        before = records()
        with patch("help_center.request_help_vision", side_effect=vision) as image_model, \
             patch("help_center.request_manual_answer", side_effect=guide) as answer_model:
            result = self.post(ROUTE, {"image": screenshot_data(), "image_reviewed": True}).get_json()
        self.assertEqual(result["mode"], "model")
        self.assertEqual(result["screenshot"]["matched"], ["真伪核验"])
        self.assertTrue(any("真伪核验" in reference["title"] for reference in result["references"]))
        image_model.assert_called_once()
        answer_model.assert_called_once()
        self.assertEqual(records(), before)

    def test_vision_failure_still_answers_text_from_role_manual(self):
        with patch("help_center.request_help_vision", side_effect=ai_review.AIUnavailable("synthetic failure")), \
             patch("help_center.request_manual_answer", side_effect=ai_review.AIUnavailable("synthetic failure")):
            data = self.post(ROUTE, {
                "question": "确认收到需求怎么操作？", "image": screenshot_data(), "image_reviewed": True,
            }, "vendor").get_json()
        self.assertEqual(data["mode"], "local")
        self.assertEqual(data["screenshot"], {"matched": [], "status": "unavailable"})
        self.assertIn("确认收到需求", data["answer"])
        self.assertTrue(data["references"])

    def test_unauthorized_unreviewed_and_unsupported_images_never_reach_gateway(self):
        image = screenshot_data()
        valid = {"image": image, "image_reviewed": True}
        with patch("ai_review.build_opener") as transport:
            response = self.app.test_client().post(ROUTE, json=valid, headers=HEADERS)
            self.assertEqual(response.status_code, 401)
            self.post(ROUTE, valid, "erp", 403)
            for data in (
                {"image": image}, {"image": image, "image_reviewed": False},
                {"image": image, "image_reviewed": 1},
                {"image": "https://example.test/report.jpg", "image_reviewed": True},
                {"image": "data:application/pdf;base64,AA==", "image_reviewed": True},
                {"image": image.replace("image/jpeg", "image/png", 1), "image_reviewed": True},
            ):
                with self.subTest(kind=data.get("image", "").partition(",")[0], reviewed=data.get("image_reviewed")):
                    self.post(ROUTE, data, "vendor", 400)
            transport.assert_not_called()
