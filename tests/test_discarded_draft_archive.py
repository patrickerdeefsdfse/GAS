from contextlib import closing

from core import connect
from files import store_file
from test_workflows import MATERIAL, WorkbenchCase, pdf_fixture


class DiscardedDraftArchiveTest(WorkbenchCase):
    def test_deleted_renewal_is_kept_separate_from_active_and_published_reports(self):
        self.setup_material()
        self.publish()
        doc={"material":MATERIAL}
        lookup=lambda user:self.get("/api/material",doc,user).json
        self.act("revise",{**doc,"revision":1,"next_revision":lookup("vendor")["material"]["next_revision"],
                          "report_kind":"TEST"},"vendor")
        test_id=self.upload("TEST","DISCARDED-TEST",{"Pb":20})
        with closing(connect(self.database)) as db,db:
            sha=store_file(db,pdf_fixture("DISCARDED-EXTRA"))
            db.execute("""insert into material_file_version(material,revision,kind,slot,version,sha,filename,actor,created)
                          values(?,2,'TEST','extra',1,?,'discarded.pdf','vendor','2026-01-01')""",(MATERIAL,sha))
        self.act("submit",{**doc,"revision":2},"vendor")
        round_id=lookup("vendor")["review_stage"]["round_token"]
        self.post("/api/reviews/withdraw",{**doc,"revision":2,"expected_round":round_id},"vendor")
        self.act("delete_material",{**doc,"revision":2},"vendor")
        for user in ("vendor","review"):
            detail=lookup(user)
            self.assertEqual(detail["material"]["revision"],1)
            self.assertEqual(detail["material"]["next_revision"],3)
            self.assertEqual([r["revision"] for r in detail["revisions"]],[1])
            for key in ("reports","composition","surveys","additional_files","review_events"):
                self.assertNotIn(2,[r["revision"] for r in detail[key]],key)
            mat=next(m for m in self.get("/api/overview",user=user).json["materials"] if m["id"]==MATERIAL)
            self.assertNotIn("DISCARDED-TEST",mat["report_numbers"])
        self.assertNotIn("discarded_drafts",lookup("vendor"))
        archived=lookup("review")["discarded_drafts"][0]
        self.assertEqual(archived["revision"],2)
        self.assertIn(test_id,[entry["id"] for entry in archived["reports"]])
        self.assertIn(sha,[entry["sha"] for entry in archived["attachments"]])
        self.assertIn("撤回材料审核",[e["action"] for e in archived["events"]])
        self.assertEqual(self.get(f"/api/evidence/{test_id}",user="review").data,pdf_fixture("DISCARDED-TEST"))
        self.assertEqual(self.get("/api/material-attachment",{**doc,"sha":sha},"review").data,pdf_fixture("DISCARDED-EXTRA"))
        self.act("revise",{**doc,"revision":1,"next_revision":3,"report_kind":"TEST"},"vendor")
        latest=lookup("vendor")
        self.assertEqual(latest["material"]["revision"],3)
        self.assertEqual(latest["material"]["rohs_expiry_revision"],1)
        self.assertNotIn("DISCARDED-TEST",[r["number"] for r in latest["reports"]])
