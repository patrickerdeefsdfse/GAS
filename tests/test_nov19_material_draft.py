"""Regression coverage for the supplier's editable report draft."""
import base64
import hashlib
import json
from datetime import date, timedelta
from werkzeug.http import parse_options_header

from reports import ROHS_KEYS
from test_workflows import WorkbenchCase, SUPPLIER, pdf_fixture


class SupplierDraftFormTest(WorkbenchCase):
    def test_bulk_nd_reopens_separately_from_manual_readings(self):
        fields={"tests":{"Pb":0,"Cd":"NA","Hg":"ND"},"edited_tests":["Pb","Cd"],"bulk_nd":["Hg"]}
        saved=self.act("material_packet",self.packet(draft_fields=fields),"vendor")
        reopened=self.get("/api/material",{"material":saved["material"]},"vendor").json["draft_fields"]
        for key in fields:
            self.assertEqual(reopened[key],fields[key])
        self.act("material_packet",self.packet(draft_fields={**fields,"bulk_nd":["Cd"]},
                 request_id="invalid-nd-marker"),"vendor",status=400)

    def packet(self, **fields):
        return {"name":"演练均质","class":"金属","model":"SYN-M","maker":"演练生产商",
                "supplier":SUPPLIER,"request_id":"nov19-form-1","material":"",
                "components":[{"cas":"/","percent":100,"remark":"合成成分"}],"reports":[],**fields}

    def document(self, kind, number=None, **fields):
        content=pdf_fixture("SYNTHETIC-"+kind)
        upload={"kind":kind,"issued":date.today().isoformat(),"filename":kind+" fixture.pdf",
                "data":base64.b64encode(content).decode(),"values":{},**fields}
        if number is not None:
            upload["number"]=number
        return upload

    def test_draft_reopens_with_entered_values_and_original_without_msds_number(self):
        self.post("/api/material-policy/clause",{"substance":"Pb","code":"QA-DRAFT","description":"合成条款","active":True})
        fields={"tests":{"Pb":"0.750","Cd":"ND","Hg":""},"claims":{"Pb":"QA-DRAFT"},
                "reports":{"MSDS":{"issued":date.today().isoformat()},"TEST":{"number":"DRAFT-TEST"}}}
        upload=self.document("MSDS")
        first=self.act("material_packet",self.packet(draft_fields=fields,reports=[upload]),"vendor")
        lookup={"material":first["material"]}
        self.assertEqual(self.act("material_packet",self.packet(draft_fields=fields,reports=[upload]),"vendor"),first)
        saved=self.get("/api/material",lookup,"vendor").get_json()
        self.assertEqual(saved["draft_fields"],fields)
        report=saved["reports"][0]
        self.assertEqual(report["filename"],upload["filename"])
        self.assertRegex(report["number"],r"^MSDS-[A-F0-9]{24}$")
        self.assertEqual(self.get("/api/evidence/"+str(report["id"]),user="vendor").data,pdf_fixture("SYNTHETIC-MSDS"))
        self.get("/api/material",lookup,"other",400)
        replacement={**fields,"tests":{**fields["tests"],"Cd":"NA"}}
        self.act("material_packet",self.packet(**lookup,request_id="nov19-form-2",draft_fields=replacement),"vendor")
        reopened=self.get("/api/material",lookup,"vendor").get_json()
        self.assertEqual(reopened["draft_fields"],replacement)
        self.assertEqual(reopened["reports"][0]["id"],report["id"])

    def test_msds_manual_value_survives_while_quotations_follow_the_saved_original(self):
        first=self.document("MSDS")
        second={**first,"data":base64.b64encode(pdf_fixture("SYNTHETIC-B")).decode()}
        def upload(document):
            return {key:document[key] for key in ("kind","filename","data")}
        def origin(document,name,content):
            return {"cas":"7439-92-1","percent":"22","original_name":name,"original_content":content,
                    "original_sha":hashlib.sha256(base64.b64decode(document["data"])).hexdigest()}
        old=origin(first,"来源 A","20%")
        new=origin(second,"来源 B","30%")
        saved=self.act("material_packet",self.packet(draft_fields={"components":[old]},draft_uploads=[upload(first)]),"vendor")
        lookup={"material":saved["material"]}
        def reopen():
            return self.get("/api/material",lookup,"vendor").get_json()["draft_fields"]["components"][0]
        self.assertEqual(reopen(),old)
        self.act("material_packet",self.packet(**lookup,request_id="msds-replace",draft_fields={"components":[old]},
                                               draft_uploads=[upload(second)]),"vendor")
        self.assertEqual(reopen(),{"cas":old["cas"],"percent":"22"})
        self.act("material_packet",self.packet(**lookup,request_id="msds-new-reading",draft_fields={"components":[new]}),"vendor")
        self.assertEqual(reopen(),new)
        self.act("material_packet",self.packet(**lookup,request_id="msds-remove",draft_fields={"components":[new]},
                                               draft_remove_files=["MSDS"]),"vendor")
        self.assertEqual(reopen(),{"cas":old["cas"],"percent":"22"})

    def test_new_rohs_packet_checks_all_ten_irrespective_of_category(self):
        readings=dict.fromkeys(ROHS_KEYS,"ND")
        old_four={key:readings[key] for key in ROHS_KEYS[:4]}
        msds=self.document("MSDS")
        rohs=self.document("TEST","SYNTHETIC-ALL-10",values=old_four)
        message=self.act("material_packet",self.packet(draft_fields={},reports=[msds,rohs]),"vendor",400)
        self.assertIn("RoHS",message["error"])
        self.assertEqual(self.get("/api/overview",user="vendor").get_json()["materials"],[])
        form={"tests":readings,"claims":{},"reports":{}}
        rohs["values"]=readings
        saved=self.act("material_packet",self.packet(draft_fields=form,reports=[msds,rohs]),"vendor")
        lookup={"material":saved["material"]}
        self.assertEqual(self.get("/api/material",lookup,"vendor").get_json()["draft_fields"],form)
        self.act("material_packet",self.packet(**lookup,request_id="nov19-form-2",draft_fields=form,submit=True),"vendor")
        self.assertIsNone(self.get("/api/material",lookup,"vendor").get_json()["draft_fields"])

    def test_unfinished_component_rows_keep_input_separate_from_declared_composition(self):
        form={"components":[
            {"cas":"7439-92-1","percent":"","remark":"","original_content":"10% - 20%","original_name":"合成材料成分"},
            {"cas":"待匹配物质","percent":"12.500","remark":"","original_content":""},
            {"cas":"/","percent":"100","remark":"合成成分","original_content":""},
        ]}
        first=self.act("material_packet",self.packet(draft_fields=form),"vendor")
        lookup={"material":first["material"]}
        reopened=self.get("/api/material",lookup,"vendor").get_json()
        self.assertEqual(reopened["draft_fields"]["components"],form["components"])
        self.assertEqual([(row["cas"],row["ppm"]) for row in reopened["composition"]],[("/",1000000)])
        invalid={"components":[{"cas":"7439-92-1","percent":False}]}
        self.act("material_packet",self.packet(**lookup,request_id="nov19-form-2",draft_fields=invalid),"vendor",400)
        reopened=self.get("/api/material",lookup,"vendor").get_json()
        self.assertEqual(reopened["draft_fields"]["components"],form["components"])

    def test_corrections_reuse_verified_report_only_before_first_submission(self):
        for code in ("SYNTHETIC-OLD","SYNTHETIC-NEW"):
            self.post("/api/material-policy/clause",{"substance":"Pb","code":code,"description":code,"active":True},"review")
        values={**dict.fromkeys(ROHS_KEYS,"ND"),"Pb":100}
        source=self.document("TEST","SYNTHETIC-CORRECTION",values=values,exemptions={"Pb":"SYNTHETIC-OLD"})
        msds=self.document("MSDS")
        created=self.act("material_packet",self.packet(reports=[source,msds],draft_fields={}),"vendor")
        lookup={"material":created["material"]}

        def report():
            archive=self.get("/api/material",lookup,"vendor").get_json()
            return next(row for row in archive["reports"] if row["kind"]=="TEST")

        original=report()
        correction={"evidence_id":original["id"],"source_sha":original["sha"],
                    "values":{**values,"Pb":120},"exemptions":{"Pb":"SYNTHETIC-NEW"}}
        submission=self.packet(**lookup,request_id="nov19-correction",revision=1,submit=True,rohs_correction=correction)
        stale={**submission,"rohs_correction":{**correction,"source_sha":"0"*64}}
        self.act("material_packet",stale,"vendor",400)
        incomplete={**submission,"rohs_correction":{**correction,"values":{"Pb":120}}}
        self.act("material_packet",incomplete,"vendor",400)
        unrelated={**submission,"rohs_correction":{**correction,"exemptions":{"Pb":"SYNTHETIC-UNKNOWN"}}}
        self.act("material_packet",unrelated,"vendor",400)
        self.act("material_packet",{**submission,"reports":[source]},"vendor",400)
        self.act("material_packet",{**submission,"components":[]},"vendor",400)
        self.act("material_packet",submission,"other",400)
        self.act("material_packet",submission,"review",400)
        self.assertEqual(report(),original)

        submitted=self.act("material_packet",submission,"vendor")
        self.assertEqual(submitted["state"],"REVIEW")
        self.assertEqual(self.act("material_packet",submission,"vendor"),submitted)
        amended=report()
        self.assertEqual(amended,{**original,"values_json":amended["values_json"],"exemptions":amended["exemptions"]})
        claim=amended["exemptions"]["Pb"]
        self.assertEqual(claim,{"code":"SYNTHETIC-NEW"})
        self.assertEqual(json.loads(amended["values_json"]),correction["values"])
        self.assertEqual(self.get("/api/evidence/"+str(original["id"]),user="vendor").data,pdf_fixture("SYNTHETIC-TEST"))

        self.act("reject",{**lookup,"reason":"演练审核退回"},"review")
        later={**submission,"request_id":"nov19-correction-repeat","correction_note":"按原件更正铅读数","rohs_correction":{
            **correction,"values":{**values,"Pb":130}}}
        resubmitted=self.act("material_packet",later,"vendor")
        self.assertEqual(resubmitted["state"],"REVIEW")
        self.assertEqual(json.loads(report()["values_json"])["Pb"],130)
        # While under REVIEW, in-place draft amendment must remain forbidden.
        blocked={**later,"request_id":"nov19-while-review","rohs_correction":{**correction,"values":{**values,"Pb":140}}}
        self.act("material_packet",blocked,"vendor",400)

    def test_saved_report_metadata_submits_without_reupload_and_keeps_original(self):
        source=pdf_fixture("REPORT-ORIGINAL-UNCHANGED")
        # Some PDF generators put a BOM or whitespace before the version header.
        source=b"\xef\xbb\xbf\r\n"+source
        upload=self.document("TEST","OLD-REPORT-1120",data=base64.b64encode(source).decode(),
                             values=dict.fromkeys(ROHS_KEYS,"ND"),issuer="Old lab")
        self.assertEqual(self.post("/api/supplier/report-draft",{"kind":"TEST","data":upload["data"]},"vendor").status_code,200)
        response=self.post("/api/supplier/report-draft",{"kind":"TEST","data":base64.b64encode(b"wrong contents").decode()},"vendor",400)
        self.assertIn("文件内容",response.get_json()["error"])
        saved=self.act("material_packet",self.packet(reports=[upload,self.document("MSDS")],draft_fields={}),"vendor")
        lookup={"material":saved["material"]}
        archive=self.get("/api/material",lookup,"vendor").get_json()
        report=next(row for row in archive["reports"] if row["kind"]=="TEST")
        correction={"kind":"TEST","evidence_id":report["id"],"source_sha":report["sha"],
                    "number":"VISIBLE-REPORT-1120","issued":upload["issued"],"issuer":"Corrected lab"}
        packet=self.packet(**lookup,request_id="nov20-metadata",revision=1,submit=True,report_corrections=[correction])
        self.act("material_packet",{**packet,"report_corrections":[{**correction,"source_sha":"0"*64}]},"vendor",400)
        self.act("material_packet",packet,"other",400)
        self.assertEqual(self.act("material_packet",packet,"vendor")["state"],"REVIEW")
        archive=self.get("/api/material",lookup,"vendor").get_json()
        amended=next(row for row in archive["reports"] if row["kind"]=="TEST")
        self.assertEqual((amended["id"],amended["sha"],amended["number"],amended["issuer"]),
                         (report["id"],report["sha"],correction["number"],correction["issuer"]))
        self.assertEqual(self.get("/api/evidence/"+str(report["id"]),user="vendor").data,source)
        listing=self.get("/api/overview",user="vendor").get_json()["materials"][0]
        self.assertIn(correction["number"],listing["report_numbers"])
        self.assertNotIn("待核实",listing["report_status"])
        self.act("reject",{**lookup,"reason":"合成审核"},"review")
        fixed={**correction,"number":"VISIBLE-REPORT-1121"}
        resubmitted=self.act("material_packet",{**packet,"request_id":"nov20-after-return",
            "correction_note":"修正报告编号","report_corrections":[fixed]},"vendor")
        self.assertEqual(resubmitted["state"],"REVIEW")
        self.assertEqual(next(r for r in self.get("/api/material",lookup,"vendor").get_json()["reports"] if r["kind"]=="TEST")["number"],"VISIBLE-REPORT-1121")
        # Once in REVIEW, in-place report amendment is forbidden.
        self.act("material_packet",{**packet,"request_id":"nov20-while-review","report_corrections":[{**fixed,"number":"VISIBLE-REPORT-1122"}]},"vendor",400)

    def test_correcting_draft_date_keeps_the_selected_report_current(self):
        today=date.today()
        earlier=(today-timedelta(days=5)).isoformat()
        readings=dict.fromkeys(ROHS_KEYS,"ND")
        first=self.document("TEST","REPORT-A",issued=earlier,values=readings)
        second=self.document("TEST","REPORT-B",values=readings,
                             data=base64.b64encode(pdf_fixture("REPORT-B")).decode())
        saved=self.act("material_packet",self.packet(reports=[first,self.document("MSDS")],draft_fields={}),"vendor")
        lookup={"material":saved["material"]}
        self.act("material_packet",self.packet(**lookup,revision=1,request_id="replace",reports=[second],draft_fields={}),"vendor")

        def current():
            archive=self.get("/api/material",lookup,"vendor").get_json()
            return next(report for report in archive["reports"] if report["kind"]=="TEST")

        selected=current()
        self.assertEqual(selected["number"],"REPORT-B")
        correction={"kind":"TEST","evidence_id":selected["id"],"source_sha":selected["sha"],"number":"REPORT-B"}
        packet=self.packet(**lookup,revision=1,request_id="correct-date",submit=True)
        older=(today-timedelta(days=6)).isoformat()
        rejected=self.act("material_packet",{**packet,"report_corrections":[{**correction,"issued":older}]},"vendor",400)
        self.assertIn("另一份报告",rejected["error"])
        self.assertEqual((current()["id"],current()["issued"]),(selected["id"],second["issued"]))
        # A true correction to the same date as the previous original keeps the newer upload.
        submitted=self.act("material_packet",{**packet,"report_corrections":[{**correction,"issued":earlier}]},"vendor")
        self.assertEqual(submitted["state"],"REVIEW")
        amended=current()
        self.assertEqual((amended["id"],amended["sha"],amended["issued"]),(selected["id"],selected["sha"],earlier))

    def test_unfinished_pdf_draft_is_private_and_promotes_using_same_bytes(self):
        uploads=[{key:value for key,value in self.document(kind).items() if key in ("kind","filename","data")}
                 for kind in ("MSDS","TEST")]
        fields={"tests":{"Pb":""},"reports":{"TEST":{"issuer":"Synthetic lab"},"MSDS":{"issued":""}}}
        created=self.act("material_packet",self.packet(draft_fields=fields,draft_uploads=uploads),"vendor")
        lookup={"material":created["material"]}
        detail=self.get("/api/material",lookup,"vendor").get_json()
        self.assertEqual(detail["reports"],[])
        self.assertEqual(detail["draft_fields"]["reports"],fields["reports"])
        self.assertEqual(detail["draft_fields"]["tests"],fields["tests"])
        files=detail["draft_files"]
        self.assertEqual(set(files),{"MSDS","TEST"})
        self.assertEqual(self.get("/api/material",lookup,"review").get_json()["draft_files"],{})
        url="/api/material-draft-file"
        args={**lookup,"kind":"MSDS","sha":files["MSDS"]["sha"]}
        self.assertEqual(self.get(url,args,"vendor").data,pdf_fixture("SYNTHETIC-MSDS"))
        self.get(url,args,"other",400)
        self.get(url,args,"review",400)
        self.get(url,{**args,"sha":"0"*64},"vendor",400)
        self.post("/api/supplier/report-draft",{"kind":"MSDS","draft_material":lookup["material"],"draft_sha":files["MSDS"]["sha"]},"vendor")

        invalid=[{**uploads[0],"data":base64.b64encode(b"%PDF-not-readable").decode()}]
        self.act("material_packet",self.packet(**lookup,request_id="draft-file-invalid",draft_fields=fields,draft_uploads=invalid),"vendor",400)
        self.assertEqual(self.get("/api/material",lookup,"vendor").get_json()["draft_files"],files)
        self.act("material_packet",self.packet(**lookup,request_id="draft-file-remove",draft_fields=fields,
                                             draft_remove_files=["MSDS"]),"vendor")
        self.get(url,args,"vendor",400)
        self.act("material_packet",self.packet(**lookup,request_id="draft-file-add-back",draft_fields=fields,
                                             draft_uploads=uploads[:1]),"vendor")
        self.assertEqual(self.get("/api/material",lookup,"vendor").get_json()["draft_files"],files)
        reports=[{"kind":kind,"draft_source_sha":files[kind]["sha"],"issued":date.today().isoformat(),
                  **({"number":"SYN-DRAFT-RH","values":dict.fromkeys(ROHS_KEYS,"ND")} if kind=="TEST" else {})}
                 for kind in ("MSDS","TEST")]
        self.act("material_packet",self.packet(**lookup,request_id="draft-file-submit",revision=1,reports=reports[:1],submit=True),"vendor",400)
        self.act("material_packet",self.packet(**lookup,request_id="draft-file-submit",revision=1,reports=reports,submit=True),"vendor")
        submitted=self.get("/api/material",lookup,"vendor").get_json()
        self.assertIsNone(submitted["draft_fields"])
        self.assertEqual(submitted["draft_files"],{})
        for report in submitted["reports"]:
            source=files[report["kind"]]
            self.assertEqual((report["sha"],report["filename"]),(source["sha"],source["filename"]))
        self.get(url,args,"vendor",400)

    def test_submit_cannot_discard_pending_replacement_pdf(self):
        reports=[self.document("MSDS"),self.document("TEST","SYN-PREVIOUS",values=dict.fromkeys(ROHS_KEYS,"ND"))]
        created=self.act("material_packet",self.packet(reports=reports,draft_fields={}),"vendor")
        lookup={"material":created["material"],"revision":1}
        replacement={"kind":"MSDS","filename":"备用原件.pdf","data":base64.b64encode(pdf_fixture("SYNTHETIC-PENDING")).decode()}
        self.act("material_packet",self.packet(**lookup,request_id="stage-replacement",draft_fields={},draft_uploads=[replacement]),"vendor")
        self.act("submit",lookup,"vendor",400)
        detail=self.get("/api/material",{"material":lookup["material"]},"vendor").get_json()
        self.assertEqual(detail["material"]["state"],"DRAFT")
        self.assertEqual(detail["draft_files"]["MSDS"]["filename"],replacement["filename"])
        self.act("material_packet",self.packet(**lookup,request_id="discard-replacement",draft_remove_files=["MSDS"],submit=True),"vendor")

    def test_targeted_optional_renewal_requires_updated_report_and_retains_original(self):
        old=self.document("HALOGEN","SYN-HALOGEN-V1",filename="C:\\来源\\卤素 报告 1.pdf")
        reports=[self.document("MSDS"),self.document("TEST","SYN-TEST",values=dict.fromkeys(ROHS_KEYS,"ND")),old]
        created=self.act("material_packet",self.packet(reports=reports,submit=True),"vendor")
        lookup={"material":created["material"]}
        detail=self.get("/api/material",lookup,"review").get_json()
        original=next(report for report in detail["reports"] if report["kind"]=="HALOGEN")
        self.act("approve",{**lookup,"revision":1,"review_token":detail["review_token"]},"review")
        self.act("revise",{**lookup,"revision":1,"report_kind":"HALOGEN"},"vendor")
        submit=self.packet(**lookup,request_id="renew-optional-report",revision=2,submit=True)
        self.act("material_packet",submit,"vendor",400)
        self.act("submit",{**lookup,"revision":2},"vendor",400)
        result=self.act("material_packet",{**submit,"reports":[self.document("HALOGEN","SYN-HALOGEN-V2")]},"vendor")
        self.assertEqual(result["state"],"REVIEW")
        originals=self.get("/api/material",lookup,"vendor").get_json()["reports"]
        self.assertEqual({r["number"] for r in originals if r["kind"]=="HALOGEN"},{"SYN-HALOGEN-V1","SYN-HALOGEN-V2"})
        url="/api/evidence/"+str(original["id"])
        download=self.get(url,user="vendor")
        self.assertEqual(download.data,pdf_fixture("SYNTHETIC-HALOGEN"))
        self.assertEqual(parse_options_header(download.headers["Content-Disposition"]),
                         ("attachment",{"filename":"卤素 报告 1.pdf"}))
        inline=self.get(url,{"inline":"1"},"review")
        self.assertEqual(parse_options_header(inline.headers["Content-Disposition"]),
                         ("inline",{"filename":"卤素 报告 1.pdf"}))
        self.get(url,user="other",status=400)

    def test_review_token_cannot_approve_a_later_submission_of_same_revision(self):
        documents=[self.document("MSDS"),self.document("TEST","SYN-TEST",values=dict.fromkeys(ROHS_KEYS,"ND"))]
        created=self.act("material_packet",self.packet(reports=documents,submit=True),"vendor")
        lookup={"material":created["material"]}
        review={**lookup,"revision":1,"review_token":self.get("/api/material",lookup,"review").get_json()["review_token"]}
        self.act("reject",{**review,"reason":"请说明选样"},"review")
        self.act("submit",{**lookup,"revision":1},"vendor")
        self.act("approve",review,"review",400)
        review["review_token"]=self.get("/api/material",lookup,"review").get_json()["review_token"]
        self.act("approve",review,"review")
