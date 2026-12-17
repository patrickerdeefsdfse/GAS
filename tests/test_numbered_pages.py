"""Direct page jumps, cursor compatibility, and a stable viewport when new rows arrive."""
from collections import OrderedDict
from contextlib import closing
import time
from unittest.mock import patch

from core import audit, connect
from database import Postgres
import substances
from test_workflows import WorkbenchCase


class NumberedPages(WorkbenchCase):
    def test_postgres_count_cache_checks_metadata_and_expiry(self):
        db=object.__new__(Postgres)
        db.url="postgresql:///one"
        stamp={"username":"tester","oid":12,"ins":0,"edits":0}
        counts=[]
        def read(_db,sql):
            if sql==substances._TOTAL_SQL:
                counts.append(1)
                return {"n":4300000+len(counts)}
            return stamp.copy()
        with patch.object(substances,"_TOTALS",OrderedDict()),patch.object(substances,"one",read), \
             patch.object(substances.time,"monotonic",return_value=10) as now:
            total=lambda: substances._chemical_total(db)
            self.assertEqual((total(),total()),(4300001,4300001))
            stamp["edits"]+=1
            self.assertEqual(total(),4300002)
            stamp["ins"]+=1
            self.assertEqual(total(),4300003)
            stamp["oid"]+=1
            self.assertEqual(total(),4300004)
            db.url="postgresql:///two"
            self.assertEqual(total(),4300005)
            now.return_value+=substances._TOTAL_TTL
            self.assertEqual(total(),4300006)
            stamp.clear()  # a writable transaction cannot seed or read this cache
            self.assertEqual((total(),total()),(4300007,4300008))

    def test_logs_do_not_shift_and_legacy_cursor_still_works(self):
        with closing(connect(self.database)) as db,db:
            db.executemany("insert into audit(actor,action) values('paging-reviewer',?)",
                           [(f"trial-{i}",) for i in range(101)])
            db.executemany("""insert into ai_provider_call(occurred_at,occurred_epoch,model,provider,outcome,duration_ms)
                           values('2026-01-01T00:00:00Z',?,?,'synthetic','SUCCESS',1)""",
                           [(int(time.time()),f"model-{i}") for i in range(41)])
        for url,params,cursor,field in [
            ("/api/audit-register",{"actor":"paging-reviewer"},"before","records"),
            ("/api/monitoring",{"kind":"audit","search":"paging-reviewer"},"before_id","records"),
            ("/api/monitoring/ai-usage",{},"before","recent")
        ]:
            head=self.get(url,{**params,"page":"1"}).json
            self.assertEqual(head["total"],head["page_size"]*2+1)
            legacy=self.get(url,{**params,cursor:head["next_before"]}).json
            with closing(connect(self.database)) as db,db:
                if field=="recent":
                    db.execute("""insert into ai_provider_call(occurred_at,occurred_epoch,model,provider,outcome,duration_ms)
                               values('2026-01-01T00:00:01Z',?,'added','synthetic','SUCCESS',1)""",(int(time.time()),))
                else:
                    db.execute("insert into audit(actor,action) values('paging-reviewer','newer')")
            last=self.get(url,{**params,"page":3,"through":head["through"]}).json
            self.assertEqual(last["total"],head["total"])
            self.assertEqual(len(last[field]),1)
            middle=self.get(url,{**params,"page":2,"through":head["through"]}).json
            self.assertEqual(middle[field],legacy[field])
            self.get(url,{"page":"1","through":"-1"},status=400)
            self.get(url,{"page":"2",cursor:"1"},status=400)
            self.get(url,{"page":"2"},user="vendor",status=403)
            if field=="records":
                with closing(connect(self.database)) as db,db:
                    db.execute("delete from audit where actor='paging-reviewer' and action='newer'")

    def test_dictionary_jumps_by_page_without_duplicating_entries(self):
        with closing(connect(self.database)) as db,db:
            db.executemany("insert into chemical values(?,?)",[(f"{i}-00-0",f"fixture {i}") for i in range(10000,10024)])
        url="/api/chemicals"
        args={"browse":"1","limit":"10"}
        head=self.get(url,{**args,"page":1}).json
        self.assertEqual(head["total"],24)
        last=self.get(url,{**args,"page":3}).json
        self.assertEqual([r["cas"] for r in last["chemicals"]],[f"{i}-00-0" for i in range(10020,10024)])
        self.assertIsNone(last["next_cursor"])
        self.assertEqual(self.get(url,args).json["total"],24)
        with closing(connect(self.database)) as db,db:
            db.execute("insert into chemical values('50-00-0','Test CAS')")
            audit(db,"test","新增CAS物质字典",{"cas":"50-00-0"})
        self.assertEqual(self.get(url,{**args,"page":1}).json["total"],25)
        for invalid in ("0","2.5","100000001","abc",""):
            self.get(url,{**args,"page":invalid},status=400)
        self.get(url,{**args,"page":1},user="vendor",status=403)
