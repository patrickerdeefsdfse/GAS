"""Read-only statistics never load an attachment or start a review."""
from contextlib import closing
import json
from unittest.mock import patch

from core import connect, initialize, js
from review_insights import summary
from test_workflows import DatabaseCase


def archive(db, ref, action, stamp, actor="review", revision=1, subject="material"):
    db.execute("""insert into flow_review_archive(subject,ref,supplier,revision,action,actor,captured_at,digest,snapshot)
                  values(?,?,'S',?,?,?,?,'sample','not to be loaded')""",
               (subject,ref,revision,action,actor,stamp))


class ReviewInsightsTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)

    def test_approved_only_and_exact_version(self):
        from review_insights import annotate_approvals
        tasks=[dict(id=i,state='CLOSED',supplier='S',kind='首次认证') for i in range(1,4)]
        older=dict(revision=1)
        materials=[dict(id='M',revision=2,state='REVIEW',supplier='S',published_flows=[older]),
                   dict(id='X',revision=2,state='PUBLISHED',supplier='S'),
                   dict(id='Y',revision=2,state='PUBLISHED',supplier='OTHER')]
        date='2026-12-21T10:00:00+00:00'
        with closing(connect(self.database)) as db,db:
            for name in ('M','X','Y'):
                archive(db,name,'approve',date,'GPM自动审核',revision=1 if name!='Y' else 2)
            archive(db,'1','approve',date,'GPM自动审核',subject='task',revision=None)
            archive(db,'2','approve',date,'review',subject='task',revision=None)
            archive(db,'3','submit',date,'GPM自动审核',subject='task',revision=None)
            annotate_approvals(db,tasks,materials)
            self.assertEqual([t.get('approved_by') for t in tasks],['automatic','manual',None])
            self.assertEqual(older['approved_by'],'automatic')
            self.assertFalse(any('approved_by' in r for r in materials))
            self.assertEqual(len(summary(db,"2026-12-21")['recent_automatic']),4)

    def test_beijing_window_and_immediately_preceding_round_only(self):
        with closing(connect(self.database)) as db, db:
            archive(db,"M","approve","2026-11-21T15:59:59+00:00")
            archive(db,"M","submit","2026-11-21T13:00:00+00:00")
            archive(db,"M","approve","2026-11-21T16:00:00+00:00","GPM自动审核")
            archive(db,"M","submit","2026-12-20T08:00:00+00:00")
            archive(db,"M","reject","2026-12-20T08:30:00+00:00")
            archive(db,"M","submit","2026-12-20T10:00:00+00:00")
            archive(db,"M","approve","2026-12-20T11:00:00+00:00")
            archive(db,"1","approve","2026-12-21T15:59:59+00:00",subject="task",revision=None)
            archive(db,"2","approve","2026-12-21T16:00:00+00:00",subject="task",revision=None)
            data = summary(db,"2026-12-21")
            self.assertEqual(data["from_date"],"2026-11-22")
            self.assertEqual((data["approved"],data["automatic"],data["manual"],data["rejected"]),(3,1,2,1))
            self.assertEqual((data["auto_percent"],data["avg_hours"],data["timed"]),(33.3,2,2))
            self.assertEqual(data["approvals_by_type"][1]["approved"],1)
            self.assertEqual(data["pending"],0)

    def test_pending_distinguishes_owned_round_and_ignores_foreign_links(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into item(code,description) values('Item','Synthetic')")
            db.execute("insert into material(id,class,supplier,state) values('M','金属','Other','REVIEW')")
            db.execute("insert into link(item,material,valid_revision) values('Item','M',1)")
            db.execute("insert into task(id,item,supplier,kind,state) values(1,'Item','S','首次认证','REVIEW')")
            db.execute("insert into task(id,supplier,kind,state) values(2,'S','环保调查','REVIEW')")
            db.execute("insert into task_flow_number values(1,'PN-202612210001')")
            db.execute("""insert into flow_review_stage(subject,ref,round_token,reviewer,started_at)
                          values('material',?,'private-token','review','stamp')""",(js(["M",1]),))
            db.execute("insert into flow_review_stage(subject,ref,round_token) values('task','1','private-token')")
            archive(db,"1","submit","2026-12-20T08:00:00+00:00",subject="task",revision=None)
        with closing(connect(self.database)) as db, db, patch("material_auto.review_material",side_effect=AssertionError):
            db.execute("begin")
            data = summary(db,"2026-12-21")
            self.assertEqual(data["pending"],2)
            self.assertIsNone(data["auto_percent"])
            self.assertIsNone(data["avg_hours"])
            self.assertEqual(sum(r["started"] for r in data["owners"]),1)
            self.assertEqual(sum(r["pending"] for r in data["owners"]),2)
            self.assertEqual([r["reason"] for r in data["cases"]],["员工已开始审核","缺少均质材料关联"])
            self.assertEqual(data["cases"][1]["code"],"PN-202612210001")
            self.assertNotIn("private-token",json.dumps(data))

    def test_detail_cap_never_truncates_totals(self):
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into material(id,supplier,state) values(?,'S','REVIEW')",
                           [(f"M{i:03d}",) for i in range(105)])
            data = summary(db,"2026-12-21")
            self.assertEqual((len(data["cases"]),data["pending"]),(100,105))
            self.assertEqual(data["owners"][0]["materials"],105)
            self.assertEqual(data["reasons"],[{"reason":"待核对送审轮次","count":105}])
