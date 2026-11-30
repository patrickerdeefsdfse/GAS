from contextlib import closing

from core import connect, one, rows
from files import evidence_bytes
from test_workflows import CAS, ITEM, MATERIAL, SUPPLIER, WorkbenchCase, pdf_fixture


class DiscardMaterialDraftTest(WorkbenchCase):
    def library(self):
        return self.get("/api/overview",user="vendor").get_json()["materials"]

    def delete(self,rev,expected=200,user="vendor"):
        return self.act("delete_material",{"material":MATERIAL,"revision":rev},user,expected)

    def test_initial_draft_and_active_reference(self):
        self.setup_material()
        self.assertTrue(self.library()[0]["can_delete"])
        self.act("link",self.link(),"vendor")
        blocked=self.library()[0]
        self.assertFalse(blocked["can_delete"])
        self.assertIn("关联",blocked["delete_block_reason"])
        self.delete(1,400)
        with closing(connect(self.database)) as db,db:
            from history import capture_link
            row=one(db,"select * from link where material=?",MATERIAL)
            db.execute("delete from link where id=?",(row["id"],))
            capture_link(db,row["id"],row,"vendor","删除材料关联")
        self.assertTrue(self.library()[0]["can_delete"])
        self.delete(1,400,"other")
        self.delete(1,400,"review")
        reply=self.delete(1)
        self.assertEqual(self.delete(1),reply)
        self.assertEqual(self.library(),[])

    def test_rejected_and_withdrawn_first_submissions(self):
        for end in ("reject","withdraw"):
            with self.subTest(end=end):
                key="DRAFT-"+end
                self.act("material",dict(material=key,name="test",**{"class":"metal"},
                                         model=key,maker="QA",supplier=SUPPLIER),"vendor")
                with closing(connect(self.database)) as db,db:
                    db.execute("update material set state='REVIEW' where id=?",(key,))
                query={"material":key,"revision":1}
                self.assertFalse(next(m for m in self.library() if m["id"]==key)["can_delete"])
                self.act("delete_material",query,"vendor",400)
                if end=="reject":
                    self.act("reject",{**query,"reason":"test reason","material_return_note_only":True})
                else:
                    self.post("/api/reviews/withdraw",query,"vendor")
                self.assertTrue(next(m for m in self.library() if m["id"]==key)["can_delete"])
                self.act("delete_material",query,"vendor")
                self.get("/api/material",{"material":key},"vendor",400)

    def test_discard_restores_published_source_and_never_reuses_discarded_number(self):
        self.setup_material()
        original_pdf=self.publish()
        self.act("link",self.link(),"vendor")
        packet={"material":MATERIAL,"revision":1}
        started=self.act("revise",packet,"vendor")
        self.assertEqual(started["revision"],2)
        self.act("material",dict(material=MATERIAL,name="discarded",**{"class":"metal"},model="replaced",
                 maker="other",supplier=SUPPLIER,color="red",raw_material_change=True),"vendor")
        discarded_pdf=self.upload("TEST","DISCARDED-REPORT",{"Pb":400})
        self.act("composition",dict(material=MATERIAL,cas=CAS,ppm=900),"vendor")
        self.assertTrue(self.library()[0]["can_delete"])
        self.assertEqual(self.delete(2)["published_revision"],1)
        self.assertEqual(self.delete(2)["published_revision"],1)
        restored=self.library()[0]
        self.assertEqual((restored["state"],restored["revision"],restored["name"],restored["color"]),
                         ("PUBLISHED",1,"合成材料",""))
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select valid_revision from link where material=?",MATERIAL)["valid_revision"],1)
            self.assertEqual(one(db,"select state from task where id=?",started["tasks"][0])["state"],"OPEN")
            self.assertEqual(evidence_bytes(db,discarded_pdf),pdf_fixture("DISCARDED-REPORT"))
            self.assertEqual(evidence_bytes(db,original_pdf),pdf_fixture("TEST-1"))
        self.act("revise",packet,"vendor",400)
        revise={**packet,"report_kind":"REACH","next_revision":3}
        fresh=self.act("revise",revise,"vendor")
        self.assertEqual(fresh["revision"],3)
        self.assertEqual(self.act("revise",revise,"vendor"),fresh)
        self.act("revise",{"material":MATERIAL,"revision":2},"vendor",400)
        self.delete(2,400)
        # Remove the copied entry from the active draft to exercise the previous-publication fallback.
        with closing(connect(self.database)) as db,db:
            db.execute("delete from composition where material=? and revision=3 and cas=?",(MATERIAL,CAS))
        matches=self.get("/api/cas",{"q":CAS}).get_json()
        self.assertEqual([(m["revision"],m["ppm"]) for m in matches],[(1,300)])
        self.act("composition",{"material":MATERIAL,"cas":CAS,"ppm":300},"vendor")
        self.upload("TEST","NEW-ROHS",{"Pb":300})
        self.assertIn("REACH",self.act("submit",{"material":MATERIAL},"vendor",400)["error"])
        self.act("change",dict(event_id="UPSTREAM-CHANGE",item=ITEM,reason="upstream",before={"a":1},after={"a":2}),"erp")
        self.delete(3)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select valid_revision from link where material=?",MATERIAL)["valid_revision"],-3)
            self.assertEqual([r["revision"] for r in rows(db,"select revision from discarded_material_revision where material=? order by revision",MATERIAL)],[2,3])

    def test_legacy_draft_missing_published_snapshot_is_not_deleted(self):
        self.setup_material()
        with closing(connect(self.database)) as db,db:
            db.execute("update material set revision=2 where id=?",(MATERIAL,))
        item=self.library()[0]
        self.assertFalse(item["can_delete"])
        self.assertIn("已发布",item["delete_block_reason"])
        self.delete(2,400)
