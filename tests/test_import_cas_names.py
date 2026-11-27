"""Check that only the published CID can name a CAS, and manual names win."""

import csv
import gzip
import tempfile
from contextlib import closing
from pathlib import Path

from core import connect, initialize, one
from database import postgres
from import_cas_names import SYNONYM_SOURCE, TITLE_SOURCE, load_names
from test_workflows import DatabaseCase


class PubChemNamesTest(DatabaseCase):
    def test_titles_promote_synonyms_without_editing_manual_or_ambiguous_entries(self):
        if not postgres(self.database):
            self.skipTest("Bulk name job requires PostgreSQL")
        import psycopg

        initialize(self.database)
        chemicals = [("50-00-0","PubChem CAS 50-00-0"),("64-17-5","公司乙醇"),
                     ("67-56-1","待核对 CAS 67-56-1"),("71-43-2","PubChem CAS 71-43-2"),
                     ("75-07-0","PubChem CAS 75-07-0")]
        sources = [("50-00-0","PubChem","10"),("64-17-5","员工新增","20"),
                   ("67-56-1","PubChem（多条映射待核对）",""),("71-43-2","PubChem（提交方同义词）","30"),
                   ("75-07-0","PubChem","50")]
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into chemical values(?,?)",chemicals)
            db.executemany("insert into chemical_source values(?,?,?)",sources)
            db.execute("create table chemical_pubchem_mapping(cas text,cid bigint,primary key(cas,cid))")
            db.executemany("insert into chemical_pubchem_mapping values(?,?)",[("75-07-0",50),("75-07-0",51)])
        with tempfile.TemporaryDirectory() as folder, psycopg.connect(self.database) as pg:
            path = Path(folder)/"test-names.csv.gz"
            with gzip.open(path,"wt",encoding="utf-8",newline="") as stream:
                csv.writer(stream).writerows([(10,"Common"),(20,"Replace attempt"),(30,"Common"),(40,"Ambiguous fail"),
                                              (50,"Different source")])
            first = load_names(pg,path,"synonym.1","synonyms")
            self.assertEqual(first["names_updated"],2)
            with closing(connect(self.database)) as db:
                self.assertEqual(one(db,"select name from chemical where cas='50-00-0'")["name"], "Common [CAS 50-00-0]")
                self.assertEqual(one(db,"select source from chemical_name_source where cas='71-43-2'")["source"], SYNONYM_SOURCE)
            with gzip.open(path,"wt",encoding="utf-8",newline="") as stream:
                csv.writer(stream).writerows([(10,"Formaldehyde"),(20,"Replace attempt"),(30,"Benzene"),(40,"Ambiguous fail")])
            second = load_names(pg,path,"title.1","titles")
            self.assertEqual(second["names_updated"],2)
            self.assertTrue(load_names(pg,path,"title.1","titles")["replayed"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select name from chemical where cas='50-00-0'")["name"],"Formaldehyde")
            self.assertEqual(one(db,"select name from chemical where cas='64-17-5'")["name"],"公司乙醇")
            self.assertEqual(one(db,"select name from chemical where cas='67-56-1'")["name"],"待核对 CAS 67-56-1")
            self.assertEqual(one(db,"select name from chemical where cas='75-07-0'")["name"],"待核对 CAS 75-07-0")
            self.assertEqual(one(db,"select source from chemical_name_source where cas='71-43-2'")["source"],TITLE_SOURCE)
