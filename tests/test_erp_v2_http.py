"""Run the public ERP examples end-to-end on isolated data (no real supplier, no remote calls)."""
import base64
import json
import os
from pathlib import Path
from unittest.mock import patch
from werkzeug.security import generate_password_hash

from app import app_for
from erp_token import TOKEN_LIFETIME, TOKEN_PATH
from test_workflows import DatabaseCase

BASE = "/api/erp/v2"
ROOT = Path(__file__).resolve().parents[1]
LOGIN = {"client_id": "QA-ERP2-HTTP", "client_secret": "fixture-only-password"}
LEGACY_LOGIN = {"UserName": LOGIN["client_id"], "PassWord": LOGIN["client_secret"]}
NATIVE = {"X-ERP-Response-Format": "native"}
TOKEN = BASE + "/token"
ITEM = BASE + "/items"
QUERY = BASE + "/certifications/query"


class ErpV2HttpTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        cfg = Path(os.environ["ENV_SECRET_FILE"]).with_name("erp-v2-http.json")
        cfg.write_text(json.dumps({
            "username": LOGIN["client_id"],
            "password_hash": generate_password_hash(LOGIN["client_secret"], method="pbkdf2:sha256:1000"),
            "signing_key": base64.urlsafe_b64encode(os.urandom(40)).decode(),
        }), encoding="utf-8")
        self.config = str(cfg)
        self.machine = self.build()
        self.headers = {"Authorization": "Bearer " + self.token()}

    def build(self, v2=None, mode="direct"):
        settings={"ENV_ERP_TOKEN_CONFIG_FILE":self.config, "ENV_ERP_V1_AUTH":mode, "ENV_AUTH_MODE":"iam_supplier"}
        if v2 is not None:
            settings["ENV_ERP_V2_TOKEN_CONFIG_FILE"]=v2
        with patch.dict(os.environ, settings):
            return app_for(self.database).test_client()

    def envelope(self, response, code=200):
        self.assertEqual(response.status_code,code)
        body = response.get_json()
        self.assertEqual(set(body),{"STATUSCODE","MESSAGE","DATA"})
        self.assertEqual(body["STATUSCODE"],code)
        if code==200:
            self.assertEqual(body["MESSAGE"],"请求成功")
        else:
            self.assertTrue(isinstance(body["MESSAGE"],str) and body["MESSAGE"].strip())
            self.assertIsNone(body["DATA"])
        return body["DATA"]

    def token(self, fields=None):
        r = self.machine.post(TOKEN, json=LOGIN if fields is None else fields)
        token = self.envelope(r)
        self.assertIsInstance(token,str)
        self.assertTrue(token)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertNotIn("Set-Cookie", r.headers)
        return token

    def test_published_collection_as_a_full_transaction_sequence(self):
        collection = json.loads((ROOT / "references/erp_v2/ERP-v2.postman_collection.json").read_text(encoding="utf-8"))
        self.assertEqual(collection["variable"][0]["value"], "https://gpm.megmeet.com")
        self.assertEqual(len(collection["item"]), 9)
        writes = {}
        for example in collection["item"]:
            req = example["request"]
            path = req["url"]["raw"].removeprefix("{{base_url}}")
            method = req["method"]
            body = json.loads(req["body"]["raw"]) if "body" in req else None
            if path == TOKEN:
                self.assertIn(body,[dict(client_id="{{erp_client_id}}",client_secret="{{erp_client_secret}}"),
                                    dict(UserName="{{erp_client_id}}",PassWord="{{erp_client_secret}}")])
                continue
            r = self.machine.open(path, method=method, headers=self.headers, json=body)
            data = self.envelope(r)
            self.assertTrue(r.headers.get("X-Request-ID"))
            self.assertNotIn("Set-Cookie", r.headers)
            if method == "POST" and "batch_id" in body:
                self.assertEqual(data["status"], "PROCESSED", data)
                self.assertEqual(data["rows"][0]["status"],"APPLIED",data)
                resource = path.split("/")[-1]
                writes[resource] = data
                self.assertEqual(self.machine.post(path, headers=self.headers, json=body).json, r.json)
                self.assertEqual(self.machine.get(BASE+"/receipts", query_string=dict(resource=resource, batch_id=body["batch_id"]), headers=self.headers).json, r.json)
            elif method == "GET":
                self.assertEqual(data,writes["certification-requests"])
            else:
                [row] = data["rows"]
                [source] = row["sources"]
                self.assertEqual(row["status"], "OK")
                self.assertEqual(source["task_id"], writes["certification-requests"]["rows"][0]["task_id"])
                self.assertEqual(source["workflow_state"],"AWAITING_RECEIPT")
                self.assertEqual(source["certification_state"],"NEEDS_REVIEW")

    def test_new_purchase_line_on_existing_material_opens_only_one_task(self):
        source=dict(item="QA-V2-I",supplier="QA-V2-S",mpn="M",brand="B")
        def push(resource,batch,record):
            result=self.envelope(self.machine.post(BASE+"/"+resource,headers=self.headers,
                json=dict(batch_id=batch,records=[record])))
            return result["rows"][0]
        self.assertEqual(push("items","i",dict(item=source["item"],description="旧物料"))["status"],"APPLIED")
        self.assertEqual(push("suppliers","s",dict(code=source["supplier"],name="合成",active=True))["status"],"APPLIED")
        self.assertEqual(push("supply-sources","r",dict(source,active=True))["status"],"APPLIED")
        order=dict(source,event_id="QA-E",order_no="QA-ORDER",line="1")
        self.envelope(self.machine.post(BASE+"/orders",json=dict(batch_id="o",records=[order])),401)
        first=push("orders","o",order)
        self.assertEqual(first["status"],"OPEN",first)
        self.assertEqual(push("orders","o",order),first)
        self.assertEqual(push("orders","duplicate",order),first)
        self.assertEqual(push("orders","next",dict(order,event_id="QA-E2",line="2"))["task"],first["task"])
        receipt=self.envelope(self.machine.get(BASE+"/receipts",headers=self.headers,
                               query_string=dict(resource="orders",batch_id="o")))
        self.assertEqual(receipt["rows"],[first])
        self.assertEqual(push("orders","missing",dict(order,event_id="QA-E3",line=""))["status"],"ERROR")

    def test_partial_batch_conflict_missing_and_recovery(self):
        batch={"batch_id":"00012/12","records":[{"item":"QA-V2-011","description":"合成"},{"item":"QA-V2-012"}]}
        r=self.machine.post(ITEM,json=batch,headers=self.headers)
        data = self.envelope(r)
        self.assertEqual(data["status"],"PARTIAL",data)
        self.assertEqual([x["status"] for x in data["rows"]],["APPLIED","ERROR"])
        params={"resource":"items","batch_id":batch["batch_id"]}
        self.assertEqual(self.machine.get(BASE+"/receipts",query_string=params,headers=self.headers).json,r.json)
        repair={"records":[{"item":"QA-V2-012","description":"合成补传"}]}
        self.envelope(self.machine.post(ITEM,json={**batch,**repair},headers=self.headers),409)
        self.assertEqual(self.envelope(self.machine.post(ITEM,json={**repair,"batch_id":"00013"},headers=self.headers))["status"],"PROCESSED")
        self.envelope(self.machine.get(BASE+"/receipts",query_string=dict(resource="items",batch_id="missing"),headers=self.headers),404)
        self.envelope(self.machine.get(BASE+"/receipts",headers=self.headers),400)

    def test_tokens_are_mandatory_and_audience_bound(self):
        payload={"records":[{"item":"QA","supplier":"QA"}]}
        with self.machine.session_transaction() as state:
            state.update(name="reviewer",auth_method="iam")
        for r in (self.machine.post(QUERY,json=payload),
                  self.machine.get(BASE+"/receipts?resource=items&batch_id=missing")):
            self.envelope(r,401)
            self.assertEqual(r.headers.get("WWW-Authenticate"),"Bearer")
        old=self.machine.post(TOKEN_PATH,json=LEGACY_LOGIN)
        self.assertEqual(old.status_code,200)
        self.assertEqual(self.machine.post(QUERY,json=payload,headers={"Authorization":"Bearer "+old.json["DATA"]}).status_code,401)
        self.assertEqual(self.machine.post("/SyncService/GetSyncResult",json={},headers=self.headers).status_code,401)
        with patch("erp_token.time.time", return_value=2_000_000_000):
            earlier=self.token()
        with patch("erp_token.time.time", return_value=2_000_000_000+TOKEN_LIFETIME):
            expired=self.machine.post(QUERY,json=payload,headers={"Authorization":"Bearer "+earlier})
        self.envelope(expired,401)
        self.assertEqual(expired.headers["expired"],"true")
        dedicated=self.build(v2=self.config,mode="session")
        self.assertEqual(dedicated.post(TOKEN,json=LOGIN).status_code,200)
        off=self.build(v2=self.config+".missing")
        self.envelope(off.post(TOKEN,json=LOGIN),503)
        self.envelope(off.post(QUERY,json=payload,headers=self.headers),503)

    def test_old_field_names_issue_a_working_v2_token_and_native_format_is_explicit(self):
        payload = {"records":[{"item":"QA-V2","supplier":"QA-S"}]}
        token = self.token(LEGACY_LOGIN)
        headers = {"Authorization":"Bearer "+token}
        data = self.envelope(self.machine.post(QUERY,json=payload,headers=headers))
        self.assertEqual(data["rows"][0]["sources"],[])
        self.envelope(self.machine.post("/SyncService/GetSyncResult",json={},headers=headers),401)
        for fields in (LOGIN,LEGACY_LOGIN):
            native = self.machine.post(TOKEN,json=fields,headers=NATIVE)
            self.assertEqual(native.status_code,200)
            self.assertEqual(set(native.json),{"access_token","token_type","expires_in"})
            self.assertEqual((native.json["token_type"],native.json["expires_in"]),("Bearer",43_200))
            request_headers = {**NATIVE,"Authorization":"Bearer "+native.json["access_token"]}
            self.assertEqual(self.machine.post(QUERY,json=payload,headers=request_headers).json,data)
        native_error = self.machine.post(QUERY,json=payload,headers=NATIVE)
        self.assertEqual(native_error.status_code,401)
        self.assertEqual(set(native_error.json),{"error"})
        self.assertEqual(native_error.headers["WWW-Authenticate"],"Bearer")

    def test_rejects_mixed_credentials_and_preserves_retry_header(self):
        self.envelope(self.machine.post(TOKEN,json={**LEGACY_LOGIN,**LOGIN}),400)
        self.envelope(self.machine.post(TOKEN,json={"client_id":LOGIN["client_id"],"PassWord":"wrong"}),400)
        for fields in ({"UserName":LOGIN["client_id"]},{"UserName":LOGIN["client_id"],"PassWord":"wrong"}):
            self.envelope(self.machine.post(TOKEN,json=fields),401)
        with patch("erp_token.reserve_attempt",return_value=None):
            limited=self.machine.post(TOKEN,json=LEGACY_LOGIN)
        self.envelope(limited,429)
        self.assertEqual(limited.headers["Retry-After"],"60")

    def test_invalid_input_and_unknown_route(self):
        self.envelope(self.machine.post(TOKEN,json={**LOGIN,"client_secret":"wrong-fixture"}),401)
        for path, headers, body, content_type, code in (
                (TOKEN, {"Origin":"https://example.invalid"}, b"{}", "application/json", 403),
                (TOKEN, {}, b"{}", "text/plain", 415),
                (TOKEN, {}, b"x"*8193, "application/json", 413),
                (ITEM, self.headers, b'{"a":1,"a":2}',"application/json",400),
                (ITEM, self.headers, b"[]","application/json",400),
                (QUERY, self.headers, b"{}","text/plain",415),
                (QUERY, self.headers, b'{"records":[]}',"application/json",400)):
            self.envelope(self.machine.post(path,data=body,headers=headers,content_type=content_type),code)
        self.envelope(self.machine.get(BASE+"/not-an-erp-resource"),404)
        self.envelope(self.machine.get(ITEM,headers=self.headers),405)
