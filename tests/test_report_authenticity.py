from contextlib import closing
from unittest.mock import patch

from core import connect, one
from test_workflows import MATERIAL, WorkbenchCase


class ReportAuthenticityTests(WorkbenchCase):
    def test_manual_verification_binds_original_and_retains_history(self):
        self.setup_material()
        report=self.upload("TEST","LAB-QA-1",{"Pb":100})
        url=f"/api/evidence/{report}/authenticity"
        self.get(url,user="vendor",status=403)
        self.get(url,user="erp",status=403)
        with patch("socket.socket.connect",side_effect=AssertionError("external query")):
            initial=self.get(url).get_json()
            self.assertEqual((initial["version"],initial["status"]),(0,"PENDING"))
            self.assertTrue(all("LAB-QA-1" not in p["url"] for p in initial["portals"]))
            data=dict(sha=initial["report"]["sha"],version=0,status="MATCH",source="issuer_reply",reference="模拟工单 Q1",note="")
            self.post(url,data,"vendor",403)
            self.post(url,{**data,"reference":""},status=400)
            for _ in range(2):
                got=self.post(url,data).get_json()
                self.assertEqual(len(got["history"]),1)
            changed={**data,"status":"UNCONFIRMED","reference":"","note":"机构尚未确认修订"}
            self.post(url,changed,status=409)
            self.post(url,{**changed,"version":1,"sha":"0"*64},status=409)
            got=self.post(url,{**changed,"version":1}).get_json()
            self.assertEqual([r["status"] for r in got["history"]],["UNCONFIRMED","MATCH"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select state from material where id=?",MATERIAL)["state"],"DRAFT")
