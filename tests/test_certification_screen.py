import json
from contextlib import closing
from copy import deepcopy

import a18_policy
import test_certification_decision as fixtures
from certification_review import review_data
from certification_screen import screen
from core import connect, one
from reports import ROHS_KEYS
from test_workflows import WorkbenchCase


class CertificationScreenTests(WorkbenchCase):
    def submit_review(self):
        values = dict.fromkeys(ROHS_KEYS, "ND")
        # A mix of numerical metal results and ND requires a packaging sum bound.
        values.update({"DIBP":0, "Cr6+":"Negative"})
        fixtures.CertificationDecisionTests.submit(self, values=values, usage_path=[dict(name="普通", qty=1)])

    def bind_readings(self, db):
        row = one(db, "select * from evidence where id=?", self.report)
        db.execute("""insert into report_metadata(evidence_id,issuer,conclusion) values(?,?,?)
            on conflict(evidence_id) do update set issuer=excluded.issuer,conclusion=excluded.conclusion""",
                   (self.report, "测试检测机构", "合格"))
        fields = dict(number=row["number"], issued=row["issued"], issuer="测试检测机构", sample_name="TEST-ALLOY")
        summary = dict(version="1.5", source_sha=row["sha"], kind="TEST", sample="", available_samples=[],
                       page_count=2,completed_pages=[1,2],whole_report=True,unread_pages=[],
                       fields={key:dict(value=value, page=1) for key,value in fields.items()},
                       spec_check=dict(standard="A18", source_sha=a18_policy.SHA256, status="checked", hits=[]),
                       preliminary=dict(status="pass", reasons=[]),
                       readings=[dict(key=k, raw="0.00" if k=="DIBP" else "N.D.", value=0.0 if k=="DIBP" else "ND",
                                      unit="mg/kg", page=2) for k in ROHS_KEYS])
        db.execute("insert into supplier_report_reading(evidence_id,summary_json) values(?,?)",
                   (self.report, json.dumps(summary)))
        return summary

    def bind_issuer(self, db):
        db.execute("""insert into evidence_pdf_comparison(evidence_id,sha,version,status,official_sha,
            reference,details,actor,created_at) select id,sha,1,'IDENTICAL',sha,'测试回执','{}','review',
            '2026-12-17' from evidence where id=?""", (self.report,))

    def test_current_review_only_verified_complete_nd_and_zero_is_eligible(self):
        self.submit_review()
        with closing(connect(self.database)) as db, db:
            task = one(db, "select * from task where id=?", self.task)
            missing = screen(db, task, *review_data(db, task))
            self.assertEqual(missing["status"], "MANUAL")
            self.assertIn("缺少原件识别结果", missing["reasons"])
            self.bind_readings(db)
            unverified = screen(db, task, *review_data(db, task))
            self.assertEqual(unverified["unverified_count"], 1)
            self.assertEqual(unverified["reasons"], ["尚未验真，需人工核实"])
            self.bind_issuer(db)
            data = review_data(db, task)
            self.assertEqual(data[2]["screen"], screen(db, task, *data))
            self.assertEqual(data[2]["screen"],
                             dict(status="ELIGIBLE", reasons=[], unverified_count=0, report_count=1))
            self.assertEqual(one(db, "select state from task where id=?", self.task)["state"], "REVIEW")
            for status in ("NOT_CHECKED","UNVERIFIABLE","DIFFERENT","AWAITING_COMPARISON","ISSUER_MATCH","STAMP_VERIFIED"):
                with self.subTest(issuer=status):
                    a, c, r = deepcopy(data)
                    r["materials"][0]["engineer_reports"][0]["third_party"]["status"] = status
                    result = screen(db, task, a, c, r)
                    self.assertEqual(result["status"], "ELIGIBLE" if status == "STAMP_VERIFIED" else "MANUAL")
            for field in ("exemption", "missing", "required_scopes", "exemption_issue", "verdict"):
                with self.subTest(finding=field):
                    a, c, r = deepcopy(data)
                    a["details"][0][field] = "FAIL"
                    self.assertEqual(screen(db, task, a, c, r)["status"], "MANUAL")
            for field in ("review_points", "blocking_reasons", "exemption_note"):
                with self.subTest(review=field):
                    a, c, r = deepcopy(data)
                    r[field] = ["待核实"]
                    self.assertEqual(screen(db, task, a, c, r)["status"], "MANUAL")
            self.assertEqual(screen(db, {**task, "state":"CLOSED"}, *data)["status"], "MANUAL")

    def test_stale_incomplete_negative_or_ambiguous_original_is_never_eligible(self):
        self.submit_review()
        with closing(connect(self.database)) as db, db:
            task = one(db, "select * from task where id=?", self.task)
            summary = self.bind_readings(db)
            self.bind_issuer(db)
            for patch in (
                dict(source_sha="stale"), dict(unread_pages=[1]),
                dict(whole_report=False),dict(page_count=None),dict(completed_pages=[1]),dict(completed_pages=[1,1]),
                dict(page_count=1,completed_pages=[1]),
                dict(readings=[dict(row,read_source="MODEL") for row in summary["readings"]]),
                dict(readings=[dict(row,mdl_raw="80 ppm") if row["key"]=="Cd" else row for row in summary["readings"]]),
                dict(preliminary=dict(status="pending", reasons=[dict(reason="unverified_bound", key="Hg")])),
                dict(readings=summary["readings"][:-1]),
                dict(readings=[dict(row, value=1) if row["key"] == "Pb" else row for row in summary["readings"]]),
                dict(fields={**summary["fields"], "conclusion":dict(value="不合格", page=1)}),
                dict(spec_check={**summary["spec_check"], "hits":[dict(type="exemption")]}),
            ):
                with self.subTest(change=list(patch)):
                    db.execute("update supplier_report_reading set summary_json=? where evidence_id=?",
                               (json.dumps({**summary, **patch}), self.report))
                    self.assertEqual(screen(db, task, *review_data(db, task))["status"], "MANUAL")

    def test_equivalent_mass_suffixes_only_with_consistent_source_units(self):
        self.submit_review()
        with closing(connect(self.database)) as db, db:
            task = one(db, "select * from task where id=?", self.task)
            summary = self.bind_readings(db)
            self.bind_issuer(db)
            target = next(row for row in summary["readings"] if row["key"]=="DIBP")
            for raw,unit,expected in [("0.00 mg/kg","mg/kg","ELIGIBLE"),("0 ppm","ppm","ELIGIBLE"),
                                       ("<0.5 mg/kg","mg/kg","MANUAL"),("0 ppm","µg/cm²","MANUAL"),
                                       ("0.1 ppm","ppm","MANUAL"),("0–1","ppm","MANUAL")]:
                with self.subTest(raw=raw,unit=unit):
                    target.update(raw=raw, source_unit=unit)
                    db.execute("update supplier_report_reading set summary_json=? where evidence_id=?",
                               (json.dumps(summary), self.report))
                    self.assertEqual(screen(db, task, *review_data(db, task))["status"],expected)
