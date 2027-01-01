"""Small DB-API boundary shared by PostgreSQL deployment and local SQLite fixtures."""
import atexit
from collections import OrderedDict, deque
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

SEQUENCES = {"task", "contact", "exception_grant", "evidence", "link", "link_history", "assessment", "notice", "audit",
             "request_log", "announcement", "survey_batch", "company_contact_directory", "ai_provider_call",
             "erp_legacy_message"}

_POOLS_LOCK = threading.Lock()
_POOLS = OrderedDict()
_MAX_POOLED_URLS = 4
_POOL_IDLE_SECONDS = 300.0
_POOL_PING_SECONDS = 30.0


def _pool_limit():
    raw = os.environ.get("ENV_DB_POOL_SIZE", "8").strip()
    try:
        return max(0, min(32, int(raw)))
    except ValueError:
        return 8


def _discard_connection(connection):
    try:
        if not connection.closed:
            connection.close()
    except Exception:
        pass


def close_pools(url=None):
    """Close idle pooled PostgreSQL connections belonging to the current process."""
    pid = os.getpid()
    to_close = []
    with _POOLS_LOCK:
        keys = [(pid, str(url))] if url is not None else [k for k in _POOLS if k[0] == pid]
        for key in keys:
            bucket = _POOLS.pop(key, None)
            if bucket:
                to_close.extend(conn for conn, _ in bucket)
    for conn in to_close:
        _discard_connection(conn)


atexit.register(close_pools)


