"""Verify privacy, fallback and reviewer-only access to AI guidance."""

import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler

import ai_review
from prompt_templates import ENGINEER_VERSION, engineer_report_guidance
from monitoring import capture_ai_calls
from test_workflows import WorkbenchCase


GUIDE = {"summary":"核对原件和申报。", "checks":{key:"查看原件。" for key in ai_review.TOPICS}}
COMPARISON = {"records":[{"substance":"铅 (Pb)","comparison":"有差异","report_value":42420}],
              "material":"fixture-private-material", "supplier":"fixture-private-supplier"}


class CompanyGatewayRequestTest(unittest.TestCase):
    def test_image_and_sample_label_are_data_separate_from_transcription_rules(self):
        body=json.dumps({"choices":[{"finish_reason":"stop","message":{"content":"{}"}}]}).encode()
        with patch.object(ai_review,"build_opener") as opener:
            opener.return_value.open.return_value=nullcontext(BytesIO(body))
            ai_review._request_json("tk-fixture-placeholder","fixed rule","report_vision",dict,
                                    image="data:image/png;base64,AA==",image_context="fixture-sample")
        system,user=json.loads(opener.return_value.open.call_args.args[0].data)["messages"]
        self.assertEqual(system["role"],"system")
        self.assertIn("fixed rule",system["content"])
        self.assertNotIn("fixture-sample",system["content"])
        self.assertEqual(user["role"],"user")
        self.assertEqual(user["content"][0]["text"],"fixture-sample")
        self.assertEqual(user["content"][1]["type"],"image_url")

    def test_invalid_diagnostics_separate_token_limit_from_invalid_data_without_logging_the_reply(self):
        def validate(_):
            raise ValueError("private fixture content")

        for finish, content, reason in [("length", "private fixture content", "token_limit"),
                                        ("stop", "private fixture content", "invalid_json"),
                                        ("stop", '"private fixture content"', "validation_failed")]:
            payload={"choices":[{"finish_reason":finish,"message":{"content":content}}]}
            with (self.subTest(reason=reason), patch.object(ai_review,"build_opener") as opener,
                  self.assertLogs("ai_review",level="WARNING") as messages):
                opener.return_value.open.return_value=nullcontext(BytesIO(json.dumps(payload).encode()))
                with self.assertRaises(ai_review.AIInvalidResponse):
                    ai_review._request_json("tk-fixture-placeholder","fixed","certification_brief",validate)
            self.assertIn(reason,messages.output[0])
            self.assertNotIn("private fixture content",messages.output[0])

    def test_guide_uses_only_fixed_public_prompt(self):
        body = json.dumps({"choices":[{"finish_reason":"stop","message":{"content":json.dumps(GUIDE)}}]}).encode()
        with patch.object(ai_review,"build_opener") as opener:
            opener.return_value.open.return_value = nullcontext(BytesIO(body))
            result = ai_review.generate_guide("tk-fixture-placeholder")
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://tokenkey.megmeet.com/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer tk-fixture-placeholder")
        handlers = opener.call_args.args
        self.assertEqual(next(h.proxies for h in handlers if isinstance(h, ProxyHandler)), {})
        redirects = next(h for h in handlers if isinstance(h, ai_review.NoRedirect))
        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                self.assertIsNone(redirects.redirect_request(request, None, code, "", {}, "https://external.invalid/"))
        payload = json.loads(request.data)
        self.assertEqual(payload["messages"], [{"role":"user","content":engineer_report_guidance("TEST")+"\n\n"+ai_review.PROMPT}])
        self.assertEqual(result["template_version"],ENGINEER_VERSION)
        self.assertEqual(payload["model"], "deepseek-v4.1-flash-1214")
        self.assertEqual(result["checks"], GUIDE["checks"])

    def test_public_key_cannot_reach_gateway_and_old_paths_are_ignored(self):
        old_secret = "sk-test-legacy-only"
        with tempfile.TemporaryDirectory() as folder:
            legacy_key = Path(folder)/"old.key"
            legacy_guide = Path(folder)/"old-guide.json"
            legacy_key.write_text(old_secret, encoding="ascii")
            legacy_guide.write_text("{}", encoding="ascii")
            defaults = (Path(folder)/"unconfigured.key", Path(folder)/"unconfigured.json")
            with patch.dict(os.environ,{"ENV_DEEPSEEK_KEY_FILE":str(legacy_key),
                                        "ENV_DEEPSEEK_GUIDE_FILE":str(legacy_guide)},clear=True), \
                 patch.object(ai_review,"KEY_PATH",defaults[0]), patch.object(ai_review,"GUIDE_PATH",defaults[1]), \
                 patch.object(ai_review,"build_opener") as transport:
                self.assertEqual(ai_review._paths(), defaults)
                self.assertFalse(ai_review.review_configured())
                with patch.dict(os.environ,{"ENV_COMPANY_MODEL_KEY_FILE":str(legacy_key)}):
                    self.assertEqual(ai_review.credential_state()[0], "INVALID_FORMAT")
                    for style in ("report","delivery"):
                        with self.subTest(style=style), self.assertRaises(ai_review.AIUnavailable):
                            ai_review.generate_guide(old_secret,style=style)
                transport.assert_not_called()

    def test_live_guidance_takes_priority_over_fresh_snapshot_and_is_reused(self):
        stamp = datetime.now(timezone.utc).isoformat()
        with tempfile.TemporaryDirectory() as folder:
            guide = Path(folder)/"guide.json"
            key = Path(folder)/"key"
            cached = {**GUIDE, "generated_at":stamp, "model":ai_review.MODEL, "template_version":ENGINEER_VERSION}
            live = {**cached, "summary":"Review the original evidence."}
            guide.write_text(json.dumps(cached), encoding="utf-8")
            key.write_text("tk-fixture-placeholder", encoding="ascii")
            with patch.dict(os.environ,{"ENV_COMPANY_MODEL_KEY_FILE":str(key),"ENV_COMPANY_MODEL_GUIDE_FILE":str(guide)}), \
                 patch.object(ai_review,"_current_guide",None), patch.object(ai_review,"_retry_after",0.0), \
                 patch.object(ai_review,"generate_guide",return_value=live) as provider:
                first = ai_review.match_review(COMPARISON)
                self.assertEqual(first, ai_review.match_review(COMPARISON))
                provider.assert_called_once_with("tk-fixture-placeholder")
        self.assertEqual(first["mode"], "LIVE")
        self.assertEqual(first["summary"], live["summary"])

    def test_network_unavailable_keeps_saved_guidance_and_matches_locally(self):
        stamp = (datetime.now(timezone.utc)-timedelta(days=3)).isoformat()
        with tempfile.TemporaryDirectory() as folder:
            guide = Path(folder)/"guide.json"
            key = Path(folder)/"key"
            guide.write_text(json.dumps({**GUIDE,"generated_at":stamp,"model":ai_review.MODEL}), encoding="utf-8")
            self.assertIsNone(ai_review._snapshot(guide))
            guide.write_text(json.dumps({**GUIDE,"generated_at":stamp,"model":ai_review.MODEL,
                                         "template_version":ENGINEER_VERSION}), encoding="utf-8")
            key.write_text("tk-fixture-placeholder",encoding="ascii")
            with patch.dict(os.environ,{"ENV_COMPANY_MODEL_KEY_FILE":str(key),"ENV_COMPANY_MODEL_GUIDE_FILE":str(guide)}), \
                 patch.object(ai_review,"_current_guide",None), patch.object(ai_review,"_retry_after",0.0), \
                 patch.object(ai_review,"generate_guide", side_effect=ai_review.AIUnavailable("unavailable")) as store:
                result = ai_review.match_review(COMPARISON)
                self.assertEqual(result, ai_review.match_review(COMPARISON))
                store.assert_called_once_with("tk-fixture-placeholder")
        self.assertEqual(result["mode"], "PREGENERATED")
        self.assertIn("铅 (Pb)", result["checks"][1]["item"])
        self.assertNotIn("fixture-private", json.dumps(result))
        # The reviewer gets a locally assembled return draft; public template text stays generic.
        self.assertIn("42420", result["return_draft"])
        self.assertNotIn("42420", json.dumps(result["checks"]))

    def test_key_rotation_refreshes_cached_guidance(self):
        with tempfile.TemporaryDirectory() as folder:
            guide = Path(folder)/"guide.json"
            key = Path(folder)/"key"
            key.write_text("tk-fixture-placeholder", encoding="ascii")
            response = {**GUIDE, "generated_at":datetime.now(timezone.utc).isoformat(), "model":ai_review.MODEL}
            with patch.dict(os.environ,{"ENV_COMPANY_MODEL_KEY_FILE":str(key),"ENV_COMPANY_MODEL_GUIDE_FILE":str(guide)}), \
                 patch.object(ai_review,"_current_guide",None), patch.object(ai_review,"_current_credential",None), \
                 patch.object(ai_review,"generate_guide",return_value=response) as provider:
                self.assertEqual(ai_review.match_review(COMPARISON)["mode"], "LIVE")
                self.assertEqual(ai_review.match_review(COMPARISON)["mode"], "LIVE")
                key.write_text("tk-fixture-key-rotated", encoding="ascii")
                self.assertEqual(ai_review.match_review(COMPARISON)["mode"], "LIVE")
                self.assertEqual([call.args for call in provider.call_args_list],
                                 [("tk-fixture-placeholder",), ("tk-fixture-key-rotated",)])


