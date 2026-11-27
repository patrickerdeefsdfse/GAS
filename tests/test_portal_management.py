"""Supplier portal provisioning keeps shared access separate from internal accounts."""
import hashlib
import json
import secrets
import sys
from contextlib import closing
from unittest.mock import patch

from test_workflows import DatabaseCase
from app import account
from core import Problem, connect, initialize, one
from manage import configure_supplier_portal, main, update_account


class PortalManagementTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)

    def verify_password(self, row, password):
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes(row["salt"]), 310000)
        self.assertEqual(bytes(row["digest"]), digest)

    def test_six_character_password_is_scoped_to_supplier_portal(self):
        with closing(connect(self.database)) as db, db:
            account(db, "shared", "123456", "supplier_portal")
            self.verify_password(one(db,"select * from account where name=?","shared"), "123456")
            with self.assertRaises(Problem):
                account(db, "short-internal", "123456", "reviewer")
            with self.assertRaises(Problem):
                account(db, "bound-portal", "123456", "supplier_portal", "V-1")
            with self.assertRaises(Problem):
                account(db, "too-short", "12345", "supplier_portal")

    def test_reconfigure_existing_account_revokes_old_sessions_and_records_no_secret(self):
        with closing(connect(self.database)) as db, db:
            account(db, "admin", secrets.token_urlsafe(18), "reviewer")
            db.execute("update account set enabled=0,credential_version=5 where name=?", ("admin",))
            configure_supplier_portal(db,"admin","123456")
            row = one(db,"select * from account where name=?","admin")
            self.assertEqual((row["role"],row["supplier"],row["enabled"],row["credential_version"]),
                             ("supplier_portal","",1,6))
            self.verify_password(row,"123456")
            record = one(db,"select detail from audit where action=?","configure-supplier-portal")
            self.assertEqual(json.loads(record["detail"]), {"name":"admin","role":"supplier_portal"})
            self.assertNotIn("123456",record["detail"])

    def test_portal_reset_keeps_short_password_policy_and_increments_version(self):
        with closing(connect(self.database)) as db, db:
            configure_supplier_portal(db,"shared","123456")
            update_account(db,"shared","set-password","654321")
            row = one(db,"select * from account where name=?","shared")
            self.assertEqual(row["credential_version"],2)
            self.verify_password(row,"654321")

    def test_cli_default_configures_admin_portal(self):
        with patch.dict("os.environ", {"ENV_DATABASE_URL":str(self.database)}), \
                patch.object(sys,"argv",["manage.py","configure-supplier-portal"]), \
                patch("manage.new_password",return_value="123456") as prompt:
            main()
        prompt.assert_called_once_with(minimum=6)
        with closing(connect(self.database)) as db:
            row = one(db,"select * from account where name=?","admin")
            self.assertEqual((row["role"],row["supplier"]),("supplier_portal",""))
            self.assertEqual(one(db,"select count(*) as n from iam_login_state")["n"],0)
