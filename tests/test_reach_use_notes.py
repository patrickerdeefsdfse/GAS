import base64
from contextlib import closing
from datetime import date

from core import connect, latest
from engineer_report import review_report
from packet import draft_form
from supplemental_results import use_notes_for
import test_packet
from test_workflows import MATERIAL, WorkbenchCase, pdf_fixture


class ReachUseNotesTest(WorkbenchCase):
    material={"material":MATERIAL,"revision":1}
    key="SVHC-253"
    reason="为保证柔韧性，在密封部位作为增塑剂使用"

    def packet(self, **parts):
        packet=test_packet.PacketTests.packet(self)
        packet["reports"].append({"kind":"REACH","number":"R1","filename":"R1.pdf",
            "issued":date.today().isoformat(),"data":base64.b64encode(pdf_fixture("R1")).decode(),
            "values":{self.key:1000.001},**parts})
        return packet

    def reach(self,user="vendor",revision=1):
        return next(r for r in self.get("/api/material",{"material":MATERIAL},user).json["reports"]
                    if r["kind"]=="REACH" and r["revision"]==revision)

    def test_per_row_threshold_and_non_numeric_results(self):
        packet=self.packet(values={"SVHC-001":"1000","SVHC-002":"NA","SVHC-003":"ND","SVHC-004":0,
                                  "SVHC-005":999.99,self.key:1000.01})
        reach=packet["reports"][-1]
        for notes in [{},{"SVHC-001":self.reason},{self.key:"   "},{self.key:"123"},{self.key:"N/A"}]:
            reach["use_notes"]=notes
            error=self.act("material_packet",packet,"vendor",400)["error"]
            self.assertIn(self.key,error)
            self.assertNotIn("SVHC-001",error)
        reach["use_notes"]={self.key:self.reason}
        self.act("material_packet",packet,"vendor")
        self.assertEqual(self.reach("review")["use_notes"],reach["use_notes"])
        self.assertEqual(self.reach()["use_notes"],reach["use_notes"])
        with closing(connect(self.database)) as db:
            summary=review_report(db,latest(db,MATERIAL,1)["REACH"],date.today().isoformat())
        self.assertEqual(summary["use_notes"],reach["use_notes"])
        self.assertEqual(summary["values"],{self.key:1000.01})

    def test_draft_allows_missing_notes_but_cannot_bypass_direct_submission(self):
        packet=self.packet()
        packet.update(submit=False,draft_fields={"reports":{"REACH":{"use_notes":{self.key:self.reason}}}})
        self.act("material_packet",packet,"vendor")
        draft=self.get("/api/material",{"material":MATERIAL},"vendor").json["draft_fields"]
        self.assertEqual(draft["reports"]["REACH"]["use_notes"],{self.key:self.reason})
        self.assertIn(self.key,self.act("submit",self.material,"vendor",400)["error"])
        report=self.reach()
        correction={"kind":"REACH","evidence_id":report["id"],"source_sha":report["sha"],
                    "use_notes":{self.key:self.reason}}
        packet.pop("item")
        packet.pop("draft_fields")
        packet.update(submit=True,request_id="fix",reports=[],report_corrections=[correction])
        self.act("material_packet",packet,"vendor")
        self.act("approve",self.material)
        self.act("revise",{**self.material,"report_kind":"TEST"},"vendor")
        self.assertEqual(self.reach(revision=2)["use_notes"],{self.key:self.reason})
        self.assertNotEqual(self.reach(revision=2)["id"],report["id"])

    def test_returned_revision_only_allows_notes_and_preserves_snapshot(self):
        packet=self.packet(use_notes={self.key:self.reason})
        self.act("material_packet",packet,"vendor")
        report=self.reach()
        self.act("reject",{**self.material,"reason":"请说明部位","material_return_note_only":True})
        packet.pop("item")
        correction={"kind":"REACH","evidence_id":report["id"],"source_sha":report["sha"],
                    "use_notes":{self.key:"为达到绝缘要求，在端子护套中作增塑剂"}}
        packet.update(request_id="fix",reports=[],correction_note="已核对用途")
        for invalid in [{"issued":"2025-01-01"},{"source_sha":"bad"},{"evidence_id":-1},{"use_notes":{}}]:
            self.act("material_packet",{**packet,"report_corrections":[{**correction,**invalid}]},"vendor",400)
        self.act("material_packet",{**packet,"report_corrections":[correction]},"vendor")
        self.assertEqual(self.reach()["use_notes"],correction["use_notes"])
        events=self.post("/api/reviews/archive",self.material).json["events"]
        old=self.post("/api/reviews/archive",{**self.material,"archive_id":events[-1]["id"]}).json
        archived=old["snapshot"]["materials"][MATERIAL]["reports"]["REACH"]
        self.assertEqual(archived["use_notes"],{self.key:self.reason})
        self.assertEqual(self.reach()["sha"],archived["sha"])

    def test_bad_keys_types_and_lengths(self):
        for bad in [{"SVHC-254":"x"},[],None,{self.key:42},{self.key:"x"*501},{self.key:"a\x00b"}]:
            with self.assertRaises(ValueError):
                draft_form({"reports":{"REACH":{"use_notes":bad}}})
        with self.assertRaises(ValueError):
            use_notes_for("HALOGEN",{self.key:self.reason})
        with self.assertRaises(ValueError):
            use_notes_for("REACH",{self.key:self.reason},{})
