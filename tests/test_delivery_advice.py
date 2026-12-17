import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime,timezone
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import patch
import ai_review
from delivery import delivery_actions
from test_workflows import BOM, WorkbenchCase


class DeliveryCacheTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.key=Path(directory.name)/"credential"
        self.key.write_text("tk-synthetic-old-credential",encoding="ascii")
        paths=patch.object(ai_review,"_paths",return_value=(self.key,None))
        paths.start()
        self.addCleanup(paths.stop)
        self.addCleanup(ai_review._delivery_state.cache_clear)

    def rotate(self):
        replacement=self.key.with_suffix(".new")
        replacement.write_text("tk-synthetic-new-credential",encoding="ascii")
        os.replace(replacement,self.key)

    def test_single_flight_does_not_block_a_rotated_credential(self):
        started,release=Event(),Event()
        def generate(secret,*,style):
            self.assertEqual(style,"delivery")
            if secret=="tk-synthetic-old-credential":
                started.set()
                self.assertTrue(release.wait(5))
                return {"summary":"first"}
            return {"summary":"second"}
        with patch.object(ai_review,"generate_guide",side_effect=generate) as gateway, ThreadPoolExecutor(max_workers=1) as pool:
            first=pool.submit(ai_review.delivery_guide)
            try:
                self.assertTrue(started.wait(5))
                with self.assertRaises(ai_review.AIUnavailable):
                    ai_review.delivery_guide()
                self.rotate()
                self.assertEqual(ai_review.delivery_guide(),{"summary":"second"})
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5),{"summary":"first"})
            self.assertEqual(ai_review.delivery_guide(),{"summary":"second"})
            self.assertEqual(gateway.call_count,2)

    def test_failure_backoff_expires_and_rotation_skips_old_failure(self):
        with patch.object(ai_review.time,"monotonic",return_value=200) as clock, patch.object(
            ai_review,"generate_guide",side_effect=[ai_review.AIUnavailable("busy"),ai_review.AIUnavailable("busy"),{"summary":"ok"}]
        ) as gateway:
            with self.assertRaises(ai_review.AIUnavailable):
                ai_review.delivery_guide()
            clock.return_value=200+ai_review.DELIVERY_BACKOFF_SECONDS-1
            with self.assertRaises(ai_review.AIUnavailable):
                ai_review.delivery_guide()
            self.assertEqual(gateway.call_count,1)
            clock.return_value+=1
            with self.assertRaises(ai_review.AIUnavailable):
                ai_review.delivery_guide()
            self.rotate()
            self.assertEqual(ai_review.delivery_guide(),{"summary":"ok"})
            self.assertEqual(gateway.call_count,3)

    def test_guide_refreshed_once_on_new_utc_day(self):
        with patch.object(ai_review,"datetime") as clock, patch.object(ai_review,"generate_guide",side_effect=[{"summary":"today"},{"summary":"tomorrow"}]) as gateway:
            clock.now.return_value=datetime(2026,11,19,tzinfo=timezone.utc)
            self.assertEqual(ai_review.delivery_guide(),{"summary":"today"})
            self.assertEqual(ai_review.delivery_guide(),{"summary":"today"})
            clock.now.return_value=datetime(2026,11,20,tzinfo=timezone.utc)
            self.assertEqual(ai_review.delivery_guide(),{"summary":"tomorrow"})
            self.assertEqual(gateway.call_count,2)


class DeliveryAdviceTests(WorkbenchCase):
    def test_live_prompt_contains_only_public_instructions(self):
        guide={"summary":"核对缺项。","checks":{topic:"确认资料并复查。" for topic in ai_review.DELIVERY_TOPICS}}
        reply={"choices":[{"finish_reason":"stop","message":{"content":json.dumps(guide)}}]}
        with patch.object(ai_review,"build_opener") as transport:
            transport.return_value.open.return_value=nullcontext(BytesIO(json.dumps(reply).encode()))
            result=ai_review.generate_guide("tk-private-test-key",style="delivery")
        self.assertEqual(result["checks"],guide["checks"])
        request=transport.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url,"https://tokenkey.megmeet.com/v1/chat/completions")
        self.assertEqual(json.loads(request.data)["model"],"deepseek-v4.1-flash-1214")
        self.assertEqual(json.loads(request.data)["messages"],[{"role":"user","content":ai_review.DELIVERY_PROMPT}])

    def test_reviewer_only_rechecks_data_and_can_fall_back(self):
        self.make_order()
        url="/api/delivery/advice"
        data={**BOM,"customers":["合成客户"]}
        self.post(url,data,"vendor",403)
        with patch.object(ai_review,"delivery_guide",side_effect=ai_review.AIUnavailable("offline")):
            result=self.post(url,data).get_json()
        self.assertEqual(result["mode"],"local")
        self.assertFalse(result["ready"])
        self.assertEqual(result["groups"][0]["examples"],[{"customer":"合成客户","issue":"缺客户模板"}])
        guide={"model":"deepseek-v4.1-flash-1214","generated_at":"2026-01-01","checks":{"setup":"请核对模板。"}}
        with patch.object(ai_review,"delivery_guide",return_value=guide) as generate:
            result=self.post(url,data).get_json()
            generate.assert_called_once_with()
        self.assertEqual((result["mode"],result["groups"][0]["action"]),("model","请核对模板。"))
        self.assertFalse(self.post("/api/delivery",{**data,"preview":True}).get_json()["ready"])

    def test_duplicate_causes_get_one_action_and_examples_are_bounded(self):
        issue={"customer":"A","item":"T","issue":"缺调查 HF","category":"materials"}
        gaps=[issue,issue,{"customer":"A","issue":"PENDING","category":"review","detail":{"gaps":["缺调查 HF"]}}]
        gaps.extend({**issue,"item":str(n)} for n in range(8))
        result=delivery_actions({"gaps":gaps})
        self.assertEqual(len(result),1)
        self.assertEqual((result[0]["count"],len(result[0]["examples"])),(9,5))
        self.assertEqual(result[0]["focus"],"A · T：缺调查 HF")
