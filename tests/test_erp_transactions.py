from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

from flask import Flask

from database import connect, initialize, postgres
from erp_token import reserve_attempt
from test_workflows import DatabaseCase


class ErpTransactionTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)

    def test_read_snapshot_and_following_write_have_requested_modes(self):
        if not postgres(self.database):
            self.skipTest("PostgreSQL transaction modes")
        with closing(connect(self.database)) as db:
            notices = []
            db.connection.add_notice_handler(lambda n: notices.append(n.message_primary))
            db.execute("begin")
            self.assertEqual(db.execute("show transaction_isolation").fetchone()[0], "repeatable read")
            self.assertEqual(db.execute("show transaction_read_only").fetchone()[0], "on")
            self.assertEqual(db.execute("show jit").fetchone()[0], "off")
            self.assertEqual(db.execute("select count(*) from item").fetchone()[0], 0)
            with closing(connect(self.database)) as writer, writer:
                writer.execute("insert into item values('SNAPSHOT','fixture')")
            self.assertEqual(db.execute("select count(*) from item").fetchone()[0], 0)
            db.commit()
            db.execute("begin immediate")
            self.assertEqual(db.execute("show transaction_read_only").fetchone()[0], "off")
            self.assertEqual(db.execute("select count(*) from item").fetchone()[0], 1)
            db.rollback()
            self.assertEqual(notices, [])

    def test_token_reservations_keep_limit_while_business_writer_is_busy(self):
        app = Flask(__name__)
        workers = 16
        start = Barrier(workers)

        def reserve(_):
            with app.test_request_context(environ_base={"REMOTE_ADDR":"127.0.0.1"}):
                start.wait(timeout=10)
                return reserve_attempt(self.database)

        with ThreadPoolExecutor(max_workers=workers) as pool, closing(connect(self.database)) as writer:
            if postgres(self.database):
                writer.execute("begin immediate")
            results = [pool.submit(reserve, i) for i in range(workers)]
            accepted = [f.result(timeout=10) for f in results]
            self.assertEqual(sum(attempt is not None for attempt in accepted), 12)
            self.assertEqual(len(set(accepted) - {None}), 12)
