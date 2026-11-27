"""Cross-database import of the delivered 170-item / 905-row prototype archive."""
import os
from contextlib import closing
from pathlib import Path

from test_workflows import DatabaseCase
from app import seed
from core import connect, initialize, one


class PrototypeSeedTest(DatabaseCase):
    def test_import_and_repeat_preserve_actual_item_codes_and_unverified_state(self):
        configured = os.environ.get("ENV_PROTOTYPE_ARCHIVE")
        archive = Path(configured) if configured else next(
            Path(__file__).resolve().parents[2].glob("EW环保接入_MCP验证_交付包_20261103.zip"), None
        )
        if archive is None:
            self.skipTest("此部署包未附原型数据，可用 ENV_PROTOTYPE_ARCHIVE 指定")
        initialize(self.database)
        with closing(connect(self.database)) as db, db:
            for _ in range(2):
                seed(db, archive)
                for table, expected in [("item",170), ("link",905), ("material",905)]:
                    self.assertEqual(one(db,"select count(*) as n from "+table)["n"], expected)
            self.assertEqual(one(db,"select count(*) as n from link where item=?", "R26061432")["n"], 6)
            self.assertEqual(one(db,"select count(*) as n from material where state='DRAFT'")["n"], 905)
            self.assertEqual(one(db,"select count(*) as n from evidence")["n"], 0)
