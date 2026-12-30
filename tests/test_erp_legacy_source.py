import json
from contextlib import closing
from unittest.mock import patch

from core import connect,initialize,one,rows
from erp import receive_batch
from erp_legacy import receive,receipt
from erp_legacy_source import LEGACY_IDENTITIES,MANUFACTURER_LABEL,MODEL_LABEL,project_flow,project_source
from test_workflows import DatabaseCase
from workflow import apply


USER={"name":"legacy-fixture","role":"integration"}
VENDOR={"name":"supplier-fixture","role":"supplier","supplier":"S-1"}
SUP={"CODE":"S-1","NAME":"合成供应商","STATUS":"1","ID":"00011"}
ITEM={"CODE":"P-1","NAME":"合成物料","ID":"000A","COMPANY":"甲"}
MF={"ID":"J-M","PART_CODE":"P-1","PART_ID":"000A","MPN_CODE":"MF-01","MPN_ID":"0099",
    "MPN_MODEL_ID":"007","MPN_MODEL_NAME":"M1","MPN_NAME":"合成制造商","MPN_ENABLE":"1"}
SOURCE={"ID":"J-S","PART":"P-1","PART_ID":"000A","MPN":"MF-01","MPN_ID":"0099","MPN_MODEL_ID":"007",
        "MPN_MODEL":"M1","SUPPLIER":SUP["CODE"],"SUPPLIER_STATUS":"1","Deault_STATUS":"1","REMARK1":"合成"}
FLOW={"ID":"J-F","PART":"P-1","PART_ID":"000A","MPN":"MF-01","MPN_MODEL_ID":"007",
      "MPN_MODEL":"M1","SUPPLIER":SUP["CODE"],"TYPE":"1","OWNER":"","CE":""}


class LegacyFlowSourceTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=self.enterContext(closing(connect(self.database)))
        self.db.execute("begin immediate")
        for kind,record in (("syncsupplier",SUP),("syncpart",ITEM),("syncpartmpnrel",MF)):
            self.assertEqual(self.send(kind,"seed",record)["TOTAL_STATUS"],1)

    def send(self,kind,id,*records):
        body=json.dumps({"MESSAGE_HEADER":{"MESSAGE_ID":id},"REQUESTS":records}).encode()
        receive(self.db,kind,body,None,USER)
        return receipt(self.db,{"API_NAME":kind,"MESSAGE_ID":id})["DATA"]

    def catalog(self,model="007",name="M1",brand="合成品牌"):
        row={"item":"P-1","manufacturer_code":"MF-01","model_id":model,"model_code":model,
             "model_name":name,"brand":brand,"manufacturer_name":"合成制造商","active":True}
        result=receive_batch(self.db,"manufacturers",{"batch_id":"catalog-"+model,"records":[row]},USER)
        self.assertEqual(result["status"],"PROCESSED")

    def flow_statuses(self,message,*records):
        self.send("syncflow",message,*records)
        summary=one(self.db,"""select result from erp_legacy_message
            where kind='syncflow' and message_id=? order by id desc limit 1""",str(message))
        return [r["status"] for r in json.loads(summary["result"])["rows"]]

    def packaging_pair(self,part,short,full,model):
        maker="浙江联和"
        supplier="531511"
        master={**MF,"PART_CODE":part,"MPN_CODE":maker,"MPN_MODEL_ID":model,"MPN_MODEL_NAME":short}
        source={**SOURCE,"PART":part,"SUPPLIER":supplier,"MPN":maker,"MPN_MODEL_ID":model,"MPN_MODEL":short}
        for kind,record in (("syncsupplier",{**SUP,"CODE":supplier}),("syncpart",{**ITEM,"CODE":part}),
                            ("syncpartmpnrel",master),("syncpartsupplierrel",source)):
            self.assertEqual(self.send(kind,part,record)["TOTAL_STATUS"],1)
        return master,source,{**FLOW,**source,"MPN_MODEL":full,"MPN_MODEL_ID":"local"}

    def test_confirmed_packaging_labels_keep_canonical_source_receipt_and_deduplication(self):
        from erp_legacy_source import planning_resolver
        for part,short,full,model in (
            ("R300403G9","XHB-5A(2.4长针)红编","XHB-5A(2.4长针)红编带(反)","10120154"),
            ("R300403GB","XHB-4A(2.4)黄编带(空)","XHB-4A(2.4)黄编带(空)(反)","10120419"),
            ("R300403GC","XHB-4A(2.4)红编带(空)","XHB-4A(2.4)红编带(空)(反)","10120166")):
            _,source,flow=self.packaging_pair(part,short,full,model)
            native,rel,_=planning_resolver(self.db)(flow,flow=True)
            self.assertEqual(rel["mpn"],short+" · "+MODEL_LABEL+model)
            self.assertEqual(self.flow_statuses(part,flow,flow,dict(flow,MPN_MODEL=short,MPN_MODEL_ID=model)),
                             ["APPLIED","SKIPPED","SKIPPED"])
            msg=one(self.db,"select raw_payload,result from erp_legacy_message where kind='syncflow' and message_id=?",part)
            self.assertEqual(json.loads(msg["raw_payload"])["REQUESTS"][0]["MPN_MODEL"],full)
            self.assertIn(full+" → "+short,json.loads(msg["result"])["rows"][0]["reason"])
            self.assertEqual(rows(self.db,"select item,supplier,mpn,brand from task where item=?",part),[native])

    def test_order_against_existing_legacy_part_uses_registered_keys_even_on_replay(self):
        from erp_v2 import submit
        self.send("syncpartsupplierrel","s",SOURCE)
        record=dict(item="P-1",supplier="S-1",mpn="M1",brand="MF-01",event_id="e",order_no="p",line="01")
        def push(key,**changes):
            return submit(self.db,"orders",dict(batch_id=key,records=[{**record,**changes}]),USER)["rows"][0]
        self.assertEqual(push("conflict",details={"manufacturer_id":"wrong"})["status"],"ERROR")
        self.assertEqual(push("unknown",mpn="M2")["status"],"ERROR")
        self.assertEqual(one(self.db,"select count(*) n from task")["n"],0)
        first=push("first")
        self.assertEqual(first["status"],"OPEN",first)
        self.assertEqual(one(self.db,"select mpn,brand from task"),one(self.db,"select mpn,brand from relation"))
        self.assertEqual(push("next",order_no="p2",event_id="e2")["task"],first["task"])
        self.assertEqual(project_flow(self.db,FLOW,USER)["task_id"],first["task"])
        self.db.execute("update relation set active=0")
        self.assertEqual(push("off",order_no="p3",event_id="e3")["status"],"SKIPPED")
        self.db.execute("delete from erp_reference where kind='manufacturers'")
        self.assertEqual(receive_batch(self.db,"orders",dict(batch_id="retry",records=[record]),USER)["rows"][0],first)
        self.assertEqual(push("wrong",event_id="another",mpn="M2")["status"],"ERROR")
        self.assertEqual(one(self.db,"select count(*) n from task")["n"],1)

    def test_alias_needs_unique_cross_checked_identity_and_never_changes_supply(self):
        master,source,flow=self.packaging_pair("R300403GC","XHB-4A(2.4)红编带(空)","XHB-4A(2.4)红编带(空)(反)","007")
        for field,value in [("PART_ID",""),("MPN_ID","bad"),("MPN_ID",""),("SUPPLIER","S-1"),
                            ("MPN_MODEL",flow["MPN_MODEL"]+"B"),("MPN","other")]:
            self.assertEqual(project_flow(self.db,{**flow,field:value},USER)["status"],"PENDING",field)
        self.db.execute("update relation set exempt='免认证'")
        self.assertEqual(project_flow(self.db,flow,USER)["status"],"SKIPPED")
        self.db.execute("update relation set exempt=''")
        self.send("syncpartmpnrel","two",{**master,"MPN_MODEL_ID":"008","MPN_MODEL_NAME":"another"})
        self.assertEqual(project_flow(self.db,{**flow,"ID":"new"},USER)["status"],"PENDING")
        self.assertEqual(one(self.db,"select count(*) n from task")["n"],0)
        self.send("syncpartmpnrel","exact",{**master,"MPN_MODEL_ID":"009","MPN_MODEL_NAME":flow["MPN_MODEL"]})
        self.send("syncpartsupplierrel","exact",{**source,"MPN_MODEL_ID":"009","MPN_MODEL":flow["MPN_MODEL"]})
        self.assertEqual(project_flow(self.db,{**flow,"ID":"new"},USER)["status"],"APPLIED")
        self.assertEqual(one(self.db,"select mpn from task")["mpn"],flow["MPN_MODEL"]+" · "+MODEL_LABEL+"009")

    def test_item_id_as_job_scopes_distinct_applications_and_reuses_valid_or_pending(self):
        self.send("syncpartsupplierrel","s",SOURCE)
        row={**FLOW,"ID":ITEM["ID"],"MPN_ID":MF["MPN_ID"],"MPN_MODEL_ID":SUP["ID"]}
        canonical={**row,"MPN_MODEL_ID":"007"}
        self.assertEqual(self.flow_statuses(101,row,canonical,row),["APPLIED","SKIPPED","SKIPPED"])
        self.db.execute("update task set state='CLOSED'")
        self.assertEqual(self.flow_statuses("101",canonical),["SKIPPED"])
        self.assertEqual(self.flow_statuses(101,{**row,"TYPE":"0"}),["ERROR"])
        self.assertEqual(one(self.db,"select count(*) as n from erp_v2_cert_request")["n"],1)
        self.assertEqual(self.flow_statuses(102,row),["APPLIED"])
        self.assertEqual(self.flow_statuses(103,canonical),["SKIPPED"])
        records=[json.loads(r["result"]) for r in rows(self.db,"select result from erp_v2_cert_request")]
        [reused]=[r for r in records if r["status"]=="REUSED"]
        self.assertEqual(reused["task_id"],one(self.db,"select max(id) as id from task")["id"])
        self.db.execute("update task set state='CLOSED'")
        with patch("erp_v2.reusable_certification",return_value={"task":reused["task_id"],"reason":"有效认证"}):
            self.assertEqual(self.flow_statuses(104,row),["SKIPPED"])
            self.assertEqual(self.flow_statuses(105,{**row,"TYPE":"0"}),["APPLIED"])
        self.assertEqual(one(self.db,"select count(*) as n from task")["n"],3)

    def test_late_unresolved_message_cannot_reopen_newer_closed_application(self):
        row={**FLOW,"ID":ITEM["ID"],"TYPE":"0"}
        self.assertEqual(self.flow_statuses(101,row),["PENDING"])
        self.send("syncpartsupplierrel","s",SOURCE)
        self.assertEqual(self.flow_statuses(102,row),["APPLIED"])
        self.db.execute("update task set state='CLOSED'")
        self.assertEqual(self.flow_statuses(101,row),["SKIPPED"])
        self.assertEqual(self.flow_statuses(101,{**row,"REMARK1":"纠正备注"}),["SKIPPED"])
        self.assertEqual(one(self.db,"select count(*) as n from task")["n"],1)

    def test_pre_upgrade_request_keeps_original_message_and_allows_new_application(self):
        self.send("syncpartsupplierrel","s",SOURCE)
        row={**FLOW,"ID":ITEM["ID"],"MPN_ID":MF["MPN_ID"],"MPN_MODEL_ID":SUP["ID"]}
        with patch("erp_legacy_source._flow_message",return_value=None):
            self.assertEqual(self.flow_statuses(101,row),["APPLIED"])
        self.db.execute("update task set state='CLOSED'")
        self.assertEqual(self.flow_statuses(101,{**row,"MPN_MODEL_ID":"007"}),["SKIPPED"])
        self.assertEqual(self.flow_statuses(102,{**row,"TYPE":"0"}),["APPLIED"])
        self.assertEqual(self.flow_statuses(102,{**row,"TYPE":"0","REMARK1":"备注"}),["SKIPPED"])
        self.assertEqual(one(self.db,"select count(*) as n from task")["n"],2)

    def test_pre_upgrade_unnamed_model_uses_unique_source_on_corrected_retry(self):
        self.send("syncpartmpnrel","blank",{**MF,"MPN_MODEL_NAME":""})
        self.send("syncpartsupplierrel","s",{**SOURCE,"MPN_MODEL":""})
        row={**FLOW,"ID":ITEM["ID"],"MPN_ID":MF["MPN_ID"],"MPN_MODEL_ID":SUP["ID"],"MPN_MODEL":""}
        with patch("erp_legacy_source._flow_message",return_value=None):
            self.assertEqual(self.flow_statuses(101,row),["APPLIED"])
        self.db.execute("update task set state='CLOSED'")
        self.assertEqual(self.flow_statuses(101,{**row,"MPN_MODEL_ID":"007"}),["SKIPPED"])
        self.assertEqual(one(self.db,"select count(*) as n from task")["n"],1)

    def test_distinct_job_id_and_generated_headers_keep_original_retry_semantics(self):
        self.send("syncpartsupplierrel","s",SOURCE)
        self.assertEqual(self.flow_statuses(101,FLOW),["APPLIED"])
        self.db.execute("update task set state='CLOSED'")
        self.assertEqual(self.flow_statuses(102,FLOW),["SKIPPED"])
        for note in ("a","b"):
            raw=json.dumps({"REQUESTS":[{**FLOW,"ID":ITEM["ID"],"REMARK1":note}]}).encode()
            receive(self.db,"syncflow",raw,None,USER)
            self.db.execute("update task set state='CLOSED'")
        self.assertEqual(one(self.db,"select count(*) as n from task")["n"],2)

    def test_supplier_code_wins_even_when_another_master_has_the_same_internal_id(self):
        other={**SUP,"CODE":SUP["ID"],"ID":"00022","NAME":"另一家分销商"}
        self.assertEqual(self.send("syncsupplier","other",other)["TOTAL_STATUS"],1)
        self.assertEqual(self.send("syncpartsupplierrel","s",SOURCE,
                                   {**SOURCE,"SUPPLIER":other["CODE"]})["TOTAL_STATUS"],1)
        self.assertEqual(self.send("syncflow","f",{**FLOW,"SUPPLIER":other["CODE"]})["TOTAL_STATUS"],1)
        self.assertEqual(rows(self.db,"select supplier from task"),[{"supplier":"00011"}])
        sources=[json.loads(r["payload"]) for r in rows(self.db,"select payload from erp_reference where kind='sources'")]
        self.assertEqual({s["supplier"]:s["details"]["supplier_id"] for s in sources},
                         {"S-1":"00011","00011":"00022"})

    def test_missing_code_never_uses_another_suppliers_id_even_with_matching_source(self):
        self.assertEqual(self.send("syncpartsupplierrel","s",SOURCE)["TOTAL_STATUS"],1)
        for kind,record in (("syncpartsupplierrel",{**SOURCE,"SUPPLIER_STATUS":"0"}),("syncflow",FLOW)):
            with self.subTest(kind=kind):
                pending=self.send(kind,"only-id",{**record,"SUPPLIER":SUP["ID"]})
                self.assertEqual(pending["TOTAL_STATUS"],0)
                self.assertEqual(pending["ITEMS"][0]["STATUS"],0)
        self.assertEqual(rows(self.db,"select supplier,active from relation"),[{"supplier":"S-1","active":1}])
        self.assertEqual(rows(self.db,"select supplier from task"),[])
        self.assertEqual(rows(self.db,"select * from erp_v2_cert_request"),[])

    def test_legacy_envelopes_create_real_source_and_receivable_tasks_without_order(self):
        self.catalog()
        self.assertEqual(self.send("syncpartsupplierrel","s1",SOURCE)["TOTAL_STATUS"],1)
        src=one(self.db,"select * from relation")
        self.assertEqual((src["item"],src["supplier"],src["brand"],src["mpn"],src["active"]),
                         ("P-1","S-1","合成品牌","M1",1))
        details=json.loads(one(self.db,"select payload from erp_reference where kind='sources'")["payload"])["details"]
        self.assertEqual((details["manufacturer_code"],details["model_id"],details["supplier_id"]),
                         ("MF-01","007","00011"))
        self.assertEqual(self.send("syncflow","f1",FLOW,FLOW)["TOTAL_STATUS"],1)
        self.assertEqual(self.send("syncflow","f1",FLOW,FLOW)["TOTAL_STATUS"],1)
        self.assertEqual(self.send("syncflow","f2",FLOW)["TOTAL_STATUS"],1)
        [task]=rows(self.db,"select * from task")
        self.assertEqual((task["item"],task["supplier"],task["mpn"],task["brand"],task["order_no"],task["line"]),
                         ("P-1","S-1","M1","合成品牌",None,None))
        apply(self.db,"receive",{"task":task["id"]},VENDOR)
        self.assertTrue(one(self.db,"select received from task where id=?",task["id"])["received"])
        self.assertEqual(one(self.db,"select count(*) as n from order_line")["n"],0)
        self.assertEqual(one(self.db,"select count(*) as n from erp_v2_cert_request")["n"],1)

    def test_rows_with_shared_job_id_keep_distinct_source_identity(self):
        self.catalog()
        self.catalog("008","M2")
        different={"MPN_MODEL_ID":"008","MPN_MODEL":"M2"}
        self.assertEqual(self.send("syncpartsupplierrel","s1",SOURCE,{**SOURCE,**different})["TOTAL_STATUS"],1)
        self.assertEqual(self.send("syncflow","f1",FLOW,FLOW,{**FLOW,**different})["TOTAL_STATUS"],1)
        self.assertEqual([r["mpn"] for r in rows(self.db,"select mpn from task order by mpn")],["M1","M2"])

    def test_native_source_identifiers_can_resolve_missing_model_label_and_preserve_exemption(self):
        native={"item":"P-1","supplier":"S-1","mpn":"M-actual","brand":"注册品牌","active":True,"exempt":"已登记免认证",
                "details":{"manufacturer_code":"MF-01","model_id":"007"}}
        receive_batch(self.db,"sources",{"batch_id":"native","records":[native]},USER)
        for flag,expected in (("0",0),("1",1)):
            result=project_source(self.db,{**SOURCE,"MPN_MODEL":"","SUPPLIER_STATUS":flag},USER)
            self.assertEqual(result["status"],"APPLIED",result)
            rel=one(self.db,"select active,exempt from relation")
            self.assertEqual((rel["active"],rel["exempt"]),(expected,native["exempt"]))
        result=project_flow(self.db,{**FLOW,"MPN_MODEL":"","TYPE":"0"},USER)
        self.assertEqual((result["status"],result["task_id"]),("SKIPPED",None))
        self.assertEqual(one(self.db,"select count(*) as n from task")["n"],0)

    def test_no_brand_guess_strict_ids_and_no_ambiguous_source(self):
        for row in ({**SOURCE,"PART_ID":"000Other"},{**SOURCE,"SUPPLIER":"missing"},
                    {**SOURCE,"MPN_MODEL":"","MPN_MODEL_ID":""}):
            self.assertEqual(project_source(self.db,row,USER)["status"],"PENDING")
        self.assertEqual(one(self.db,"select count(*) as n from relation")["n"],0)
        for brand in ("品牌一","品牌二"):
            record={"item":"P-1","supplier":"S-1","brand":brand,"mpn":"M1","active":True,
                    "details":{"model_id":"007","manufacturer_code":"MF-01"}}
            receive_batch(self.db,"sources",{"batch_id":brand,"records":[record]},USER)
        self.assertEqual(project_flow(self.db,FLOW,USER)["status"],"PENDING")
        self.assertEqual(one(self.db,"select count(*) as n from task")["n"],0)

    def test_only_old_envelopes_use_named_manufacturer_identity_without_an_invented_brand(self):
        # setUp used the unchanged old vendor, item and manufacturer envelopes only.
        source2={**SOURCE,"MPN_MODEL_ID":"008","MPN_MODEL":""}
        self.assertEqual(self.send("syncpartsupplierrel","s1",SOURCE,source2)["TOTAL_STATUS"],1)
        self.assertEqual(self.send("syncflow","f1",FLOW,{**FLOW,"MPN_MODEL_ID":"008","MPN_MODEL":""})["TOTAL_STATUS"],1)
        tasks=rows(self.db,"select * from task order by id")
        self.assertEqual(len(tasks),2)
        self.assertEqual(tasks[0]["brand"],MANUFACTURER_LABEL+SOURCE["MPN"])
        self.assertTrue(tasks[1]["mpn"].startswith(MODEL_LABEL))
        self.assertEqual({t["brand"] for t in tasks},{MANUFACTURER_LABEL+SOURCE["MPN"]})
        stored=[json.loads(r["payload"]) for r in rows(self.db,"select payload from erp_reference where kind=?",LEGACY_IDENTITIES)]
        self.assertEqual({s["model_id"] for s in stored},{"007","008"})
        self.assertEqual({s["brand_identity"] for s in stored},{"manufacturer_code"})
        apply(self.db,"receive",{"task":tasks[1]["id"]},VENDOR)
        self.assertTrue(one(self.db,"select received from task where id=?",tasks[1]["id"])["received"])
        self.send("syncflow","f2",FLOW)
        self.assertEqual(one(self.db,"select count(*) as n from task")["n"],2)
        self.assertEqual(one(self.db,"select count(*) as n from order_line")["n"],0)

    def test_same_old_label_distinct_model_ids_stay_separate(self):
        self.assertEqual(self.send("syncpartsupplierrel","s1",SOURCE,{**SOURCE,"MPN_MODEL_ID":"008"})["TOTAL_STATUS"],1)
        self.assertEqual(self.send("syncflow","f1",FLOW,{**FLOW,"MPN_MODEL_ID":"008"})["TOTAL_STATUS"],1)
        records=rows(self.db,"select mpn,brand from task")
        self.assertEqual(len({r['mpn'] for r in records}),2)
        self.assertEqual({r['brand'] for r in records},{MANUFACTURER_LABEL+SOURCE["MPN"]})
        self.assertEqual(project_flow(self.db,{**FLOW,"MPN_MODEL_ID":""},USER)["status"],"PENDING")

    def test_unique_matching_registered_source_preserves_real_brand(self):
        native={"item":"P-1","supplier":"S-1","brand":"注册商业品牌","mpn":"M1","active":True}
        receive_batch(self.db,"sources",{"batch_id":"already","records":[native]},USER)
        self.assertEqual(project_source(self.db,SOURCE,USER)["status"],"APPLIED")
        self.assertEqual(project_flow(self.db,FLOW,USER)["brand"],native["brand"])
        self.assertEqual(one(self.db,"select count(*) as n from relation")["n"],1)

    def test_native_model_label_alone_cannot_claim_other_known_manufacturers_source(self):
        receive_batch(self.db,"sources",{"batch_id":"already","records":[
          {"item":"P-1","supplier":"S-1","brand":"注册商业品牌","mpn":"M1","active":True}]},USER)
        result=project_source(self.db,{**SOURCE,"MPN":"another-maker","MPN_MODEL_ID":"another-model"},USER)
        self.assertEqual(result["status"],"PENDING",result)
        self.assertEqual(one(self.db,"select count(*) as n from relation")["n"],1)

    def test_new_source_cannot_overwrite_another_maker_at_same_native_key(self):
        self.catalog()
        native={"item":"P-1","supplier":"S-1","mpn":"M1","brand":"合成品牌","active":True,
                "details":{"manufacturer_code":"OTHER","model_id":"007"}}
        receive_batch(self.db,"sources",{"batch_id":"different-mf","records":[native]},USER)
        result=project_source(self.db,{**SOURCE,"SUPPLIER_STATUS":"0"},USER)
        self.assertEqual(result["status"],"PENDING",result)
        self.assertEqual(one(self.db,"select active from relation")["active"],1)

    def test_inconsistent_internal_maker_identifier_does_not_change_source(self):
        self.catalog()
        self.assertEqual(project_source(self.db,SOURCE,USER)["status"],"APPLIED")
        for field in ("MPN_ID","PART_ID","MPN_MODEL_ID"):
            result=project_source(self.db,{**SOURCE,field:"new-id","SUPPLIER_STATUS":"0"},USER)
            self.assertEqual(result["status"],"PENDING",result)
        self.assertEqual(one(self.db,"select active from relation")["active"],1)

    def test_flow_local_id_requires_confirmed_source_and_preserves_native_request_key(self):
        from erp_legacy_source import planning_resolver
        from erp_pending_review import _assess, _tokens
        row={**FLOW,"MPN_ID":MF["MPN_ID"],"MPN_MODEL_ID":SUP["ID"]}
        self.assertEqual(project_flow(self.db,row,USER)["status"],"PENDING")
        self.assertEqual(self.send("syncpartsupplierrel","s",SOURCE)["TOTAL_STATUS"],1)
        resolve=planning_resolver(self.db)
        self.assertIsNone(resolve(row)[1])
        self.assertIsNotNone(resolve(row,flow=True)[1])
        self.assertEqual(_assess(self.db,"syncflow",row,_tokens("syncflow",row),{"P-1":True},resolve)[0],"ready")
        self.assertEqual(self.send("syncflow","flow",row)["TOTAL_STATUS"],1)
        self.assertEqual(self.send("syncflow","corrected",FLOW)["TOTAL_STATUS"],1)
        self.assertEqual(self.send("syncflow","other-id",{**row,"MPN_MODEL_ID":876})["TOTAL_STATUS"],1)
        self.assertEqual(one(self.db,"select count(*) as n from erp_v2_cert_request")["n"],1)
        self.assertEqual(rows(self.db,"select item,supplier,mpn from task"),
                         [{"item":"P-1","supplier":"S-1","mpn":"M1 · "+MODEL_LABEL+"007"}])
        payload=one(self.db,"select raw_payload from erp_legacy_message where message_id='flow'")["raw_payload"]
        self.assertEqual(json.loads(payload)["REQUESTS"][0]["MPN_MODEL_ID"],SUP["ID"])
        self.assertEqual(json.loads(one(self.db,"select payload from erp_reference where kind='sources'")["payload"])["details"]["model_id"],"007")

    def test_flow_local_id_conflicts_do_not_fall_back_to_nearest_supplier_or_model(self):
        self.send("syncpartsupplierrel","s",SOURCE)
        row={**FLOW,"MPN_ID":MF["MPN_ID"],"MPN_MODEL_ID":"local"}
        for field,value in [("MPN","other"),("SUPPLIER",SUP["ID"]),("MPN_ID","wrong"),
                            ("PART_ID",""),("MPN_MODEL","other"),("MPN_ID","")]:
            self.assertEqual(project_flow(self.db,{**row,field:value},USER)["status"],"PENDING",field)
        self.send("syncpartmpnrel","second",{**MF,"MPN_MODEL_ID":"008","MPN_MODEL_NAME":"M2"})
        self.assertEqual(project_flow(self.db,{**row,"MPN_MODEL_ID":"008"},USER)["status"],"PENDING")
        self.send("syncpartmpnrel","same-name",{**MF,"MPN_MODEL_ID":"009"})
        self.assertEqual(project_flow(self.db,row,USER)["status"],"PENDING")
        self.assertEqual(rows(self.db,"select * from task"),[])

    def test_flow_local_id_does_not_override_exemption_or_disabled_model(self):
        self.send("syncpartsupplierrel","s",SOURCE)
        row={**FLOW,"MPN_ID":MF["MPN_ID"],"MPN_MODEL_ID":"local"}
        self.db.execute("update relation set exempt='exempt'")
        self.assertEqual(project_flow(self.db,row,USER)["status"],"SKIPPED")
        self.db.execute("update relation set exempt=''")
        self.send("syncpartmpnrel","off",{**MF,"MPN_ENABLE":"0"})
        self.assertEqual(project_flow(self.db,{**row,"ID":"second"},USER)["status"],"PENDING")
        self.assertEqual(rows(self.db,"select * from task"),[])

    def test_unnamed_model_requires_single_master_and_single_id_bound_source(self):
        self.send("syncpartmpnrel","blank",{**MF,"MPN_MODEL_NAME":""})
        self.send("syncpartsupplierrel","blank",{**SOURCE,"MPN_MODEL":""})
        row={**FLOW,"MPN_ID":MF["MPN_ID"],"MPN_MODEL_ID":"local","MPN_MODEL":""}
        self.assertEqual(project_flow(self.db,row,USER)["status"],"APPLIED")
        self.assertEqual(one(self.db,"select mpn from task")["mpn"],MODEL_LABEL+"007")
        self.send("syncpartmpnrel","other-model",{**MF,"MPN_MODEL_ID":"008","MPN_MODEL_NAME":"M2"})
        self.assertEqual(project_flow(self.db,{**row,"ID":"next"},USER)["status"],"PENDING")

    def test_blank_application_name_cannot_match_named_model_with_foreign_id(self):
        self.send("syncpartsupplierrel","s",SOURCE)
        row={**FLOW,"MPN_ID":MF["MPN_ID"],"MPN_MODEL_ID":"local","MPN_MODEL":""}
        self.assertEqual(project_flow(self.db,row,USER)["status"],"PENDING")

    def test_flow_id_collision_never_overrides_a_conflicting_explicit_name(self):
        self.send("syncpartsupplierrel","s",SOURCE)
        self.assertEqual(project_flow(self.db,{**FLOW,"MPN_MODEL":"007"},USER)["status"],"PENDING")
        self.db.execute("delete from erp_reference where kind='manufacturers'")
        self.assertEqual(project_flow(self.db,{**FLOW,"MPN_MODEL":"other"},USER)["status"],"PENDING")
        self.assertEqual(rows(self.db,"select * from task"),[])
