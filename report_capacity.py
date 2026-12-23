"""Small per-worker backstops for interactive analysis, independent of the durable job budget."""
from collections import OrderedDict, deque
import hashlib
import json
from threading import Lock
import time


class ReportCapacity:
    MINUTE = {
        "report_identity": 30, "preview_supplier_report": 60, "supplier_issuer_check": 60,
        "automatic_issuer_check": 20, "engineer_report_advice": 24, "correction_advice": 24,
        "report_review_ai": 24, "delivery_advice": 24, "certification_ai_brief": 60,
    }

    def __init__(self):
        self.lock=Lock()
        self.hits=OrderedDict()
        self.guides=OrderedDict()

    def allow(self, endpoint, user):
        if endpoint not in self.MINUTE:
            return True
        tenant=user.get("supplier") or user["name"]
        key=(endpoint,user["role"],tenant)
        with self.lock:
            now=time.monotonic()
            events=self.hits.setdefault(key,deque())
            self.hits.move_to_end(key)
            if len(self.hits)>4096:
                self.hits.popitem(last=False)
            while events and events[0]<=now-60:
                events.popleft()
            if len(events)>=self.MINUTE[endpoint]:
                return False
            events.append(now)
            return True

    def advice(self, actor, basis, report, generate):
        # Always resolve the user's task and current evidence before using a cached response.
        key=hashlib.sha256(json.dumps([actor,basis,report],sort_keys=True,default=str).encode()).digest()
        with self.lock:
            hit=self.guides.get(key)
            if hit and hit[0]>time.monotonic():
                self.guides.move_to_end(key)
                return hit[1]
        guide=generate(report)
        with self.lock:
            self.guides[key]=(time.monotonic()+300,guide)
            if len(self.guides)>128:
                self.guides.popitem(last=False)
        return guide
