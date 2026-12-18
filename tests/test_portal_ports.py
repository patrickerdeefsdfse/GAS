"""Real request/session boundaries, with synthetic accounts and no IAM traffic."""
import os
import secrets
from contextlib import closing
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from app import account, app_for
from core import connect
from iam_auth import IAMConfig
from test_workflows import DatabaseCase, HEADERS


HOST = "gpm.megmeet.com"
EMPLOYEE = "https://" + HOST + ":7443"
SUPPLIER = "https://" + HOST + ":7442"
INTERNAL = "https://" + HOST
CALLBACK = "/api/iam/callback"


class PortalPortsTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"ENV_HTTPS":"1", "ENV_TRUST_PROXY":"1", "ENV_AUTH_MODE":"iam_supplier",
            "ENV_GPM_SPLIT_PORTS":"0", "ENV_IAM_EXTERNAL_ORIGIN":"single:"+EMPLOYEE,
            "ENV_ERP_V1_AUTH":"direct", "ENV_ERP_TOKEN_CONFIG_FILE":"", "ENV_ERP_V2_TOKEN_CONFIG_FILE":""})
        env.start()
        self.addCleanup(env.stop)
        iam = patch.object(IAMConfig, "load", return_value=IAMConfig("https://iam.invalid", "test",
                          "synthetic", INTERNAL, INTERNAL+CALLBACK, None))
        iam.start()
        self.addCleanup(iam.stop)
        self.app = app_for(self.database)
        self.client = self.app.test_client()
        self.password = secrets.token_urlsafe(20)
        with closing(connect(self.database)) as db,db:
            account(db,"QA-PORT",self.password,"supplier","QA-PORT")
            account(db,"TEST-ERP",self.password,"integration")
            db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                          values('QA-PORT','合成供应商','','ERP','2026-01-01',1)""")

    def visit(self, origin, path, data=None, status=200):
        headers = {"X-GPM-Entry-Port":str(urlsplit(origin).port or 443),"X-Forwarded-For":"192.0.2.7"}
        if data is None:
            response = self.client.get(path, base_url=origin, headers=headers)
        else:
            response = self.client.post(path, base_url=origin, headers={**headers,**HEADERS}, json=data)
        self.assertEqual(response.status_code,status,response.get_json(silent=True))
        return response

    def login(self, origin, name="QA-PORT", status=200, **extra):
        return self.visit(origin, "/api/login", {"name":name,"password":self.password,**extra},status)

    def test_default_keeps_old_entries_and_blocks_wrong_role_or_services_on_supplier_port(self):
        for origin in (INTERNAL, EMPLOYEE):
            self.assertNotIn("portal_mode",self.visit(origin,"/api/auth/options").json)
            self.login(origin,entry="supplier")
        options = self.visit(SUPPLIER, "/api/auth/options").json
        self.assertEqual(options["portal_mode"], "supplier")
        self.assertFalse(options["iam_configured"])
        self.visit(SUPPLIER,"/api/overview",status=401)
        self.login(SUPPLIER,"TEST-ERP",401)
        self.visit(SUPPLIER,"/api/login",{"ticket":"example"},403)
        for path in ("/api/iam/status","/api/iam/login",CALLBACK,"/api/erp/v2/receipts","/api/erp-console"):
            self.visit(SUPPLIER,path,status=403)
        for path in ("/Authentication/GetToken","/SyncService/returnflow","/api/erp/v1/batches/items",
                     "/api/erp/v2/token","/mcp"):
            self.visit(SUPPLIER,path,{},403)
        self.visit(SUPPLIER,"/api/supplier-access/request-code",{},400)
        self.login(SUPPLIER,entry="supplier")
        self.visit(SUPPLIER,"/api/catalog/items",status=403)

    def test_cutover_disallows_existing_supplier_sessions_and_self_service_but_keeps_erp(self):
        self.login(EMPLOYEE)
        with patch.dict(os.environ,{"ENV_GPM_SPLIT_PORTS":"1"}):
            self.assertTrue(app_for(self.database).config["GPM_SPLIT_PORTS"])
        self.app.config["GPM_SPLIT_PORTS"] = True
        self.visit(EMPLOYEE,"/api/overview",status=401)
        for origin in (INTERNAL,EMPLOYEE):
            options = self.visit(origin,"/api/auth/options").json
            self.assertEqual(options["portal_mode"],"employee")
            self.assertFalse(options["supplier_verification_mail_configured"])
            self.login(origin,status=403,entry="supplier")
            self.login(origin,status=401)
            for path in ("/api/supplier-access/request-code","/api/supplier-access/verify"):
                self.visit(origin,path,{},403)
            self.visit(origin,"/SyncService/returnflow",{},503)
            self.visit(origin,"/api/erp/v1/batches/items",{},503)
        self.login(EMPLOYEE,"TEST-ERP")
        self.login(SUPPLIER,entry="supplier")

    def test_supplier_login_preserves_inflight_iam_and_logout_is_independent(self):
        self.app.config["GPM_SPLIT_PORTS"] = True
        start = self.visit(EMPLOYEE,"/api/iam/login",status=303)
        params = parse_qs(urlsplit(start.location).query)
        self.assertEqual(params["redirect_uri"],[EMPLOYEE+CALLBACK])
        vendor = self.login(SUPPLIER,entry="supplier")
        cookie = vendor.headers["Set-Cookie"]
        self.assertTrue(cookie.startswith("gpm_supplier_session="))
        for flag in ("HttpOnly","Secure","SameSite=Lax"):
            self.assertIn(flag,cookie)
        with patch("iam_auth.identity_from_code",return_value="SYNTHETIC-EMPLOYEE"):
            finish = self.visit(EMPLOYEE,CALLBACK+"?code=sample&state="+params["state"][0],status=303)
            self.assertEqual(finish.location,"/")
        self.assertTrue(finish.headers["Set-Cookie"].startswith("session="))
        self.assertEqual(self.visit(EMPLOYEE,"/api/overview").json["user"]["role"],"reviewer")
        self.assertEqual(self.visit(SUPPLIER,"/api/overview").json["user"]["role"],"supplier")
        self.visit(SUPPLIER,"/api/logout",{})
        self.visit(SUPPLIER,"/api/overview",status=401)
        self.visit(INTERNAL,"/api/overview")
        self.login(SUPPLIER)
        self.visit(EMPLOYEE,"/api/logout",{})
        self.visit(SUPPLIER,"/api/overview")

    def test_different_signatures_and_untrusted_entry_headers(self):
        # Compatibility mode accepts supplier credentials on either port; even
        # here a signed cookie issued for one must not validate on the other.
        self.login(EMPLOYEE)
        self.login(SUPPLIER)
        normal = self.client.get_cookie("session", domain=HOST).value
        vendor = self.client.get_cookie("gpm_supplier_session", domain=HOST).value
        self.client.set_cookie("session",vendor,domain=HOST)
        self.client.set_cookie("gpm_supplier_session",normal,domain=HOST)
        self.visit(SUPPLIER,"/api/overview",status=401)
        self.visit(EMPLOYEE,"/api/overview",status=401)
        self.assertEqual(self.client.get("/api/auth/options",base_url=SUPPLIER).status_code,421)
        self.visit("https://other.invalid:7442","/api/auth/options",status=421)
        response = self.client.get("/api/auth/options",base_url=SUPPLIER,headers={"X-GPM-Entry-Port":"7442"},
                                   environ_overrides={"REMOTE_ADDR":"192.0.2.99"})
        self.assertEqual(response.status_code,421)
