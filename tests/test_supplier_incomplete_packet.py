import base64
from contextlib import closing
from datetime import date

from core import Problem, connect, one
from packet import save_packet
from reports import ROHS_KEYS
from test_workflows import CAS, SUPPLIER, WorkbenchCase, pdf_fixture


class IncompleteSupplierPacketTest(WorkbenchCase):
    def packet(self, request_id, **overrides):
        return dict({"request_id":request_id,"supplier":SUPPLIER,"name":"演练焊料","class":"金属",
                     "model":"S1","maker":"演练生产商","components":[],"reports":[]},**overrides)

    def test_partial_basics_and_attachments_resume_without_placeholder(self):
        content=pdf_fixture("SYNTHETIC-DRAFT-ONLY")
        document={"kind":"TEST","filename":"测试.pdf","data":base64.b64encode(content).decode()}
        partial=self.packet("draft-1",name="",model="",maker="",**{"class":""})
        partial.update(draft_fields={"reports":{"TEST":{"number":"DRAFT-01"}}},draft_uploads=[document])
        first=self.act("material_packet",partial,"vendor")
        self.assertEqual(self.act("material_packet",partial,"vendor"),first)
        key={"material":first["material"]}
        opened=self.get("/api/material",key,"vendor").json
        self.assertTrue(all(opened["material"][field]=="" for field in ("name","class","model","maker")))
        self.assertEqual(opened["draft_files"]["TEST"]["filename"],document["filename"])
        self.assertEqual(opened["draft_fields"]["reports"]["TEST"]["number"],"DRAFT-01")
        for field in ("均质名称","材料类别","均质型号","均质供应商名称"):
            self.assertIn(field,self.act("submit",key,"vendor",400)["error"])
        self.act("approve",key,"review",400)
        self.get("/api/material",key,"other",400)
        updated=self.packet("draft-2",**key,**{"class":""},draft_fields=opened["draft_fields"],
                            draft_token=opened["draft_token"])
        self.act("material_packet",updated,"vendor")
        reopened=self.get("/api/material",key,"vendor").json
        self.assertEqual(reopened["material"]["class"],"")
        self.assertEqual(reopened["material"]["name"],updated["name"])
        self.assertEqual(opened["draft_files"],reopened["draft_files"])
        self.assertIn("材料类别",self.act("material_packet",{**updated,"request_id":"send","draft_token":reopened["draft_token"],
                      "submit":True},"vendor",400)["error"])

    def test_continue_created_packet_save_twice_then_submit_same_material(self):
        self.act("chemical",{"cas":CAS,"name":"测试铅"})
        parts=[{"cas":CAS,"percent":"100"}]
        uploads=[{"kind":kind,"filename":kind+".pdf","data":base64.b64encode(pdf_fixture("QA-"+kind)).decode()}
                 for kind in ("TEST","MSDS")]
        draft=dict(components=parts,draft_fields={"components":parts},continue_editing=True)
        first=self.act("material_packet",self.packet("create",**draft,draft_uploads=uploads),"vendor")
        identity={"material":first["material"],"revision":first["revision"]}
        second_payload=self.packet("edit",**identity,**draft,name="新名称",draft_token=first["draft_token"])
        second=self.act("material_packet",second_payload,"vendor")
        self.assertEqual(second,self.act("material_packet",second_payload,"vendor"))
        self.assertEqual(first["draft_files"],second["draft_files"])
        self.assertNotEqual(first["draft_token"],second["draft_token"])
        self.assertIn("其他窗口",self.act("material_packet",{**second_payload,"request_id":"stale"},"vendor",400)["error"])
        reports=[{"kind":kind,"issued":date.today().isoformat(),"draft_source_sha":file["sha"],"values":{}}
                 for kind,file in second["draft_files"].items()]
        next(r for r in reports if r["kind"]=="TEST").update(number="QA-TEST",values=dict.fromkeys(ROHS_KEYS,"ND"))
        sent=self.act("material_packet",self.packet("send",**identity,name="新名称",components=parts,
                      draft_token=second["draft_token"],reports=reports,submit=True),"vendor")
        self.assertEqual((sent["material"],sent["state"]),(first["material"],"REVIEW"))

    def test_production_supplier_can_defer_class_but_cannot_save_an_invalid_choice(self):
        user={"role":"supplier","supplier":SUPPLIER,"name":"vendor","require_rohs10":True}
        with closing(connect(self.database)) as db:
            with db:
                saved=save_packet(db,self.packet("no-class",**{"class":""}),user)
            self.assertEqual(one(db,"select class from material where id=?",saved["material"])["class"],"")
            with self.assertRaisesRegex(Problem,"系统提供的材料类别"),db:
                save_packet(db,self.packet("invalid-class",material=saved["material"],**{"class":"未识别类型"}),user)
            self.assertEqual(one(db,"select class from material where id=?",saved["material"])["class"],"")
            with self.assertRaisesRegex(Problem,"材料类别"),db:
                save_packet(db,self.packet("submit-empty",material=saved["material"],**{"class":""},submit=True),user)

    def test_duplicate_rows_are_editable_and_submit_requires_correction(self):
        self.act("chemical",{"cas":CAS,"name":"测试铅"})
        comp=[{"cas":CAS,"percent":"30"},{"cas":CAS,"percent":"70"}]
        encoded=base64.b64encode(pdf_fixture("SYNTHETIC-READINGS")).decode()
        doc={"issued":date.today().isoformat(),"data":encoded,"filename":"原件.pdf","values":{}}
        reports=[{**doc,"kind":"MSDS"},{**doc,"kind":"TEST","number":"SYN-ROHS","values":dict.fromkeys(ROHS_KEYS,"ND")}]
        saved=self.act("material_packet",self.packet("duplicates",components=comp,draft_fields={"components":comp},
                       reports=reports),"vendor")
        lookup={"material":saved["material"]}
        opened=self.get("/api/material",lookup,"vendor").json
        self.assertEqual(opened["draft_fields"]["components"],comp)
        self.assertEqual(opened["composition"],[])
        self.assertIn("重复",self.act("submit",lookup,"vendor",400)["error"])
        self.assertIn(CAS,self.act("material_packet",self.packet("invalid",**lookup,components=comp,submit=True),
                      "vendor",400)["error"])
        mismatched=self.packet("mismatched",**lookup,components=[{"cas":CAS,"percent":"100"}],
                               draft_fields={"components":comp},submit=True)
        self.assertIn("重复",self.act("material_packet",mismatched,"vendor",400)["error"])
        fixed=self.act("material_packet",self.packet("corrected",**lookup,components=[{"cas":CAS,"percent":"100"}],
                       submit=True),"vendor")
        self.assertEqual(fixed["state"],"REVIEW")
