"""Synthetic model responses only. These cases do not invoke a model or read a PDF."""
from unittest import TestCase

from report_vision import validate_rows


def read(table, *supplements, declared=None):
    return validate_rows({"test_tables":[table],"rows":list(supplements)},"TEST",3,
                         whole_report=True,declared_samples=declared)


class VisionTableTests(TestCase):
    def test_metadata_columns_and_long_congener_list(self):
        table={"headers":["序号 No.","CAS No.","Test Item","Limit","Unit","MDL","S-01"],
               "rows":[["1","7439-92-1","Lead (Pb)","1000","mg/kg","2","3"]]}
        for index in range(2,31):
            table["rows"].append([str(index),"-","DecaBDE","-","mg/kg","5","ND"])
        for index,key in enumerate(("BBP","DBP","DEHP","DIBP"),31):
            table["rows"].append([str(index),"-",key,"1000","mg/kg","50",str(index+100)])
        rows=read(table)
        self.assertEqual([(r["key"],r["value"]) for r in rows],
                         [("Pb",3),("BBP",131),("DBP",132),("DEHP",133),("DIBP",134)])
        self.assertTrue(all(r["sample"]=="S-01" and r["limit_raw"]=="1000" for r in rows))
        table["rows"].append(["35","7439-92-1","Pb","1000","ppm","2","<3"])
        lead=[r for r in read(table) if r["key"]=="Pb"]
        self.assertEqual({r["raw"] for r in lead},{"3","<3"})
        self.assertTrue(all(r["value"] is None and "不一致" in r["issue"] for r in lead))

    def test_only_known_prefixes_and_complete_unique_columns(self):
        table={"headers":["CAS","检测项目","单位","SN1"],"rows":[["7439-92-1","铅","ppm","14"]]}
        self.assertEqual(read(table)[0]["value"],14)
        for prefix in ("Test Item","Result","S-01","Limit",""):
            with self.subTest(prefix=prefix):
                self.assertFalse(read(dict(table,headers=[prefix,*table["headers"][1:]])))
        for header in ("MDL","MDL1","LOQ-1","Limit 1","CAS No.","S-01/S-02","Sample 1, 2"):
            with self.subTest(header=header):
                self.assertFalse(read(dict(table,headers=[*table["headers"][:-1],header])))
        self.assertFalse(read(dict(table,rows=[["Pb","ppm","17"]])))

    def test_sample_ids_in_headers_subheaders_and_captions(self):
        names=["S-01","SN1","C001-A","Sample 1","Sample 002"]
        expected=["S-01","SN1","C001-A","1","002"]
        table={"headers":["Test Item","Unit",*names],"rows":[["Pb","ppm","3","4","5","6","—"]]}
        paired=dict(table,headers=["Test Item","Unit",*(["Result"]*5)],subheaders=["","",*names])
        for source in (table,paired):
            samples=set()
            rows=read(source,declared=samples)
            self.assertEqual(samples,set(expected))
            self.assertEqual([(r["sample"],r["value"]) for r in rows],list(zip(expected,[3,4,5,6])))
        for code in names[:3]:
            caption={"headers":["Test Item","Result (mg/kg)"],"sample_quote":"Sample ID: "+code,
                     "rows":[["Hg","7"]]}
            combined={"headers":["Test Item",f"Result: {code} (mg/kg)"],"rows":[["Hg","7"]]}
            for source in (caption,combined):
                row,=read(source)
                self.assertEqual((row["sample"],row["value"],row["unit"]),(code,7,"mg/kg"))
        self.assertFalse(read(dict(paired,subheaders=["","","S-01",*names[1:4],"s-01"])))
        self.assertFalse(read(dict(caption,subheaders=["","S-01/S-02"])))

    def test_mixed_layouts_require_matching_printed_rows_and_keep_conflicts(self):
        table={"headers":["No.","Item","Unit","A1","A2"],
               "rows":[["1","Pb","ppm","4","5"],["2","Hg","ppm","-",""]]}
        def flat(key,raw,label,sample="A1",**fields):
            return dict(key=key,raw=raw,unit="mg/kg",sample=sample,item_label=label,**fields)
        rows=read(table,flat("Pb","4","Lead"),flat("Pb","<5","Lead (Pb)"),
                  flat("Hg","22","Mercury"),flat("Hg","25","Mercury","A2"),
                  flat("BBP","ND","Butyl benzyl phthalate (BBP)"),flat("Cd","8","Hg"),
                  flat("DBP","ND",""),flat("PBDE","2","DecaBDE",group_label="Sum of PBDEs",group_result=True))
        self.assertEqual([(r["sample"],r["key"],r["raw"],r["value"]) for r in rows],
                         [("A1","Pb","4",None),("A1","Pb","<5",None),
                          ("A2","Pb","5",5),("A1","BBP","ND","ND")])
        self.assertTrue(all("不一致" in r["issue"] for r in rows[:2]))
        self.assertEqual(rows[0]["table_item"],"Pb")
        repeated=read(table,flat("Pb","8",""))
        self.assertTrue(all(r["value"] is None for r in repeated if r["sample"]=="A1"))

    def test_limits_and_incompatible_units_do_not_supply_values(self):
        table={"headers":["No.","Item","MDL","Limit","Unit","C001-A (mg/kg)"],
               "rows":[["1","Pb","1","1000","ppm","<5"],["2","Cd","1","100","mg/kg","≤4"],
                       ["3","Cr(VI)","0.1","1000","µg/cm²","0.4"],["4","Hg","2","1000","mg/kg",""]]}
        rows=read(table)
        self.assertEqual([(r["key"],r["raw"],r["value"]) for r in rows],[("Pb","<5",None),("Cd","≤4",None)])
        self.assertTrue(all(r["issue"] and r["mdl_raw"]=="1" for r in rows))
        row,=read({"headers":["Test Item","S-01 (ppm)","S-02"],"rows":[["Pb","20","50"]]})
        self.assertEqual((row["sample"],row["value"],row["unit"]),("S-01",20,"ppm"))
