"""Owner-scoped report recognition, shared by the web workers."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager
from hashlib import sha256
from itertools import islice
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
from prompt_templates import SUPPLIER_VERSION
import report_vision
from ai_review import AIUnavailable, MODEL
from files import MAX_ROHS_PAGES


LOG = logging.getLogger(__name__)
RETENTION = 3600
CACHE_SECONDS = 30 * 86400
CACHE_MAX_ENTRIES = 512
CACHE_MAX_RESULT_BYTES = 512 * 1024
# Bump when extraction, model response validation, or sample merging changes.
EXTRACTOR_VERSION = "2026-12-23.2"
MAX_PENDING = 64
MAX_TENANT_JOBS = 4
TENANT_HOURLY_PAGES = 800
MAX_QUEUE_BYTES = 1024**3


class QueueBusy(Exception):
    """The original may still be saved and completed manually."""

LEASE_SECONDS = 120
_drivers = {}
_guard = Lock()


def queue_path(database):
    if postgres(database):
        directory = Path(os.environ.get("ENV_ROHS_JOB_DIR", "/var/lib/env-workbench/rohs-processing"))
    else:
        directory = Path(database).with_suffix(".rohs-processing")
    return directory / "queue.sqlite"


def _original_path(store, job_id):
    return store.parent / "originals" / f"{job_id}.pdf"


def _write_original(store, job_id, raw):
    folder = store.parent / "originals"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = folder / f"{job_id}.pdf"
    tmp = folder / f".{job_id}.{secrets.token_hex(4)}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        os.replace(tmp, target)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _read_original(store, job):
    if job["original"] is not None:
        return bytes(job["original"])
    target = _original_path(store, job["id"])
    if target.is_file():
        return target.read_bytes()
    return None


def _unlink_original(store, job_id):
    try:
        _original_path(store, job_id).unlink()
    except OSError:
        pass


def _is_sqlite_busy(exc):
    return isinstance(exc, sqlite3.OperationalError) and (
        (getattr(exc, "sqlite_errorcode", 0) & 0xff) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
        or "locked" in str(exc).lower()
        or "busy" in str(exc).lower()
    )


def init_queue(database):
    _create(queue_path(database))


@contextmanager
def connection(store):
    with closing(sqlite3.connect(store, timeout=12)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            yield db


def _create(store):
    store.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with connection(store) as db:
        if db.execute("PRAGMA user_version").fetchone()[0]>=3:
            return
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
            db.execute("PRAGMA auto_vacuum=INCREMENTAL")
        # Other workers may be starting or finishing a claim while this file is first opened.
        # SQLite's journal-mode change can return BUSY without waiting on busy_timeout.
        deadline=time.monotonic()+10
        while True:
            try:
                mode=db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                if mode!="wal":
                    raise RuntimeError("无法启用报告队列 WAL")
                break
            except sqlite3.OperationalError as exc:
                if (exc.sqlite_errorcode & 0xff) not in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED) or time.monotonic()>=deadline:
                    raise
                time.sleep(.05)
        db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS jobs(
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, state TEXT NOT NULL, local TEXT NOT NULL,
                original BLOB, total INTEGER NOT NULL, stamp REAL NOT NULL, request_id TEXT,
                lease TEXT, lease_until REAL, result TEXT, prior_calls INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state,stamp);
            CREATE TABLE IF NOT EXISTS pages(
                job TEXT REFERENCES jobs(id) ON DELETE CASCADE, page INTEGER, data TEXT, error TEXT,
                unrendered INTEGER NOT NULL, calls INTEGER NOT NULL, PRIMARY KEY(job,page));
            CREATE TABLE IF NOT EXISTS recognized(
                key TEXT PRIMARY KEY, expires REAL NOT NULL, result TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS recognized_expiry ON recognized(expires);
        """)
        # Check again under the write lock. Several web workers can open the
        # existing queue at the same time during an upgrade.
        if db.execute("PRAGMA user_version").fetchone()[0]<2:
            db.execute("ALTER TABLE jobs ADD COLUMN cache_key TEXT")
            db.execute("ALTER TABLE jobs ADD COLUMN stopped_pages INTEGER NOT NULL DEFAULT 0")
            db.execute("UPDATE jobs SET cache_key=id")
            db.execute("CREATE UNIQUE INDEX current_reading ON jobs(cache_key) WHERE state<>'cancelled'")
            db.execute("PRAGMA user_version=2")
        if db.execute("PRAGMA user_version").fetchone()[0]<3:
            db.execute("ALTER TABLE jobs ADD COLUMN tenant TEXT")
            db.execute("UPDATE jobs SET tenant=owner")
            db.execute("CREATE INDEX jobs_tenant ON jobs(tenant,state)")
            db.execute("""CREATE TABLE service_turn(
                         tenant TEXT PRIMARY KEY, last_start REAL NOT NULL)""")
            db.execute("CREATE TABLE page_usage(tenant TEXT, stamp REAL, pages INTEGER)")
            db.execute("CREATE INDEX usage_expiry ON page_usage(stamp)")
            db.execute("PRAGMA user_version=3")