class Record(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class Result:
    def __init__(self, cursor, inserted=False):
        self.cursor = cursor
        self._columns = None
        self.rowcount = cursor.rowcount
        row = cursor.fetchone() if inserted else None
        self.lastrowid = row[0] if row else None
        if inserted or cursor.description is None:
            cursor.close()

    def fetchone(self):
        if self.cursor.closed:
            return None
        row = self.cursor.fetchone()
        if row is None:
            self.cursor.close()
            return None
        # Psycopg builds column objects for every description access. A Result
        # wraps one statement, so a single set of names covers the entire list.
        if self._columns is None:
            self._columns = tuple(c.name for c in self.cursor.description)
        return Record(zip(self._columns, row))

    def __iter__(self):
        try:
            while (row := self.fetchone()) is not None:
                yield row
        finally:
            if not self.cursor.closed:
                self.cursor.close()


class Postgres:
    def __init__(self, url, timeout=None):
        self.url = url
        self._pooled = _pool_limit() > 0
        self.connection = self._checkout(url, timeout)

    @staticmethod
    def _checkout(url, timeout):
        import psycopg
        from psycopg.pq import TransactionStatus

        limit = _pool_limit()
        if limit > 0:
            key = (os.getpid(), url)
            now = time.monotonic()
            while True:
                with _POOLS_LOCK:
                    bucket = _POOLS.get(key)
                    if bucket:
                        _POOLS.move_to_end(key)
                        conn, returned_at = bucket.pop()
                    else:
                        conn = returned_at = None
                if conn is None:
                    break
                if conn.closed or conn.broken or now - returned_at > _POOL_IDLE_SECONDS:
                    _discard_connection(conn)
                    continue
                try:
                    if conn.info.transaction_status != TransactionStatus.IDLE:
                        conn.rollback()
                    if now - returned_at > _POOL_PING_SECONDS:
                        conn.execute("SELECT 1")
                        conn.rollback()
                    return conn
                except Exception:
                    _discard_connection(conn)
        conn = psycopg.connect(url, autocommit=True,
                               **({"connect_timeout": max(1, int(timeout))} if timeout is not None else {}))
        try:
            # The task list's joins trigger costly LLVM compilation even for a single row.
            conn.execute("SET jit = off").close()
            conn.autocommit = False
            return conn
        except Exception:
            conn.close()
            raise

    def execute(self, sql, parameters=()):
        if sql.strip().lower() == "begin immediate":
            sql = "SELECT pg_advisory_xact_lock(27621117)"
        elif sql.strip().lower() == "begin":
            # psycopg opens the transaction before sending its first statement.
            sql = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        # Application SQL uses positional parameters and never contains literal question marks.
        sql = sql.replace("?", "%s")
        match = re.match(r"\s*insert\s+into\s+(\w+)", sql, re.I)
        inserted = bool(match and match[1].lower() in SEQUENCES and "returning" not in sql.lower())
        if inserted:
            sql = sql.rstrip().rstrip(";") + " RETURNING id"
        cursor = self.connection.cursor()
        cursor.execute(sql, tuple(parameters) if parameters else None)
        return Result(cursor, inserted)

    def executemany(self, sql, records):
        with self.connection.cursor() as cursor:
            cursor.executemany(sql.replace("?", "%s"), records)

    def commit(self):
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    def close(self):
        conn = self.connection
        if conn is None:
            return
        self.connection = None
        limit = _pool_limit() if self._pooled else 0
        if limit <= 0 or conn.closed or conn.broken:
            _discard_connection(conn)
            return
        from psycopg.pq import TransactionStatus
        try:
            if conn.info.transaction_status != TransactionStatus.IDLE:
                conn.rollback()
            if conn.closed or conn.broken or conn.info.transaction_status != TransactionStatus.IDLE:
                _discard_connection(conn)
                return
        except Exception:
            _discard_connection(conn)
            return
        key = (os.getpid(), self.url)
        evicted = []
        with _POOLS_LOCK:
            bucket = _POOLS.get(key)
            if bucket is None:
                bucket = deque()
                _POOLS[key] = bucket
            else:
                _POOLS.move_to_end(key)
            if len(bucket) < limit:
                bucket.append((conn, time.monotonic()))
                conn = None
            while len(_POOLS) > _MAX_POOLED_URLS:
                _, stale = _POOLS.popitem(last=False)
                evicted.extend(item for item, _ in stale)
        if conn is not None:
            _discard_connection(conn)
        for stale_conn in evicted:
            _discard_connection(stale_conn)

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        self.rollback() if error else self.commit()


def postgres(path):
    return str(path).startswith(("postgres://", "postgresql://"))


def connect(path, timeout=None):
    if postgres(path):
        return Postgres(str(path), timeout=timeout)
    db = sqlite3.connect(path, timeout=12 if timeout is None else timeout)
    db.row_factory = sqlite3.Row
    db.create_function("regexp", 2, lambda pattern, value: bool(re.search(pattern, value or "")),
                       deterministic=True)
    db.execute("pragma foreign_keys=on")
    return db


def add_columns(db, is_postgres, changes):
    for table, columns in changes.items():
        existing = set() if is_postgres else {row["name"] for row in db.execute(f"pragma table_info({table})")}
        for column, definition in columns.items():
            if column not in existing:
                clause = "if not exists " if is_postgres else ""
                db.execute(f"alter table {table} add column {clause}{column} {definition}")


def migrate_contact_mailboxes(db, is_postgres):
    """Keep each contact's ID and opt-in while allowing colleagues to share one mailbox."""
    if is_postgres:
        db.execute("""create unique index if not exists contact_person_mailbox
                      on contact(supplier,lower(trim(email)),trim(name),trim(phone))""")
        db.execute("alter table contact drop constraint if exists contact_supplier_email_key")
    elif any([field["name"] for field in db.execute("select name from pragma_index_info(?) order by seqno",
                                                   (idx["name"],))]==["supplier","email"]
             for idx in db.execute("pragma index_list(contact)") if idx["unique"]):
        # SQLite cannot drop an inline UNIQUE. Preserve the dependent table across the rebuild.
        db.execute("create temp table keep_contact_prefs as select * from contact_preference")
        db.execute("create table contact_new(id integer primary key,supplier text,name text,job text,email text,phone text)")
        db.execute("insert into contact_new select id,supplier,name,job,email,phone from contact")
        db.execute("drop table contact")
        db.execute("alter table contact_new rename to contact")
        db.execute("""create unique index contact_person_mailbox
                      on contact(supplier,lower(trim(email)),trim(name),trim(phone))""")
        db.execute("insert into contact_preference select * from keep_contact_prefs")
        db.execute("drop table keep_contact_prefs")
    db.execute("insert into workbench_migration(name) values('contact_person_mailbox_v1')")


def migrate(db, is_postgres):
    from history import backfill_history, backfill_task_dates
    account_migration = "account_version_material_history_v1"
    task_migration = "task_issued_v1"
    monitor_migration = "request_log_peer_v1"
    applied = {row["name"] for row in db.execute("select name from workbench_migration")}
    if "contact_person_mailbox_v1" not in applied:
        migrate_contact_mailboxes(db, is_postgres)
    if "mineral_empty_declaration_v1" not in applied:
        add_columns(db,is_postgres,{"mineral_file":{"declared_empty":"INTEGER NOT NULL DEFAULT 0"}})
        db.execute("insert into workbench_migration(name) values('mineral_empty_declaration_v1')")
    if "mineral_removal_plan_v1" not in applied:
        add_columns(db,is_postgres,{"mineral_file":{
            name:"TEXT NOT NULL DEFAULT ''" for name in ("removal_plan","submitted_plan","plan_scope")}})
        db.execute("insert into workbench_migration(name) values('mineral_removal_plan_v1')")
    if "mineral_plan_dates_v1" not in applied:
        add_columns(db,is_postgres,{"mineral_file":{
            name:"TEXT NOT NULL DEFAULT ''" for name in ("plan_due","submitted_due")}})
        db.execute("insert into workbench_migration(name) values('mineral_plan_dates_v1')")
    if "mineral_submitted_reports_v1" not in applied:
        add_columns(db,is_postgres,{"mineral_file":{"submitted":"INTEGER NOT NULL DEFAULT 0",
            "replaces":"TEXT NOT NULL DEFAULT ''","retired_at":"TEXT NOT NULL DEFAULT ''"}})
        db.execute("""update mineral_file set submitted=1 where active=1 and submitted=0 and replaces=''
            and kind in ('CMRT','EMRT') and exists (select 1 from mineral_task t where t.id=mineral_file.task
                and (t.state in ('SUBMITTED','COMPLETE') or (t.state='REMEDIATION' and exists (
                     select 1 from mineral_event e where e.task=t.id
                     and e.action in ('供应商送审','整改资料复验后送审') and e.at>mineral_file.created))))""")
        db.execute("create index if not exists mineral_file_submitted on mineral_file(task,factory,kind) where submitted=1")
        db.execute("insert into workbench_migration(name) values('mineral_submitted_reports_v1')")
    if "first_stage_standard_revision_v1" not in applied:
        add_columns(db, is_postgres, {"task_a17_review": {"standard_version": "TEXT NOT NULL DEFAULT 'A17'",
                                                          "scope_checks": "TEXT NOT NULL DEFAULT '{}'"}})
        db.execute("insert into workbench_migration(name) values('first_stage_standard_revision_v1')")
    if "supplier_rotation_v1" not in applied:
        import time
        db.execute("""insert into supplier_password_policy(name,changed_at,first_contacts)
                      select a.name,?,case when a.name=a.supplier and a.name<>'QA-GPCM-SUPPLIER'
                          and not exists(select 1 from supplier_login_device d where d.name=a.name)
                          and not exists(select 1 from supplier_contact_check c where c.supplier=a.supplier)
                          then 1 else 0 end from account a where a.role='supplier'""",(int(time.time()),))
        db.execute("insert into workbench_migration(name) values('supplier_rotation_v1')")
    if "employee_name_source_v1" not in applied:
        add_columns(db,is_postgres,{"employee_display":{"name_source":"TEXT NOT NULL DEFAULT 'iam'"}})
        db.execute("insert into workbench_migration(name) values('employee_name_source_v1')")
    if "material_colour_v1" not in applied:
        add_columns(db,is_postgres,{"material":{"color":"TEXT NOT NULL DEFAULT ''"}})
        db.execute("insert into workbench_migration(name) values('material_colour_v1')")
    if account_migration not in applied:
        add_columns(db, is_postgres, {"account": {"enabled": "INTEGER NOT NULL DEFAULT 1",
                                                  "credential_version": "INTEGER NOT NULL DEFAULT 1"},
                                      "supplier_master": {"source_version": "BIGINT"}})
        backfill_history(db)
        db.execute("insert into workbench_migration(name) values(?)", (account_migration,))
    if "erp_account_hold_v1" not in applied:
        add_columns(db,is_postgres,{"task":{"account_hold":"INTEGER NOT NULL DEFAULT 0"}})
        db.execute("insert into workbench_migration(name) values('erp_account_hold_v1')")
    if task_migration not in applied:
        add_columns(db, is_postgres, {"task": {"issued": "TEXT",
                                               "issue_source": "TEXT NOT NULL DEFAULT 'recorded'"}})
        backfill_task_dates(db)
        db.execute("insert into workbench_migration(name) values(?)", (task_migration,))
    if "task_flow_numbers_v1" not in applied:
        from task_number import backfill_task_numbers
        backfill_task_numbers(db)
        db.execute("insert into workbench_migration(name) values('task_flow_numbers_v1')")
    if monitor_migration not in applied:
        add_columns(db, is_postgres, {"request_log": {"peer": "TEXT NOT NULL DEFAULT ''"}})
        db.execute("insert into workbench_migration(name) values(?)", (monitor_migration,))
    if "portal_feedback_v1" not in applied:
        add_columns(db, is_postgres, {"supplier_master": {"active": "INTEGER NOT NULL DEFAULT 1"}})
        db.execute("""update account set enabled=0,credential_version=credential_version+1
                      where role='supplier_portal' and enabled=1""")
        db.execute("insert into workbench_migration(name) values('portal_feedback_v1')")
    if "supplier_invitation_link_v1" not in applied:
        add_columns(db, is_postgres, {"supplier_access_challenge":{"expires_at":"BIGINT","link_hash":"TEXT"}})
        db.execute("insert into workbench_migration(name) values('supplier_invitation_link_v1')")
    if "company_contact_directory_v1" not in applied:
        previous = db.execute("select name,email,phone from company_environment_contact where id=1").fetchone()
        if previous:
            db.execute("insert into company_contact_directory(name,email,phone) values(?,?,?)",
                       tuple(previous[key] for key in ("name","email","phone")))
        db.execute("insert into workbench_migration(name) values('company_contact_directory_v1')")
    if "scale_indexes_20270101_v1" not in applied:
        db.execute("create index if not exists bom_bom on bom(bom)")
        db.execute("create index if not exists task_kind_hold_id on task(kind,account_hold,id desc)")
        db.execute("create index if not exists flow_review_archive_captured on flow_review_archive(captured_at)")
        db.execute("insert into workbench_migration(name) values('scale_indexes_20270101_v1')")


def initialize(path):
    root = Path(__file__).resolve().parent
    if postgres(path):
        db = connect(path)
        try:
            # Serialize schema startup across application workers.
            db.execute("select pg_advisory_xact_lock(27621116)")
            for statement in (root / "schema.postgres.sql").read_text(encoding="utf-8").split(";"):
                if statement.strip():
                    db.execute(statement)
            migrate(db, True)
            db.execute("create index if not exists supplier_master_active on supplier_master(active,code)")
            db.commit()
        finally:
            db.close()
        return
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as db:
        db.execute("pragma journal_mode=WAL")
        db.executescript((root / "schema.sql").read_text(encoding="utf-8"))
        db.execute("begin immediate")
        migrate(db, False)
        db.execute("create index if not exists supplier_master_active on supplier_master(active,code)")
    db.close()
