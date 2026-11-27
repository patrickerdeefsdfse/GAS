"""Short-lived, owner-scoped RoHS recognition jobs shared by the web workers."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import secrets
import sqlite3
from threading import Event, Lock, Thread
import time

from database import postgres
from monitoring import capture_ai_calls, record_local_ai
import report_vision
from ai_review import AIUnavailable


LOG = logging.getLogger(__name__)
RETENTION = 3600
LEASE_SECONDS = 120
_drivers = {}
_guard = Lock()


def queue_path(database):
    if postgres(database):
        directory = Path(os.environ.get("ENV_ROHS_JOB_DIR", "/var/lib/env-workbench/rohs-processing"))
    else:
        directory = Path(database).with_suffix(".rohs-processing")
    return directory / "queue.sqlite"


@contextmanager
def connection(store):
    with closing(sqlite3.connect(store, timeout=12)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        with db:
            yield db


def _create(store):
    store.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with connection(store) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, state TEXT NOT NULL, local TEXT NOT NULL,
                original BLOB, total INTEGER NOT NULL, stamp REAL NOT NULL, request_id TEXT,
                lease TEXT, lease_until REAL, result TEXT, prior_calls INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state,stamp);
            CREATE TABLE IF NOT EXISTS pages(
                job TEXT REFERENCES jobs(id) ON DELETE CASCADE, page INTEGER, data TEXT, error TEXT,
                unrendered INTEGER NOT NULL, calls INTEGER NOT NULL, PRIMARY KEY(job,page));
        """)


def job_id(owner, digest):
    # A new upload must not reuse a result produced before printed group rows
    # were distinguished from individual congeners on continuation pages.
    return sha256(("rohs-group-rows-v2:" + owner + ":" + digest).encode("ascii")).hexdigest()


