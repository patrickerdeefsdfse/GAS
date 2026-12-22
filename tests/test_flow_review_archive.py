"""Review history is a separate, scoped evidence trail, never a certificate for reuse."""
import json
from contextlib import closing

import a18_policy
from core import connect
from reports import ROHS_KEYS
from test_workflows import WorkbenchCase, MATERIAL, CAS


class ReviewArchiveTest(WorkbenchCase):
    material = {"material":MATERIAL,"revision":1}

    def read(self, ref, event=None, **kwargs):
        body = {**ref,"archive_id":event} if event is not None else ref
        return self.post("/api/reviews/archive",body,**kwargs).json

    def test_same_revision_return_old_report_composition_and_note_survive(self):
        self.setup_material()
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1_000_000},"vendor")
        self.upload("MSDS","MSDS-1")
        first = self.upload("TEST","FIRST",{"Pb":35})
        self.act("submit",{**self.material,"password":"never-retain-this"},"vendor")
        self.act("reject",{**self.material,"reason":"成分与原件不符","material_return_note_only":True})
        with closing(connect(self.database)) as db,db:
            db.execute("update material set model='NEW' where id=?",(MATERIAL,))
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":300},"vendor")
        self.act("composition",{"material":MATERIAL,"cas":"/","ppm":999700},"vendor")
        second = self.upload("TEST","SECOND",{"Pb":300})
        self.act("submit",{**self.material,"correction_note":"第一次更正"},"vendor")
        self.post("/api/reviews/withdraw",self.material,"vendor")
        self.act("submit",{**self.material,"correction_note":"第二次更正"},"vendor")
        self.act("approve",self.material)
        events = self.read(self.material)["events"]
        self.assertEqual([e["action"] for e in events],["approve","submit","withdraw","submit","reject","submit"])
        self.assertTrue(all("snapshot" not in e for e in events))
        snapshots = [self.read(self.material,e["id"])["snapshot"] for e in events]
        self.assertEqual([snapshots[i]["note"] for i in (1,3,4)],["第二次更正","第一次更正","成分与原件不符"])
        old,new = [snapshots[i]["materials"][MATERIAL] for i in (-1,0)]
        self.assertEqual((old["model"],new["model"]),("TEST-ALLOY","NEW"))
        self.assertEqual(old["composition"][0]["ppm"],1_000_000)
        self.assertEqual([m["reports"]["TEST"]["id"] for m in (old,new)],[first,second])
        self.assertEqual(len(old["reports"]["TEST"]["sha"]),64)
        self.assertIn(b"SYNTHETIC TEST FIRST",self.get(f"/api/evidence/{first}").data)
        self.assertNotIn("never-retain-this",json.dumps(snapshots))

    def test_task_feedback_before_replacement_and_limited_access(self):
        task = {"task_id":self.setup_material()}
        self.publish()
        self.act("link",self.link(),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        self.upload_test_weight(task["task_id"])
        for _ in range(2):
            self.act("task_submit",{**task,"response":"第一版"},"vendor")
        self.post("/api/reviews/withdraw",task,"vendor")
        self.act("task_submit",{**task,"response":"第二版"},"vendor")
        events = self.read(task)["events"]
        self.assertEqual([e["action"] for e in events],["submit","withdraw","submit"])
        self.assertEqual([self.read(task,e["id"])["snapshot"]["record"]["feedback"] for e in events],
                         ["第二版","第一版","第一版"])
        for user in ("vendor","other"):
            self.read(task,user=user,status=400)
            self.read(self.material,user=user,status=400)
        self.read(self.material,events[0]["id"],status=400)
        with closing(connect(self.database)) as db,db:
            db.execute("update flow_review_archive set actor='tampered' where id=?",(events[0]["id"],))
        self.assertIn("校验",self.read(task,events[0]["id"],status=400)["error"])

    def test_manual_approval_keeps_evidence_after_revision_without_creating_reusable_certificate(self):
        task_id = self.setup_material()
        self.act("standard",a18_policy.company_standard())
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":1_000_000},"vendor")
        self.upload("MSDS","MSDS-1")
        report = self.upload("TEST","ROHS-1",{**dict.fromkeys(ROHS_KEYS,1),"Pb":100})
        self.act("submit",self.material,"vendor")
        self.act("approve",self.material)
        self.act("link",self.link(path=[{"name":"包装","qty":1}]),"vendor")
        self.post("/api/learning/attend",{},"vendor")
        self.post("/api/learning/quiz",{"answers":[0,1,2]},"vendor")
        ref = {"task_id":task_id}
        self.upload_test_weight(task_id)
        self.act("task_submit",ref,"vendor")
        path = f"/api/tasks/{task_id}"
        review = self.get(path+"/certification-review").json
        decision = {"task":task_id,"decision":"approve","expected_round":review["round_token"],
                    "basis":review["decision_token"],"note":"已核实并接受"}
        self.act("certification_decision",{**decision,"basis":"wrong"},status=400)
        self.assertFalse(self.act("certification_decision",decision)["reusable"])
        self.act("revise",self.material,"vendor")
        self.upload("TEST","ROHS-2",dict.fromkeys(ROHS_KEYS,"ND"))
        for user in ("vendor","review"):
            detail = self.get(path,user=user).json
            self.assertEqual(detail["evidence_source"],"certification_snapshot")
            self.assertEqual(detail["links"][0]["revision"],1)
            self.assertEqual(next(r["id"] for r in detail["reports"] if r["kind"]=="TEST"),report)
            self.assertNotIn("sha",detail["reports"][0])
        events = self.read(ref)["events"]
        self.assertEqual([e["action"] for e in events],["approve","submit"])
        signed = self.read(ref,events[0]["id"])["snapshot"]
        self.assertTrue(signed["decision"]["override"])
        self.assertEqual(signed["note"],"已核实并接受")
        self.assertNotIn("decision_token",json.dumps(signed))
