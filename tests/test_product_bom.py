from contextlib import closing
from pathlib import Path
from io import BytesIO
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook
from core import connect, one
from bom_export_rows import export_rows
from mineral_bom import product_members, resolve_bom
from product_bom import ERP, PRODUCT, supplement
from test_workflows import WorkbenchCase


class MergedProductTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        path=Path(self.enterContext(TemporaryDirectory()))/"products.sqlite"
        with closing(sqlite3.connect(path)) as src:
            src.executescript("""
              create table parts(part_id text primary key,code text,name text,status int,
                    unit text,is_main int,company_id text,erp_id text);
              create table headers(bom_id text,code text,part_id text,company_id text,bom_type text,
                    is_procurement int,disabled text);
              create table lines(line_id int,bom_id text,child_part_id text,qty text,substitute_part_guids text);
              insert into parts values ('1','R07051077','测试电源',1,'PCS',1,'c','1'),
                  ('2','SUB001','主板',1,'PCS',1,'c','2'),('3','ALT2','替代',1,'PCS',1,'c','3'),
                  ('4','CHILD','子件',1,'PCS',1,'c','4'),('5','DUP','双号',1,'PCS',1,'c','5'),
                  ('6','STOP','停用',2,'PCS',1,'c','6'),('7','EMPTY','空',1,'PCS',1,'c','7');
              insert into headers values ('a','R07051077','1','c','1',0,null),('b','SUB001','2','c','1',0,null),
                  ('d','DUP','5','c','1',0,null),('e','DUP','5','c','1',0,null),
                  ('f','STOP','6','c','1',0,null),('g','EMPTY','7','c','1',0,null);
              insert into lines values (11,'a','2','0.0910000','2,3,3'),(12,'b','4','4',''),
                  (13,'d','1','1',null),(14,'e','2','1',null),(15,'f','6','0',null);
            """)
        self.enterContext(patch("product_bom.ARCHIVE",path))
        self.db=self.enterContext(closing(connect(self.database)))
        with self.db as db:
            db.executemany("insert into item values (?,?)",[("SUB001","新主板"),("CHILD","新子件"),("X","新零件")])

    def search(self,code,**opts):
        return self.get("/api/catalog/items",dict(q=code,links=1,profile=1,**opts)).get_json()

    def test_missing_parent_in_both_search_modes_and_product_download(self):
        code="R07051077"
        for mode in ("","bom"):
            result=self.search(code.lower(),lookup=mode,scope="formal")
            self.assertEqual(result["total"],1)
            item,=result["rows"]
            self.assertTrue(item["supplemental"])
            self.assertEqual(item["bom_count"],1)
        self.assertFalse(self.search(code,scope="demo")["rows"])
        query=dict(bom=code,project=PRODUCT)
        linked=self.get("/api/catalog/boms",dict(linked_item=code,profile=1)).get_json()["rows"]
        self.assertEqual(linked,[dict(query,is_parent=1,supplemental=True)])
        details=self.get("/api/bom/sources",query).get_json()
        self.assertEqual(details["items"][0]["description"],"新主板")
        child,=details["erp"]["components"]
        self.assertEqual((child["item"],child["quantity"],child["replacement_list"]),("SUB001","0.091",["ALT2"]))
        for params in (query,dict(item=code)):
            doc=self.get("/api/item",dict(params,export="dossier",download="files",scope="formal")).get_json()
            xlsx=doc["files"][0]
            self.assertTrue(xlsx["name"].endswith(".xlsx"))
            with self.get(xlsx["url"]) as response:
                wb=load_workbook(BytesIO(response.data),read_only=True)
                data=[r for r in wb["BOM清单"].values if code in r or "SUB001" in r or "CHILD" in r]
                self.assertEqual([r[3] for r in data], [code,"SUB001","CHILD"])
                self.assertEqual(data[0][4],"测试电源")
                wb.close()
        self.assertEqual(resolve_bom(self.db,"",code),(PRODUCT,code))
        self.assertEqual([r["item"] for r in product_members(self.db,PRODUCT,code)],["SUB001","CHILD"])
        self.assertIsNone(one(self.db,"select 1 from item where code=?",code))
        self.assertIsNone(one(self.db,"select 1 from bom"))
        self.get("/api/bom/sources",query,"vendor",400)
        self.get("/api/catalog/items",dict(links=1,profile=1,q=code),"vendor",403)
        self.get("/api/item",dict(item=code,export="dossier"),"vendor",403)

    def test_erp_priority_at_any_level_ambiguity_and_cycles(self):
        self.assertFalse(supplement(self.db,"DUP"))
        self.assertFalse(supplement(self.db,"EMPTY"))
        self.assertFalse(supplement(self.db,"STOP","demo"))
        rows=export_rows(self.db,"STOP")
        self.assertEqual(len(rows),2)
        self.assertIn("停用",rows[0]["note"])
        self.assertIn("循环",rows[1]["note"])
        self.assertIn("用量待核对",rows[1]["note"])
        with self.db as db:
            db.execute("insert into bom(project,bom,item) values(?,?,?)",(ERP,"SUB001","X"))
        self.assertFalse(supplement(self.db,"SUB001"))
        data=export_rows(self.db,"R07051077")
        self.assertEqual([r["item"] for r in data],["R07051077","SUB001","X"])
        self.assertEqual([r["level"] for r in data],[0,1,2])
        self.assertEqual(self.search("SUB001")["rows"][0]["bom_count"],1)