def start(database, owner, raw, local, request_id):
    store = queue_path(database)
    _create(store)
    key = job_id(owner, local["source_sha"])
    with connection(store) as db:
        _purge(db)
        db.execute("""INSERT INTO jobs(id,owner,state,local,original,total,stamp,request_id)
                      VALUES (?,?,'queued',?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
                   (key, owner, json.dumps(local,ensure_ascii=False), raw, local["page_count"], time.time(), request_id))
    wake(database)
    return status(database, owner, key, include_result=False)


def _purge(db):
    db.execute("DELETE FROM jobs WHERE state IN ('done','partial','failed') AND stamp<=?", (time.time()-RETENTION,))


def status(database, owner, key, *, include_result=True):
    store = queue_path(database)
    if not store.exists():
        return None
    with connection(store) as db:
        db.execute("BEGIN")
        row = db.execute("""SELECT state,total,stamp,result FROM jobs WHERE id=? AND owner=?""", (key,owner)).fetchone()
        if not row or (row["state"] in ("partial","failed","done") and row["stamp"] <= time.time()-RETENTION):
            return None
        terminal = row["result"] is not None
        if terminal:
            result = json.loads(row["result"])
            failed = result["model_failed_pages"]
            done = row["total"]
        else:
            done = db.execute("SELECT count(*) FROM pages WHERE job=?", (key,)).fetchone()[0]
            failed = [p[0] for p in db.execute("SELECT page FROM pages WHERE job=? AND error IS NOT NULL ORDER BY page",(key,))]
    return dict(id=key, state=row["state"], pages_done=done, pages_total=row["total"], failed_pages=failed,
                **({"result":result} if terminal and include_result else {}))


def retry(database, owner, key, request_id):
    store = queue_path(database)
    if not store.exists():
        return None
    with connection(store) as db:
        db.execute("BEGIN IMMEDIATE")
        _purge(db)
        row = db.execute("SELECT state FROM jobs WHERE id=? AND owner=?", (key,owner)).fetchone()
        if not row:
            return None
        if row["state"] in ("partial","failed"):
            failed_calls = db.execute("SELECT sum(calls) FROM pages WHERE job=? AND error IS NOT NULL",(key,)).fetchone()[0] or 0
            db.execute("DELETE FROM pages WHERE job=? AND error IS NOT NULL", (key,))
            db.execute("""UPDATE jobs SET result=NULL,state='queued',stamp=?,request_id=?,prior_calls=prior_calls+?
                          WHERE id=?""",(time.time(),request_id,failed_calls,key))
    wake(database)
    return status(database,owner,key)


def wake(database):
    store = queue_path(database)
    if not store.is_file():
        return
    with _guard:
        if store in _drivers:
            _drivers[store].set()
            return
        signal = Event()
        _drivers[store] = signal
        Thread(target=_drain,args=(database,store,signal),name="rohs-page-reader",daemon=True).start()


def _claim(db):
    now = time.time()
    db.execute("BEGIN IMMEDIATE")
    _purge(db)
    job = db.execute("""SELECT id,original,local,total,request_id,prior_calls FROM jobs WHERE state='queued' OR
                        (state='running' AND lease_until<=?) ORDER BY stamp LIMIT 1""",(now,)).fetchone()
    if not job:
        return None
    lease = secrets.token_hex(16)
    db.execute("UPDATE jobs SET state='running',lease=?,lease_until=? WHERE id=?",(lease,now+LEASE_SECONDS,job["id"]))
    return job,lease


def _read(database, store, job, lease):
    key = job["id"]
    with connection(store) as db:
        completed = {r[0] for r in db.execute("SELECT page FROM pages WHERE job=?",(key,))}
    for page in range(1,job["total"]+1):
        if page in completed:
            continue
        with connection(store) as db:
            if not db.execute("UPDATE jobs SET lease_until=? WHERE id=? AND lease=?",
                              (time.time()+LEASE_SECONDS,key,lease)).rowcount:
                return
        data, error, unrendered = None,None,False
        with capture_ai_calls(database, linked_request_id=job["request_id"]) as activity:
            try:
                try:
                    answer = report_vision.extract_vision(job["original"],"TEST",page,automatic=True)
                except AIUnavailable:
                    transient = (activity.get("last_outcome") in ("TIMEOUT","NETWORK_ERROR","RATE_LIMITED","INVALID_RESPONSE")
                                 or (activity.get("last_http_status") or 0)>=500)
                    if not transient:
                        raise
                    time.sleep(2)
                    answer = report_vision.extract_vision(job["original"],"TEST",page,automatic=True)
                data = json.dumps(answer,ensure_ascii=False)
            except report_vision.RenderError as exc:
                error,unrendered = str(exc),True
            except (AIUnavailable,ValueError) as exc:
                error = str(exc)
            except Exception as exc:
                LOG.warning("RoHS page processing failed (%s)",type(exc).__name__)
                error = "本页处理未完成，请重试。"
        if error and not activity["calls"]:
            record_local_ai(database,"report_vision","not_sent")
        with connection(store) as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM jobs WHERE id=? AND lease=?",(key,lease)).fetchone():
                return
            db.execute("INSERT INTO pages VALUES(?,?,?,?,?,?)",
                       (key,page,data,error,int(unrendered),activity["calls"]))
    with connection(store) as db:
        pages = db.execute("SELECT * FROM pages WHERE job=? ORDER BY page",(key,)).fetchall()
    results = {p["page"]:json.loads(p["data"]) for p in pages if p["data"] is not None}
    errors = {p["page"]:p["error"] for p in pages if p["error"] is not None}
    result = report_vision.summarize_rohs_pages(json.loads(job["local"]),results,errors,
                            unrendered=[p["page"] for p in pages if p["unrendered"]])
    result["model_call_count"] = job["prior_calls"] + sum(p["calls"] for p in pages)
    state = ("partial" if results else "failed") if errors else "done"
    with connection(store) as db:
        updated = db.execute("""UPDATE jobs SET state=?,lease=NULL,lease_until=NULL,stamp=?,result=?,
                                original=CASE WHEN ?='done' THEN NULL ELSE original END WHERE id=? AND lease=?""",
                             (state,time.time(),json.dumps(result,ensure_ascii=False),state,key,lease)).rowcount
        if updated and state=="done":
            db.execute("DELETE FROM pages WHERE job=?",(key,))


def _drain(database,store,signal):
    try:
        while store.is_file():
            try:
                with connection(store) as db:
                    claim = _claim(db)
                if claim:
                    _read(database,store,*claim)
                    continue
            except Exception as exc:
                LOG.warning("RoHS queue processing interrupted (%s)",type(exc).__name__)
            signal.wait(30)
            signal.clear()
    finally:
        with _guard:
            _drivers.pop(store,None)
