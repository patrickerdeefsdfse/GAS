from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_workflows import DatabaseCase
from backfill_bom_basics import apply_batches, preview, verify
from core import connect, initialize, one
from erp_legacy_mapping import _item
from erp_record_details import store_reference
import product_bom as bom


class BomBasicTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        archive = Path(self.enterContext(TemporaryDirectory())) / "test.sqlite"
        with closing(sqlite3.connect(archive)) as src, src:
            src.executescript("""
                create table parts(part_id text primary key,code text,name text,status int,
                    is_main int,company_id text,erp_id text);
                create table headers(bom_id text,code text,part_id text,company_id text,bom_type text,
                    is_procurement int,disabled text,status int);
                create table lines(bom_id text,child_part_id text);
            """)
            for code in ("R07051077", "X", "STOP", "OFF", "DISABLED", "DUP", "TWICE", "QA-DEMO",
                         "EMPTY", "QA_CHILD", "OWNED", "CURRENT", "EXISTS", "NO_NAME", "OLD_ID",
                         "ERP", "PROJECT"):
                src.execute("insert into parts values(?,?,?,1,1,'org',?)", (code, code, "产品"+code, "ID"+code))
                src.execute("insert into headers values(?,?,?,'org','1',0,null,1)", (code, code, code))
                if code != "EMPTY":
                    src.execute("insert into lines values(?,?)", (code, "QA-DEMO" if code=="QA_CHILD" else "child"))
            src.executescript("""
                insert into parts values('child','C','零件',1,1,'org','c'),
                    ('dup','DUP','另一主记录',1,1,'org','dup2');
                update parts set name='  ' where code='NO_NAME';
                update parts set status=2 where code='STOP';
                update headers set status=2 where code='OFF';
                update headers set disabled='2025' where code='DISABLED';
                insert into headers select * from headers where code='TWICE';
            """)
        self.enterContext(patch("product_bom.ARCHIVE", archive))
        with self.db as db:
            db.execute("insert into item values('EXISTS','保留本地名称')")
            db.execute("insert into erp_bom_snapshot values(?, 'CURRENT','v',1,'d')", (bom.ERP,))
            db.execute("insert into erp_bom_snapshot values('P','B','v',1,'d')")
            db.execute("insert into bom values('P','B','EXISTS')")
            store_reference(db, "bom", ("P","B"), {"source_version": 1, "details":{"parent_item":"PROJECT"}})
            store_reference(db, bom.OWNER_KIND, (bom.ERP,"OWNED"), {})
            store_reference(db, "items", "ERP", {"item":"ERP"})
            store_reference(db, "items", "NEW", {"item":"NEW", "details":{"erp_id":"IDOLD_ID"}})

    def test_preview_fill_verify_and_repeat(self):
        report, ready = preview(self.db)
        self.assertEqual(set(ready), {"R07051077", "X"})
        self.assertEqual(report["ready"], 2)
        self.assertEqual(verify(self.db)["provisional"], 0)
        self.assertEqual(apply_batches(self.db, ready, batch_size=1), 2)
        self.assertEqual(apply_batches(self.db, ready), 0)
        self.assertEqual(preview(self.db)[1], {})
        self.assertEqual(verify(self.db), {"provisional":2, "inconsistent":0, "examples":[]})
        with self.db as db:
            self.assertEqual(one(db, "select description from item where code='EXISTS'")["description"], "保留本地名称")
            self.assertEqual(one(db, "select description from item where code='R07051077'")["description"], "产品R07051077")
            self.assertEqual(one(db, "select count(*) as n from erp_reference where kind='items'")["n"], 2)
            for table in ("task", "relation", "mail_ledger"):
                self.assertFalse(one(db, "select 1 from " + table))

    def test_real_erp_update_and_concurrent_changes_win(self):
        _, ready = preview(self.db)
        with self.db as db:
            db.execute("insert into item values('X','人工维护')")
        self.assertEqual(apply_batches(self.db, ready), 1)
        with self.db as db:
            reply = _item(db, {"CODE":"R07051077", "NAME":"正式名称", "ID":"123"},
                          {"name":"erp", "role":"integration", "bulk_replay":True})
            self.assertEqual(reply["status"], "APPLIED")
            self.assertEqual(one(db, "select description from item where code='R07051077'")["description"], "正式名称")
            self.assertEqual(one(db, "select description from item where code='X'")["description"], "人工维护")
        self.assertEqual(verify(self.db)["provisional"], 0)
        self.assertEqual(apply_batches(self.db, ready), 0)

    def test_stale_preview_and_marker_integrity(self):
        _, ready = preview(self.db)
        with self.db as db:
            db.execute("insert into erp_bom_snapshot values(?,'X','v',1,'d')", (bom.ERP,))
        self.assertEqual(apply_batches(self.db, ready), 1)
        with self.db as db:
            db.execute("update item set description='改名' where code='R07051077'")
        self.assertEqual(verify(self.db)["examples"], ["R07051077"])
