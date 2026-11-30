import base64
import json
from contextlib import closing
from datetime import date,timedelta
from io import BytesIO

from openpyxl import load_workbook

from core import connect
from files import MAX_REPORT_BYTES,decode_report_pdf
from material_policy import exemption_register
import test_packet
from test_workflows import WorkbenchCase,MATERIAL,pdf_fixture


class MaterialIntakeTest(WorkbenchCase):
    def stage(self, user, name):
        return self.post("/api/material-intake/pdf",{"filename":name+".pdf",
            "data":base64.b64encode(pdf_fixture(name)).decode()},user).get_json()

    def test_claim_requires_matching_material_basis_and_reviewer_acceptance(self):
        packet=test_packet.PacketTests.packet(self)
        self.standard()
        clause=dict(code="V6",substance="Pb",description="内部适用依据",categories=["金属"],active=True)
        self.post("/api/material-policy/clause",clause)
        policy=self.get("/api/material-policy",{"category":"纸类"},"vendor").get_json()
        self.assertEqual(policy["clauses"][0],{"substance":"Pb","code":"V6","active":1,"description":"","reason":"材料类别不适用"})
        test=next(r for r in packet["reports"] if r["kind"]=="TEST")
        test["exemptions"]={"Pb":"V6"}
        expires=(date.today()+timedelta(days=7)).isoformat()
        claim={"customer":"合成客户","expires":expires,"customer_acceptance":"待确认","rationale":"合成金属应用"}
        test["claim_details"]={"Pb":claim}
        self.act("material_packet",packet,"vendor",400)
        del test["claim_details"]
        self.act("material_packet",{**packet,"class":"纸类"},"vendor",400)
        self.act("material_packet",packet,"vendor")
        detail=self.get("/api/material",{"material":MATERIAL}).get_json()
        eid=next(r["id"] for r in detail["reports"] if r["kind"]=="TEST")
        self.act("approve",{"material":MATERIAL},status=400)
        record={"evidence_id":eid,"substance":"Pb","acceptance":"接受"}
        self.post("/api/material-policy/confirm",record,"vendor",403)
        self.post("/api/material-policy/confirm",record,"review",400)
        self.post("/api/reviews/start",{"material":MATERIAL,"revision":1})
        self.assertIn("先在 RoHS",self.post("/api/material-policy/confirm",record,"review",400).json["error"])
        claim["basis"]=self.stage("review","BASIS")
        self.post("/api/material-policy/clause",{**clause,"review_config":{**claim,"customer_acceptance":"不接受"}})
        def current_template():
            evidence=self.get("/api/material",{"material":MATERIAL}).json["reports"]
            return next(r for r in evidence if r["kind"]=="TEST")["exemptions"]["Pb"]["review_config"]
        refused_token=current_template()["basis_token"]
        self.post("/api/material-policy/confirm",{**record,"acceptance":"不接受","basis_token":refused_token})
        denied=self.post("/api/material-policy/confirm",{**record,"basis_token":refused_token},"review",400)
        self.assertIn("客户不接受",denied.json["error"])
        self.post("/api/material-policy/clause",{**clause,"review_config":claim})
        preview=current_template()
        self.post("/api/material-policy/confirm",{**record,"basis_token":"old-token"},"review",400)
        record["basis_token"]=preview["basis_token"]
        self.post("/api/material-policy/confirm",record)
        employee_detail=self.get("/api/material",{"material":MATERIAL}).json
        frozen=next(r for r in employee_detail["reports"] if r["kind"]=="TEST")["exemptions"]["Pb"]
        self.assertEqual(frozen["basis_sha"],claim["basis"]["sha"])
        self.assertNotIn("review_config",frozen)
        supplier_detail=self.get("/api/material",{"material":MATERIAL},"vendor").json
        self.assertEqual(next(r for r in supplier_detail["reports"] if r["kind"]=="TEST")["exemptions"],{"Pb":{"code":"V6"}})
        query={"material":MATERIAL,"sha":claim["basis"]["sha"]}
        self.get("/api/material-attachment",query,"vendor",400)
        self.assertEqual(self.get("/api/material-attachment",query).data,pdf_fixture("BASIS"))
        self.act("approve",{"material":MATERIAL})
        with closing(connect(self.database)) as db:
            row=exemption_register(db,eid)[0]
            self.assertEqual((row["approved_by"],row["basis_sha"],row["customer_acceptance"]),("review",claim["basis"]["sha"],"接受"))

    def test_archived_and_draft_expired_clauses_must_be_replaced_before_resubmission(self):
        packet=test_packet.PacketTests.packet(self)
        clause={"substance":"Pb","code":"QA-DATED","description":"内部草稿依据","active":True,"categories":[]}
        self.post("/api/material-policy/clause",clause)
        report=next(r for r in packet["reports"] if r["kind"]=="TEST")
        report["exemptions"]={"Pb":"QA-DATED"}
        saved={**packet,"submit":False,"draft_fields":{"claims":report["exemptions"]}}
        self.act("material_packet",saved,"vendor")
        self.post("/api/material-policy/clause",{**clause,"expires":(date.today()-timedelta(days=1)).isoformat()})
        choice=next(c for c in self.get("/api/material-policy",{"scope":"exemptions"},"vendor").json["clauses"] if c["code"]=="QA-DATED")
        self.assertEqual(choice["reason"],"条款已到期")
        self.assertIn("条款已到期",self.act("submit",{"material":MATERIAL},"vendor",400)["error"])
        attempt={**packet,"request_id":"resubmit","reports":[]}
        self.assertIn("条款已到期",self.act("material_packet",attempt,"vendor",400)["error"])
        self.assertEqual(self.act("material_packet",{**saved,"request_id":"save-again"},"vendor")["state"],"DRAFT")
        self.post("/api/material-policy/clause",{**clause,"code":"QA-NEW-EXPIRED","expires":(date.today()-timedelta(days=1)).isoformat()})
        new_selection={**saved,"request_id":"expired-new","draft_fields":{"claims":{"Pb":"QA-NEW-EXPIRED"}}}
        self.assertIn("条款已到期",self.act("material_packet",new_selection,"vendor",400)["error"])
        private={"customer":"内部历史客户","rationale":"内部历史说明"}
        with closing(connect(self.database)) as db,db:
            fields=json.loads(db.execute("select fields from material_draft_form where material=?",(MATERIAL,)).fetchone()["fields"])
            fields["claim_details"]={"Pb":private}
            db.execute("update material_draft_form set fields=? where material=?",(json.dumps(fields),MATERIAL))
        detail=self.get("/api/material",{"material":MATERIAL},"vendor").json
        self.assertNotIn("claim_details",detail["draft_fields"])
        self.assertEqual(self.get("/api/material",{"material":MATERIAL}).json["draft_fields"]["claim_details"]["Pb"],private)
        current=next(r for r in detail["reports"] if r["kind"]=="TEST")
        corrected={"evidence_id":current["id"],"source_sha":current["sha"],"values":report["values"],"exemptions":{}}
        self.act("material_packet",{**attempt,"rohs_correction":{**corrected,"claim_details":{"Pb":private}}},"vendor",400)
        self.act("material_packet",{**attempt,"claim_update":{"source_sha":current["sha"],"details":{"Pb":private}}},"vendor",400)
        self.assertEqual(self.act("material_packet",{**attempt,"rohs_correction":corrected},"vendor")["state"],"REVIEW")
        self.assertNotIn("exemptions",next(r for r in self.get("/api/material",{"material":MATERIAL},"vendor").json["reports"] if r["kind"]=="TEST"))

    def test_supplier_rectification_only_shows_exemption_selection_from_legacy_difference_history(self):
        from flow_review import subject
        self.setup_material()
        reference=subject({"id":MATERIAL,"revision":1})
        visible={"field":"RoHS / Pb 豁免","before":"QA-1","after":"QA-2"}
        private={"field":"RoHS / Pb 豁免 客户","before":"内部客户-A","after":"内部客户-B"}
        with closing(connect(self.database)) as db,db:
            db.execute("""insert into flow_rectification(subject,ref,cycle,returned_at,actor,target,category,checklist,baseline,differences)
                          values(?,?,1,?,'review','','其他','[]','{}',?)""",(*reference,date.today().isoformat(),json.dumps([private,visible])))
        lookup={"material":MATERIAL}
        self.assertEqual(self.get("/api/material",lookup,"vendor").json["rectification"]["differences"],[visible])
        self.assertEqual(self.get("/api/material",lookup).json["rectification"]["differences"],[private,visible])

    def test_versioned_pdf_files_are_scoped_and_remain_downloadable(self):
        packet=test_packet.PacketTests.packet(self)
        packet.update(submit=False,reports=[],request_id="multi-1")
        first=self.stage("vendor","FIRST")
        second=self.stage("vendor","SECOND")
        owner="vendor"
        change={"kind":"MSDS","slot":"EN","version":0,"file":first}
        packet["file_changes"]=[change]
        self.act("material_packet",packet,owner)
        def save(change,request_id,status=200):
            return self.act("material_packet",{**packet,"file_changes":[change],"request_id":request_id},owner,status)
        save({**change,"file":second}, "stale",400)
        save({**change,"version":1,"file":second},"replace")
        save({"kind":"MSDS","slot":"EN","version":2,"remove":True},"remove")
        detail=self.get("/api/material",{"material":MATERIAL},owner).get_json()
        self.assertEqual([r["sha"] for r in detail["additional_files"]],["",second["sha"],first["sha"]])
        for ref,label in ((first,"FIRST"),(second,"SECOND")):
            q={"material":MATERIAL,"sha":ref["sha"]}
            self.assertEqual(self.get("/api/material-attachment",q,owner).data,pdf_fixture(label))
            self.get("/api/material-attachment",q,"other",400)
        self.assertEqual(MAX_REPORT_BYTES,20*1024**2)
        with self.assertRaisesRegex(ValueError,"20 MB"):
            decode_report_pdf("A"*(4*((MAX_REPORT_BYTES+2)//3)+1))

    def test_excel_import_preserves_percent_and_reports_unknown_cas(self):
        template=self.get("/api/material-intake/component-template",user="vendor")
        book=load_workbook(BytesIO(template.data))
        book.active.append(["/ ",0.25,"合成测试"]);book.active['B2'].number_format="0%"
        book.active.append(["/",5,"第二项备注","未编号物质"])
        book.active.append(["unknown",70,""])
        out=BytesIO();book.save(out);book.close()
        result=self.post("/api/material-intake/components",{"data":base64.b64encode(out.getvalue()).decode()},"vendor").get_json()
        self.assertEqual([(r["cas"],float(r["percent"]),r["remark"],r.get("name")) for r in result["rows"]],
                         [("/",25,"合成测试",None),("/",5,"第二项备注","未编号物质"),("unknown",70,"",None)])
        self.assertEqual([c["cas"] for c in result["chemicals"]],["/"])

    def test_optional_report_supplement_needs_valid_primary_on_submission(self):
        packet=test_packet.PacketTests.packet(self)
        change={"kind":"REACH","slot":"EN","version":0,"file":self.stage("vendor","REACH-EN")}
        self.act("material_packet",{**packet,"submit":False,"file_changes":[change],"request_id":"saved-reach"},"vendor")
        self.assertIn("REACH",self.act("submit",{"material":MATERIAL},"vendor",400)["error"])
        today=date.today()
        reach={**packet["reports"][0],"kind":"REACH","number":"REACH-SYNTHETIC","issued":(today-timedelta(days=2)).isoformat(),
               "expires":(today-timedelta(days=1)).isoformat()}
        self.assertIn("REACH",self.act("material_packet",{**packet,"reports":[reach]},"vendor",400)["error"])
        reach["expires"]=(today+timedelta(days=1)).isoformat()
        result=self.act("material_packet",{**packet,"reports":[reach]},"vendor")
        self.assertEqual(result["state"],"REVIEW")

