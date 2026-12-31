"""No live connection is used by the default SQLite test suite."""
from io import BytesIO
import json
from unittest.mock import patch

from openpyxl import Workbook
from openpyxl.styles import PatternFill

from test_workflows import WorkbenchCase, ITEM, SUPPLIER
import certification_bulk as bulk
from core import Problem, connect, js, one
from erp_record_details import reference_key
from vendor_identity import ITEM_STOP

OTHER = "合成供应商 B"


def original(supplier=SUPPLIER, item=ITEM, brand="自己的品牌", model="M1"):
    return [item, "物料名称", supplier, "旧公司名称", brand, model]


def workbook(*entries, template=False, yellow=()):
    wb = Workbook()
    sheet = wb.active
    if not template:
        sheet.title = bulk.SHEET
        wb.create_sheet("需通知的供应商").append(["忽略"])
    sheet.append([label for key, label in (bulk.manual.COLUMNS if template else bulk.COLUMNS)])
    for i, row in enumerate(entries, 2):
        sheet.append(row)
        if i in yellow:
            sheet[f"A{i}"].fill = PatternFill("solid", fgColor="FFFF00")
    sheet.row_dimensions[2].hidden = True
    output = BytesIO()
    wb.save(output)
    wb.close()
    return output.getvalue()


class CertificationBulk(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.db = db = connect(self.database)
        self.addCleanup(db.close)
        db.execute("insert into item values(?,'测试')", (ITEM,))
        for code, user in ((SUPPLIER, "vendor"), (OTHER, "other")):
            db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                          values(?,?,'','ERP','',1)""", (code, code))
            db.execute("insert into contact(supplier,name,email) values(?,'甲',?)", (code, user + "@example.com"))
            db.execute("insert into relation values(?,?,'M1','自己的品牌',1,'')", (ITEM, code))
            db.execute("insert into supplier_login_device values(?,?,'','','') on conflict do nothing", (user, user))
        db.commit()

    def check(self, *records, **options):
        # Mirror the private JSON storage boundary used by the worker.
        data = workbook(*records, **options)
        return json.loads(js(list(bulk.preview(self.db, data, "共用原因"))))

    def test_independent_sources_in_large_sheet_and_replay_protection(self):
        rows = self.check(*([original()] * 401 + [original(OTHER)]), yellow=(3,))
        self.assertEqual([r["line"] for r in rows if not r["error"]], [2, 403])
        self.assertIn("标黄", rows[1]["error"])
        self.assertIn("重复", rows[400]["error"])
        self.assertNotIn("@example.com", js(rows))
        self.assertIsNone(one(self.db, "select 1 from task"))
        with self.assertRaises(Problem):
            bulk.execute(self.db, rows[1], "review")
        self.db.commit()
        self.db.execute("begin immediate")
        for row in (rows[0], rows[-1]):
            self.assertTrue(bulk.execute(self.db, row, "review").startswith("PN-"))
        self.assertEqual(one(self.db, "select count(*) n from task")["n"], 2)
        with self.assertRaisesRegex(Problem, "在办"):
            bulk.execute(self.db, rows[0], "review")
        self.db.execute("update task set state='CLOSED'")
        with self.assertRaisesRegex(Problem, "变化"):
            bulk.execute(self.db, rows[0], "review")
        self.db.rollback()
        self.assertIsNone(one(self.db, "select 1 from task"))

    def test_changes_to_mail_account_source_and_gate_block_old_preview(self):
        row, = self.check(original())
        for sql, params in [
            ("update contact set email='changed@example.com' where supplier=?", (SUPPLIER,)),
            ("update account set enabled=0 where name='vendor'", ()),
            ("update relation set mpn='M2'", ()),
            ("insert into gate values(?,1,'冻结','review')", (SUPPLIER,)),
            ("update supplier_master set active=0", ()),
            ("update relation set exempt='免认证'", ()),
        ]:
            with self.subTest(sql=sql):
                self.db.execute(sql, params)
                with self.assertRaises(Problem):
                    bulk.execute(self.db, row, "review")
                self.assertIsNone(one(self.db, "select 1 from task"))
                self.db.rollback()

    def test_approved_original_variant_without_rewriting_source(self):
        entry, = self.check(original(model="M2"))
        self.assertIn("原表", entry["note"])
        bulk.execute(self.db, entry, "review")
        self.assertEqual(one(self.db, "select mpn from task")["mpn"], "M2")
        self.assertEqual(one(self.db, "select mpn from relation where supplier=?", SUPPLIER)["mpn"], "M1")
        self.assertIn("在办", self.check(original(model="M2"))[0]["error"])

    def test_small_batch_signature_covers_mailbox_changes_too(self):
        row = dict(item=ITEM, supplier=SUPPLIER, brand="", mpn="", reason="核对", line=2, numeric=[])
        first = bulk.manual.preview(self.db, [row])
        self.assertFalse(first[0]["error"])
        self.db.execute("update contact set email='changed@example.com' where supplier=?", (SUPPLIER,))
        self.assertNotEqual(first, bulk.manual.preview(self.db, first))

    def test_stopped_models_missing_accounts_and_own_brand(self):
        self.db.execute("insert into relation values(?,?,'M2','自己的品牌',0,'')", (ITEM, SUPPLIER))
        self.db.execute("insert into erp_reference values('manufacturers','model',?,'')",
                        (js(dict(item=ITEM, model_name="M3", brand="自己的品牌", active=False)),))
        self.db.execute("update relation set active=0 where supplier=?", (OTHER,))
        self.db.execute("insert into erp_reference values('sources',?,?,'')",
                        (reference_key((ITEM, OTHER, "M1", "自己的品牌")), js(dict(details=dict(remark1=ITEM_STOP)))))
        result = self.check(original(), original(model="M2"), original(model="M3"), original(OTHER),
                            original("630173", brand="飞玥"), original("缺失"), original(brand="飞玥"))
        self.assertFalse(result[0]["error"])
        self.assertIn("停用", result[1]["error"])
        self.assertIn("停用", result[2]["error"])
        self.assertEqual(result[3]["error"], ITEM_STOP)
        self.assertIn("代理商", result[4]["error"])
        self.assertIn("主档", result[5]["error"])
        self.assertFalse(result[6]["error"])

    def test_template_row_reason_errors_and_requirements(self):
        self.db.execute("insert into item values('0123','前导零')")
        row, error, formula = self.check([ITEM, SUPPLIER, "", "", "指定原因"],
                                         [123, SUPPLIER, "", "", ""],
                                         [ITEM, OTHER, "", "=1+2", ""], template=True)
        self.assertEqual(row["plan"]["reason"], "指定原因")
        self.assertIn("前导零", error["error"])
        self.assertIn("公式", formula["error"])
        with self.assertRaises(Problem):
            list(bulk.preview(self.db, workbook(original()), ""))
        with patch.object(bulk, "LIMIT", 1), self.assertRaises(Problem):
            self.check(original(), original(OTHER))
