"""Stable fallback routing for material and item certification, including pre-upgrade rounds."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

from app import account, app_for
from core import connect, initialize, one, rows
from flow_review import align_certification_reviews, assign_pending_reviewers, set_submitted, stage, subject
from rd_config import eligible_owners, reviewers_for_items
from test_workflows import DatabaseCase


TEAM = ["iam:M00100", "iam:M00200", "iam:M00300"]


class RotationTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        with closing(connect(self.database)) as db, db:
            for person in TEAM + ["iam:M00400"]:
                account(db, person, "fixture-account", "reviewer")
                db.execute("insert into iam_directory_account(account_no,display_name,status) values(?,?,1)",
                           (person[4:], "测试"+person[4:]))
            for person in TEAM:
                db.execute("insert into rd_owner(employee,display_name) values(?,?)", (person[4:], person))
            db.executemany("insert into rd_category(id,code,category,owner) values(?,?,?,?)", [
                ("a","3000","类别甲","M00300"), ("b","3001","类别乙","M00300"),
                ("c","3002","类别丙","M00200"), ("d","3002","类别丁","M00100"),
                ("e","3003","类别戊",None),
            ])

    def test_backfill_preserves_round_claims_and_history_then_continues_after_restart(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into item(code,description) values('R30000','合成物料')")
            db.execute("insert into task(id,item,kind,state) values(1,'R30000','首次认证','REVIEW')")
            db.executemany("insert into task(id,kind,state) values(?,?,?)", [
                (2,"首次认证","REVIEW"), (3,"变更重认证","REVIEW"), (4,"首次认证","REVIEW"),
                (5,"环保调查","REVIEW"), (6,"首次认证","OPEN"), (7,"首次认证","DONE"),
            ])
            db.execute("insert into material(id,state,revision) values('MAT-1','REVIEW',2)")
            db.execute("insert into material(id,state,revision) values('MAT-2','DRAFT',1)")
            db.executemany("""insert into flow_review_stage(subject,ref,round_token,reviewer,started_at)
                              values(?,?,?,?,?)""", [
                ("task","2","keep-token",None,None), ("task","3","old","iam:M00400",None),
                ("task","4","claimed","iam:M00400","started"),
            ])
        app_for(self.database)
        with closing(connect(self.database)) as db, db:
            self.assertEqual(assign_pending_reviewers(db), 0)
            stages = {(r["subject"],r["ref"]):r for r in rows(db, "select * from flow_review_stage")}
            mat_key = subject({"id":"MAT-1","revision":2})
            self.assertEqual(set(stages), {("task","1"),("task","2"),("task","3"),("task","4"),mat_key})
            self.assertEqual(stages["task","1"]["reviewer"], TEAM[2])
            self.assertEqual(stages["task","2"]["reviewer"], TEAM[0])
            self.assertEqual(stages["task","2"]["round_token"], "keep-token")
            self.assertEqual(stages["task","3"]["reviewer"], "iam:M00400")
            self.assertEqual(stages["task","4"]["started_at"], "started")
            self.assertEqual(stages[mat_key]["reviewer"], TEAM[1])
            self.assertIsNone(stages[mat_key]["started_at"])
            self.assertEqual(one(db,"select count(*) n from audit where action='研发配置自动分派'")["n"],3)
            self.assertEqual(one(db,"select count(*) n from notice")["n"],0)
            # Previewing unresolved and ambiguous items must not consume a turn.
            self.assertEqual(reviewers_for_items(db,["R30020","R30030"]),{"R30020":None,"R30030":None})
            for i,item in enumerate(["R30020","R30030","UNKNOWN","R30020"]):
                task = dict(id=20+i, kind="首次认证", item=item)
                set_submitted(db,task,route=True)
                self.assertEqual(stage(db,task)["reviewer"], TEAM[(2+i)%3])

    def test_inactive_owners_and_empty_pool_never_fall_through_to_unrelated_employees(self):
        with closing(connect(self.database)) as db, db:
            db.execute("update account set enabled=0 where name=?", (TEAM[0],))
            db.execute("update account set role='reader' where name=?", (TEAM[1],))
            db.execute("update iam_directory_account set status=0 where account_no=?", (TEAM[2][4:],))
            self.assertEqual(eligible_owners(db), [])
            task = dict(id=1, kind="首次认证", item="R30001")
            db.execute("insert into item(code,description) values('R30001','合成物料')")
            db.execute("insert into task(id,item,kind,state) values(1,'R30001','首次认证','REVIEW')")
            set_submitted(db,task,route=True)
            self.assertIsNone(stage(db,task)["reviewer"])
            self.assertEqual(assign_pending_reviewers(db), 0)
            self.assertIsNone(one(db,"select * from rd_review_rotation"))
            db.execute("update account set enabled=1 where name=?", (TEAM[0],))
            self.assertEqual(assign_pending_reviewers(db), 1)
            self.assertEqual(stage(db,task)["reviewer"], TEAM[0])

    def test_shared_pending_revisions_follow_actual_parent_and_preserve_claim(self):
        with closing(connect(self.database)) as db, db:
            for n in (1,2,3):
                db.execute("insert into item(code,description) values(?,?)",("X"+str(n),"料号"))
                db.execute("insert into task(id,item,supplier,kind,state) values(?,?,'V','首次认证','REVIEW')",
                           (n,"X"+str(n)))
                db.execute("insert into flow_review_stage values('task',?,?,?,null)",(str(n),str(n),TEAM[n-1]))
            for n in range(1,6):
                db.execute("insert into material(id,state,revision,supplier) values(?,'REVIEW',1,?)",
                           ("M"+str(n),"W" if n==4 else "V"))
                db.execute("insert into flow_review_stage values('material',?,'original',?,null)",
                           (subject(dict(id="M"+str(n),revision=1))[1],TEAM[2]))
            for item,material in ((1,1),(1,2),(2,2),(2,3),(1,4),(1,5),(3,5)):
                db.execute("insert into link(item,material,valid_revision) values(?,?,?)",
                           ("X"+str(item),"M"+str(material),-1 if material==5 else 1))
            self.assertEqual(align_certification_reviews(db,"W"),0)
            self.assertEqual(align_certification_reviews(db,"V"),4)
            self.assertEqual(align_certification_reviews(db),0)
            for n in range(1,6):
                current=stage(db,dict(id="M"+str(n),revision=1))
                self.assertEqual(current["round_token"],"original")
                self.assertEqual(current["reviewer"],TEAM[0] if n<=3 else TEAM[2])
            self.assertEqual(stage(db,dict(id=2,kind="首次认证"))["reviewer"],TEAM[0])
            self.assertEqual(stage(db,dict(id=3,kind="首次认证"))["reviewer"],TEAM[2])
            db.execute("update flow_review_stage set started_at='claimed',reviewer=? where ref='2'",(TEAM[1],))
            self.assertEqual(align_certification_reviews(db),4)
            self.assertEqual(stage(db,dict(id="M1",revision=1))["reviewer"],TEAM[1])
            self.assertEqual(stage(db,dict(id=2,kind="首次认证"))["started_at"],"claimed")

    def test_concurrent_submissions_rotate_once_per_transaction(self):
        barrier = Barrier(3)
        def submit(index):
            barrier.wait(timeout=15)
            with closing(connect(self.database)) as db, db:
                db.execute("begin immediate")
                task = dict(id=index,kind="变更重认证",item="UNKNOWN")
                set_submitted(db,task,route=True)
                return stage(db,task)["reviewer"]
        with ThreadPoolExecutor(max_workers=3) as workers:
            self.assertCountEqual(list(workers.map(submit,range(1,4))), TEAM)
