"""Isolated IAM employee permission changes, rendered in a real browser."""
import logging
import os
import secrets
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path

from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from app import account, app_for
from core import connect
from test_workflows import sign_in_fixture


def main():
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory(prefix="gpm-employee-permissions-") as folder:
        tmp = Path(folder)
        os.environ.pop("ENV_DATABASE_URL", None)
        os.environ.update(ENV_AUTH_MODE="iam_supplier", ENV_HTTPS="0", ENV_IAM_ADMIN_NAMES="",
                          ENV_SECRET_FILE=str(tmp/"secret"), ENV_ATTACHMENT_DIR=str(tmp/"attachments"))
        dbpath = str(tmp/"isolated.db")
        app = app_for(dbpath)
        if os.getenv("GPM_TEST_STATIC"):
            app.static_folder = str(Path(os.environ["GPM_TEST_STATIC"]).resolve())
        else:
            frontend = ROOT/"frontend"
            app.static_folder = str(tmp/"static")
            subprocess.run(["node", str(frontend/"node_modules/vite/bin/vite.js"), "build",
                            "--outDir", app.static_folder], cwd=frontend, check=True)
        # Synthetic employees only. The existing 13 grants must survive both changes.
        owners = [f"iam:qa-owner-{i:02}" for i in range(13)]
        employee = "iam:qa-employee"
        with closing(connect(dbpath)) as db, db:
            db.execute("update iam_directory_checkpoint set last_sync_at='2026-12-15' where singleton=1")
            for name in [employee, *owners]:
                account(db, name, secrets.token_urlsafe(24), "reviewer")
                db.execute("insert into iam_directory_account(account_no,display_name,status) values (?,?,1)",
                           (name[4:], "测试员工" if name==employee else "测试管理员"+name[-2:]))
            db.executemany("insert into employee_administrator(account_name) values(?)", [(n,) for n in owners])
            db.execute("""insert into supplier_master(code,name,source,address,synced_at,active)
                          values('530001','测试未开通供应商','ERP','','',1)""")
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for phase in ("grant","revoke","verify"):
                env = dict(os.environ, TEST_URL=f"http://127.0.0.1:{server.server_port}/", PHASE=phase)
                # A permission change revokes the employee's previous session.
                for key,name in (("OPERATOR",owners[0]),("EMPLOYEE",employee)):
                    client = app.test_client()
                    sign_in_fixture(client, dbpath, name)
                    env[key] = client.get_cookie("session").value
                subprocess.run(["node",str(Path(__file__).with_suffix(".cjs"))], env=env, cwd=tmp, check=True)
                with closing(connect(dbpath)) as db:
                    actual = {r["account_name"] for r in db.execute("select account_name from employee_administrator")}
                    assert actual == set(owners) | ({employee} if phase=="grant" else set()), phase
                    assert not db.execute("select 1 from account where supplier='530001'").fetchone()
            print("Verified employee and administrator navigation, grants, revocation, supplier controls and 13 unchanged grants.")
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


if __name__=="__main__":
    main()
