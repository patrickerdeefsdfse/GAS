"""The IAM feed is a separate directory, never a source of application permissions."""
import base64
import hashlib
import hmac
import json
from contextlib import closing
from unittest.mock import patch

from flask import Flask, g

from test_workflows import DatabaseCase
from database import connect, initialize
from iam_directory import (ACCOUNT_PATH, OVERLAP_MS, TOKEN_PATH, DirectoryClient, DirectoryError,
                           collect, install, register_iam_directory, synchronize)


TS = 1_779_300_000_000


def profile(code, name="Example", status=1):
    return {"app_account__account_no": code, "app_account__account_name": name, "app_account__status": status,
            "app_account__update_time": "2026-05-01 12:00:00", "private_field": "must-not-persist"}


def page(records, total=None, number=1, size=2, stamp=TS):
    return {"code":"0", "msg":"操作成功", "timestamp":str(stamp),
            "data":{"list":records, "total":str(len(records) if total is None else total),
                    "page":number, "size":size}}


class IAMDirectoryTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        clock = patch("iam_directory.time.time", return_value=(TS + 90_000) / 1000)
        clock.start()
        self.addCleanup(clock.stop)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        with self.db:
            install(self.db)

    def test_schema_bootstraps_directory_before_first_scheduled_sync(self):
        with self.db:
            self.db.execute("drop table iam_directory_checkpoint")
            self.db.execute("drop table iam_directory_account")
        initialize(self.database)
        self.assertEqual(self.state(), (0, None))
        self.assertEqual(self.db.execute("select count(*) from iam_directory_account").fetchone()[0],0)

    def state(self):
        return tuple(self.db.execute("select watermark_ms,last_sync_at from iam_directory_checkpoint").fetchone()[n]
                     for n in (0,1))

    def test_full_then_incremental_no_effect_on_logins_and_missing_records(self):
        before = [tuple(r[i] for i in range(3)) for r in self.db.execute("select name,role,enabled from account order by name")]
        requests = []
        samples = [profile("T-1"),profile("T-2"),profile("T-3", status="2")]
        def feed(n,size,start):
            requests.append((n,size,start))
            return page(samples[(n-1)*2:n*2],3,n)
        initial = synchronize(self.db, feed, size=2)
        self.assertEqual(initial["received"],3)
        self.assertEqual(requests,[(1,2,None),(2,2,None)])
        def change(n,size,start):
            self.assertEqual(start,TS-OVERLAP_MS)
            return page([profile("T-2",status=-1)], stamp=TS+1000)
        synchronize(self.db,change,size=2)
        self.assertEqual({r[0]:r[1] for r in self.db.execute("select account_no,status from iam_directory_account")},
                         {"T-1":1,"T-2":-1,"T-3":2})
        self.assertEqual(before,[tuple(r[i] for i in range(3)) for r in self.db.execute("select name,role,enabled from account order by name")])
        watermark = self.state()[0]
        synchronize(self.db,lambda *args:page([],stamp=TS+2000),size=2)
        self.assertEqual(self.state()[0],watermark)
        empty_delta=page([],number=0,size=0,stamp=TS+3000)
        self.assertEqual(synchronize(self.db,lambda *args:empty_delta,size=2)["received"],0)
        self.assertEqual(self.state()[0],watermark)
        with self.assertRaises(DirectoryError):
            synchronize(self.db,lambda *args:empty_delta,full=True,size=2)
        self.assertEqual(self.db.execute("select count(*) from iam_directory_account").fetchone()[0],3)

    def test_failed_page_never_publishes_partial_snapshot(self):
        prior = self.state()
        missing = dict(page([profile("T-3")],3,2),data={})
        for second in [page([],3,2),page([profile("T-2")],3,2),page([profile("T-3")],3,1),
                       page([profile("T-3")],4,2),page([profile("T-3",status=99)],3,2),missing]:
            with self.subTest(second=second["data"].get("total")):
                with self.assertRaises(DirectoryError):
                    synchronize(self.db,lambda n,*a: page([profile("T-1"),profile("T-2")],3) if n==1 else second,size=2)
        with self.assertRaises(DirectoryError):
            synchronize(self.db,lambda *args:page([]),size=2)
        self.assertEqual(self.state(),prior)
        self.assertEqual(self.db.execute("select count(*) from iam_directory_account").fetchone()[0],0)

    def test_concurrent_snapshot_cannot_overwrite_successful_refresh(self):
        def feed(*args):
            with closing(connect(self.database)) as other:
                synchronize(other, lambda *args:page([profile("KEPT")]),size=2)
            return page([profile("STALE")])
        with self.assertRaises(DirectoryError):
            synchronize(self.db,feed,size=2)
        self.assertEqual([r[0] for r in self.db.execute("select account_no from iam_directory_account")],["KEPT"])

    def test_one_time_auth_page_payloads_and_legacy_field_names(self):
        client = DirectoryClient({"base_url":"https://iam.example","api_key":"test","api_secret":"synthetic"})
        with patch.object(client,"post") as post:
            client.page(1,1000,None)
            client.page(2,1000,TS)
            calls = [c.args for c in post.call_args_list]
        self.assertEqual(calls[0][:2],(ACCOUNT_PATH,{"page":"1","size":"1000"}))
        self.assertEqual(calls[1][1]["startTime"],str(TS))
        tokens = [c[2].split(".") for c in calls]
        claims = []
        for header,body,signature in tokens:
            expected = hmac.digest(b"synthetic",(header+"."+body).encode(),hashlib.sha256)
            self.assertEqual(signature.encode(),base64.urlsafe_b64encode(expected).rstrip(b"="))
            claims.append(json.loads(base64.urlsafe_b64decode(body+"===")))
        self.assertEqual(claims[0]["iss"],"test")
        self.assertNotEqual(claims[0]["jti"],claims[1]["jti"])
        client.auth_mode="token_endpoint"
        with patch.object(client,"post",side_effect=[{"data":"Bearer synthetic"},{}]) as post:
            client.page(1,10,None)
            self.assertEqual(post.call_args_list[0].args[0],TOKEN_PATH)
            self.assertEqual(post.call_args_list[1].args[2],"synthetic")
        row = profile("Legacy")
        row["idt_user__user_name"] = row.pop("app_account__account_name")
        self.assertEqual(collect(lambda *args:page([row]),size=2)[0][0][1],"Example")

    def test_directory_admin_query_is_private_and_literal(self):
        with self.db:
            self.db.execute("""insert into account(name,role,supplier,salt,digest) values(?,?,?, ?,?)""",
                           ("iam:T-1","reader","",b"x",b"x"))
        sync = synchronize(self.db,lambda *args:page([profile("T-1","试点员工"),profile("T-2","含%号",0)]),size=2)
        app = Flask(__name__)
        allowed = False
        @app.before_request
        def open_db():
            g.db=self.db
        register_iam_directory(app,lambda:allowed)
        client=app.test_client()
        url="/api/admin/iam-directory"
        self.assertEqual(client.get(url).status_code,403)
        allowed=True
        got=client.get(url,query_string={"query":"试点","status":"enabled"}).get_json()
        self.assertEqual(got["last_sync_at"],sync["last_sync_at"])
        self.assertEqual(got["rows"][0]["gpm_account_state"],"enabled")
        for query in ({"query":"%"},{"query":"停用"},{"status":"disabled"},{"status":"0"}):
            item=client.get(url,query_string=query)
            self.assertEqual(item.get_json()["total"],1)
            entry=item.get_json()["rows"][0]
            self.assertEqual(set(entry),{"account_no","display_name","status","status_label","source_created_at",
                                          "source_updated_at","gpm_account_state"})
            self.assertEqual(entry["gpm_account_state"],"missing")
            self.assertIn("no-store",item.headers["Cache-Control"])
        self.assertEqual(client.get(url,query_string={"account_no":"t-2","display_name":"%",
                         "gpm_account_state":"missing","status":"disabled"}).get_json()["total"],1)
        self.assertEqual(client.get(url,query_string={"gpm_account_state":"missing","status":"1"}).get_json()["total"],0)
        self.assertEqual(client.get(url,query_string={"page":2,"limit":1}).get_json()["rows"][0]["account_no"],"T-2")
        self.assertEqual(client.get(url,query_string={"status":"bad"}).status_code,400)
        self.assertEqual(client.get(url,query_string={"limit":1000}).status_code,400)
