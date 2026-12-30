import json
import os
from contextlib import closing
from pathlib import Path

from core import Problem,bom_sources,connect,initialize,one,rows
from erp import bom_record,item_record
from erp_legacy_bom import PROJECT,project_bom,reference
from test_workflows import DatabaseCase


USER={"name":"legacy-bom-test","role":"integration"}


class LegacyBomTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db=self.enterContext(closing(connect(self.database)))
        self.db.execute("begin immediate")
        for code,i in (("P","000P"),("A","000A"),("B","000B"),("ALT","000X")):
            self.item(code,i)

    def item(self,code,old_id):
        item_record(self.db,{"item":code,"description":"合成料号","details":{"erp_id":old_id}},USER)

    def bom(self,job="100",children=None,**extra):
        return {**({"ID":job} if job else {}),"PARENT_PART":"P","PARENT_PART_ID":"000P",
                "ITEMS":children if children is not None else
                [{"PART":"A","PART_ID":"000A","NUM":"0.020","REPLACE":["000X,000B","B"],"IS_PRO":"1","IS_TOUCH":"0"},
                 {"PART":"B","PART_ID":"000B","NUM":1}],**extra}

    def send(self,row,seq):
        return project_bom(self.db,row,USER,sequence=seq)

    def saved(self):
        return reference(self.db,"bom",(PROJECT,"P"))

    def test_old_fields_generate_dedicated_native_members_quantity_units_and_alternates(self):
        # A real native project with the same parent part must keep its membership and version.
        bom_record(self.db,{"project":"已维护项目","bom":"P","version":"R8","source_version":8,"items":["ALT"]},USER)
        result=self.send(self.bom(),9)
        self.assertEqual(result["status"],"APPLIED",result)
        d=self.saved();a,b=d["components"]
        self.assertEqual((d["project"],d["bom"],d["source_version"]),(PROJECT,"P",1))
        self.assertEqual((a["quantity"],a["unit"],a["is_pro"],a["is_touch"],a["replacement_list"]),
                         ("0.02","pcs",True,False,["ALT","B"]))
        self.assertEqual(b["quantity"],"1")
        self.assertEqual(reference(self.db,"bom",("已维护项目","P"))["version"],"R8")
        self.assertEqual(self.send(self.bom(),20)["status"],"SKIPPED")
        self.assertEqual(self.saved()["source_version"],1)

    def test_new_parent_snapshot_replaces_only_its_members_and_late_retries_never_revert(self):
        self.send(self.bom(),10)
        change=self.bom("103",[{"PART":"B","NUM":0.002,"UNIT":"kg"}])
        self.assertEqual(self.send(change,13)["status"],"APPLIED")
        self.assertEqual(self.saved()["components"],[{"item":"B","quantity":"0.002","unit":"kg"}])
        self.assertEqual(self.send(self.bom("102"),15)["status"],"SKIPPED") # earlier numeric ERP job arriving late
        self.assertEqual(self.send(self.bom("non-numeric"),11)["status"],"SKIPPED") # original receive order on retry
        self.assertEqual(self.send(self.bom(),40)["status"],"SKIPPED") # historic job under a fresh message envelope
        with self.assertRaises(Problem):self.send(self.bom("103"),50)
        self.assertEqual((self.saved()["items"],self.saved()["source_version"]),(["B"],2))

    def test_pending_snapshot_with_repaired_prerequisites_cannot_undo_newer_snapshot(self):
        incomplete=self.bom("10",[{"PART":"NEW","NUM":"1"}])
        self.assertEqual(self.send(incomplete,10)["status"],"PENDING")
        self.assertEqual(self.send(self.bom("12"),12)["status"],"APPLIED")
        self.item("NEW","id-new")
        self.assertEqual(self.send(incomplete,10)["status"],"SKIPPED")
        self.assertEqual(self.saved()["source_version"],1)

    def test_no_empty_ambiguous_or_unowned_replacement(self):
        reference=self.bom()
        self.send(reference,1)
        for changed in (self.bom("102",[]),self.bom("103",[{"PART":"A","NUM":"1","REPLACE":["unknown"]}]),
                        self.bom("104",[{"PART":"B","PART_ID":"000A","NUM":1}])):
            self.assertEqual(self.send(changed,2)["status"],"PENDING",changed)
        self.assertEqual(self.saved()["source_version"],1)
        self.db.execute("insert into bom(project,bom,item) values(?,?,?)",(PROJECT,"P","ALT"))
        self.assertEqual(self.send(self.bom("200"),5)["status"],"PENDING")
        self.assertEqual(one(self.db,"select count(*) as n from bom where project=? and bom=?",PROJECT,"P")["n"],3)

    def test_prior_native_project_at_same_reserved_namespace_is_protected(self):
        bom_record(self.db,{"project":PROJECT,"bom":"P","version":"R8","source_version":8,"items":["ALT"]},USER)
        self.assertEqual(self.send(self.bom(),1)["status"],"PENDING")
        self.assertEqual(self.saved()["version"],"R8")

    def test_legacy_repeated_child_sums_usage_and_rejects_conflicting_units(self):
        data=self.bom("001",[{"PART":"A","NUM":"1.0"},{"PART":"A","NUM":"1.02"}])
        self.assertEqual(self.send(data,1)["status"],"APPLIED")
        self.assertEqual(self.saved()["components"],[{"item":"A","unit":"pcs","quantity":"2.02"}])
        data=self.bom("002",[{"PART":"A","NUM":"2","UNIT":"g"},{"PART":"A","NUM":"3","UNIT":"kg"}])
        self.assertEqual(self.send(data,2)["status"],"PENDING")

    def test_exact_long_usage_strings_round_trip_and_compare_without_rounding(self):
        a=".007575757575757575757575757575757575757576"
        b=".009259259259259259259259259259259259259259"
        data=self.bom("101",[{"PART":"A","NUM":a},{"PART":"A","NUM":a[:-1]+"5"},{"PART":"B","NUM":b}])
        self.assertEqual(self.send(data,1)["status"],"APPLIED")
        self.assertEqual([r["quantity"] for r in self.saved()["components"]],
                         ["0.015151515151515151515151515151515151515151","0"+b])
        self.assertEqual(self.send(data,2)["status"],"SKIPPED")
        self.assertEqual(self.saved()["source_version"],1)

    def test_integer_and_decimal_limits_are_independent_and_protect_prior_bom(self):
        limit="9"*38+"."+"1"*64
        self.assertEqual(self.send(self.bom("101",[{"PART":"A","NUM":limit}]),1)["status"],"APPLIED")
        for invalid in ("1"+limit,limit+"1","-1","1e-5"):
            with self.assertRaises(Problem):
                self.send(self.bom("102",[{"PART":"A","NUM":invalid}]),2)
        self.assertEqual(self.saved()["components"][0]["quantity"],limit)
        self.assertEqual(self.saved()["source_version"],1)

    def test_line_ids_are_local_to_each_snapshot_and_time_is_not_an_attribute(self):
        line={"PART":"A","NUM":1,"UPDATE_TIME":"2026-12-13 10:36:51"}
        later={**line,"UPDATE_TIME":"2026-12-13 10:36:52"}
        data=self.bom("120",[line,later,{**line,"LINE_ID":"1"},{**later,"LINE_ID":"1"},
                             {**line,"LINE_ID":"2","NUM":2}])
        self.assertEqual(self.send(data,1)["status"],"APPLIED")
        self.assertEqual(self.saved()["components"][0]["quantity"],"5")
        self.assertEqual(self.saved()["components"][0]["updated_at"],later["UPDATE_TIME"])
        data["ITEMS"][1]["UPDATE_TIME"]="2026-12-14"
        self.assertEqual(self.send(data,2)["status"],"SKIPPED")
        self.assertEqual(self.send({**data,"ID":"121"},3)["status"],"SKIPPED")
        self.assertEqual(self.saved()["source_version"],1)
        for conflicting in ({"PART":"B"},{"NUM":2},{"IS_TOUCH":1},{"REPLACE":"ALT"}):
            bad=self.bom("122",[{**line,"LINE_ID":1},{**later,"LINE_ID":"1",**conflicting}])
            self.assertEqual(self.send(bad,4)["status"],"PENDING")
        with self.assertRaises(Problem):
            self.send(self.bom("123",[line,{**line,"NUM":"9"*38}]),5)
        self.assertEqual(self.saved()["components"][0]["quantity"],"5")

    def test_software_pending_is_never_a_real_item_or_a_native_api_exception(self):
        from delivery import package
        from erp_catalog import _bom_links,page
        row=self.bom("123",[{"PART":"R31010G0A","NUM":"1.5","REPLACE":["R31010G08"]}])
        self.assertEqual(self.send(row,1)["status"],"APPLIED")
        data=self.saved()
        self.assertEqual(data["items"],["R31010G0A"])
        child=data["components"][0]
        self.assertEqual((child["quantity"],child["pending_master"],child["pending_replacements"]),
                         ("1.5",True,["R31010G08"]))
        self.assertEqual(one(self.db,"select count(*) n from item where code like 'R31%'")["n"],0)
        self.assertFalse(one(self.db,"select 1 from bom"))
        source=bom_sources(self.db,PROJECT,"P")["items"][0]
        self.assertFalse(source["valid"])
        self.assertTrue(source["pending_master"])
        sql,params=_bom_links(["P"],"formal")
        self.assertEqual(one(self.db,sql,*params)["is_parent"],1)
        self.assertEqual(page(self.db,"boms",{"q":"P"})["total"],1)
        listing=page(self.db,"items",{"lookup":"bom","links":"1","q":"P"})
        self.assertEqual([(r["code"],r["bom_count"]) for r in listing["rows"]],[("P",1)])
        summary,_=package(self.db,PROJECT,"P",["测试"],True,"test",mode="working")
        self.assertEqual((summary["ready"],summary["item_count"]),(False,1))
        self.assertTrue(any("R31 子件" in gap["issue"] for gap in summary["gaps"]))
        self.assertTrue(any("R31010G08" in gap["issue"] for gap in summary["gaps"]))
        with self.assertRaises(Problem):
            bom_record(self.db,{"project":"native","bom":"P","version":"1","source_version":1,
                                "items":["R31010G0A"]},USER)
        for bad in (self.bom("124",[{"PART":"R32001","NUM":1}]),
                    self.bom("125",[{"PART":"R31010G0A","PART_ID":"000B","NUM":1}]),
                    self.bom("126",PARENT_PART="R31ALSO",PARENT_PART_ID=None)):
            self.assertEqual(self.send(bad,2)["status"],"PENDING")
        self.assertEqual(self.saved(),data)

    def test_real_archived_parent_rows_if_available(self):
        # Optional local workbook sample is never copied into the codebase or transmitted.
        filename=os.environ.get("ENV_LEGACY_ERP_SAMPLE")
        if not filename:self.skipTest("set ENV_LEGACY_ERP_SAMPLE to ERP到环保.txt for an isolated sample replay")
        original=Path(filename).read_text(encoding="utf-8-sig")
        records=json.JSONDecoder().raw_decode(original.split("--BOM",1)[1].strip())[0]["REQUESTS"]
        self.assertEqual((len(records),sum(len(b["ITEMS"]) for b in records)),(10,329))
        mapped={r["PARENT_PART_ID"]:r["PARENT_PART"] for r in records}
        mapped.update({c["PART_ID"]:c["PART"] for r in records for c in r["ITEMS"]})
        for i,c in mapped.items():self.item(c,i)
        tokens={k.strip() for r in records for c in r["ITEMS"] for line in (c["REPLACE"] or []) for k in line.split(",") if k.strip()}
        for index,i in enumerate(sorted(tokens-set(mapped)-set(mapped.values()))):
            self.item("QA-SYNTHETIC-ALTERNATE-"+str(index),i)
        for index,row in enumerate(records,1):
            self.assertEqual(self.send(row,index)["status"],"APPLIED")
            self.assertEqual(self.send(row,index)["status"],"SKIPPED")
        self.assertEqual(one(self.db,"select count(*) as n from bom where project=?",PROJECT)["n"],329)
