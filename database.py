"""Small DB-API boundary shared by PostgreSQL deployment and local SQLite fixtures."""
import re
import sqlite3
from pathlib import Path

SEQUENCES = {"task", "contact", "exception_grant", "evidence", "link", "assessment", "notice", "audit", "request_log",
             "announcement", "survey_batch", "company_contact_directory", "ai_provider_call"}


class Record(dict):
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class Result:
    def __init__(self, cursor, inserted=False):
        self.cursor = cursor
        self.rowcount = cursor.rowcount
        row = cursor.fetchone() if inserted else None
        self.lastrowid = row[0] if row else None

    def fetchone(self):
        row = self.cursor.fetchone()
        if row is None:
            return None
        return Record(zip([c.name for c in self.cursor.description], row))

    def __iter__(self):
        while (row := self.fetchone()) is not None:
            yield row


class Postgres:
    def __init__(self, url, timeout=None):
        import psycopg
        self.connection = psycopg.connect(url, **({"connect_timeout": max(1, int(timeout))} if timeout is not None else {}))

    def execute(self, sql, parameters=()):
        if sql.strip().lower() == "begin immediate":
            self.connection.execute("BEGIN")
            sql = "SELECT pg_advisory_xact_lock(27621117)"
        elif sql.strip().lower() == "begin":
            sql = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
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
        self.connection.close()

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
    db.execute("pragma foreign_keys=on")
    return db


def add_columns(db, is_postgres, changes):
    for table, columns in changes.items():
        existing = set() if is_postgres else {row["name"] for row in db.execute(f"pragma table_info({table})")}
        for column, definition in columns.items():
            if column not in existing:
                clause = "if not exists " if is_postgres else ""
                db.execute(f"alter table {table} add column {clause}{column} {definition}")


def migrate(db, is_postgres):
    from history import backfill_history, backfill_task_dates
    account_migration = "account_version_material_history_v1"
    task_migration = "task_issued_v1"
    monitor_migration = "request_log_peer_v1"
    applied = {row["name"] for row in db.execute("select name from workbench_migration")}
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
    if task_migration not in applied:
        add_columns(db, is_postgres, {"task": {"issued": "TEXT",
                                               "issue_source": "TEXT NOT NULL DEFAULT 'recorded'"}})
        backfill_task_dates(db)
        db.execute("insert into workbench_migration(name) values(?)", (task_migration,))
    if monitor_migration not in applied:
        add_columns(db, is_postgres, {"request_log": {"peer": "TEXT NOT NULL DEFAULT ''"}})
        db.execute("insert into workbench_migration(name) values(?)", (monitor_migration,))
    if "portal_feedback_v1" not in applied:
        add_columns(db, is_postgres, {"supplier_master": {"active": "INTEGER NOT NULL DEFAULT 1"}})
        db.execute("""update account set enabled=0,credential_version=credential_version+1
                      where role='supplier_portal' and enabled=1""")
        db.execute("insert into workbench_migration(name) values('portal_feedback_v1')")
    if "company_contact_directory_v1" not in applied:
        previous = db.execute("select name,email,phone from company_environment_contact where id=1").fetchone()
        if previous:
            db.execute("insert into company_contact_directory(name,email,phone) values(?,?,?)",
                       tuple(previous[key] for key in ("name","email","phone")))
        db.execute("insert into workbench_migration(name) values('company_contact_directory_v1')")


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
    db.close()
