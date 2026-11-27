from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from a17_policy import company_standard
from core import Problem, ROOT, connect, initialize
from manage import publish_a17
from test_workflows import DatabaseCase


class A17PublicationTest(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.source = ROOT / "references" / "standard-a17.pdf"

    def test_publication_is_repeatable_and_audited_once(self):
        with closing(connect(self.database)) as db, db:
            db.execute("begin immediate")
            self.assertTrue(publish_a17(db, self.source))
            self.assertFalse(publish_a17(db, self.source))
            self.assertEqual(db.execute("select count(*) from audit where action='standard'").fetchone()[0], 1)
            db.execute("update standard set anchor=? where customer=?", ("其他原件", "公司"))
            with self.assertRaises(Problem):
                publish_a17(db, self.source)

    def test_wrong_original_and_conflicting_current_version_are_rejected(self):
        with TemporaryDirectory() as folder, closing(connect(self.database)) as db, db:
            db.execute("begin immediate")
            wrong = Path(folder) / "different.pdf"
            wrong.write_bytes(b"not the approved document")
            with self.assertRaises(Problem):
                publish_a17(db, wrong)
            official = company_standard()
            db.execute("insert into standard values(?,?,?,?,?,1)", (official["customer"],"previous","stored","[]","qa"))
            with self.assertRaises(Problem):
                publish_a17(db, self.source)
            self.assertEqual(db.execute("select version from standard where active=1").fetchone()[0], "previous")
