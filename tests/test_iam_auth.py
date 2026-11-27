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
            "ENV_IAM_BASE_URL": IAM_ORIGIN,
            "ENV_IAM_PUBLIC_ORIGIN": ORIGIN,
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

    def begin(self, client=None):
        response = (client or self.client).get("/api/iam/login", base_url=ORIGIN)
        self.assertEqual(response.status_code, 303)
        target = urlsplit(response.location)
        self.assertEqual(target.scheme + "://" + target.netloc, IAM_ORIGIN)
        self.assertEqual(target.path, "/esc-sso/oauth2.0/authorize")
        parameters = parse_qs(target.query)
        self.assertEqual(parameters["redirect_uri"], [ORIGIN + CALLBACK])
        return parameters["state"][0]

    def finish(self, state, client=None, code="synthetic-code"):
        return (client or self.client).get(CALLBACK, query_string={"state": state, "code": code}, base_url=ORIGIN)

    def iam_reply(self, config, outgoing):
        self.assertEqual(config.base_url, IAM_ORIGIN)
        if outgoing.get_method() == "POST":
            self.assertEqual(outgoing.full_url, IAM_ORIGIN + "/esc-sso/oauth2.0/accessToken")
            self.assertEqual(outgoing.get_header("Content-type"), "application/x-www-form-urlencoded")
            form = parse_qs(outgoing.data.decode("utf-8"))
            self.assertEqual(set(form), {"grant_type", "oauth_timestamp", "client_id", "client_secret", "code", "redirect_uri"})
            self.assertEqual(form["grant_type"], ["authorization_code"])
            self.assertEqual(form["redirect_uri"], [ORIGIN + CALLBACK])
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
        self.assertEqual((identity["name"], identity["role"]), ("iam:" + USERNAME, "reader"))
        with self.client.session_transaction(base_url=ORIGIN) as login_session:
            self.assertEqual(login_session["auth_method"], "iam")
            self.assertNotIn("synthetic-access", json.dumps(dict(login_session)))
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select count(*) as n from iam_login_state")["n"], 0)
            events = [str(row["detail"]) for row in db.execute("select detail from audit")]
            self.assertFalse(any("synthetic-access" in detail or "synthetic-code" in detail for detail in events))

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
