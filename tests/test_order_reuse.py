"""Order reuse requires a same-source approval snapshot and current valid evidence."""
import os
from contextlib import closing
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from test_workflows import ITEM, MATERIAL, ORDER, RELATION, WorkbenchCase, future_clock
from core import connect, one
from reports import max_expiry


class OrderReuseTest(WorkbenchCase):
    def certify(self):
        task = self.setup_material()
        self.publish()
        self.act("link",self.link(),"vendor")
        self.standard()
        result = self.act("close",{"task":task})
        self.assertTrue(result["reusable"])
        return task

    def next_order(self, suffix="2", **source):
        return self.act("order",{**ORDER,"event_id":"NEXT-"+suffix,"order_no":"PO-"+suffix,
                                  **source},"erp")

    def test_valid_same_source_reuses_approved_snapshot_and_replay_is_idempotent(self):
        certified = self.certify()
        result = self.next_order()
        self.assertEqual(result["status"],"REUSED")
        self.assertEqual(result["task"],certified)
        self.assertEqual(result["versions"],{"公司":"TEST1"})
        self.assertTrue(result["approved_at"].endswith("+00:00"))
        self.assertEqual(len(result["fingerprint"]),64)
        self.assertEqual(self.next_order(),result)
        overview = self.get("/api/overview").json
        self.assertEqual(len(overview["tasks"]),1)
        self.assertEqual(overview["tasks"][0]["state"],"CLOSED")
        self.assertEqual(len([n for n in overview["notices"] if n["kind"]=="任务下发"]),1)

    def test_expired_reports_reopen_once_without_resetting_existing_pending_deadline(self):
        certified = self.certify()
        with patch("core.date",future_clock(31)):
            reopened = self.next_order()
        self.assertEqual(reopened["status"],"OPEN")
        self.assertNotEqual(reopened["task"],certified)
        with closing(connect(self.database)) as db:
            due = one(db,"select due from task where id=?",reopened["task"])["due"]
        with patch("core.date",future_clock(40)):
            repeated = self.next_order("3")
        self.assertEqual(repeated["task"],reopened["task"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select due from task where id=?",repeated["task"])["due"],due)

    def test_missing_original_reopens_even_when_snapshot_and_measurements_match(self):
        self.certify()
        next(Path(os.environ["ENV_ATTACHMENT_DIR"]).rglob("*.pdf")).unlink()
        self.assertEqual(self.next_order()["status"],"OPEN")

    def test_new_rule_version_requires_new_certification_even_if_current_values_pass(self):
        self.certify()
        self.standard(limit=600,version="V2")
        self.assertEqual(self.judge()["verdict"],"PASS")
        self.assertEqual(self.next_order()["status"],"OPEN")

    def test_link_change_and_restore_do_not_reuse_an_old_approval(self):
        self.certify()
        link = self.get("/api/material",{"material":MATERIAL}).json["links"][0]
        for weight in (200,100):
            changed = self.act("link",{**self.link(weight=weight),"link_id":link["id"]})
            self.assertEqual(changed["valid_revision"],0)
            self.act("confirm_link",{"link_id":link["id"]})
        self.assertEqual(self.judge()["verdict"],"PASS")
        self.assertEqual(self.next_order()["status"],"OPEN")

    def test_revision_uses_pending_recertification_then_latest_new_approval(self):
        self.certify()
        revision = self.act("revise",{"material":MATERIAL,"revision":1,"reason":"新报告"},"vendor")
        task = revision["tasks"][0]
        def status():
            return self.get("/api/erp/v1/certifications",RELATION,"erp").json["DATA"]["sources"][0]
        current = status()
        self.assertEqual((current["task_id"],current["workflow_state"]),(task,"AWAITING_RECEIPT"))
        manual = self.post("/api/admin/manual_issue",{**RELATION,"reason":"人工检查遗漏下发"}).json
        self.assertEqual(manual,{"task_id":task,"existing":True})
        result = self.next_order()
        self.assertEqual((result["status"],result["task"]),("OPEN",task))
        self.act("receive",{"task":task},"vendor")
        self.publish(rev=2,lead=250)
        self.act("link",self.link(),"vendor")
        # Transitional reports may still carry stored dates beyond current policy.
        with closing(connect(self.database)) as db, db:
            db.execute("update evidence set expires=? where material=? and revision=2",
                       ((date.today()+timedelta(days=730)).isoformat(),MATERIAL))
            issued=one(db,"select issued from evidence where material=? and revision=2 and kind='TEST'",MATERIAL)["issued"]
        self.assertTrue(self.act("close",{"task":task})["reusable"])
        result = self.next_order("3")
        self.assertEqual((result["status"],result["task"]),("REUSED",task))
        current = status()
        self.assertEqual((current["task_id"],current["workflow_state"],current["certification_state"]),
                         (task,"COMPLETED","CURRENT"))
        self.assertEqual(current["report_valid_until"],max_expiry("TEST",issued))

    def test_unsigned_completed_task_does_not_accept_first_receipt(self):
        task = self.make_order()
        with closing(connect(self.database)) as db, db:
            db.execute("update task set state='CLOSED' where id=?",(task,))
        self.act("receive",{"task":task},"vendor",400)
        self.assertIsNone(self.get(f"/api/tasks/{task}",user="vendor").json["task"]["received"])

    def test_task_evidence_keeps_closing_reports_and_weights_after_material_changes(self):
        task = self.setup_material()
        self.publish()
        link_id = self.act("link",self.link(weight=120),"vendor")["link_id"]
        self.standard()
        with closing(connect(self.database)) as db, db:
            db.execute("update evidence set expires=? where material=? and kind='TEST'",
                       ((date.today()+timedelta(days=730)).isoformat(),MATERIAL))
            db.execute("update evidence set expires=null where material=? and kind='MSDS'",(MATERIAL,))
        route = f"/api/tasks/{task}"
        current = self.get(route,user="vendor").json
        self.assertEqual(current["evidence_source"],"current")
        self.assertEqual(len(current["reports"]),2)
        for report in current["reports"]:
            self.assertEqual(report["expires"],max_expiry(report["kind"],report["issued"]))
        self.assertTrue(self.act("close",{"task":task})["reusable"])
        revision = self.act("revise",{"material":MATERIAL,"revision":1},"vendor")
        self.act("link",{**self.link(weight=200),"link_id":link_id})
        latest = self.get(f"/api/tasks/{revision['tasks'][0]}").json
        self.assertEqual((latest["links"][0]["revision"],latest["links"][0]["weight"]),(2,200))
        for user in ("vendor","review"):
            with self.subTest(user=user):
                archived = self.get(route,user=user).json
                self.assertEqual(archived["evidence_source"],"certification_snapshot")
                self.assertEqual((archived["links"][0]["revision"],archived["links"][0]["weight"],
                                  archived["links"][0]["grams"]),(1,120,current["links"][0]["grams"]))
                self.assertEqual(sorted(archived["reports"],key=lambda report:report["id"]),
                                 sorted(current["reports"],key=lambda report:report["id"]))

    def test_item_export_separates_workflow_status_and_published_report_expiry(self):
        self.certify()
        self.act("revise", {"material": MATERIAL, "revision": 1, "report_kind": "TEST"}, "vendor")
        self.upload("TEST", "TEST-2", {"Pb": 200}, life=120)
        with patch("reports.date", future_clock(31)):
            library = self.get("/api/material", {"material": MATERIAL}, "vendor").get_json()["material"]
            response = self.get("/api/item", {"item": ITEM, "export": "1"})
        book = load_workbook(BytesIO(response.data), read_only=True)
        try:
            headings, values = book.active.values
        finally:
            book.close()
        entry = dict(zip(headings, values))
        self.assertEqual((entry["物料编码"], entry["均质材料编码"], entry["版本"]), (ITEM, MATERIAL, 2))
        self.assertEqual((library["report_status"], entry["流程状态"], entry["报告状态"], entry["关联状态"]),
                         ("已过期", "草稿", "已过期", "待重认证"))
        self.assertIn("TEST-2（第 2 版", entry["当前版本报告"])
        self.assertIn(f"TEST-1（第 1 版，失效日期 {library['rohs_expires']}）", entry["报告状态依据"])
        self.assertNotIn("TEST-2", entry["报告状态依据"])
        self.assertAlmostEqual(entry["用量重量（g）"], .1)
        self.get("/api/item", {"item": ITEM, "export": "1"}, "vendor", 400)

    def test_closed_legacy_task_without_snapshot_requires_new_certification(self):
        certified = self.certify()
        with closing(connect(self.database)) as db, db:
            db.execute("delete from task_certification where task_id=?",(certified,))
            db.execute("delete from flow_review_archive where subject='task' and ref=?",(str(certified),))
        detail = self.get(f"/api/tasks/{certified}").json
        self.assertEqual(detail["evidence_source"],"legacy_current")
        self.assertIn("历史结案未保存快照",detail["links_caption"])
        self.assertIn("历史结案未保存快照",detail["report_caption"])
        self.assertEqual(self.judge()["verdict"],"PASS")
        self.assertEqual(self.next_order()["status"],"OPEN")

    def test_other_mpn_does_not_reuse_same_supplier_materials(self):
        certified = self.certify()
        self.act("relation",{**RELATION,"active":False},"erp")
        self.act("relation",{**RELATION,"mpn":"OTHER-MPN","active":True},"erp")
        self.assertEqual(self.judge()["verdict"],"PASS")
        result = self.next_order(mpn="OTHER-MPN")
        self.assertEqual(result["status"],"OPEN")
        self.assertNotEqual(result["task"],certified)

    def test_other_brand_does_not_reuse_same_supplier_materials(self):
        certified = self.certify()
        self.act("relation",{**RELATION,"active":False},"erp")
        self.act("relation",{**RELATION,"brand":"OTHER-BRAND","active":True},"erp")
        self.assertEqual(self.judge()["verdict"],"PASS")
        result = self.next_order(brand="OTHER-BRAND")
        self.assertEqual(result["status"],"OPEN")
        self.assertNotEqual(result["task"],certified)

    def test_other_supplier_does_not_borrow_certified_source(self):
        certified = self.certify()
        self.act("relation",{**RELATION,"supplier":"OTHER-SUPPLIER","active":True},"erp")
        result = self.next_order(supplier="OTHER-SUPPLIER")
        self.assertEqual(result["status"],"OPEN")
        self.assertNotEqual(result["task"],certified)

    def test_pending_partial_mpn_cannot_cover_a_different_mpn(self):
        pending = self.make_order()
        with closing(connect(self.database)) as db, db:
            db.execute("update task set mpn=?,brand=null where id=?",("OTHER-MPN",pending))
        self.assertNotEqual(self.next_order()["task"],pending)

    def test_pending_partial_brand_cannot_cover_a_different_brand(self):
        pending = self.make_order()
        with closing(connect(self.database)) as db, db:
            db.execute("update task set mpn=null,brand=? where id=?",("OTHER-BRAND",pending))
        self.assertNotEqual(self.next_order()["task"],pending)

    def test_matching_partial_pending_source_keeps_existing_deadline(self):
        pending = self.make_order()
        with closing(connect(self.database)) as db, db:
            db.execute("update task set brand=null where id=?",(pending,))
        self.assertEqual(self.next_order()["task"],pending)

    def test_new_order_context_uses_the_same_normalized_keys_as_relation_matching(self):
        self.act("item",{"item":RELATION["item"],"description":"source normalization"},"erp")
        self.act("relation",{**RELATION,"active":True},"erp")
        result = self.act("order",{**ORDER,"mpn":" "+RELATION["mpn"]+" ",
                                    "brand":" "+RELATION["brand"]+" "},"erp")
        with closing(connect(self.database)) as db:
            task = one(db,"select mpn,brand from task where id=?",result["task"])
        self.assertEqual(task,{"mpn":RELATION["mpn"],"brand":RELATION["brand"]})

