"""Exercise the batch import using PostgreSQL and synthetic mappings."""

import csv
import gzip
import tempfile
from contextlib import closing
from pathlib import Path

from core import connect, initialize, one, rows
from database import postgres
from import_cas_pubchem import load_snapshot
from test_workflows import DatabaseCase


class PubChemImportTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        if not postgres(self.database):
            self.skipTest("Bulk importer requires PostgreSQL")
        initialize(self.database)
        import psycopg
        self.pg = psycopg.connect(self.database)
        self.addCleanup(self.pg.close)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "cas.csv.gz"

    def write_csv(self, values):
        with gzip.open(self.file, "wt", encoding="utf-8", newline="") as output:
            csv.writer(output, quoting=csv.QUOTE_ALL).writerows(values)

    def test_import_replays_keeps_reviewed_record_and_retains_all_cids(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into chemical values(?,?)", ("50-00-0", "受控名称"))
            db.execute("insert into chemical_source values(?,?,?)", ("50-00-0", "受控来源", "QA"))
        self.write_csv([("50-00-0", 1, "覆盖尝试"), ("64-17-5", 2, "Common title"),
                        ("67-56-1", 3, "Common title"), ("71-43-2", 4, "Version A"),
                        ("71-43-2", 5, "Version B"), ("7732-18-5", 6, None)])
        result = load_snapshot(self.pg, self.file, "fixture.1")
        self.assertEqual((result["distinct_cas"],result["new_mappings"],result["catalog_count"],result["ambiguous_cas"]),
                         (5,6,5,1))
        self.assertTrue(load_snapshot(self.pg, self.file, "fixture.1")["replayed"])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select name from chemical where cas=?","50-00-0")["name"],"受控名称")
            self.assertEqual(one(db,"select source from chemical_source where cas=?","50-00-0")["source"],"受控来源")
            self.assertEqual([item["cid"] for item in rows(db,"select cid from chemical_pubchem_mapping where cas=? order by cid","71-43-2")],[4,5])
            self.assertEqual(one(db,"select source_ref from chemical_source where cas=?","71-43-2")["source_ref"],"")
        self.write_csv([("7732-18-5", 6, "Water")])
        later = load_snapshot(self.pg, self.file, "fixture.2")
        self.assertEqual((later["inserted"],later["names_enriched"]),(0,1))
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select title from chemical_pubchem_mapping where cid=6")["title"],"Water")

    def test_invalid_input_rolls_back(self):
        self.write_csv([("50-00-0", 1, "Formal name"), ("invalid", 6, "Invalid")])
        with self.assertRaisesRegex(ValueError,"invalid CAS"):
            load_snapshot(self.pg, self.file, "fixture.invalid")
        with closing(connect(self.database)) as db:
            self.assertEqual([(row["cas"],row["name"]) for row in rows(db,"select cas,name from chemical")],
                             [("/","其它")])
