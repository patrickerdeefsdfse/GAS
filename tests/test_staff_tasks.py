"""Synthetic employee task pages, independent of the HTTP session and suppliers' views."""
import json
from unittest.mock import patch

from test_workflows import DatabaseCase
from core import connect, initialize, Problem
from staff_tasks import ACTOR, overview, page


ME = {"role":"reviewer", "name":"me", "supplier":""}


class StaffTaskPages(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        self.db.execute("insert into item(code,description) values('P-001','薄膜电容 25%')")
        self.db.execute("""insert into supplier_master(code,name,address,source,synced_at)
            values('S01','合成厂商','地址','ERP','2026-12-01')""")
        for account in ["me","other","old"]:
            self.db.execute("""insert into account(name,role,supplier,enabled,salt,digest)
                values(?,'reviewer','',?,?,?)""", (account, int(account != "old"), b"", b""))
        self.db.execute("insert into employee_display(account_name,display_name) values('me','审核甲')")

    def task(self, state="REVIEW", due="2026-12-31", owner=None, kind="首次认证", held=0, supplier="S01"):
        num = self.db.execute("""insert into task(item,supplier,kind,state,due,account_hold,brand,mpn,issue_source)
            values('P-001',?,?,?,?,?,'旧 ERP 厂家编码 · ＡＢＣ','FM_X · 旧 ERP 型号 ID · 999','manual')""",
            (supplier,kind,state,due,held)).lastrowid
        if owner:
            self.db.execute("""insert into flow_review_stage(subject,ref,reviewer,round_token)
                values('task',?,?,'r1')""", (str(num),owner))
        return num

    def ids(self, **args):
        result = page(self.db,ME,args)
        self.assertEqual(result["total"],len(result["tasks"]))
        return [r["id"] for r in result["tasks"]]

    def test_overview_and_inbox_match_active_round_and_priority(self):
        self.assertEqual(overview(self.db,ME), ([],{"pending":0,"held":False,"cancelled":False}))
        mine = self.task(owner="me")
        shared = self.task()
        orphan = self.task(owner="old", due="2026-12-20")
        later = self.task(due="2027-01-02")
        no_date = self.task(due=None)
        other = self.task(owner="other", due="2026-12-10")
        survey = self.task(kind="环保调查",due="2026-12-01")
        held = self.task(state="OPEN",held=1)
        cancelled = self.task(state="CANCELED")
        priority, info = overview(self.db,ME)
        self.assertEqual(info, {"pending":5,"held":True,"cancelled":True})
        self.assertEqual([r["id"] for r in priority],[orphan,mine,shared])
        self.assertIs(priority[0]["can_reassign"],True)
        self.assertEqual(priority[1]["reviewer_name"],"审核甲")
        self.assertEqual(self.ids(scope="inbox"), [no_date,later,orphan,shared,mine])
        self.assertEqual(self.ids(scope="inbox",id=str(other)),[])
        self.assertEqual(self.ids(scope="history",id=other),[other])
        self.assertEqual(self.ids(scope="history",id=survey),[])
        self.assertEqual(self.ids(filters={"status_name":"已终止"}),[cancelled])
        self.assertEqual(self.ids(filters={"status_name":"暂存（待开通或激活账号）"}),[held])
        self.assertEqual(self.ids(columns={"current_handler":"审核甲"}),[mine])
        self.assertEqual(self.ids(scope="inbox",q="审核甲"),[mine])

    def test_cursor_offset_and_large_export(self):
        self.db.executemany("insert into task(item,supplier,kind) values('P-001','S01',?)",
                            [("首次认证",)] * 1005)
        full = page(self.db,ME,{"limit":"1000"})
        self.assertEqual(full["total"],1005)
        result = [r["id"] for r in full["tasks"]]
        self.assertEqual(len(result),1000)
        self.assertEqual(result,sorted(set(result),reverse=True))
        tail = page(self.db,ME,{"offset":"1000","limit":"20"})
        self.assertEqual(tail["total"],1005)
        self.assertEqual(len(tail["tasks"]),5)
        self.task()
        cursor = page(self.db,ME,{"before":result[-1]})
        self.assertEqual(cursor["total"],5)
        self.assertEqual(cursor["tasks"],tail["tasks"])
        self.assertEqual(page(self.db,ME,{"offset":"1006"}),{"tasks":[],"total":1006})

    def test_matching_labels_columns_and_local_time(self):
        task = self.task("OPEN")
        self.db.execute("insert into task_flow_number(task_id,flow_no) values(?,'PN-XX')", (task,))
        self.db.execute("""insert into task_submission(task_id,review_note,submitted_at)
            values(?,'退回补充','2026-12-31T16:45:04+00:00')""",(task,))
        self.task()
        filters = json.dumps({"flow_type":"物料环保认证流程","status_name":"驳回"})
        columns = json.dumps({"flow_id":"pn-xx","supplier":"厂商","brand":"abc","submitted_at":"27-01-01 00:45",
                              "item_name":"25%","mpn":"FM_","cert_origin":"员工补发","review_note":"退回"})
        self.assertEqual(self.ids(filters=filters,columns=columns,q="Ｐ－００１"), [task])
        self.assertEqual(self.ids(columns={"flow_id":str(task)},q="合成厂商"), [task])
        self.assertEqual(self.ids(columns={"mpn":"999"}), [])
        self.assertEqual(self.ids(columns={"item":"%"}), [])
        self.assertEqual(self.ids(columns={"item":"_"}), [])
        self.assertEqual(self.ids(q="旧 ERP"), [])
        self.assertEqual(self.ids(q="27-01-01 00:45"), [task])
        detail = page(self.db,ME,{"id":str(task)})["tasks"][0]
        self.assertEqual(detail["submitted_at_local"],"2027-01-01 00:45")
        self.assertEqual(detail["supplier_name"],"合成厂商")

    def test_malformed_dates_and_code_search_do_not_require_report_details(self):
        task = self.task()
        self.db.execute("insert into task_submission(task_id,submitted_at) values(?,?)",
                        (task,"2026-02-31T25:67:99"))
        self.db.execute("insert into task_flow_number(task_id,flow_no) values(?,'PN-202612310009')", (task,))
        self.db.execute("insert into material(id,supplier,state) values('MAT-SAMPLE','S01','REVIEW')")
        self.db.execute("insert into link(item,material,valid_revision) values('P-001','MAT-SAMPLE',1)")
        with patch("staff_tasks.add_library_status", side_effect=AssertionError("unexpected report read")):
            for term in ("P-001","PN-202612310009","MAT-SAMPLE","合成厂商"):
                self.assertEqual(self.ids(q=term),[task])
            self.assertEqual(self.ids(q="R28012158"),[])
            # Short numeric prefixes (e.g., vendor code prefix "53" or "88") must NOT trigger full material scans.
            self.assertEqual(self.ids(q="53"),[])
            self.assertEqual(self.ids(q="88"),[])
        self.assertEqual(self.ids(columns={"submitted_at":"2026-02-31"}),[task])
        self.assertEqual(self.ids(q="27-01-01 08:00"),[])

    def test_approval_classification_uses_last_matching_approval_only(self):
        task = self.task("CLOSED")
        unknown = self.task("CLOSED")
        self.task()
        def event(actor, supplier="S01", action="approve"):
            self.db.execute("""insert into flow_review_archive(subject,ref,supplier,action,actor,captured_at,digest,snapshot)
                values('task',?,?,?,?,'2026-12-31','abc','{}')""",(str(task),supplier,action,actor))
        event(ACTOR)
        event("me","other")
        event("me",action="reject")
        self.assertEqual(self.ids(filters={"review_channel":"AI 自动审核"}),[task])
        self.assertEqual(self.ids(filters={"review_channel":"历史未记录"}),[unknown])
        self.assertEqual(page(self.db,ME,{"id":task})["tasks"][0]["approved_by"],"automatic")
        event("me")
        self.assertEqual(self.ids(q="人工审核"),[task])
        self.assertEqual(self.ids(columns={"review_channel":"AI"}),[])

    def test_report_search_is_scoped_to_supplier_and_open_item(self):
        task = self.task()
        other = self.task(supplier="S02")
        closed = self.task("CLOSED")
        self.db.execute("""insert into material(id,supplier,state) values('MAT-A','S01','PUBLISHED')""")
        self.db.execute("insert into link(item,material,valid_revision) values('P-001','MAT-A',1)")
        self.db.execute("""insert into evidence(material,revision,kind,issued,expires)
            values('MAT-A',1,'TEST','2018-01-01','2018-04-12')""")
        for label in ("已过期","报告缺项","18-04-12","MAT-A","RoHS","暂无报告记录"):
            self.assertEqual(self.ids(columns={"report_status":label}),[task])
        self.assertEqual(self.ids(q="未关联均质材料"),[other])
        self.assertEqual(self.ids(q="见结案报告记录"),[closed])

    def test_reject_non_staff_and_invalid_arguments(self):
        self.task()
        for user in ({"name":"t","role":"supplier"},{"name":"t","role":"integration"},{**ME,"supplier":"S01"}):
            with self.assertRaises(Problem):
                page(self.db,user,{})
            with self.assertRaises(Problem):
                overview(self.db,user)
        self.assertEqual(page(self.db,{**ME,"role":"reader"},{})["total"],1)
        for args in ({"scope":"all"},{"offset":-1},{"limit":0},{"limit":"1001"},{"before":"x"},
                     {"id":"1 or 1=1"},{"columns":"[]"},{"filters":"{"},{"columns":{"t.id":"1"}},
                     {"columns":{"item":[]}},{"q":"x"*201}):
            with self.subTest(args=args), self.assertRaises(Problem):
                page(self.db,ME,args)
