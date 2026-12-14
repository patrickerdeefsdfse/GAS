import json

from test_workflows import DatabaseCase
from core import Problem, connect, initialize
from erp_record_details import store_reference
from erp_legacy_returnflow import return_flow

KEYS = set("""SERIAL_NUMBER SUPPLIER_CODE PART_ID PART_CODE MPN_CODE MODEL_CODE CREATE_TIME
              EXPIRE_TIME FINISH_TIME CURRENT_STEP_NAME CURRENT_FINISH_STATUS PART_DOC_EXPIREDATE
              FLOWURL PARTURL REMARK1 REMARK2 REMARK3""".split())


class ReturnFlowTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        self.db.execute("begin immediate")
        for item in ("I01","I02"):
            self.db.execute("insert into item(code,description) values(?,?)",(item,"fixture"))
        store_reference(self.db,"items","I01",{"item":"I01","details":{"erp_id":"00073"}})
        store_reference(self.db,"suppliers","S01",{"code":"S01","details":{"erp_id":"00091"}})

    def task(self,model,brand="Brand",*,item="I01",supplier="S01",state="OPEN",kind="首次认证",received=None):
        return self.db.execute("""insert into task(item,supplier,mpn,brand,state,kind,received,issued,due)
            values(?,?,?,?,?,?,?,?,?)""",(item,supplier,model,brand,state,kind,received,"2026-01-02","2026-02-02")).lastrowid

    def archive_source(self,model,kind="sources",**fields):
        key=("I01","S01",model,"Brand")
        source=dict(zip(("item","supplier","mpn","brand"),key))
        store_reference(self.db,kind,key,{**source,**({"details":fields} if kind=="sources" else fields)})

    def cert(self,task,model,brand="Brand"):
        snap={"basis":{"links":[{"reports":{
            "RoHS":{"kind":"RoHS","issued":"2026-02-02","expires":"2026-11-20"},
            "MSDS":{"kind":"MSDS","issued":"2026-02-02","expires":"2028-01-01"}}}]}}
        self.db.execute("""insert into task_certification(task_id,item,supplier,mpn,brand,approved_at,fingerprint,snapshot)
            values(?,?,?,?,?,?,?,?)""",(task,"I01","S01",model,brand,"2026-02-07T22:00:00+00:00","h",json.dumps(snap)))

    def query(self,*requests):
        response=return_flow(self.db,{"MESSAGE_HEADER":{"MESSAGE_ID":"test"},"REQUESTS":list(requests)})
        self.assertEqual(set(response),{"STATUSCODE","MESSAGE","DATA"})
        self.assertEqual((response["STATUSCODE"],response["MESSAGE"]),(200,"请求成功"))
        return response["DATA"]

    def test_registered_fixture_hidden_from_erp_readers_only(self):
        from erp import certification_status
        from erp_v2 import query_certifications

        pairs=[("I01","S01"),("I02","S01"),("I01","OTHER")]
        for item,supplier in pairs:
            self.task("M1",item=item,supplier=supplier)
            self.db.execute("insert into relation values(?,?,'M1','Brand',1,'')",(item,supplier))
        self.db.execute("insert into qa_fixture_source values('I01','S01')")
        self.assertEqual({(r["PART_CODE"],r["SUPPLIER_CODE"]) for r in self.query()},set(pairs[1:]))
        self.assertEqual(self.query({"PART_CODE":"I01","SUPPLIER_CODE":"S01"}),[])
        inputs=[dict(item=item,supplier=supplier) for item,supplier in pairs]
        for index,record in enumerate(inputs):
            self.assertEqual(bool(certification_status(self.db,record,for_erp=True)["sources"]),index!=0)
        self.assertTrue(certification_status(self.db,inputs[0])["sources"])
        v2=query_certifications(self.db,{"records":inputs})["rows"]
        self.assertEqual([(r["status"],len(r["sources"])) for r in v2],[("OK",0),("OK",1),("OK",1)])

    def test_pilot_for_real_supplier_is_visible_only_to_employees(self):
        from erp import certification_status
        from erp_catalog import page
        from erp_v2 import query_certifications
        pilot = "QA-PILOT-000099-01"
        owner = "000099"
        self.db.execute("insert into item values(?,?)",(pilot,"试点"))
        for item in (pilot,"I01"):
            self.db.execute("insert into relation values(?,?,'M1','Brand',1,'')",(item,owner))
            self.task("M1",item=item,supplier=owner)
        record = dict(item=pilot,supplier=owner)
        self.assertEqual(page(self.db,"relations",dict(item=pilot,eligible="1"))["total"],1)
        self.assertTrue(certification_status(self.db,record)["sources"])
        self.assertEqual(query_certifications(self.db,{"records":[record]})["rows"][0]["sources"],[])
        self.assertEqual(self.query({"PART_CODE":pilot}),[])
        self.assertEqual([row["PART_CODE"] for row in self.query({"SUPPLIER_CODE":owner})],["I01"])

    def test_purchase_and_erp_use_same_fixture_boundaries_and_classify_blank_due(self):
        from core import Problem, control, string
        from erp import certification_status

        hidden=("qa-PiLoT-1","Qa-TeSt-1","registered")
        for item in (*hidden,"QA-OTHER"):
            self.db.execute("insert into item values(?,?)",(item,"fixture"))
            self.db.execute("insert into relation values(?,'S01','M1','Brand',1,'')",(item,))
            task=self.task("M1",item=item)
            if item=="QA-OTHER":
                self.db.execute("update task set due='  ' where id=?",(task,))
        self.db.execute("insert into qa_fixture_source values('registered','S01')")
        for action in ("purchase","promise"):
            gate=control(self.db,"S01",action,"2027-01-01")
            self.assertFalse(gate["allowed"])
            self.assertEqual(gate["overdue"],[])
            self.assertEqual([row["id"] for row in gate["unknown_due"]],[task])
        self.assertEqual([r["PART_CODE"] for r in self.query()],["QA-OTHER"])
        for item in hidden:
            record={"item":item,"supplier":"S01"}
            self.assertFalse(certification_status(self.db,record,for_erp=True)["sources"])
            self.assertTrue(certification_status(self.db,record)["sources"])
        with self.assertRaises(Problem):
            string({"item":"ERP\x00item"},"item")

    def test_exact_legacy_request_and_dto(self):
        t1=self.task("Order Part 01",state="CLOSED")
        self.cert(t1,"Order Part 01")
        self.archive_source("Order Part 01",manufacturer_code="MA1",model_code="STABLE-01",model_name="Model A",model_id="0010")
        self.task("Other Part")
        result=self.query({"SUPPLIER_CODE":"00091","PART_ID":"00073","PART_CODE":"I01",
                           "MPN_CODE":"MA1","MODEL_CODE":"0010","REMARK1":None,"REMARK2":"","REMARK3":""})
        self.assertEqual(len(result),1)
        d=result[0]
        self.assertEqual(set(d),KEYS)
        self.assertEqual([d[k] for k in ("SERIAL_NUMBER","SUPPLIER_CODE","PART_CODE","PART_ID","MPN_CODE","MODEL_CODE")],
                         [str(t1),"S01","I01","00073","MA1","Model A"])
        self.assertEqual([d[k] for k in ("CURRENT_FINISH_STATUS","CREATE_TIME","EXPIRE_TIME","FINISH_TIME","PART_DOC_EXPIREDATE")],
                         [2,"2026-01-02","2026-02-02","2026-02-08","2026-11-20"])
        self.assertIsNone(d["FLOWURL"])
        self.assertIsNone(d["PARTURL"])
        for model in ("STABLE-01","Model A","Order Part 01"):
            self.assertEqual(self.query({"model_code":model}),result)
        for bad in ({"PART_CODE":"I02"},{"PART_ID":"73"},{"MPN_CODE":"Brand"},{"MODEL_CODE":"unknown"},
                    {"SUPPLIER_CODE":"wrong"},{"REMARK1":"not recorded"}):
            self.assertEqual(self.query(bad),[])

    def test_latest_observed_task_only_never_inherits_previous_or_sibling_approval(self):
        old=self.task("M1",state="CLOSED")
        self.cert(old,"M1")
        new=self.task("M1",state="REVIEW")
        sibling=self.task("M2",state="CANCELED")
        self.task("M3",supplier="OTHER")
        self.task(None,state="OPEN")
        self.task("M1",kind="环保调查",state="CLOSED")
        result=self.query({"PART_CODE":"I01","SUPPLIER_CODE":"S01"})
        self.assertEqual([d["SERIAL_NUMBER"] for d in result],[str(new),str(sibling)])
        self.assertEqual([d["CURRENT_FINISH_STATUS"] for d in result],[1,3])
        self.assertEqual([d["CURRENT_STEP_NAME"] for d in result],["待审核","已取消"])
        self.assertTrue(all(d["FINISH_TIME"] is None and d["PART_DOC_EXPIREDATE"] is None for d in result))
        self.assertEqual(self.query({"PART_CODE":"no-such-item"}),[])

    def test_only_confirmed_catalog_identity_no_fabricated_brand_or_model(self):
        self.task("NativeModel","Br")
        self.task("ForeignModel","Br")
        def catalog(maker):
            key=("I01",maker,"M-code")
            store_reference(self.db,"manufacturers",key,{"item":"I01","manufacturer_code":maker,
                "model_code":"M-code","model_name":"NativeModel","model_id":"00025","brand":"Br"})
        catalog("Maker1")
        self.assertEqual(len(self.query({"MPN_CODE":"Maker1","MODEL_CODE":"00025"})),1)
        self.assertEqual(self.query({"MPN_CODE":"Br"}),[])
        catalog("Maker2")
        self.assertEqual(self.query({"MPN_CODE":"Maker1","MODEL_CODE":"00025"}),[])
        rows=self.query({"SUPPLIER_CODE":"S01"})
        self.assertTrue(all(r["MPN_CODE"] is None and r["MODEL_CODE"] is None for r in rows))

    def test_mapped_legacy_manufacturer_placeholder_not_exposed_and_dated_closed_snapshot_binding(self):
        model="旧 ERP 型号 ID · 0045"
        self.task(model)
        self.archive_source(model,"legacy-source-identities",manufacturer_code="F9",model_id="0045",model_name="Original model")
        d=self.query({"PART_ID":"00073","MPN_CODE":"F9","MODEL_CODE":"0045"})[0]
        self.assertEqual(d["MODEL_CODE"],"Original model")
        self.assertNotIn("旧 ERP",json.dumps(d,ensure_ascii=False))
        other=self.task(None,brand=None,state="CLOSED")
        self.cert(other,"known-source",brand="Known")
        self.assertIn(str(other),[r["SERIAL_NUMBER"] for r in self.query({"PART_CODE":"I01"})])

    def test_ambiguous_supplier_internal_id_does_not_match_even_one_selected_part(self):
        self.task("M")
        self.task("N",item="I02",supplier="S02")
        store_reference(self.db,"suppliers","S02",{"code":"S02","details":{"erp_id":"00091"}})
        self.assertEqual(self.query({"SUPPLIER_CODE":"00091","PART_CODE":"I01"}),[])
        self.assertEqual(len(self.query({"SUPPLIER_CODE":"S01"})),1)

    def test_backdated_import_does_not_override_newer_issued_task(self):
        live=self.task("M",state="REVIEW")
        old=self.task("M",state="CLOSED")
        self.db.execute("update task set issued='2025-12-01' where id=?",(old,))
        self.assertEqual(self.query({"PART_CODE":"I01"})[0]["SERIAL_NUMBER"],str(live))

    def test_filterless_rows_empty_batch_and_overlapping_requests(self):
        self.task("M",received="2026-01-03")
        other=self.task("N",item="I02",supplier="S02")
        with self.subTest("explicit empty array means all observed tasks"):
            self.assertEqual(len(self.query()),2)
        self.assertEqual(self.query({},{"REMARK1":""}),[])
        self.assertEqual(self.query({"PART_CODE":"I01"},{"PART_CODE":"I01"}),
                         self.query({"PART_CODE":"I01"})*2)
        self.assertEqual(self.query({"part_code":"I02"})[0]["SERIAL_NUMBER"],str(other))
        self.assertEqual(self.query({"PART_CODE":"I01"})[0]["CURRENT_STEP_NAME"],"待提交")
        for invalid in ({},{"REQUESTS":None},{"REQUESTS":["X"]},{"REQUESTS":[{"ITEM":1,"PART_ID":{}}]},
                        {"REQUESTS":[{"PART_CODE":"x","part_code":"Y"}]}):
            with self.assertRaises(Problem):
                return_flow(self.db,invalid)