class ReviewAdviceAccessTest(WorkbenchCase):
    def test_homogeneous_review_reads_once_and_keeps_comparison_if_model_is_unavailable(self):
        route="/api/report-review/7"
        facts={**COMPARISON,"id":7}
        with patch("ai_review.review_configured",return_value=True),patch("reports.compare_report",return_value=facts) as read, \
                patch("ai_review._pick_guide",return_value=({**GUIDE,"model":ai_review.MODEL},"LIVE")) as guide:
            self.post(route,{"include_advice":True},user="vendor",status=403)
            guide.assert_not_called()
            first=self.post(route,{"include_advice":True}).get_json()
            self.assertEqual(first["records"],facts["records"])
            self.assertEqual(first["ai_advice"]["summary"],GUIDE["summary"])
            read.assert_called_once()
            guide.assert_called_once()
            guide.side_effect=ai_review.AIUnavailable("服务暂不可用")
            after=self.post(route,{"include_advice":True}).get_json()
            self.assertEqual(after["records"],facts["records"])
            self.assertEqual(after["ai_error"],"服务暂不可用")
            self.assertNotIn("ai_advice",after)

    def test_advice_is_available_only_to_reviewer(self):
        route = "/api/report-review/7/ai"
        with patch("ai_review.review_configured",return_value=True), \
             patch("reports.compare_report",return_value=COMPARISON), \
             patch("ai_review._pick_guide",return_value=({**GUIDE,"model":ai_review.MODEL},"LIVE")) as guide:
            for user in ("vendor", "erp", "other"):
                self.post(route,{},user,status=403)
            guide.assert_not_called()
            response = self.post(route,{}).get_json()
        self.assertEqual(response["mode"], "LIVE")
        self.assertEqual(len(response["checks"]), 2)
        with patch("ai_review.review_configured",return_value=False):
            self.post(route,{},status=503)

    def test_provider_monitor_counts_real_attempts_and_keeps_payload_private(self):
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder)/"key"
            secret = "tk-private-monitor-fixture"
            key.write_text(secret, encoding="ascii")
            guide_path = key.with_name("guide.json")
            clean_response = json.dumps({"choices":[{"finish_reason":"stop","message":{"content":json.dumps(GUIDE)}}]}).encode()
            url, route = ai_review.URL, "/api/report-review/7/ai"
            with patch.dict(os.environ,{"ENV_COMPANY_MODEL_KEY_FILE":str(key),"ENV_COMPANY_MODEL_GUIDE_FILE":str(guide_path)}), \
                 patch("reports.compare_report",return_value=COMPARISON), patch("ai_review.build_opener") as opener, \
                 patch.object(ai_review,"_current_guide",None), patch.object(ai_review,"_current_credential",None):
                first = self.get("/api/monitoring").get_json()["summary"]["ai"]
                self.assertEqual((first["status"], first["calls_24h"]), ("UNVERIFIED", 0))
                opener.return_value.open.return_value = nullcontext(BytesIO(clean_response))
                response = self.post(route,{})
                self.assertEqual(response.get_json()["mode"], "LIVE")
                self.post(route,{})
                good = self.get("/api/monitoring").get_json()["summary"]["ai"]
                self.assertEqual((good["key_status"], good["calls_24h"], good["success_count"]), ("HEALTHY", 1, 1))
                self.assertEqual((good["provider"],good["model"]),("麦米模型网关","deepseek-v4.1-flash-1214"))
                self.assertEqual(good["latest_call"]["request_id"], response.headers["X-Request-ID"])
                for error in (URLError(TimeoutError("PRIVATE_TIMEOUT")), URLError("PRIVATE_NETWORK"),
                              HTTPError(url, 429,"PRIVATE_QUOTA",{},None), HTTPError(url,401,"PRIVATE_AUTH",{},None)):
                    opener.return_value.open.side_effect = error
                    with self.assertRaises(ai_review.AIUnavailable), capture_ai_calls(self.database):
                        ai_review.generate_guide(secret)
                failed = self.get("/api/monitoring").get_json()["summary"]["ai"]
                self.assertEqual((failed["key_status"], failed["status"], failed["failure_count"]),
                                 ("AUTH_FAILED", "DEGRADED", 4))
                self.assertEqual([row["outcome"] for row in failed["recent_calls"]],
                                 ["AUTH_ERROR","RATE_LIMITED","NETWORK_ERROR","TIMEOUT","SUCCESS"])
                self.assertEqual(failed["latest_call"]["http_status"], 401)
                self.assertIsNotNone(failed["last_success_at"])
                encoded = json.dumps(failed)
                for forbidden in (secret, "PRIVATE_", "fixture-private", "42420", "messages", "Authorization"):
                    self.assertNotIn(forbidden, encoded)
                # A local key that cannot be used is not a network call.
                key.write_text("invalid fixture key", encoding="ascii")
                with self.assertRaises(ai_review.AIUnavailable), capture_ai_calls(self.database):
                    ai_review.generate_guide("invalid fixture key")
                invalid = self.get("/api/monitoring").get_json()["summary"]["ai"]
                self.assertEqual((invalid["key_status"], invalid["calls_24h"]), ("INVALID_FORMAT", 5))
