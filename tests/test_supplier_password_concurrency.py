"""Password work must not serialize unrelated requests or overwrite a concurrent change."""
import hashlib
import secrets
from contextlib import closing
from unittest.mock import patch

from app import account, app_for
from core import connect, one
from database import Postgres
from test_workflows import DatabaseCase, HEADERS


class PasswordConcurrencyTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.client = app_for(self.database).test_client()
        self.password = secrets.token_urlsafe(22)
        with closing(connect(self.database)) as db, db:
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('QA-LOCK','Test','','test','2026-01-01',1)")
            account(db, "QA-LOCK", self.password, "supplier", "QA-LOCK")
            self.original = one(db, "select digest from account where name='QA-LOCK'")["digest"]

    def check_concurrent_change(self, path, payload):
        calls = []
        derive = hashlib.pbkdf2_hmac

        def concurrent(*args, **kwargs):
            # A separate transaction must be able to take the writer lock
            # during both the old password check and the new password hash.
            with closing(connect(self.database)) as db, db:
                if isinstance(db, Postgres):
                    db.execute("set local lock_timeout='750ms'")
                else:
                    db.execute("pragma busy_timeout=750")
                db.execute("begin immediate")
                calls.append(True)
                if len(calls) == 2:
                    db.execute("update account set credential_version=credential_version+1 where name='QA-LOCK'")
            return derive(*args, **kwargs)

        with patch.object(hashlib, "pbkdf2_hmac", side_effect=concurrent):
            response = self.client.post(path, json=payload, headers=HEADERS)
        self.assertEqual(len(calls), 2)
        self.assertEqual(response.status_code, 401)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db, "select digest from account where name='QA-LOCK'")["digest"], self.original)

    def test_supplier_password_changed_concurrently(self):
        result = self.client.post("/api/login", json={"name":"QA-LOCK","password":self.password}, headers=HEADERS)
        self.assertEqual(result.status_code, 200)
        self.check_concurrent_change("/api/supplier/change-password",
                                     {"current":self.password,"password":secrets.token_urlsafe(22)})

    def test_expired_password_changed_concurrently(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into supplier_password_policy(name,changed_at) values('QA-LOCK',1)")
        self.check_concurrent_change("/api/login",
                                     {"name":"QA-LOCK","password":self.password,"new_password":secrets.token_urlsafe(22)})
