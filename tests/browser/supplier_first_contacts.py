"""Build the UI and exercise first-use contact setup in an isolated local database.

Requires Node, an installed Playwright browser, and the frontend npm dependencies.
Set GPM_BROWSER_EXECUTABLE to use an existing Chromium/Edge installation.
Set NODE_PATH if Playwright is installed separately.
"""
import json
import logging
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from app import account, app_for
from communications import SUPPLIER_ROLES
from database import connect
from test_workflows import HEADERS, sign_in_fixture


def seed(app, database, scenario, role_count):
    supplier = f"QA-FIRST-{scenario}"
    username = f"qa-contact-{scenario}"
    with closing(connect(database)) as db, db:
        db.execute("insert into supplier_master(code,name,address,source,synced_at) values(?,?,?,?,?)",
                   (supplier, supplier, "", "QA", ""))
        account(db, username, secrets.token_urlsafe(28), "supplier", supplier)
        db.execute("""insert into supplier_password_policy(name,changed_at,first_contacts) values(?,?,1)
                      on conflict(name) do update set first_contacts=1""", (username, int(time.time())))
    client = app.test_client()
    sign_in_fixture(client, database, username, "local")
    for index, role in enumerate(SUPPLIER_ROLES[:role_count]):
        response = client.post("/api/supplier/role-contact", json={
            "role": role, "name": f"QA Contact {index}", "phone": "555-0137",
            "email": f"test-{index}@example.invalid",
        }, headers=HEADERS)
        assert response.status_code == 200, response.status_code
    return client.get_cookie("session").value


def main():
    with tempfile.TemporaryDirectory(prefix="gpm-first-contact-ui-") as temporary:
        directory = Path(temporary)
        database = directory / "business.db"
        os.environ.update(ENV_AUTH_MODE="local", ENV_HTTPS="0", ENV_ATTACHMENT_DIR=str(directory / "files"))
        os.environ.pop("ENV_DATABASE_URL", None)
        frontend = ROOT / "frontend"
        static = directory / "static"
        subprocess.run(["node", str(frontend / "node_modules/vite/bin/vite.js"), "build",
                        "--outDir", str(static)], cwd=frontend, check=True)
        app = app_for(database)
        app.static_folder = str(static)
        sessions = {name: seed(app, database, name, count)
                    for name, count in (("desktop", 0), ("mobile", 2), ("home", 3))}
        with closing(connect(database)) as db, db:
            revision = datetime.now(timezone.utc).isoformat()
            db.execute("insert into announcement values(1,?,?,?,?,?)",
                       ("QA notice", "Synthetic published notice", "QA staff", revision, revision))
            for scenario in ("desktop", "mobile"):
                db.execute("insert into announcement_receipt values(1,?,?)",
                           (f"qa-contact-{scenario}", revision))
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                child_env = {**os.environ, "GPM_TEST_ORIGIN": f"http://127.0.0.1:{server.server_port}",
                             "GPM_TEST_SESSIONS": json.dumps(sessions)}
                subprocess.run(["node", str(Path(__file__).with_suffix(".cjs"))], env=child_env,
                               timeout=120, check=True)
            finally:
                server.shutdown()
                worker.join()
        with closing(connect(database)) as db:
            assert db.execute("select count(*) from contact_confirmation_event").fetchone()[0] == 3
            assert db.execute("select count(*) from supplier_role_contact").fetchone()[0] == 9


if __name__ == "__main__":
    main()
