"""Replay the nine legacy ERP endpoints over authenticated HTTP against an isolated database."""
import base64
import json
import os
import secrets
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from werkzeug.security import generate_password_hash

from app import app_for
from core import connect
from test_workflows import DatabaseCase


class LegacyERPContract(DatabaseCase):
    def setUp(self):
        super().setUp()
        username,password = "ERP-TEST-ONLY",secrets.token_urlsafe(24)
        config=Path(os.environ["ENV_SECRET_FILE"]).with_name("legacy-contract-fixture.json")
        config.write_text(json.dumps({"username":username,
                                      "password_hash":generate_password_hash(password,method="pbkdf2:sha256:1000"),
                                      "signing_key":base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")}),
                          encoding="utf-8")
        with patch.dict(os.environ,{"ENV_AUTH_MODE":"iam_supplier","ENV_HTTPS":"1","ENV_ERP_V1_AUTH":"direct",
                                    "ENV_ERP_TOKEN_CONFIG_FILE":str(config),"ENV_ERP_V2_TOKEN_CONFIG_FILE":str(config)}):
            self.http=app_for(self.database).test_client(use_cookies=False)
        self.login={"UserName":username,"PassWord":password}

    def post(self,path,body):
        r=self.http.post("/SyncService/"+path,json=body,headers=self.bearer)
        self.assertEqual(r.status_code,200,(path,r.get_json()))
        out=r.get_json()
        self.assertEqual(set(out),{"STATUSCODE","MESSAGE","DATA"})
        self.assertEqual((out["STATUSCODE"],out["MESSAGE"]),(200,"请求成功"))
        return out["DATA"]

    def test_nine_legacy_erp_endpoints_no_v2_request_shape_or_manual_master_data(self):
        item,parent,alternative="T-ITEM","T-ASSY","T-ALT"
        vendor,vid="T-VENDOR","000051"
        itemid, modelid, model, maker = "000085", "000020", "MODEL-A", "T-MAKER"
        query={"MESSAGE_HEADER":{"MESSAGE_ID":"T-QUERY"},"REQUESTS":[
            {"SUPPLIER_CODE":vid,"PART_CODE":item,"PART_ID":itemid,"MPN_CODE":maker,"MODEL_CODE":modelid,
             "REMARK1":"","REMARK2":"","REMARK3":""}]}
        self.assertEqual(self.http.post("/SyncService/ReturnFlow",json=query).status_code,401)
        token=self.http.post("/Authentication/GetToken",json=self.login)
        self.assertEqual(token.status_code,200)
        self.assertEqual((token.json["STATUSCODE"],token.json["MESSAGE"]),(200,"请求成功"))
        self.assertIsInstance(token.json["DATA"],str)
        self.bearer={"Authorization":"Bearer "+token.json["DATA"]}
        self.assertEqual(self.post("ReturnFlow",query),[])

        flow={"ID":"T-JOB","PART_ID":itemid,"PART":item,"MPN":maker,"MPN_MODEL_ID":modelid,
              "MPN_MODEL":model,"SUPPLIER":vendor,"OWNER":"","CE":"","TYPE":"0"}
        imports=[
            ("SyncSupplier",[{"ID":vid,"CODE":vendor,"NAME":"合成供应商","ADDRESS":"","STATUS":"1",
                              "REMARK":"","REMARK1":"","REMARK2":"","REMARK3":""}]),
            ("SyncPart",[{"ID":sid,"CODE":code,"NAME":"合成物料","COMPANY":"联调",
                          "ENGNAME":"","CATEGORY":"C","CATEGORY_NAME":"合成类别","STATUS":"2","REV":"A"}
                         for sid,code in [(itemid,item),("000086",parent),("000087",alternative)]]),
            ("SyncPartMpnRel",[{"ID":"T-MREL","PART_ID":itemid,"PART_CODE":item,"MPN_ID":"0099",
                                "MPN_CODE":maker,"MPN_NAME":"合成制造商","MPN_MODEL_ID":modelid,
                                "MPN_MODEL_NAME":model,"MPN_ENABLE":1,"COMPANY":"联调"}]),
            ("SyncPartSupplierRel",[{"ID":"T-SREL","PART_ID":itemid,"PART":item,"MPN":maker,
                                     "MPN_MODEL_ID":modelid,"MPN_MODEL":model,"SUPPLIER":vendor,
                                     "SUPPLIER_STATUS":"1","Deault_STATUS":"1"}]),
            ("SyncBom",[{"PARENT_PART_ID":"000086","PARENT_PART":parent,"ITEMS":[
                {"PART":item,"PART_ID":itemid,"NUM":"2.5000","UNIT":"pcs","REPLACE":["000087"],
                 "IS_PRO":"1","IS_TOUCH":"0"}]}]),
            ("SyncFlow",[flow]),
        ]
        for action,records in imports:
            mid="T-SEND-"+action
            packet={"MESSAGE_HEADER":{"MESSAGE_ID":mid},"REQUESTS":records}
            self.assertEqual(self.post(action,packet),"")
            receipt=self.post("GetSyncResult",{"API_NAME":action,"MESSAGE_ID":mid})
            self.assertEqual(receipt["TOTAL_STATUS"],1,(action,receipt))
            self.assertEqual([d["STATUS"] for d in receipt["ITEMS"]],[1]*len(records))
            self.assertEqual([d["ERROR"] for d in receipt["ITEMS"]],[""]*len(records))
        [dto]=self.post("ReturnFlow",query)
        self.assertEqual((dto["SUPPLIER_CODE"],dto["PART_CODE"],dto["PART_ID"],dto["MPN_CODE"],dto["MODEL_CODE"]),
                         (vendor,item,itemid,maker,model))
        self.assertEqual(dto["CURRENT_FINISH_STATUS"],1)
        self.assertIsNone(dto["FINISH_TIME"])
        self.assertIsNone(dto["PART_DOC_EXPIREDATE"])
        self.assertEqual(self.post("ReturnFlow",{"REQUESTS":[{"PART_CODE":item,"MPN_CODE":"other"}]}),[])
        for mid in ("T-SEND-SyncFlow","T-FLOW-REDELIVERY"):
            self.assertEqual(self.post("SyncFlow",{"MESSAGE_HEADER":{"MESSAGE_ID":mid},"REQUESTS":[flow]}),"")
            self.assertEqual(self.post("GetSyncResult",{"API_NAME":"SyncFlow","MESSAGE_ID":mid})["TOTAL_STATUS"],1)
        self.assertEqual(self.post("ReturnFlow",query),[dto])
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select count(*) from task").fetchone()[0],1)
            self.assertEqual(db.execute("select count(*) from order_line").fetchone()[0],0)
            stored=json.loads(db.execute("select payload from erp_reference where kind='bom'").fetchone()[0])
            self.assertEqual(stored["details"]["parent_item"],parent)
            c=stored["components"][0]
            self.assertEqual((c["item"],c["quantity"],c["replacement_list"]),(item,"2.5",[alternative]))
