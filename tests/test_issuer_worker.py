"""Only synthetic database rows. No outbound network calls or real report URLs."""
from datetime import datetime, timedelta, timezone
import hashlib
from unittest.mock import patch

from core import connect, initialize, one, rows
import flow_review
import report_issuer_worker as worker
from test_workflows import DatabaseCase


class IssuerWorkerTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=connect(self.database)
        self.addCleanup(self.db.close)
        self.lookup=self.enterContext(patch("report_issuer._lookup",return_value=("NO_CODE","无二维码","","",None)))
        with self.db as db:
            for code in ("V1","QA-GPCM-SUPPLIER","V2"):
                db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                              values(?,?,'','ERP','',1)""",(code,code))
            db.execute("update supplier_master set active=0 where code='V2'")
            self.cutoff=self.report("OLD")[0]

    def report(self,mid,*,vendor="V1",kind="TEST",revision=1,content=None,issued="2026-10-15",number="R1"):
        data=content or mid.encode()
        sha=hashlib.sha256(data).hexdigest()
        db=self.db
        db.execute("""insert into material(id,name,supplier,state,revision) values(?,'Product',?,'REVIEW',?)
                      on conflict(id) do update set revision=excluded.revision""",(mid,vendor,revision))
        ident=db.execute("""insert into evidence(material,revision,kind,number,issued,filename,sha,data,values_json)
                           values(?,?,?,?,?,'report.pdf',?,?,'{}')""",(mid,revision,kind,number,issued,sha,data)).lastrowid
        mat=one(db,"select * from material where id=?",mid)
        flow_review.set_submitted(db,mat)
        flow_review.capture(db,mat,"submit",vendor)
        return ident,sha

    def test_retired_timer_cannot_run_issuer_or_upload_checks(self):
        with patch.object(worker,"connect") as connect, patch.object(worker,"run_check") as lookup, \
                patch("supplier_issuer.process") as process:
            self.assertEqual(worker.main(["--after-id","15"]),0)
            connect.assert_not_called()
            process.assert_not_called()
            lookup.assert_not_called()

    def test_preview_then_only_three_each_run_no_replay(self):
        with self.db as db:
            ids=[self.report(f"M{i}",kind="ROHS" if i==1 else "TEST")[0] for i in range(4)]
        for bad in (None,True,0,-1,2**63):
            with self.assertRaises(ValueError):
                worker.run(self.db,bad)
        self.assertEqual(worker.run(self.db,self.cutoff,preview=True)["selected"],3)
        self.lookup.assert_not_called()
        self.assertEqual(worker.run(self.db,self.cutoff)["processed"],3)
        self.assertEqual(worker.run(self.db,self.cutoff)["processed"],1)
        self.assertEqual(worker.run(self.db,self.cutoff)["selected"],0)
        self.assertEqual(self.lookup.call_count,4)
        checked=rows(self.db,"select evidence_id,actor from evidence_issuer_lookup order by evidence_id")
        self.assertEqual(checked,[dict(evidence_id=n,actor=worker.ACTOR) for n in ids])

    def test_reused_historical_replaced_withdrawn_and_qa_reports_never_checked(self):
        with self.db as db:
            self.report("M1",content=b"OLD")
            self.report("M2",kind="MSDS")
            self.report("M3",vendor="QA-GPCM-SUPPLIER")
            self.report("M4",vendor="V2")
            self.report("QA-OTHER")
            self.report("M5")
            db.execute("update material set state='DRAFT' where id='M5'")
            self.report("M6")
            self.report("M6",revision=2)  # New evidence ID, same carried-over PDF.
            self.report("M7")
            flow_review.capture(db,one(db,"select * from material where id='M7'"),"withdraw","V1")
            self.report("M8")
            db.execute("insert into item values('QA-PILOT-01','pilot')")
            db.execute("insert into link(item,material,valid_revision) values('QA-PILOT-01','M8',1)")
            _,sha=self.report("M9")
            for version,digest in [(1,sha),(2,"")]:
                db.execute("""insert into material_file_version values(
                           'M9',1,'TEST','primary',?,?,'fixture.pdf','V1','')""",(version,digest))
            self.report("M10",content=b"newest")
            self.report("M10",number="R2",content=b"older issue date",issued="2026-05-01")
        self.assertEqual(worker.run(self.db,self.cutoff)["processed"],1)
        self.lookup.assert_called_once_with(b"newest")

    def test_only_active_production_supplements_qualify_for_issuer_check(self):
        with self.db as db:
            db.execute("update supplier_master set source='业务补录'")
            self.report("NEW")
            self.report("STOP",vendor="V2")
            self.report("QA",vendor="QA-GPCM-SUPPLIER")
        self.assertEqual(worker.run(self.db,self.cutoff,preview=True)["selected"],1)
        self.lookup.assert_not_called()

    def test_no_manual_or_comparison_override(self):
        with self.db as db:
            db.execute("""insert into evidence_verification values(?,?,1,'MATCH','issuer_reply','ref','','staff','')""",
                       self.report("MANUAL"))
            db.execute("""insert into evidence_pdf_comparison values(?,?,1,'IDENTICAL',null,'ref','{}','staff','')""",
                       self.report("COMPARED"))
            db.execute("insert into evidence_official_pending values(?,?,'hash','ref','staff','')",self.report("PENDING"))
        self.assertEqual(worker.run(self.db,self.cutoff)["selected"],0)
        self.lookup.assert_not_called()

    def test_only_unavailable_retries_after_half_hour_three_total(self):
        self.lookup.return_value=("UNAVAILABLE","网络不可用","","",None)
        with self.db:
            self.report("NEW")
        for i in range(3):
            self.assertEqual(worker.run(self.db,self.cutoff)["processed"],1)
            self.assertEqual(worker.run(self.db,self.cutoff)["selected"],0)
            with self.db as db:
                stamp=(datetime.now(timezone.utc)-timedelta(minutes=31)).isoformat()
                db.execute("update evidence_issuer_lookup set checked_at=?",(stamp,))
        self.assertEqual(worker.run(self.db,self.cutoff)["selected"],0)
        self.assertEqual(self.lookup.call_count,3)

    def test_new_snapshot_for_each_check_rollback_failure_and_skip_concurrent_withdrawal(self):
        with self.db as db:
            self.report("FIRST")
            self.report("NEXT")
            self.report("LAST")
        def offline(data):
            if data==b"FIRST":
                with self.db as db:
                    db.execute("update material set state='DRAFT' where id='NEXT'")
                raise ValueError("no sensitive values in logs")
            return "NO_CODE","无二维码","","",None
        self.lookup.side_effect=offline
        self.assertEqual(worker.run(self.db,self.cutoff),dict(selected=3,processed=1,skipped=1,errors=1))
        self.assertEqual([args.args[0] for args in self.lookup.call_args_list],[b"FIRST",b"LAST"])
