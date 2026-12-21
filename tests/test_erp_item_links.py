import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock

from core import connect
from erp_catalog import page
from erp_legacy_bom import PROJECT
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
            self.assertEqual(params, ("A", "B", PROJECT, "A", "B"))
            if isinstance(db, sqlite3.Connection):
                plan = " ".join(r["detail"] for r in db.execute("explain query plan "+sql, params))
                self.assertIn("bom_item", plan)
                self.assertIn("project=? AND bom=?", plan)
