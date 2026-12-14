import base64
import hashlib
from contextlib import closing

import test_packet
from core import connect
from supplier_interpretation import attach
from test_workflows import WorkbenchCase, MATERIAL


class RohsModelAgreementTests(WorkbenchCase):
    def record(self,key,value,**source):
        return {"sample":"","key":key,"value":value,"raw":str(value),"unit":"ppm",
                "page":1,"read_source":"MODEL",**source}

    def reports(self,records):
        packet=test_packet.PacketTests.packet(self)
        doc=next(report for report in packet["reports"] if report["kind"]=="TEST")
        digest=hashlib.sha256(base64.b64decode(doc["data"])).hexdigest()
        draft={"source_sha":digest,"records":records,"fields":{"issuer":{"value":"SGS","page":1}}}
        attach(draft,"TEST",self.app.secret_key)
        doc["reading"]=draft["interpretations"][""]
        return packet,doc

    def stats(self):
        return self.get("/api/monitoring/ai-usage").get_json()["rohs_agreement"]

    def test_first_actual_submission_counts_only_trustworthy_same_sample_model_fields(self):
        records=[self.record("Pb",80.0,unit="mg/kg"),self.record("Hg",8),
                 self.record("Cr6+","Negative",unit="µg/cm²"),self.record("PBB","ND",read_source="TEXT"),
                 self.record("PBDE","ND",raw="<MDL"),self.record("BBP","ND",unit="unknown"),
                 self.record("Cd",1),self.record("Cd",2),self.record("DBP","ND",issue="ambiguous"),
                 self.record("DEHP","ND",sample="Other"),self.record("DIBP","ND",page=None)]
        packet,doc=self.reports(records)
        doc["values"]["Hg"]=9
        doc["values"]["Cr6+"]="ND µg/cm²"
        draft={**packet,"submit":False,"request_id":"FORM-DRAFT"}
        self.act("material_packet",draft,"vendor")
        self.assertEqual(self.stats(),[])
        self.act("material_packet",packet,"vendor")
        self.act("material_packet",packet,"vendor")
        actual={(r["substance"],r["matched"]) for r in self.stats()}
        self.assertEqual(actual,{("Pb",1),("Hg",0),("Cr6+",1)})
        self.assertTrue(all(r["compared"]==1 and r["issuer_group"]=="SGS" for r in self.stats()))
        self.act("reject",{"material":MATERIAL,"reason":"check synthetic data"})
        self.act("material_packet",{**packet,"request_id":"FORM-RESUBMIT","correction_note":"checked synthetic data"},"vendor")
        self.assertTrue(all(r["compared"]==1 for r in self.stats()))

    def test_unknown_model_source_legacy_or_forged_envelope_is_never_counted(self):
        packet,doc=self.reports([self.record("Pb",80,read_source="TEXT")])
        receipt=doc["reading"]
        doc["reading"]={**receipt,"data":receipt["data"].replace('"raw":"80"','"raw":"80","read_source":"MODEL"')}
        self.act("material_packet",packet,"vendor",400)
        self.assertEqual(self.stats(),[])
        doc["reading"]=receipt
        self.act("material_packet",packet,"vendor")
        self.assertEqual(self.stats(),[])

    def test_multi_sample_report_compares_only_the_selected_sample(self):
        from test_supplier_draft import HEAD,VALUES,text_pdf
        packet=test_packet.PacketTests.packet(self)
        doc=next(r for r in packet["reports"] if r["kind"]=="TEST")
        pdf=text_pdf(["Report No.: SYNTHETIC-TEST",HEAD,VALUES])
        doc.update(data=base64.b64encode(pdf).decode(),sample="A2")
        doc["values"]["Pb"]=12
        draft={"source_sha":hashlib.sha256(pdf).hexdigest(),"samples":["A1","A2"],
               "records":[self.record("Pb",300,sample="A1"),self.record("Pb",12,sample="A2")]}
        attach(draft,"TEST",self.app.secret_key)
        doc["reading"]=draft["interpretations"]["A1"]
        self.act("material_packet",packet,"vendor",400)
        self.assertEqual(self.stats(),[])
        doc["reading"]=draft["interpretations"]["A2"]
        self.act("material_packet",packet,"vendor")
        self.assertEqual(self.stats(),[{"issuer_group":"OTHER","substance":"Pb","compared":1,"matched":1}])

    def test_copy_of_a_previous_revision_is_not_a_new_model_read(self):
        packet,doc=self.reports([self.record("Cr6+","ND",unit="µg/cm²")])
        self.act("material_packet",packet,"vendor")
        with closing(connect(self.database)) as db:
            source=db.execute("select id from evidence where kind='TEST'").fetchone()[0]
        self.assertEqual([(r["compared"],r["matched"]) for r in self.stats()],[(1,0)])
        self.act("approve",{"material":MATERIAL})
        self.act("revise",{"material":MATERIAL,"report_kind":"MSDS"},"vendor")
        with closing(connect(self.database)) as db:
            from supplier_interpretation import read_saved
            latest=db.execute("select id from evidence where kind='TEST' and revision=2").fetchone()[0]
            self.assertEqual(read_saved(db,latest)["origin_evidence_id"],source)
        msds=next(r for r in packet["reports"] if r["kind"]=="MSDS")
        self.act("evidence",{**msds,"material":MATERIAL},"vendor")
        self.act("submit",{"material":MATERIAL,"revision":2},"vendor")
        self.assertEqual([(r["compared"],r["matched"]) for r in self.stats()],[(1,0)])
