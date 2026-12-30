"""Product smelters come from the BOM's declared manufacturers, without supplier inference."""
from contextlib import closing
from io import BytesIO
from unittest.mock import Mock

from openpyxl import load_workbook

from core import Problem, js
from database import connect, initialize
from erp import bom_record
from erp_legacy_bom import PROJECT, project_bom
from erp_record_details import store_reference
from mineral_bom import product_rows, product_workbook, resolve_bom
from test_workflows import DatabaseCase


ERP = {"name":"test", "role":"integration"}


def entry(n, **attrs):
    return {"cid":f"CID{n:06d}", "name":f"冶炼厂 {n}", "metal":"Gold", "country":"CN", **attrs}


class MineralBomTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = self.enterContext(closing(connect(self.database)))
        for vendor in ("A","B"):
            self.db.execute("""insert into supplier_master(code,name,source,address,synced_at,active)
                               values(?,?,'ERP','','',1)""",(vendor,"供应商 "+vendor))
        for item in ("01","02","03","04"):
            self.db.execute("insert into item(code,description) values(?,?)",(item,"料号 "+item))
        self.db.execute("insert into mineral_blob(sha,data) values('h',?)",(b"synthetic",))
        self.db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,evaluated)
                        values('ref',null,'','RMAP','Q4','test.xlsx','h','2026-12-01',1,?)""",
                        (js([entry(1,status="Conformant"),entry(2,status="Non-Conformant")]),))

    def bom(self, *lines):
        bom_record(self.db, dict(project="P",bom="B",version="V1",source_version=1,
                   components=[dict(quantity="2", **r) for r in lines]), ERP)

    def report(self, ident, factory, entries, *, vendor="A", kind="CMRT", stamp="2026-12-01", submitted=1):
        self.db.execute("""insert into mineral_task(id,supplier,title,year,requirements,due,state,created,creator,updated)
                         values(?,?,'调查',2026,'','2027-01-01','COMPLETE',?,'review',?)""",
                        (ident,vendor,stamp,stamp))
        self.db.execute("""insert into mineral_file(id,task,factory,kind,version,filename,sha,created,active,evaluated,submitted)
                         values(?,?,?,?,'3','test.xlsx','h',?,1,?,?)""",
                        (ident,ident,factory,kind,stamp,entries if isinstance(entries,str) else js(entries),submitted))

    def manufacturer(self, code, name, model="A", active=True):
        store_reference(self.db,"manufacturers",(code,name,model),dict(
            item=code,manufacturer_name=name,model_name=model,active=active))

    def test_uses_bom_model_and_latest_per_canonical_factory_kind_across_suppliers(self):
        self.bom(dict(item="01",manufacturer_model="上海维安(CB-HFT/φ12/黑色)"),
                 dict(item="02",manufacturer_model="维安（M）"),
                 dict(item="03",remark1="厂家型号：乙厂(A)"),
                 dict(item="04",remark2="备注里只有维安"))
        self.db.execute("insert into relation values('04','A','Part','维安',1,'')")
        self.db.execute("insert into bom_source values('P','B','04','A','test','')")
        self.manufacturer("01","乙厂")
        self.report("prior","上海维安",[entry(4)])
        self.report("latest"," 维安 ",[entry(1),entry(1),entry(2)],vendor="B",stamp="2026-12-02T18:00:00+00:00")
        self.report("other-kind","上海维安",[entry(5,metal="Cobalt")],kind="EMRT")
        self.report("draft","上海维安",[entry(7)],stamp="2026-12-05",submitted=0)
        self.report("branch","上海维安（分公司）",[entry(8)],stamp="2026-12-06")
        self.report("other","乙厂",[entry(1),entry(3)])
        facilities, members = product_rows(self.db,"P","B")
        self.assertEqual([r["factory"] for r in members],["上海维安","上海维安","乙厂","未获取"])
        self.assertEqual([r["match"] for r in members],["已匹配","已匹配","已匹配","原厂缺失"])
        self.assertIn("2026-12-03",members[0]["sent_date"])
        data = {r["cid"]:r for r in facilities}
        self.assertEqual(set(data),{"CID000001","CID000002","CID000003","CID000005"})
        first = data["CID000001"]
        self.assertEqual((first["item_count"],first["factory_count"],first["status"]),(3,2,"合规"))
        self.assertIn("CMRT V3 2026-12-03",first["source"])
        self.assertEqual(data["CID000002"]["status"],"未获取")
        self.assertIn("不合规",data["CID000002"]["note"])
        self.assertEqual(data["CID000003"]["status"],"未收录")
        self.assertEqual(data["CID000005"]["status"],"未获取")
        with self.assertRaisesRegex(Problem,"无物料"):
            resolve_bom(self.db,"other","B")

    def test_item_manufacturers_are_explicit_and_keep_missing_or_unreadable_declarations(self):
        self.bom(dict(item="01"),dict(item="02"),dict(item="03"),dict(item="04"))
        self.manufacturer("01","维安")
        self.manufacturer("01","厂二","B")
        self.manufacturer("01","禁用","C",False)
        self.manufacturer("02","厂三")
        self.manufacturer("03","厂四")
        self.manufacturer("04","空型号","")
        self.report("valid","维安",[entry(1)])
        self.report("bad","厂二","broken")
        self.report("raw","厂三","")
        self.report("disabled","禁用",[entry(2)])
        detail, rows = product_rows(self.db,"P","B")
        self.assertEqual(len(rows),4)
        self.assertEqual([(r["cid"],r["factory_count"]) for r in detail],[("CID000001",1)])
        self.assertEqual(rows[0]["origin"],"物料主档厂家型号")
        self.assertIn("厂二 报告解析失败",rows[0]["match"])
        self.assertIn("上海维安 已匹配",rows[0]["match"])
        self.assertEqual([r["match"] for r in rows[1:]],["报告解析失败","未提交报告","原厂缺失"])
        self.assertNotIn("禁用",str(rows))

    def test_nested_legacy_branches_and_repeated_items_are_counted_once(self):
        for parent, children in (("01",["02","03"]),("02",["04"]),("03",["04"]),("04",["01"])):
            result = project_bom(self.db,dict(ID="100",PARENT_PART=parent,ITEMS=[
                dict(PART=c,NUM="1",MPN_MODEL="甲厂(M)" if c=="04" else "") for c in children]),ERP)
            self.assertEqual(result["status"],"APPLIED")
        self.report("factory","甲厂",[entry(1)])
        smelters, rows = product_rows(self.db,PROJECT,"01")
        self.assertEqual(len(rows),6)
        self.assertEqual([(r["parent"],r["match"]) for r in rows if r["item"]=="04"],
                         [("02","已匹配"),("03","已匹配")])
        self.assertEqual(smelters[0]["item_count"],1)
        self.assertEqual(sum("循环引用" in r["note"] for r in rows),2)

    def test_private_model_id_hidden_without_losing_factory_or_legacy_bom_lookup(self):
        project_bom(self.db,dict(ID="200",PARENT_PART="01",ITEMS=[dict(PART="02",NUM="1")]),ERP)
        store_reference(self.db,"manufacturers",("02","甲厂","162133"),dict(
            item="02",manufacturer_name="甲厂",model_code="162133",model_id="162133",active=True))
        self.report("factory","甲厂",[entry(1)])
        facilities,members=product_rows(self.db,PROJECT,"01")
        self.assertEqual((members[0]["factory"],members[0]["match"]),("甲厂","已匹配"))
        self.assertEqual(len(facilities),1)
        with closing(load_workbook(BytesIO(product_workbook(facilities,members)),read_only=True)) as book:
            text=str(list(book["BOM 展开"].values))
            self.assertNotIn("旧 ERP",text)
            self.assertNotIn("162133",text)
        self.assertEqual(resolve_bom(self.db,PROJECT,"01"),(PROJECT,"01"))

    def test_missing_cid_deduplicates_only_explicit_identity_and_cells_are_text(self):
        self.bom(dict(item="01",manufacturer_model="=厂家(M)"))
        without_id = entry(1,cid="",name="=Smelter")
        self.report("aliases","=厂家",[without_id,without_id,dict(without_id,country="JP")])
        detail, members = product_rows(self.db,"P","B")
        self.assertEqual(len(detail),2)
        self.assertTrue(all(r["status"]=="未获取" for r in detail))
        data=product_workbook(detail,members)
        with closing(load_workbook(BytesIO(data),read_only=True)) as book:
            self.assertEqual(book.worksheets[0]["C2"].data_type,"s")
            self.assertEqual(book.worksheets[1]["C2"].data_type,"s")

    def test_over_5000_bom_rows_requests_async_at_first_excess_row(self):
        def insert(start,end):
            codes=[(f"m-{n}",) for n in range(start,end)]
            self.db.executemany("insert into item(code,description) values(?,'synthetic')",codes)
            self.db.executemany("insert into bom(project,bom,item) values('P','B',?)",codes)
        insert(0,5000)
        alert=Mock()
        self.assertEqual(len(product_rows(self.db,"P","B",on_large=alert)[1]),5000)
        alert.assert_not_called()
        insert(5000,5001)
        self.assertEqual(len(product_rows(self.db,"P","B",on_large=alert)[1]),5001)
        alert.assert_called_once()
