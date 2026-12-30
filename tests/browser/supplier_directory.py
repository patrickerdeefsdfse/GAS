"""Isolated supplier directory export in a real browser. Requires Playwright for Node."""
import json
import logging
import os
import secrets
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path

from openpyxl import load_workbook
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from app import app_for, account
from core import connect
from test_workflows import sign_in_fixture


def main():
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    with tempfile.TemporaryDirectory(prefix="gpm-supplier-export-") as folder:
        tmp = Path(folder)
        os.environ.pop("ENV_DATABASE_URL", None)
        os.environ.update(ENV_AUTH_MODE="iam_supplier", ENV_HTTPS="0",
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
        with closing(connect(dbpath)) as db, db:
            from mineral_iqc import _today
            from supplier_onboarding import prepare, store_initial
            store_initial(db,prepare(db,[dict(code="010008", name="体验电子 010008", row=2, person="甲；乙",
                          phone="02112345678", email="check@example.invalid")],"a"*64),"fixture")
            db.execute("""insert into mineral_iqc_unmatched(day,supplier,supplier_name,factory,reason,synced_at)
                         values(?,'530014','模拟缺档厂商','原厂','供应商无唯一匹配','')""",(_today().isoformat(),))
            db.execute("""insert into supplier_directory_review(supplier,supplier_name,batch,reason)
                         values('010001','体验电子 010001','old','近两年无送检记录')""")
            # IAM staff have review rights. Use a separate read-only service identity for reader checks.
            users={"reviewer":"iam:qa-reviewer","reader":"qa-reader","admin":"iam:qa-admin"}
            for role,user in users.items():
                account(db,user,secrets.token_urlsafe(24),"reviewer" if role=="admin" else role)
            db.execute("insert into employee_administrator(account_name) values('iam:qa-admin')")
            for i in range(42):
                code=f"01{i:04}"
                db.execute("insert into supplier_master(code,name,source,address,synced_at,active) values(?,?,'ERP',?,?,?)",
                           (code, "=2+2" if i==0 else "体验电子 "+code, "城市 "+code, "2026-12-11T18:06:25Z", int(i!=8)))
                if i not in (2,4):
                    db.execute("insert into account(name,role,supplier,salt,digest,enabled) values(?,'supplier',?,?,?,?)",
                               (code,code,b"salt",b"unusable",int(i!=6)))
                db.execute("insert into contact(supplier,name,email,job) values (?,?,?,'品质')",
                           (code,"小李" if i%2==0 else "小王","qa@example.invalid"))
            db.execute("insert into supplier_contact_check values ('010000','2026-12-12')")
            db.execute("insert into supplier_login_device values('test','010041','2026-10-01T16:00:00+00:00','192.0.2.1','Test')")
            for code in ("001122","310001","900001"):
                db.execute("insert into supplier_master(code,name,source,address,synced_at,active) values(?,'示例','ERP','','',1)",(code,))
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            env=dict(os.environ,TEST_URL=f"http://127.0.0.1:{server.server_port}/")
            for role,user in users.items():
                client=app.test_client()
                sign_in_fixture(client,dbpath,user)
                env[role.upper()]=client.get_cookie("session").value
            subprocess.run(["node",str(Path(__file__).with_suffix(".cjs"))],env=env,cwd=tmp,check=True)
            expected=json.loads((tmp/"expected.json").read_text("utf-8"))
            for name,count in [("all",45),("inactive",1),("logged",1),("filtered",5)]:
                sheet=load_workbook(tmp/(name+".xlsx"))["供应商管理"]
                actual=[list(row) for row in sheet.values]
                assert len(actual)==count+1, (name,len(actual))
                assert actual==expected[name], next(((a,e) for a,e in zip(actual,expected[name]) if a!=e),name)
                assert all(cell.data_type=="s" for row in sheet for cell in row)
            print("Verified 45 suppliers, 3 pages, 4 matching exports, structured filters and reader/reviewer/admin access.")
        finally:
            server.shutdown()
            thread.join()


if __name__=="__main__":
    main()