def _cache_key(owner, digest, kind="TEST", mode="full"):
    identity = [EXTRACTOR_VERSION,SUPPLIER_VERSION,MODEL,owner,digest,kind,mode]
    return sha256(json.dumps(identity).encode("utf-8")).hexdigest()


def complete_reading(result, kind):
    required = report_vision.ROHS_KEYS if kind=="TEST" else report_vision.ASSAYS.get(kind)
    if not required or result.get("model_status")!="EXTRACTED" or result.get("supplemental_ambiguous"):
        return False
    if any(result.get(key) for key in ("model_error","model_failed_pages","model_unrendered_pages")):
        return False
    total = result.get("page_count",0)
    pages = result.get("model_completed_pages",result.get("model_pages",[]))
    if not total or set(pages)!=set(range(1,total+1)):
        return False
    fields = ["number","issued","issuer"]
    if kind!="TEST":
        fields.append("conclusion")
    if any(not (result.get("fields",{}).get(k) or {}).get("value") for k in fields):
        return False
    samples = set(result.get("samples") or [""])
    if kind!="TEST" and len(samples)>1:
        return False
    expected = {(sample,key) for sample in samples for key in required}
    seen = set()
    for row in result.get("records",[]):
        if row.get("key") not in required:
            continue
        pair = (row.get("sample") or "",row["key"])
        if pair not in expected or pair in seen or row.get("issue") or row.get("value") in (None,""):
            return False
        seen.add(pair)
    return seen==expected


def _get_cached(db, key, digest, kind):
    row = db.execute("SELECT result FROM recognized WHERE key=? AND expires>?",(key,time.time())).fetchone()
    if row:
        try:
            result = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        if isinstance(result,dict) and result.get("source_sha")==digest and complete_reading(result,kind):
            return {**result,"recognition_cached":True,"model_call_count":0}


def _remember(db, key, result, kind):
    if not complete_reading(result,kind):
        return
    encoded=json.dumps(result,ensure_ascii=False,separators=(",",":"))
    if len(encoded.encode("utf-8"))>CACHE_MAX_RESULT_BYTES:
        return
    db.execute("INSERT OR REPLACE INTO recognized VALUES(?,?,?)",(key,time.time()+CACHE_SECONDS,encoded))
    db.execute("""DELETE FROM recognized WHERE key IN
                  (SELECT key FROM recognized ORDER BY expires DESC, key DESC LIMIT -1 OFFSET ?)""",(CACHE_MAX_ENTRIES,))


def read_automatically(database, owner, raw, kind, local):
    """Cache complete automatic supplementary readings only, before any sample selection or signing."""
    store = queue_path(database)
    digest = sha256(raw).hexdigest()
    if digest!=local["source_sha"]:
        raise ValueError("原件已变更，请重新读取。")
    if kind not in report_vision.ASSAYS:
        # Full RoHS is cached by start(); the legacy early-stop reader and MSDS
        # cannot establish whole-report sample or composition coverage.
        return report_vision.extract_automatically(raw,kind,local,legacy=kind=="TEST")
    key = _cache_key(owner,digest,kind,"supplement")
    try:
        _create(store)
        with connection(store) as db:
            _purge(db)
            cached = _get_cached(db,key,digest,kind)
        if cached:
            return cached
    except (OSError,sqlite3.Error,ValueError) as exc:
        LOG.warning("Recognition cache read unavailable (%s)",type(exc).__name__)
    result = report_vision.extract_automatically(raw,kind,local,legacy=kind=="TEST")
    if result.get("model_status")=="EXTRACTED":
        try:
            with connection(store) as db:
                _remember(db,key,result,kind)
        except (OSError,sqlite3.Error) as exc:
            LOG.warning("Recognition cache write unavailable (%s)",type(exc).__name__)
    return result


def _originals_bytes(store):
    folder = store.parent / "originals"
    if not folder.is_dir():
        return 0
    total = 0
    for entry in folder.iterdir():
        try:
            if entry.is_file():
                total += entry.stat().st_size
        except OSError:
            pass
    return total


