from contextlib import closing
from pathlib import Path
import json
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_workflows import DatabaseCase
from backfill_component_basics import apply_batches, preview
from core import connect, initialize, js, one, rows
from erp_legacy import payload_from
from erp_legacy_bom import WAIT_KIND
from erp_legacy_mapping import _item
from erp_record_details import store_reference
import product_bom as bom


class ComponentBasicsTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        path = Path(self.enterContext(TemporaryDirectory()))/"products.sqlite"
        self.enterContext(patch("product_bom.ARCHIVE", path))
        with closing(sqlite3.connect(path)) as src, src:
            src.executescript("""
                create table parts(part_id text primary key, code text, name text, status int,
                    is_main int, company_id text, erp_id text);
                create table headers(bom_id text, code text, part_id text, company_id text,
                    bom_type text, is_procurement int, disabled text, status int);
                create table lines(line_id integer primary key,bom_id text,child_part_id text,qty text);
            """)
            parents = ("PROD","OWNED","OFF","PO","QA-PILOT","OTHER","AMBIG")
            for idx,parent in enumerate(parents):
                src.execute("insert into parts values(?,?,?,1,1,'A',?)",
                            (parent,parent,"产品"+parent,str(100+idx)))
                src.execute("insert into headers values(?,?,?,'A','1',0,null,1)",("b"+parent,parent,parent))
            src.execute("update headers set disabled='2025' where code='OFF'")
            src.execute("update headers set is_procurement=1 where code='PO'")
            src.execute("insert into headers select 'dup',code,part_id,'A','1',0,null,1 from headers where code='AMBIG'")
            labels = ["CHILD1","CHILD2","OFFPART","MODEL","DUP","DUP_ID","NAME","WRONG","零件丢失",
                      "NO_ID","ZERO","QA-CHILD","OUTSIDE","ALREADY","CLAIMED","PROVISIONAL",
                      "SYNC","MISMATCH","A","B","C","D","E","F","SAME_NAME"]
            self.ids = {code:str(1000+i) for i,code in enumerate(labels)}
            headers = dict(A="OWNED",B="OFF",C="PO",D="QA-PILOT",E="OTHER",F="AMBIG",**{"QA-CHILD":"QA-PILOT"})
            for code,ident in self.ids.items():
                src.execute("insert into parts values(?,?,?,1,1,'A',?)",
                            (code,code,"同名材料" if code in ("CHILD1","SAME_NAME") else "物料"+code,ident))
                if code not in ("SAME_NAME","OUTSIDE"):
                    src.execute("insert into lines(bom_id,child_part_id,qty) values(?,?,'1')",
                                ("b"+headers.get(code,"PROD"),code))
            src.executescript("""
                update parts set status=2 where code='OFFPART';
                update parts set is_main=null where code='MODEL';
                update parts set erp_id='' where code='NO_ID';
                update parts set company_id='X' where code='WRONG';
                update lines set qty='0' where child_part_id='ZERO';
                insert into parts select 'more',code,name,status,is_main,company_id,erp_id from parts where code='DUP';
                insert into parts select 'id2','different',name,1,1,'A',erp_id from parts where code='DUP_ID';
                insert into parts select 'other',code,'另类',1,null,'A',erp_id from parts where code='NAME';
            """)
        with self.db as db:
            db.executemany("insert into item values(?,?)",[(code,"产品"+code) for code in parents]+[
                ("ALREADY","真实物料"),("EXIST","已有")])
            db.execute("insert into qa_fixture_source values('OTHER','vendor')")
            db.execute("insert into erp_bom_snapshot values(?,'OWNED','v',1,'digest')",(bom.ERP,))
            db.execute("insert into bom_item_basic values('EXIST','已有',?,'abc')",(self.ids["PROVISIONAL"],))
            store_reference(db,"items","ERP",{"item":"ERP","details":{"erp_id":self.ids["CLAIMED"]}})
            store_reference(db,"items","SYNC",{"item":"SYNC"})
            store_reference(db,"manufacturers","M",{"item":"MISMATCH","part_id":"777"})

    def pending(self,kind,record):
        raw = js({"REQUESTS":[record]})
        result = js({"pending":1,"failed":0,"applied":0,"rows":[{"row":1,"status":"PENDING"}]})
        with self.db as db:
            db.execute("""insert into erp_legacy_message(kind,message_id,digest,raw_payload,
                received_at,row_count,result) values(?,?,?,?,?,1,?)""",
                (kind,kind,payload_from(raw.encode())[2],raw,"2026-01-01",result))

    def test_only_actual_members_and_real_erp_can_take_over(self):
        report, ready = preview(self.db)
        self.assertEqual(set(ready),{"CHILD1","CHILD2"})
        self.assertEqual(report["missing"],report["ready"]+sum(report["held"].values()))
        with self.assertRaises(ValueError):
            apply_batches(self.db, ready, "wrong")
        self.assertEqual(apply_batches(self.db,ready,report["sha256"],batch_size=1),2)
        self.assertEqual(apply_batches(self.db,ready,report["sha256"]),0)
        self.assertEqual(preview(self.db)[1],{})
        with self.db as db:
            self.assertEqual(one(db,"select bom_id from bom_item_basic where code='CHILD1'")["bom_id"],"bPROD")
            changes=rows(db,"select detail from audit where action='bom_component_basic_backfill'")
            self.assertEqual({json.loads(row["detail"])["rows"][0]["parent"] for row in changes},{"PROD"})
            for table in ("task","notice","relation","bom"):
                self.assertFalse(one(db,"select 1 from "+table))
            self.assertEqual(one(db,"select count(*) n from erp_reference where kind='items'")["n"],2)
            outcome=_item(db,{"CODE":"CHILD1","NAME":"正式名称","ID":self.ids["CHILD1"]},
                          {"name":"erp","role":"integration","bulk_replay":True})
            self.assertEqual(outcome["status"],"APPLIED")
            self.assertFalse(one(db,"select 1 from bom_item_basic where code='CHILD1'"))
            self.assertEqual(one(db,"select description from item where code='CHILD1'")["description"],"正式名称")

    def test_pending_flow_and_source_cannot_be_enabled_by_backfill(self):
        self.pending("syncflow",{"PART":"CHILD1"})
        summary,ready=preview(self.db)
        self.assertEqual(set(ready),{"CHILD2"})
        self.pending("syncpartsupplierrel",{"PART":"OTHER","PART_ID":self.ids["CHILD2"]})
        self.assertEqual(apply_batches(self.db,ready,summary["sha256"]),0)
        self.assertEqual(preview(self.db)[1],{})

    def test_child_also_used_on_deferred_or_pending_erp_bom_is_held(self):
        with self.db as db:
            store_reference(db,WAIT_KIND,(bom.ERP,"CURRENT"),{"items":["CHILD1"]})
        summary,ready = preview(self.db)
        self.assertEqual(set(ready),{"CHILD2"})
        self.pending("syncbom",{"PARENT_PART":"X","ITEMS":[{"PART":"Y","REPLACE":"CHILD2"}]})
        self.assertEqual(apply_batches(self.db,ready,summary["sha256"]),0)
        self.assertEqual(preview(self.db)[0]["held"]["pending"],2)

    def test_authoritative_bom_or_item_arriving_after_preview_wins(self):
        summary,ready=preview(self.db)
        with self.db as db:
            db.execute("insert into item values('CHILD1','手工已有')")
            store_reference(db,bom.OWNER_KIND,(bom.ERP,"PROD"),{})
        self.assertEqual(apply_batches(self.db,ready,summary["sha256"]),0)
        self.assertEqual(preview(self.db)[1],{})
        with self.db as db:
            self.assertFalse(one(db,"select 1 from item where code='CHILD2'"))
            self.assertEqual(one(db,"select description from item where code='CHILD1'")["description"],"手工已有")
