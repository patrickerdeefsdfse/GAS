import json
import time
from contextlib import closing, nullcontext
from io import BytesIO
from unittest.mock import patch

import ai_review
from core import connect
from monitoring import capture_ai_calls, record_local_ai
from test_workflows import WorkbenchCase


class UsageTests(WorkbenchCase):
    def test_usage_is_measured_for_good_and_invalid_guides_and_missing_stays_unknown(self):
        data={"model":"deepseek-v4.1-flash-1017","usage":{"prompt_tokens":30,"completion_tokens":15,"total_tokens":45,
              "prompt_cache_hit_tokens":12,"prompt_cache_miss_tokens":18,"completion_tokens_details":{"reasoning_tokens":4}},
              "choices":[{"finish_reason":"stop","message":{"content":json.dumps({
                 "summary":"核对样品。","checks":{k:"核对原件。" for k in ai_review.TOPICS}})}}]}
        with patch.object(ai_review,"build_opener") as opener:
            encoded=json.dumps(data).encode()
            opener.return_value.open.return_value=nullcontext(BytesIO(encoded))
            with capture_ai_calls(self.database):
                ai_review.generate_guide("tk-synthetic-long-key")
            size=len(opener.return_value.open.call_args.args[0].data)
            data["choices"][0]["finish_reason"]="length"
            broken=json.dumps(data).encode()
            opener.return_value.open.return_value=nullcontext(BytesIO(broken))
            with self.assertRaises(ai_review.AIUnavailable), capture_ai_calls(self.database):
                ai_review.generate_guide("tk-synthetic-long-key")
        with closing(connect(self.database)) as db,db:
            # Earlier provider records remain part of usage history after the gateway migration.
            db.execute("""insert into ai_provider_call(occurred_at,occurred_epoch,model,provider,outcome,duration_ms)
                         values(?,?,'deepseek-flash','DeepSeek','SUCCESS',1)""",("2026-01-01T00:00:00Z",int(time.time())-2*86400))
        record_local_ai(self.database,"delivery","reuse")
        url="/api/monitoring/ai-usage"
        day=self.get(url).get_json()
        counts=day["totals"]
        self.assertEqual([counts[k] for k in ("calls","successes","with_usage","total_tokens","input_tokens",
                         "output_tokens","cache_hit_tokens","cache_miss_tokens","reasoning_tokens")],[2,1,2,90,60,30,24,36,8])
        self.assertEqual((counts["request_bytes"],counts["response_bytes"]),(2*size,len(encoded)+len(broken)))
        self.assertEqual(day["local"],[{"feature":"delivery","mode":"reuse","uses":1}])
        week=self.get(url,{"period":"7d"}).get_json()
        self.assertEqual((week["totals"]["calls"],week["totals"]["with_usage"]),(3,2))
        self.assertIsNone(next(row for row in week["recent"] if row["feature"] is None)["total_tokens"])
        legacy=next(row for row in week["features"] if row["feature"]=="legacy")
        self.assertIsNone(legacy["total_tokens"])
        self.assertEqual(day["recent"][0]["outcome"],"INVALID_RESPONSE")
        self.assertEqual(day["recent"][0]["served_model"],"deepseek-v4.1-flash-1017")
        self.assertNotIn("synthetic-long-key",json.dumps(week))
        self.get(url,user="vendor",status=403)
        self.get(url,{"period":"forever"},status=400)
        self.get(url,{"before":"-1"},status=400)
        page=self.get(url,{"before":str(day["recent"][0]["id"])}).get_json()
        self.assertEqual(len(page["recent"]),1)

    def test_unreported_and_invalid_counters_are_not_zero(self):
        counters=ai_review.response_counters({"model":"untrusted free text","usage":{
            "prompt_tokens":-9,"total_tokens":"1234","completion_tokens":True,"prompt_tokens_details":{"cached_tokens":0}}})
        self.assertEqual(counters["cache_hit_tokens"],0)
        for k in ("served_model","input_tokens","output_tokens","total_tokens","cache_miss_tokens","reasoning_tokens"):
            self.assertIsNone(counters[k])
