"""Company IAM integration with synthetic credentials and mocked HTTPS responses."""
import json
import os
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from test_workflows import DatabaseCase
from app import account, app_for
from core import connect, one
from iam_auth import IAMConfig, IAMFailure, NoRedirect, request_json


ORIGIN = "https://gas.megmeet.com"
EXTERNAL = ORIGIN + ":7443"
IAM_ORIGIN = "https://iam.megmeet.com"
USERNAME = "SYNTHETIC-EMPLOYEE-A"
CALLBACK = "/api/iam/callback"


class IAMLoginTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.secret_file = Path(os.environ["ENV_SECRET_FILE"]).parent / "iam-secret.txt"
        self.secret_file.write_text("synthetic-application-secret\n", encoding="utf-8")
        environment = patch.dict(os.environ, {
            "ENV_AUTH_MODE": "iam_supplier", "ENV_PASSWORDLESS_WEB": "1",
            "ENV_IAM_ADMIN_NAMES": "",
            "ENV_IAM_BASE_URL": IAM_ORIGIN,
            "ENV_IAM_PUBLIC_ORIGIN": ORIGIN,
            "ENV_IAM_EXTERNAL_ORIGIN": "",
            "ENV_IAM_CLIENT_ID": "synthetic-app-id",
            "ENV_IAM_CLIENT_SECRET_FILE": str(self.secret_file),
            "ENV_IAM_REDIRECT_URI": ORIGIN + CALLBACK,
            "ENV_IAM_CA_FILE": "",
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.app = app_for(self.database)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def begin(self, client=None, *, origin=ORIGIN, headers=None):
        response = (client or self.client).get("/api/iam/login", base_url=origin, headers=headers)
        self.assertEqual(response.status_code, 303)
        target = urlsplit(response.location)
        self.assertEqual(target.scheme + "://" + target.netloc, IAM_ORIGIN)
        self.assertEqual(target.path, "/esc-sso/oauth2.0/authorize")
        parameters = parse_qs(target.query)
        self.assertEqual(parameters["redirect_uri"], [origin + CALLBACK])
        return parameters["state"][0]

    def finish(self, state, client=None, code="synthetic-code", *, origin=ORIGIN, headers=None):
        return (client or self.client).get(CALLBACK, query_string={"state": state, "code": code},
                                           base_url=origin, headers=headers)

    def test_external_origin_can_be_enabled_and_revoked_without_dropping_active_requests(self):
        original = Path.read_text
        def read(path, *args, **kw):
            if path.as_posix()=="/etc/env-workbench-iam-origin":
                return EXTERNAL + "\n"
            return original(path, *args, **kw)
        with patch.object(Path, "read_text", read):
            del os.environ["ENV_IAM_EXTERNAL_ORIGIN"]
            self.begin(origin=EXTERNAL)
            os.environ["ENV_IAM_EXTERNAL_ORIGIN"]=""
            response=self.client.get("/api/iam/login",base_url=EXTERNAL)
            self.assertEqual(response.location,ORIGIN+"/api/iam/login")

    def iam_reply(self, config, outgoing, *, origin=ORIGIN):
        self.assertEqual(config.base_url, IAM_ORIGIN)
        if outgoing.get_method() == "POST":
            self.assertEqual(outgoing.full_url, IAM_ORIGIN + "/esc-sso/oauth2.0/accessToken")
            self.assertEqual(outgoing.get_header("Content-type"), "application/x-www-form-urlencoded")
            form = parse_qs(outgoing.data.decode("utf-8"))
            self.assertEqual(set(form), {"grant_type", "oauth_timestamp", "client_id", "client_secret", "code", "redirect_uri"})
            self.assertEqual(form["grant_type"], ["authorization_code"])
            self.assertEqual(form["redirect_uri"], [origin + CALLBACK])
            self.assertEqual(len(form["oauth_timestamp"][0]), 13)
            return {"access_token": "synthetic-access", "token_type": "bearer", "expires_in": 7200}
        profile = urlsplit(outgoing.full_url)
        self.assertEqual(profile.path, "/esc-sso/oauth2.0/profile")
        self.assertEqual(parse_qs(profile.query), {"access_token": ["synthetic-access"]})
        return {"attributes": {"username": USERNAME}, "id": "ignored-main-account"}

    def test_configuration_status_and_missing_configuration_have_no_anonymous_fallback(self):
        self.assertEqual(self.client.get("/api/iam/status", base_url=ORIGIN).status_code, 200)
        self.assertEqual(self.client.get("/api/overview", base_url=ORIGIN).status_code, 401)
        with patch.dict(os.environ, {"ENV_IAM_CLIENT_SECRET_FILE": ""}):
            self.assertEqual(self.client.get("/api/iam/status", base_url=ORIGIN).status_code, 503)
            self.assertEqual(self.client.get("/api/iam/login", base_url=ORIGIN).status_code, 503)
            self.assertEqual(self.client.get("/api/overview", base_url=ORIGIN).status_code, 401)

    def test_registered_callback_is_exact_and_https_is_required(self):
        for name, value in (("ENV_IAM_BASE_URL", "http://iam.megmeet.com"),
                            ("ENV_IAM_PUBLIC_ORIGIN", "https://gas.megmeet.com.attacker/path"),
                            ("ENV_IAM_REDIRECT_URI", "https://other.example/api/iam/callback")):
            with self.subTest(name=name), patch.dict(os.environ, {name: value}):
                self.assertEqual(self.client.get("/api/iam/login", base_url=ORIGIN).status_code, 503)

    def test_ip_entry_moves_to_registered_host_before_binding_cookie(self):
        response = self.client.get("/api/iam/login?next=https://attacker.example", base_url="http://10.4.56.62:8080")
        self.assertEqual((response.status_code, response.location), (303, ORIGIN + "/api/iam/login"))
        self.assertNotIn("Set-Cookie", response.headers)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select count(*) as n from iam_login_state")["n"], 0)
        self.begin()

    def test_external_entry_requires_explicit_same_host_https_registration(self):
        login = "/api/iam/login"
        self.assertEqual(self.client.get(login, base_url=EXTERNAL).location, ORIGIN + login)
        for origin in ("http://gas.megmeet.com:7443", "https://other.example:7443",
                       EXTERNAL + "/path", EXTERNAL + "?redirect", ORIGIN + ":8443"):
            with self.subTest(origin=origin), patch.dict(os.environ, {"ENV_IAM_EXTERNAL_ORIGIN": origin}):
                self.assertEqual(self.client.get(login, base_url=EXTERNAL).status_code, 503)
        with patch.dict(os.environ, {"ENV_IAM_EXTERNAL_ORIGIN": EXTERNAL}):
            for origin in ("https://gas.megmeet.com.invalid:7443", ORIGIN + ":8443"):
                result = self.client.get(login + "?redirect_uri=https://other.example", base_url=origin)
                self.assertEqual(result.location, ORIGIN + login)
                self.assertNotIn("Set-Cookie", result.headers)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select count(*) as n from iam_login_state")["n"], 0)

    def test_single_callback_uses_one_origin_before_issuing_state(self):
        with patch.dict(os.environ, {"ENV_IAM_EXTERNAL_ORIGIN":"single:"+EXTERNAL}):
            redirect=self.client.get("/api/iam/login?next=http://untrusted.invalid",base_url=ORIGIN)
            self.assertEqual((redirect.status_code,redirect.location),(303,EXTERNAL+"/api/iam/login"))
            self.assertNotIn("Set-Cookie",redirect.headers)
            with closing(connect(self.database)) as db:
                self.assertEqual(one(db,"select count(*) n from iam_login_state")["n"],0)
            state=self.begin(origin=EXTERNAL)
            with patch("iam_auth.request_json",side_effect=lambda c,r:self.iam_reply(c,r,origin=EXTERNAL)) as network:
                wrong=self.finish(state,origin=ORIGIN)
                self.assertIn("iam_invalid_state",wrong.location)
                network.assert_not_called()
                correct=self.finish(state,origin=EXTERNAL)
                self.assertEqual((correct.status_code,correct.location),(303,"/"))
                self.assertEqual(network.call_count,2)
                self.assertIn("iam_invalid_state",self.finish(state,origin=EXTERNAL).location)
        for value in ["single:https://other.invalid:7443", "single:"+ORIGIN+":7443/path", "single:"+ORIGIN+":8443"]:
            with patch.dict(os.environ,{"ENV_IAM_EXTERNAL_ORIGIN":value}):
                self.assertEqual(self.client.get("/api/iam/login",base_url=ORIGIN).status_code,503)

    def test_login_keeps_registered_port_for_authorization_and_exchange(self):
        with patch.dict(os.environ, {"ENV_IAM_EXTERNAL_ORIGIN": EXTERNAL + "/"}):
            for origin, other in ((ORIGIN, EXTERNAL), (EXTERNAL, ORIGIN)):
                with self.subTest(origin=origin):
                    browser = self.app.test_client()
                    headers = {"X-Forwarded-Host": urlsplit(other).netloc, "X-Forwarded-Port": "8443",
                               "Forwarded": "host=other.example;proto=http"}
                    state = self.begin(browser, origin=origin, headers=headers)
                    def mock_reply(config, outgoing):
                        return self.iam_reply(config, outgoing, origin=origin)
                    with patch("iam_auth.request_json", side_effect=mock_reply) as network:
                        refused = self.finish(state, browser, origin=other)
                        self.assertIn("iam_invalid_state", refused.location)
                        network.assert_not_called()
                        accepted = self.finish(state, browser, origin=origin, headers=headers)
                        self.assertEqual((accepted.status_code, accepted.location), (303, "/"))
                        self.assertIn("iam_invalid_state", self.finish(state, browser, origin=origin).location)
                        self.assertEqual(network.call_count, 2)
                    who = browser.get("/api/overview", base_url=origin).get_json()["user"]
                    self.assertEqual(who["name"], "iam:" + USERNAME)

    def test_callback_requires_registration_even_for_a_valid_browser_state(self):
        with patch.dict(os.environ, {"ENV_IAM_EXTERNAL_ORIGIN": EXTERNAL}):
            state = self.begin(origin=EXTERNAL)
        with patch("iam_auth.request_json") as network:
            self.assertIn("iam_invalid_state", self.finish(state, origin=EXTERNAL).location)
            network.assert_not_called()

    def test_unregistered_host_cannot_consume_the_primary_login(self):
        state = self.begin()
        # Simulate an untrusted Host even if an intermediary forwards the same cookie.
        browser = self.app.test_client(use_cookies=False)
        headers = {"Cookie": "session=" + self.client.get_cookie("session", domain=urlsplit(ORIGIN).hostname).value,
                   "X-Forwarded-Host": urlsplit(ORIGIN).netloc}
        with patch("iam_auth.request_json", side_effect=self.iam_reply) as network:
            result = self.finish(state, browser, origin="https://other.example", headers=headers)
            self.assertIn("iam_invalid_state", result.location)
            network.assert_not_called()
            self.assertEqual(self.finish(state).location, "/")

    def test_get_callback_uses_lax_secure_httponly_host_cookie(self):
        # OAuth returns through a top-level GET, including when IAM uses another login site.
        # Assert the browser-facing cookie contract; the test client does not emulate SameSite.
        with patch.dict(os.environ, {"ENV_HTTPS": "1"}):
            app = app_for(self.database)
        browser = app.test_client()
        response = browser.get("/api/iam/login", base_url=ORIGIN)
        state = parse_qs(urlsplit(response.location).query)["state"][0]
        for expected in ("SameSite=Lax", "Secure", "HttpOnly"):
            self.assertIn(expected, response.headers["Set-Cookie"])
        self.assertNotIn("Domain=", response.headers["Set-Cookie"])
        with patch("iam_auth.request_json", side_effect=self.iam_reply):
            response = self.finish(state, browser)
        self.assertEqual((response.status_code, response.location), (303, "/"))
        for expected in ("SameSite=Lax", "Secure", "HttpOnly"):
            self.assertIn(expected, response.headers["Set-Cookie"])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")

    def test_lax_cookie_does_not_enable_cross_site_post(self):
        origin = {"Origin": "https://untrusted.example"}
        form = self.client.post("/api/login", data={"name": "admin", "password": "fixture"},
                                headers=origin, base_url=ORIGIN)
        missing_header = self.client.post("/api/login", json={"name": "admin", "password": "fixture"},
                                          headers=origin, base_url=ORIGIN)
        self.assertEqual(form.status_code, 403)
        self.assertEqual(missing_header.status_code, 403)
        preflight = self.client.options("/api/login", headers={
            **origin, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-workbench",
        }, base_url=ORIGIN)
        self.assertNotIn("Access-Control-Allow-Origin", preflight.headers)
        self.assertNotIn("Access-Control-Allow-Headers", preflight.headers)
        self.assertEqual(self.client.get("/api/overview", base_url=ORIGIN).status_code, 401)

    def test_state_is_hashed_browser_bound_and_once_only(self):
        state = self.begin()
        with closing(connect(self.database)) as db:
            row = one(db, "select * from iam_login_state")
            self.assertNotEqual(row["digest"], state)
            self.assertEqual(len(row["digest"]), 64)
        other_browser = self.app.test_client()
        with patch("iam_auth.request_json", side_effect=self.iam_reply) as network:
            refused = self.finish(state, other_browser)
            self.assertIn("iam_invalid_state", refused.location)
            network.assert_not_called()
            accepted = self.finish(state)
            self.assertEqual((accepted.status_code, accepted.location), (303, "/"))
            self.assertEqual(network.call_count, 2)
            replay = self.finish(state)
            self.assertIn("iam_invalid_state", replay.location)
            self.assertEqual(network.call_count, 2)
        identity = self.client.get("/api/overview", base_url=ORIGIN).get_json()["user"]
        self.assertEqual((identity["name"], identity["role"]), ("iam:" + USERNAME, "reviewer"))
        with self.client.session_transaction(base_url=ORIGIN) as login_session:
            self.assertEqual(login_session["auth_method"], "iam")
            self.assertNotIn("synthetic-access", json.dumps(dict(login_session)))
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select count(*) as n from iam_login_state")["n"], 0)
            events = [str(row["detail"]) for row in db.execute("select detail from audit")]
            self.assertFalse(any("synthetic-access" in detail or "synthetic-code" in detail for detail in events))

    def test_directory_name_access_and_active_employee_lookup(self):
        from iam_auth import active_employee,active_employees
        name="iam:"+USERNAME
        with closing(connect(self.database)) as db, db:
            account(db,name,"synthetic-local-password","reader")
            account(db,"iam:disabled","synthetic-local-password","reviewer")
            account(db,"machine","synthetic-local-password","reader")
            account(db,"iam:vendor","synthetic-local-password","reviewer")
            db.execute("insert into supplier_master(code,name,address,source,synced_at) values('vendor','QA','','ERP','')")
            db.execute("update account set enabled=0 where name='iam:disabled'")
            db.execute("update iam_directory_checkpoint set last_sync_at='2026-12-15' where singleton=1")
            db.executemany("insert into iam_directory_account(account_no,display_name,status) values(?,?,1)",
                           [(USERNAME,"试点工程师"),("disabled","停用员工"),("vendor","供应商"),("missing","未开通")])
        with patch("iam_auth.request_json",side_effect=self.iam_reply):
            self.assertEqual(self.finish(self.begin()).location,"/")
        identity=self.client.get("/api/overview?slim=1",base_url=ORIGIN).json["user"]
        self.assertEqual((identity["name"],identity["display_name"],identity["role"]),(name,"试点工程师","reviewer"))
        settings=self.client.get("/api/admin/workspace?section=settings",base_url=ORIGIN).json
        self.assertFalse(settings["can_manage_users"])
        self.assertFalse(settings["can_manage_accounts"])
        self.assertFalse(settings["can_manage"])
        self.assertEqual(settings["users"],[])
        with closing(connect(self.database)) as db, db:
            self.assertEqual(active_employees(db),{name:"试点工程师"})
            self.assertEqual(active_employee(db,name),{"name":name,"display_name":"试点工程师"})
            db.execute("update iam_directory_account set display_name='更新姓名' where account_no=?",(USERNAME,))
        self.assertEqual(self.client.get("/api/overview",base_url=ORIGIN).json["user"]["display_name"],"更新姓名")
        with closing(connect(self.database)) as db, db:
            db.execute("update iam_directory_account set status=2 where account_no=?",(USERNAME,))
            self.assertIsNone(active_employee(db,name))
        self.assertEqual(self.client.get("/api/overview",base_url=ORIGIN).status_code,403)
        self.assertEqual(self.client.get("/api/admin/workspace",base_url=ORIGIN).status_code,401)

    def test_no_access_for_supplier_or_missing_or_disabled_iam_identity(self):
        with closing(connect(self.database)) as db, db:
            db.execute("update iam_directory_checkpoint set last_sync_at='2026-12-15' where singleton=1")
            db.execute("insert into supplier_master(code,name,address,source,synced_at) values('vendor','QA','','ERP','')")
            db.executemany("insert into iam_directory_account(account_no,display_name,status) values(?,?,?)",
                           [("vendor","供应商",1),("locked","锁定员工",2),("disabled","停用员工",0)])
        for code in ("absent","locked","disabled","vendor"):
            with self.subTest(code=code),patch("iam_auth.identity_from_code",return_value=(code,"")):
                self.assertIn("iam_account_disabled",self.finish(self.begin()).location)
                self.assertEqual(self.client.get("/api/overview",base_url=ORIGIN).status_code,401)
                with closing(connect(self.database)) as db:
                    self.assertIsNone(one(db,"select 1 from account where name=?","iam:"+code))

    def test_database_employee_upgrade_keeps_unauthorized_identities_out(self):
        from database import postgres
        from iam_auth import active_employees
        with closing(connect(self.database)) as db, db:
            db.execute("update iam_directory_checkpoint set last_sync_at='2026-12-15' where singleton=1")
            db.executemany("insert into iam_directory_account(account_no,display_name,status) values(?,?,?)",
                           [(USERNAME,"员工",1),("vendor","供应商",1),("locked","锁定员工",2),("disabled","停用员工",1)])
            db.execute("insert into supplier_master(code,name,address,source,synced_at) values('vendor','QA','','ERP','')")
            db.executemany("insert into account(name,role,supplier,salt,digest) values(?,'reader','',?,?)",
                           [(n,b"x",b"x") for n in ("iam:"+USERNAME,"iam:vendor","iam:disabled","iam:locked","iam:absent","machine")])
            db.execute("update account set enabled=0 where name='iam:disabled'")
            if postgres(self.database):
                sql_path=Path(__file__).resolve().parents[1]/"deploy"/"employee_administrators.sql"
                for _ in range(2):
                    for statement in sql_path.read_text(encoding="utf8").split(";"):
                        if statement.strip():
                            db.execute(statement)
                self.assertEqual(one(db,"select count(*) n from audit where action='管理员工权限'")["n"],1)
                self.assertEqual(one(db,"select display_name from employee_display where account_name=?","iam:"+USERNAME)["display_name"],"员工")
            else:
                db.execute("update account set role='reviewer' where name=?",("iam:"+USERNAME,))
            self.assertEqual(active_employees(db),{"iam:"+USERNAME:"员工"})
            self.assertEqual(one(db,"select count(*) n from account where role='reader'")["n"],5)

    def test_expired_state_and_duplicate_parameters_do_not_exchange_code(self):
        state = self.begin()
        with closing(connect(self.database)) as db, db:
            db.execute("update iam_login_state set expires_epoch=?", (int(time.time()) - 1,))
        with patch("iam_auth.request_json") as network:
            self.assertIn("iam_invalid_state", self.finish(state).location)
            duplicated = self.client.get(CALLBACK, query_string=[("state", state), ("state", state), ("code", "synthetic")], base_url=ORIGIN)
            self.assertIn("iam_invalid_state", duplicated.location)
            network.assert_not_called()

    def test_failure_consumes_state_and_does_not_replay_code(self):
        state = self.begin()
        with patch("iam_auth.request_json", side_effect=IAMFailure("iam_unavailable", "fixture failure")) as network:
            first = self.finish(state)
            self.assertEqual(first.location, "/?iam_error=iam_unavailable")
            self.assertIn("iam_invalid_state", self.finish(state).location)
            self.assertEqual(network.call_count, 1)
        self.assertEqual(self.client.get("/api/overview", base_url=ORIGIN).status_code, 401)

    def test_configuration_loss_after_authorization_also_consumes_state(self):
        state = self.begin()
        with patch.dict(os.environ, {"ENV_IAM_CLIENT_SECRET_FILE": ""}):
            self.assertEqual(self.finish(state).location, "/?iam_error=iam_not_configured")
        with patch("iam_auth.request_json") as network:
            self.assertIn("iam_invalid_state", self.finish(state).location)
            network.assert_not_called()

    def test_profile_requires_attributes_username_and_stopped_account_remains_stopped(self):
        state = self.begin()
        with patch("iam_auth.request_json", side_effect=[
            {"access_token": "synthetic-access", "expires_in": 7200},
            {"id": USERNAME, "username": USERNAME},
        ]):
            self.assertIn("iam_invalid_profile", self.finish(state).location)
        with closing(connect(self.database)) as db, db:
            account(db, "iam:" + USERNAME, "synthetic-local-password", "reviewer")
            db.execute("update account set enabled=0 where name=?", ("iam:" + USERNAME,))
        state = self.begin()
        with patch("iam_auth.request_json", side_effect=self.iam_reply):
            self.assertIn("iam_account_disabled", self.finish(state).location)
        self.assertEqual(self.client.get("/api/overview", base_url=ORIGIN).status_code, 401)

    def test_iam_routes_are_disabled_in_local_mode(self):
        self.app.config["AUTH_MODE"] = "local"
        for path in ("/api/iam/login", "/api/iam/callback", "/api/iam/status"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, base_url=ORIGIN).status_code, 404)

    def test_transport_has_no_proxy_redirects_and_retains_tls_verification(self):
        config = IAMConfig.load()
        self.assertNotIn("synthetic-application-secret", repr(config))
        with patch("iam_auth.build_opener") as build:
            build.return_value.open.side_effect = OSError("synthetic network failure")
            with self.assertRaises(IAMFailure):
                from urllib.request import Request
                request_json(config, Request(IAM_ORIGIN + "/esc-sso/heartbeat"))
        handlers = build.call_args.args
        self.assertEqual(handlers[0].proxies, {})
        self.assertIsNone(handlers[1].redirect_request(None, None, 302, "", {}, "https://other.example"))
        context = handlers[2]._context
        self.assertTrue(context.check_hostname)
        import ssl
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
