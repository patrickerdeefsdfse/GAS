"""Product mineral exports must never borrow a different manufacturer's report."""
from core import Problem
from database import connect, initialize
from erp_record_details import store_reference
from mineral_bom import product_rows
from test_workflows import DatabaseCase


def declaration(vendor, factory, cid, kind="CMRT"):
    return dict(supplier=vendor,supplier_name="过期名称",factory=factory,kind=kind,cid=cid,
                metal="Gold" if kind=="CMRT" else "Cobalt",name="冶炼厂 "+cid,
                status="Conformant",verdict="compliant")


class MineralBomTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        for vendor in ("A","B","C"):
            self.db.execute("""insert into supplier_master(code,name,source,address,synced_at,active)
                               values(?,?,'ERP','','',?)""",(vendor,"供应商 "+vendor,int(vendor!="C")))
        for item in ("01","02","03","04"):
            self.db.execute("insert into item(code,description) values(?,?)",(item,"料号 "+item))
            self.db.execute("insert into bom(project,bom,item) values('P','B',?)",(item,))

    def source(self,item,vendor="A",brand="原厂",model="M",active=1,**details):
        key=(item,vendor,model,brand)
        self.db.execute("insert into relation(item,supplier,mpn,brand,active,exempt) values(?,?,?,?,?,'')",
                        (*key,active))
        if details:
            store_reference(self.db,"sources",key,dict(item=item,supplier=vendor,mpn=model,brand=brand,
                                                       active=bool(active),details=details))

    def pick(self,item,vendor,project="P"):
        self.db.execute("""insert into bom_source(project,bom,item,supplier,actor,selected_at)
                            values(?,'B',?,?,'review','')""",(project,item,vendor))

    def test_select_by_specific_bom_and_exact_supplier_brand_or_show_missing(self):
        for item in ("01","02","03"):
            self.source(item)
            self.source(item,"B",active=int(item!="03"))
        self.source("03","C")
        self.pick("01","B")
        self.db.execute("insert into bom(project,bom,item) values('other','B','02')")
        self.pick("02","B","other")
        records=[declaration("A","原厂","CID000001"),declaration("B","原厂","CID000002"),
                 declaration("A","原厂","CID000003","EMRT"),declaration("B","原厂其他","CID000004")]
        result=product_rows(self.db,"P","B",records)
        self.assertEqual([(r["item"],r["cid"]) for r in result],[
            ("01","CID000002"),("02","未获取"),("03","CID000001"),("03","CID000003"),("04","未获取")])
        self.assertEqual(result[0],dict(records[1],supplier_name="供应商 B",project="P",bom="B",
                                        item="01",brand="原厂",mpn="M"))
        self.assertEqual(result[1]["supplier"],"未获取")
        self.assertEqual(result[-1]["verdict"],"未获取")
        with self.assertRaisesRegex(Problem,"无物料"):
            product_rows(self.db,"other","nonexistent",records)

    def test_inactive_selected_source_duplicate_models_and_similar_names_do_not_match(self):
        self.source("01","A",active=0)
        self.source("01","B")
        self.pick("01","A")
        self.source("02")
        self.source("02",model="M2")
        self.pick("02","A")
        self.source("03",brand="原厂（分公司）")
        self.source("04",brand="旧 ERP 厂家编码 · X")
        records=[declaration("A","原厂","CID000001"),declaration("B","原厂","CID000002"),
                 declaration("A","旧 ERP 厂家编码 · X","CID000003")]
        result=product_rows(self.db,"P","B",records)
        self.assertEqual([r["cid"] for r in result],["未获取"]*4)
        self.assertEqual(result[1]["supplier_name"],"供应商 A")
        self.assertEqual(result[1]["mpn"],"未获取")

    def test_erp_exact_model_and_source_identifiers_and_conflicts(self):
        self.source("01",manufacturer_name="准确原厂")
        for item in ("02","03","04"):
            self.source(item,manufacturer_code="MFR",model_id="id1",manufacturer_id="m1")
            maker=dict(item=item,manufacturer_code="MFR",manufacturer_id="m2" if item=="03" else "m1",
                       model_id="id1",model_code="X",manufacturer_name="准确原厂",active=True)
            store_reference(self.db,"manufacturers",(item,"MFR","X"),maker)
            if item=="04":
                store_reference(self.db,"manufacturers",(item,"MFR","Y"),dict(maker,model_code="Y"))
        records=[declaration("A","准确原厂","CID000001")]
        result=product_rows(self.db,"P","B",records)
        self.assertEqual([r["cid"] for r in result],["CID000001","CID000001","未获取","未获取"])
        # A report for another supplier must not be used even if the ERP name is known.
        other=product_rows(self.db,"P","B",[declaration("B","准确原厂","CID000002")])
        self.assertEqual(other[0]["factory"],"准确原厂")
        self.assertEqual(other[0]["status"],"未获取")
        records.append(declaration("A","原厂","CID000003"))
        self.assertEqual([r["cid"] for r in product_rows(self.db,"P","B",records)],["未获取"]*4)

    def test_nested_source_selection_and_reused_branches(self):
        from erp_legacy_bom import PROJECT
        from bom_export_rows import member_counts
        from mineral_bom import product_members
        for parent,child in [("01","02"),("01","03"),("02","04"),("03","04"),("04","01")]:
            self.db.execute("insert into bom(project,bom,item) values(?,?,?)",(PROJECT,parent,child))
        self.source("04","A")
        self.source("04","B")
        self.db.execute("""insert into bom_source(project,bom,item,supplier,actor,selected_at)
                          values(?,'02','04','B','review','')""",(PROJECT,))
        members=product_members(self.db,PROJECT,"01")
        self.assertEqual(len(members),6)
        self.assertEqual(member_counts(self.db,[(PROJECT,"01")],[])[PROJECT,"01"],6)
        records=[declaration("B","原厂","CID000002")]
        result=product_rows(self.db,PROJECT,"01",records,members=members)
        self.assertEqual([(r["parent"],r["cid"]) for r in result if r["item"]=="04"],
                         [("02","CID000002"),("03","未获取")])
