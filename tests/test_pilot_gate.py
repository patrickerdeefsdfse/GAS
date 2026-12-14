from core import connect, control, initialize
from test_workflows import DatabaseCase


class PilotGateTests(DatabaseCase):
    def test_trial_tasks_do_not_gate_real_purchases_or_commitments(self):
        initialize(self.database)
        db = connect(self.database)
        self.addCleanup(db.close)
        db.execute("begin immediate")
        def task(code, due):
            db.execute("insert into item(code,description) values(?,?)", (code,code))
            return db.execute("insert into task(item,supplier,kind,state,due) values(?,'supplier','首次认证','REVIEW',?)",
                              (code,due)).lastrowid
        day = '2026-12-11'
        task('QA-PILOT-X-01','2026-12-01')
        task('QA-PILOT-X-02',None)
        for action in ('purchase','promise'):
            self.assertTrue(control(db,'supplier',action,day)['allowed'])
        expired=task('FORMAL-QA-PILOT-01','2026-12-02')
        undated=task('FORMAL-02',None)
        for action in ('purchase','promise'):
            result=control(db,'supplier',action,day)
            self.assertFalse(result['allowed'])
            self.assertEqual([r['id'] for r in result['overdue']],[expired])
            self.assertEqual([r['id'] for r in result['unknown_due']],[undated])
