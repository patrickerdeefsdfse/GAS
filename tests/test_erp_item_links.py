import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

from core import connect
from erp_catalog import page
from erp_item_profile import makers_for_items
from erp_legacy_bom import PROJECT
from erp_record_details import store_reference
from test_workflows import WorkbenchCase


class ItemLinksTest(WorkbenchCase):
    def setUp(self):
        super().setUp()
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into item(code,description) values(?,?)", [
                ("A", "母件"), ("B", "电阻"), ("C", "电阻"), ("D", "独立母件"),
                ("E", "无关联"), ("QA-X", "演示件")])
            db.execute("""insert into supplier_master(code,name,address,source,synced_at)
                          values('S01','合成电子','','ERP','2026-01-01')""")
            db.executemany("insert into relation(item,supplier,mpn,brand,active,exempt) values(?,?,?,?,?,?)", [
                ("A","S01","M-1","Brand",1,""), ("A","S01","M-2","Brand",0,""),
                ("B","S01","M-3","Brand",1,""), ("C","S02","Model_%","Other",1,""),
                ("A","QA-S","M-4","QA-Only",1,""), ("QA-X","S01","M-5","Brand",1,"")])
            db.executemany("insert into bom(project,bom,item) values(?,?,?)", [
                (PROJECT,"A","A"), (PROJECT,"A","B"), (PROJECT,"A","C"), (PROJECT,"D","A"),
                ("Project","C","A"), ("Project","C","B"), ("Second","C","A"),
                ("QA-Lab","Z","A"), ("Project","QA-Y","A"), (PROJECT,"QA-X","A"),
                ("QA-Lab","Z","QA-X"), ("Project","C","QA-X")])

    def items(self, **query):
        return self.get("/api/catalog/items", {"links":"1", **query}).get_json()

    def boms(self, code, **query):
        return self.get("/api/catalog/boms", {"linked_item":code, **query}).get_json()

    def test_page_counts_and_detail_obey_each_catalog_scope(self):
        old = self.get("/api/catalog/items").get_json()
        self.assertEqual(old, self.items(links="0"))
        self.assertEqual(set(old["rows"][0]), {"code", "description"})
        self.assertEqual(set(self.get("/api/catalog/boms").get_json()["rows"][0]), {"project", "bom"})
        for scope, expected in (
            ("all", {"A":(3,7), "B":(1,2), "C":(1,1), "D":(0,1), "E":(0,0), "QA-X":(1,3)}),
            ("formal", {"A":(2,4), "B":(1,2), "C":(1,1), "D":(0,1), "E":(0,0)}),
            ("demo", {"QA-X":(1,2)}),
        ):
            data = self.items(scope=scope)
            self.assertEqual(data["total"], len(expected))
            self.assertEqual({r["code"]:(r["relation_count"],r["bom_count"]) for r in data["rows"]}, expected)
            for code, (_, count) in expected.items():
                self.assertEqual(self.boms(code, scope=scope)["total"], count)
        self.assertEqual(self.items(page=2, limit=1)["rows"][0]["code"], "B")
        self.assertEqual(self.items(page=2, limit=100)["rows"], [])

    def test_profile_reports_current_makers_without_inventing_supplier(self):
        with closing(connect(self.database)) as db, db:
            store_reference(db,"items","E",{"item":"E","details":{"english_name":"Fuse","remark1":"RoHS2.0",
                "remark2":"internal only","category_name":"定制件","status_code":"2"}})
            store_reference(db,"manufacturers",("E","X","01"),{"item":"E","manufacturer_code":"X",
                "manufacturer_name":"厂商甲","model_name":"MODEL X","model_code":"01","active":True})
        result=self.items(profile="1",q="E",scope="formal")["rows"][0]
        self.assertEqual((result["english_name"],result["environment"],result["erp_status"]),("Fuse","RoHS2.0","2"))
        self.assertEqual((result["relation_count"],result["maker_count"],result["brand"],result["model_name"]),
                         (0,1,"厂商甲","MODEL X"))
        self.assertNotIn("internal only",str(result))
        self.get("/api/catalog/items",{"links":"1","profile":"1"},user="vendor",status=403)
        self.get("/api/catalog/relations",{"profile":"1"},status=400)

    def test_profile_exact_source_and_latest_non_survey_flow(self):
        with closing(connect(self.database)) as db, db:
            store_reference(db,"sources",("A","S01","M-1","Brand"),{"item":"A","details":{
                "model_name":"Clean model","is_default":True,"manufacturer_code":"X","model_code":"07"}})
            store_reference(db,"manufacturers",("A","X","07"),{"item":"A","manufacturer_code":"X",
                "model_code":"07","manufacturer_name":"原厂甲","active":True})
            db.executemany("""insert into task(id,item,supplier,kind,mpn,brand,state)
                values(?,'A','S01',?,'M-1',?,?)""",[(801,"首次认证","Brand","CLOSED"),
                (802,"变更重认证","Brand","REVIEW"),(803,"环保调查","Brand","OPEN"),(804,"首次认证","Other","REVIEW")])
            db.execute("insert into task_flow_number(task_id,flow_no) values(802,'PN-202612220001')")
        first,second=self.get("/api/catalog/relations",{"profile":"1","scope":"formal","item":"A"}).json["rows"]
        self.assertEqual((first["task_id"],first["flow_no"],first["task_status"]),(802,"PN-202612220001","REVIEW"))
        self.assertEqual((first["supplier_name"],first["manufacturer_name"],first["model_name"],first["is_default"]),
                         ("合成电子","原厂甲","Clean model",True))
        self.assertNotIn("task_id",second)

    def test_all_manufacturers_and_models_are_paired_before_rendering(self):
        with closing(connect(self.database)) as db, db:
            for i in range(13):
                maker = "M1" if i < 10 else "M2"
                store_reference(db,"manufacturers",("E",maker,str(i)),dict(
                    item="E",manufacturer_code=maker,manufacturer_name="原厂"+maker,
                    brand="共用品牌",model_name=maker+"-"+str(i),model_code=str(i),active=i!=12))
            data = makers_for_items(db, ["E","D","QA-X"])
            self.assertEqual(set(data), {"E","D"})
            self.assertEqual(data["D"], [])
        page1 = self.items(profile="1", q="E", scope="formal", limit=1)
        self.assertEqual(page1["total"],1)
        row = page1["rows"][0]
        self.assertEqual(row["maker_count"],13)
        self.assertEqual(row["makers"],data["E"])
        self.assertTrue(all(m["model_name"].startswith(m["manufacturer_code"]+"-") for m in row["makers"]))
        self.assertEqual(row["relation_count"],0)
        self.assertEqual(self.items(profile="1",q="E",scope="formal",limit=1,page=2)["rows"],[])

    def test_commercial_models_keep_their_own_identity_without_assigning_supplier_names(self):
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into relation(item,supplier,mpn,brand,active,exempt) values(?,?,?,?,1,'')",
                [("A","S01","ALT-"+str(i),"B-"+str(i)) for i in range(12)]+[
                 ("A","S01","旧 ERP 型号 ID · 095","旧 ERP 厂家编码 · M")])
            store_reference(db,"sources",("A","S01","M-1","Brand"),{"details":{
                "manufacturer_code":"X","manufacturer_name":"原厂甲","model_name":"产品1","model_code":"1"}})
            store_reference(db,"manufacturers",("A","X","1"),dict(item="A",manufacturer_code="X",
                manufacturer_name="原厂甲",model_code="1",active=True))
            models = makers_for_items(db, ["A"])["A"]
        self.assertEqual([m["model_name"] for m in models if m["manufacturer_code"]=="X"], ["产品1"])
        self.assertEqual({(m["brand"],m["model_name"]) for m in models if m["origin"]=="sources"},
                         {("Brand","M-2")}|{("B-"+str(i),"ALT-"+str(i)) for i in range(12)})
        for unexpected in ("QA-Only","旧 ERP","合成电子","S01"):
            self.assertNotIn(unexpected,str(models))

    def test_current_explicit_parent_can_differ_from_bom_number(self):
        with closing(connect(self.database)) as db, db:
            for project,code in (("Project","C"),("QA-Lab","Z")):
                db.execute("insert into erp_bom_snapshot(project,bom,version,source_version,digest) values(?,?,'R',2,'x')",(project,code))
                store_reference(db,"bom",(project,code),{"project":project,"bom":code,"source_version":2,"details":{"parent_item":"E"}})
        self.assertEqual(self.boms("E",profile="1",scope="formal")["rows"],[{"project":"Project","bom":"C","is_parent":1}])
        self.assertEqual(self.boms("E",profile="1",scope="demo")["total"],1)
        records=self.items(profile="1",q="Project",lookup="bom",scope="formal")["rows"]
        self.assertEqual([r["code"] for r in records],["A","B","E"])
        self.assertEqual(records[-1]["bom_count"],1)
        self.assertNotIn("QA-Only",str(records))

    def test_bom_roles_deduplication_and_combined_filters(self):
        detail = self.boms("A", scope="formal")
        self.assertEqual({(r["project"],r["bom"]):r["is_parent"] for r in detail["rows"]},
                         {(PROJECT,"A"):1, (PROJECT,"D"):0, ("Project","C"):0, ("Second","C"):0})
        self.assertEqual(self.boms("D")["rows"], [{"project":PROJECT,"bom":"D","is_parent":1}])
        self.assertEqual(self.boms("C", q="Project")["total"], 0)
        self.assertEqual(self.boms("A", q="project", columns=json.dumps({"bom":"C"}))["rows"],
                         [{"project":"Project","bom":"C","is_parent":0}])
        self.assertEqual(self.boms("A", q="C", scope="formal", limit=1, page=2),
                         {"rows":[{"project":"Second","bom":"C","is_parent":0}], "total":2})
        self.assertEqual(self.boms("A", scope="demo")["total"], 3)
        self.assertEqual(self.boms("missing")["total"], 0)

    def test_reverse_lookup_uses_matching_sources_but_counts_all_visible_links(self):
        def codes(lookup, q, **filters):
            return [r["code"] for r in self.items(lookup=lookup, q=q, **filters)["rows"]]

        for term in ("s01", "合成电子", "brand"):
            self.assertEqual(codes("relation", term), ["A", "B", "QA-X"])
        self.assertEqual(codes("relation", "M-2", scope="formal"), ["A"])
        self.assertEqual(codes("relation", "_%"), ["C"])
        self.assertEqual(codes("relation", "QA-Only", scope="formal"), [])
        self.assertEqual(codes("relation", "QA-Only", scope="demo"), [])
        self.assertEqual(codes("relation", "QA-Only"), ["A"])
        self.assertEqual(codes("bom", "Project", scope="formal"), ["A", "B"])
        self.assertEqual(codes("bom", "QA-Y", scope="formal"), [])
        self.assertEqual(codes("bom", "C", scope="demo"), [])
        self.assertEqual(codes("bom", "D"), ["A", "D"])
        self.assertEqual(codes("bom", "旧 ERP", scope="formal"), ["A", "B", "C", "D"])
        self.assertEqual(codes("bom", "旧 ERP", columns=json.dumps({"description":"电阻"})), ["B", "C"])
        self.assertEqual(codes("relation", "S01", columns=json.dumps({"code":"B"})), ["B"])
        self.assertEqual(codes("bom", "no-hit"), [])
        self.assertEqual(codes("relation", "' or 1=1 --"), [])
        self.assertEqual(self.items(lookup="bom", q="  "), self.items())
        data = self.items(lookup="relation", q="S01", limit=1)
        self.assertEqual(data["total"], 3)
        self.assertEqual(data["rows"][0], self.items()["rows"][0])
        self.assertEqual(self.items(lookup="relation", q="S01", limit=1, page=4), {"rows":[], "total":3})

    def test_rejects_bad_filters_and_supplier_access(self):
        for kind, query in (("items", {"links":"2"}), ("items", {"lookup":"bom"}),
                            ("items", {"links":"1","lookup":"invalid"}), ("items", {"linked_item":"A"}),
                            ("items", {"links":["0","1"]}), ("boms", {"linked_item":" "}),
                            ("boms", {"linked_item":"A","columns":'{"unknown":"B"}'}),
                            ("items", {"links":"1","lookup":"bom","q":"q"*201})):
            self.get("/api/catalog/"+kind, query, status=400)
        for user in ("vendor", "erp"):
            self.get("/api/catalog/items", {"links":"1","lookup":"relation","q":"S01"}, user, 403)
            self.get("/api/catalog/boms", {"linked_item":"A"}, user, 403)

    def test_item_search_literal_match_count_and_scope(self):
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into item(code,description) values(?,?)", [
                ("X-%!_AbC", "电阻"), ("Y", "备件 %!_aBC 详情"),
                ("Z", "备件 %!xabc"), ("QA-XX", "%!_ABC")])
        args = {"q": "%!_aBc", "scope": "formal", "limit": 1}
        first = self.items(**args)
        self.assertEqual(first["total"], 2)
        self.assertEqual(first["rows"][0]["code"], "X-%!_AbC")
        self.assertNotIn("matched_count", first["rows"][0])
        self.assertEqual(self.items(**args, page=2)["rows"][0]["code"], "Y")
        self.assertEqual(self.items(**args, page=3), {"rows": [], "total": 2})
        self.assertEqual(self.items(**args, columns='{"description":"电阻"}')["total"], 1)
        self.assertEqual(self.items(q="missing", scope="formal"), {"rows": [], "total": 0})

    def test_filtered_item_page_uses_one_query(self):
        with closing(connect(self.database)) as db:
            for args in ({"q":"演示件"}, {"columns":'{"description":"演示件"}'}, {"q":"no match"}):
                wrapped = Mock(wraps=db)
                page(wrapped, "items", args)
                self.assertEqual(wrapped.execute.call_count, 1)

    def test_links_use_only_current_page_and_indexed_queries(self):
        with closing(connect(self.database)) as db:
            wrapped = Mock(wraps=db)
            page(wrapped, "items", {"links":"1", "scope":"formal", "limit":"2"})
            calls = wrapped.execute.call_args_list
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[-2].args[1], ("A", "B"))
            sql, params = calls[-1].args
            # Reverse membership, materialized parents and snapshot-only parents
            # must all be constrained to the two items on the current page.
            self.assertIn("erp_bom_snapshot", sql)
            self.assertEqual(params, ("A", "B", PROJECT, "A", "B", PROJECT, "A", "B"))
            if isinstance(db, sqlite3.Connection):
                plan = " ".join(r["detail"] for r in db.execute("explain query plan "+sql, params))
                self.assertIn("bom_item", plan)
                self.assertIn("project=? AND bom=?", plan)
