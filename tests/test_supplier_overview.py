"""Supplier history stays complete and scoped even above the employee paging threshold."""
from contextlib import closing
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from test_workflows import SUPPLIER, WorkbenchCase
from core import connect, rows
from database import Result
import portal


class SupplierOverviewTests(WorkbenchCase):
    def test_read_only_task_visits_and_unique_activity(self):
        with closing(connect(self.database)) as db, db:
            ident=db.execute("insert into task(supplier,kind) values(?,'环保调查')",(SUPPLIER,)).lastrowid
        queries=[]
        def traced(*args, **kw):
            db=connect(*args, **kw)
            if hasattr(db,"set_trace_callback"):
                db.set_trace_callback(queries.append)
            else:
                original=db.execute
                def execute(sql, *params):
                    queries.append(sql)
                    return original(sql,*params)
                db.execute=execute
            return db

        with patch("app.connect",side_effect=traced):
            for suffix in ("","/download"):
                url=f"/api/tasks/{ident}{suffix}"
                for actor,status,writes in (("review",200,0),("other",404,0),("vendor",200,1),
                                            ("vendor",200,0),("review",200,0)):
                    queries.clear()
                    self.get(url,user=actor,status=status).close()
                    self.assertEqual(sum(q.lower()=="begin immediate" for q in queries),writes)
        with closing(connect(self.database)) as db:
            visits=rows(db,"select action,actor from task_activity where task_id=?",ident)
            self.assertCountEqual(visits,[dict(action=a,actor="vendor") for a in ("查看需求","下载需求")])

    def test_first_view_rechecks_access_after_obtaining_write_lock(self):
        with closing(connect(self.database)) as db, db:
            ident=db.execute("insert into task(supplier,kind) values(?,'环保调查')",(SUPPLIER,)).lastrowid
        with patch("app.supplier_access",side_effect=[True,False]):
            self.get(f"/api/tasks/{ident}",user="vendor",status=401)
        with closing(connect(self.database)) as db:
            self.assertFalse(rows(db,"select * from task_activity where task_id=?",ident))

    def test_large_scoped_history_keeps_fields_dates_surveys_and_visibility(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into item(code,description) values('P-1','电容器，测试')")
            db.executemany("""insert into task(item,supplier,kind,state,account_hold)
                values('P-1',?,'首次认证',?,?)""", [(SUPPLIER,"OPEN",0)]*1001 + [
                (SUPPLIER,"CLOSED",0), (SUPPLIER,"OPEN",1), ("other","OPEN",0)])
            submitted = db.execute("""insert into task(item,supplier,kind,state)
                values('P-1',?,'变更重认证','REVIEW')""", (SUPPLIER,)).lastrowid
            db.execute("insert into task_submission(task_id,submitted_at) values(?,?)",
                       (submitted,"2026-12-31T17:00:00+00:00"))
            db.execute("""insert into flow_review_stage(subject,ref,round_token,reviewer,started_at)
                values('task',?,'R1','review','2026-12-31')""", (str(submitted),))
            db.execute("insert into task(supplier,kind,reason) values(?,'环保调查','新年调查')", (SUPPLIER,))
            expected = rows(db, portal.task_query(True) +
                          " where t.supplier=? and t.account_hold=0 order by t.id desc", SUPPLIER)
            for task in expected:
                task["submitted_at_local"] = portal.local_minute(task.get("submitted_at"))
                task["under_review"] = bool(task["under_review"])
        response = self.get("/api/overview", {"slim":"1"}, "vendor")
        self.assertEqual(response.mimetype, "application/json")
        self.assertIn("电容器，测试".encode(),response.data)
        result = response.get_json()
        self.assertNotIn("task_paging",result)
        tasks = result["tasks"]
        self.assertEqual(len(tasks),1004)
        self.assertEqual(tasks,expected)
        self.assertEqual(tasks[0]["survey_title"],"新年调查")
        self.assertIs(tasks[1]["under_review"],True)
        self.assertEqual(tasks[1]["submitted_at_local"],"2027-01-01 01:00")
        self.assertNotIn("current_reviewer",tasks[1])

    def test_without_pending_materials_skip_submission_audit(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into material(id,state,supplier) values('M-1','PUBLISHED',?)", (SUPPLIER,))
            with patch("portal.rows", wraps=rows) as queries:
                portal.material_flow_context(db,[{"id":"M-1","revision":1,"state":"PUBLISHED"}],SUPPLIER)
            self.assertFalse(any("from audit " in c.args[1].lower() for c in queries.call_args_list))


class LargeResultTests(TestCase):
    def test_columns_are_shared_only_inside_each_statement(self):
        class Cursor:
            reads=0
            closed=False
            rowcount=1000
            def __init__(self,name):
                self.name=name
                self.values=iter((i,) for i in range(self.rowcount))
            @property
            def description(self):
                self.reads+=1
                return (SimpleNamespace(name=self.name),)
            def fetchone(self):
                return next(self.values,None)
            def close(self):
                self.closed=True
        for name in ("item","supplier"):
            cursor=Cursor(name)
            result=Result(cursor)
            self.assertEqual(result.fetchone()[0],0)
            self.assertEqual(list(result),[{name:i} for i in range(1,1000)])
            self.assertTrue(cursor.closed)
            self.assertLessEqual(cursor.reads,2)