def _reserve(db, tenant, pages, extra_bytes=0, *, store=None):
    # Serialised by the same SQLite transaction as enqueue/retry, across all workers.
    count,active=db.execute("""SELECT count(*),count(CASE WHEN tenant=? THEN 1 END)
        FROM jobs WHERE state IN ('queued','running')""",(tenant,)).fetchone()
    if count>=MAX_PENDING or active>=MAX_TENANT_JOBS or not 1<=pages<=MAX_ROHS_PAGES:
        raise QueueBusy
    if extra_bytes:
        used=db.execute("PRAGMA page_count").fetchone()[0]-db.execute("PRAGMA freelist_count").fetchone()[0]
        disk_used = _originals_bytes(store) if store is not None else 0
        if used*db.execute("PRAGMA page_size").fetchone()[0]+disk_used+extra_bytes>MAX_QUEUE_BYTES:
            raise QueueBusy
    used=db.execute("SELECT coalesce(sum(pages),0) FROM page_usage WHERE tenant=?",(tenant,)).fetchone()[0]
    if used+pages>TENANT_HOURLY_PAGES:
        raise QueueBusy
    db.execute("INSERT INTO page_usage VALUES(?,?,?)",(tenant,time.time(),pages))


def start(database, owner, raw, local, request_id, *, tenant=None):
    tenant=tenant or owner
    store = queue_path(database)
    try:
        _create(store)
    except sqlite3.OperationalError as exc:
        if _is_sqlite_busy(exc):
            raise QueueBusy from None
        raise
    digest = sha256(raw).hexdigest()
    if digest!=local["source_sha"]:
        raise ValueError("原件已变更，请重新读取。")
    cache_key = _cache_key(owner, digest)
    written_key = None
    try:
        with connection(store) as db:
            db.execute("BEGIN IMMEDIATE")
            _purge(db, store)
            cached = _get_cached(db,cache_key,digest,"TEST")
            previous=db.execute("""SELECT id,state,result FROM jobs
                                   WHERE cache_key=? AND owner=? AND state<>'cancelled'""",(cache_key,owner)).fetchone()
            if previous and previous["state"]=="done" and not cached and not complete_reading(json.loads(previous["result"]),"TEST"):
                # All pages were visited but a sample or analyte remained unreadable.
                db.execute("DELETE FROM jobs WHERE id=?",(previous["id"],))
                _unlink_original(store, previous["id"])
                previous=None
            if previous:
                key=previous["id"]
            else:
                # A cached document and an individual run have different lifetimes.
                # Never let an old tab's cancel URL target a later run.
                key=secrets.token_hex(32)
                encoded="{}" if cached else json.dumps(local,ensure_ascii=False)
                if not cached:
                    _reserve(db,tenant,local["page_count"],len(raw)+len(encoded.encode()),store=store)
                    _write_original(store, key, raw)
                    written_key = key
                db.execute("""INSERT INTO jobs(id,cache_key,owner,tenant,state,local,original,total,stamp,request_id,result)
                              VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                           (key,cache_key,owner,tenant,"done" if cached else "queued",encoded,
                            None,local["page_count"],time.time(),request_id,json.dumps(cached,ensure_ascii=False) if cached else None))
    except sqlite3.OperationalError as exc:
        if written_key:
            _unlink_original(store, written_key)
        if _is_sqlite_busy(exc):
            raise QueueBusy from None
        raise
    except Exception:
        if written_key:
            _unlink_original(store, written_key)
        raise
    wake(database)
    state = status(database, owner, key, include_result=False)
    if cached and state and state["state"]=="done":
        state["recognition_cached"]=True
        record_local_ai(database,"report_vision","cache")
    elif previous and state and state["state"] in ("partial","failed"):
        # A fresh upload explicitly requests a full read. Retry only pages still in error.
        return retry(database,owner,key,request_id)
    return state


def _purge(db, store=None):
    db.execute("DELETE FROM page_usage WHERE stamp<=?",(time.time()-3600,))
    db.execute("DELETE FROM service_turn WHERE last_start<=?",(time.time()-86400,))
    cutoff = time.time()-RETENTION
    expired_ids = [r[0] for r in db.execute(
        "SELECT id FROM jobs WHERE state IN ('done','partial','failed','cancelled') AND stamp<=?", (cutoff,))]
    if expired_ids:
        db.execute("DELETE FROM jobs WHERE state IN ('done','partial','failed','cancelled') AND stamp<=?", (cutoff,))
        if store is not None:
            for jid in expired_ids:
                _unlink_original(store, jid)
    db.execute("DELETE FROM recognized WHERE expires<=?",(time.time(),))


def _maintain_idle(store):
    # Queue housekeeping runs outside upload transactions. Give a concurrent
    # submit or claim priority and try again on a later idle pass.
    try:
        with connection(store) as db:
            db.execute("PRAGMA busy_timeout=100")
            if db.execute("SELECT 1 FROM jobs WHERE state IN ('queued','running') LIMIT 1").fetchone():
                return
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                db.execute("PRAGMA journal_mode=WAL").fetchone()
            free = db.execute("PRAGMA freelist_count").fetchone()[0]
            if free < 128:
                return
            mode = db.execute("PRAGMA auto_vacuum").fetchone()[0]
            if mode == 2:
                db.execute("PRAGMA incremental_vacuum(128)").fetchall()
            elif mode == 0 and store.stat().st_size <= 16 * 1024**2 and not db.execute("SELECT 1 FROM jobs LIMIT 1").fetchone():
                # SQLite requires a rebuild for an existing queue to adopt this mode.
                # Only do this automatically for a small, empty queue.
                db.execute("PRAGMA auto_vacuum=INCREMENTAL")
                db.execute("VACUUM")
    except sqlite3.OperationalError as exc:
        if (exc.sqlite_errorcode & 0xff) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise


def current(database, owner, digest):
    """Resume a staged PDF without reattaching a cancelled attempt."""
    return status(database,owner,_cache_key(owner,digest),include_result=False,by_document=True)


def status(database, owner, key, *, include_result=True, by_document=False):
    store = queue_path(database)
    if not store.exists():
        return None
    try:
        _create(store)
        with connection(store) as db:
            db.execute("BEGIN")
            match = "cache_key=? AND state<>'cancelled'" if by_document else "id=?"
            row = db.execute(f"""SELECT id,state,total,stamp,result,stopped_pages FROM jobs
                                 WHERE {match} AND owner=?""", (key,owner)).fetchone()
            if not row or (row["state"] in ("partial","failed","done","cancelled") and row["stamp"] <= time.time()-RETENTION):
                return None
            key = row["id"]
            terminal = row["result"] is not None
            if terminal:
                result = json.loads(row["result"])
                failed = result["model_failed_pages"]
                done = row["total"]
            elif row["state"]=="cancelled":
                done,failed = row["stopped_pages"],[]
            else:
                done = db.execute("SELECT count(*) FROM pages WHERE job=?", (key,)).fetchone()[0]
                failed = [p[0] for p in db.execute("SELECT page FROM pages WHERE job=? AND error IS NOT NULL ORDER BY page",(key,))]
    except sqlite3.OperationalError as exc:
        if _is_sqlite_busy(exc):
            raise QueueBusy from None
        raise
    return dict(id=key, state=row["state"], pages_done=done, pages_total=row["total"], failed_pages=failed,
                **({"result":result} if terminal and include_result else {}))


def cancel(database, owner, key):
    """Drop temporary inputs and revoke the lease. In-flight replies can no longer be committed."""
    store = queue_path(database)
    if not store.is_file():
        return None
    try:
        _create(store)
        with connection(store) as db:
            db.execute("BEGIN IMMEDIATE")
            stopped=db.execute("""UPDATE jobs SET state='cancelled', original=NULL, local='{}',
                    stopped_pages=(SELECT count(*) FROM pages WHERE job=jobs.id),
                    lease=NULL, lease_until=NULL, stamp=? WHERE id=? AND owner=? AND state IN ('queued','running')""",
                    (time.time(),key,owner)).rowcount
            if stopped:
                db.execute("DELETE FROM pages WHERE job=?",(key,))
                _unlink_original(store, key)
    except sqlite3.OperationalError as exc:
        if _is_sqlite_busy(exc):
            raise QueueBusy from None
        raise
    return status(database,owner,key)


def retry(database, owner, key, request_id):
    store = queue_path(database)
    if not store.exists():
        return None
    try:
        _create(store)  # Also upgrades a queue opened before the recognition cache existed.
        with connection(store) as db:
            db.execute("BEGIN IMMEDIATE")
            _purge(db, store)
            row = db.execute("SELECT state,tenant,total FROM jobs WHERE id=? AND owner=?", (key,owner)).fetchone()
            if not row:
                return None
            if row["state"] in ("partial","failed"):
                remaining=db.execute("SELECT count(*) FROM pages WHERE job=? AND error IS NOT NULL",(key,)).fetchone()[0]
                _reserve(db,row["tenant"] or owner,remaining or row["total"],store=store)
                failed_calls = db.execute("SELECT sum(calls) FROM pages WHERE job=? AND error IS NOT NULL",(key,)).fetchone()[0] or 0
                db.execute("DELETE FROM pages WHERE job=? AND error IS NOT NULL", (key,))
                db.execute("""UPDATE jobs SET result=NULL,state='queued',stamp=?,request_id=?,prior_calls=prior_calls+?
                              WHERE id=?""",(time.time(),request_id,failed_calls,key))
    except sqlite3.OperationalError as exc:
        if _is_sqlite_busy(exc):
            raise QueueBusy from None
        raise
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


def _claim(db, store=None):
    now = time.time()
    db.execute("BEGIN IMMEDIATE")
    _purge(db, store)
    job = db.execute("""SELECT j.id,j.cache_key,j.original,j.local,j.total,j.request_id,j.prior_calls,
                        coalesce(j.tenant,j.owner) AS group_id FROM jobs j
                        LEFT JOIN service_turn t ON t.tenant=coalesce(j.tenant,j.owner)
                        WHERE (j.state='queued' OR (j.state='running' AND coalesce(j.lease_until,0)<=?))
                        AND NOT EXISTS(SELECT 1 FROM jobs r WHERE r.state='running'
                            AND r.tenant=coalesce(j.tenant,j.owner) AND r.lease_until>?)
                        ORDER BY coalesce(t.last_start,0),j.stamp,j.id LIMIT 1""",(now,now)).fetchone()
    if not job:
        return None
    lease = secrets.token_hex(16)
    db.execute("INSERT OR REPLACE INTO service_turn VALUES(?,?)",(job["group_id"],now))
    db.execute("UPDATE jobs SET state='running',lease=?,lease_until=? WHERE id=?",(lease,now+LEASE_SECONDS,job["id"]))
    return job,lease


def _renew(store, key, lease):
    with connection(store) as db:
        return db.execute("UPDATE jobs SET lease_until=? WHERE id=? AND lease=?",
                          (time.time()+LEASE_SECONDS,key,lease)).rowcount


def _read_page(database, store, job, lease, page, raw_bytes):
    key = job["id"]
    if not _renew(store,key,lease):
        return False
    data, error, unrendered = None,None,False
    with capture_ai_calls(database, linked_request_id=job["request_id"]) as activity:
        try:
            try:
                answer = report_vision.extract_vision(raw_bytes,"TEST",page,automatic=True)
            except AIUnavailable:
                transient = (activity.get("last_outcome") in ("TIMEOUT","NETWORK_ERROR","RATE_LIMITED","INVALID_RESPONSE")
                             or (activity.get("last_http_status") or 0)>=500)
                if not transient:
                    raise
                time.sleep(2)
                if not _renew(store,key,lease):
                    return False
                answer = report_vision.extract_vision(raw_bytes,"TEST",page,automatic=True)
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
            return False
        db.execute("INSERT INTO pages VALUES(?,?,?,?,?,?)",
                   (key,page,data,error,int(unrendered),activity["calls"]))
    return True


def _read(database, store, job, lease):
    key = job["id"]
    if not _renew(store, key, lease):
        return
    raw_bytes = _read_original(store, job)
    with connection(store) as db:
        completed = {r[0] for r in db.execute("SELECT page FROM pages WHERE job=?",(key,))}
    remaining = (page for page in range(1,job["total"]+1) if page not in completed)
    # Refill each slot as soon as it is free, without waiting for a slower sibling page.
    # Each task checks the lease before sending a page and before saving its result.
    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = set()
        while True:
            pending.update(workers.submit(_read_page,database,store,job,lease,page,raw_bytes)
                           for page in islice(remaining, 2-len(pending)))
            if not pending:
                break
            finished,pending=wait(pending,return_when=FIRST_COMPLETED)
            if not all(future.result() for future in finished):
                return
    with connection(store) as db:
        if not db.execute("SELECT 1 FROM jobs WHERE id=? AND lease=?",(key,lease)).fetchone():
            return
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
            _remember(db,job["cache_key"],result,"TEST")
            db.execute("DELETE FROM pages WHERE job=?",(key,))
            _unlink_original(store, key)


def _drain(database,store,signal):
    try:
        _create(store)
        while store.is_file():
            try:
                with connection(store) as db:
                    claim = _claim(db, store)
                if claim:
                    _read(database,store,*claim)
                    continue
                _maintain_idle(store)
            except Exception as exc:
                LOG.warning("RoHS queue processing interrupted (%s)",type(exc).__name__)
            signal.wait(2)
            signal.clear()
    finally:
        with _guard:
            _drivers.pop(store,None)
