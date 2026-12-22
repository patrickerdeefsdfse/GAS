import json
import os
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from test_workflows import DatabaseCase
from core import connect, initialize, one
from mes_pcn_sync import SyncError, fetch_page, read_records, sync


BEFORE = "变更申请描述(详述变更前差别)"
AFTER = "变更申请描述(详述变更后差别)"
EVIDENCE = "变更相关佐证资料"


def notice(code, item, total, **changes):
    row = {"PCN编码": code, "物料编码": item, "总条数": total, "申请日期": "2026-09-10 09:11:12",
           "供应商名称": "合成甲", "厂家型号": "MODEL-1", "分类代码": "A", "变更申请的潜在影响": "尺寸",
           BEFORE: "合成说明（旧）", AFTER: "合成说明（新）", EVIDENCE: "private/source/ref"}
    row.update(changes)
    return row


class MesPcnTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)

    def read(self, **args):
        with closing(connect(self.database)) as db:
            return read_records(db, **args)

    def test_multiple_items_refresh_and_preserve_local_workflows(self):
        local_id = "PCN-01"
        with closing(connect(self.database)) as db, db:
            db.execute("""insert into product_change_notice(id,kind,item,material,supplier,effective,reason,
                       customer_plan,state,actor,updated) values(?,?,?,?,?,?,?,?,?,?,?)""",
                       (local_id,"本地","A","","合成甲","2026-09-01","独立审核","","待评估","合成审核员","2026-09-01"))
        data = [notice("PCN-01","A_1%",3), notice("PCN-01","B",3), notice("PCN-010","C",3)]
        refresh = lambda: sync(self.database,fetch=lambda page: data)
        first = refresh()
        again = refresh()
        self.assertEqual((first["status"],first["record_count"],first["changed_count"]), ("success",3,3))
        self.assertEqual(again["changed_count"], 0)
        self.assertEqual(self.read()["pcn_count"], 2)
        self.assertEqual(self.read(query="_1%")["total"], 1)
        found = self.read(code="PCN-01", page_size=1, page=4)
        self.assertEqual((found["total"],found["pcn_count"],found["page"]), (2,1,2))
        record=found["records"][0]
        self.assertEqual(record["applied_at"], "2026-09-10T09:11:12+08:00")
        self.assertIs(record["details"][EVIDENCE], True)
        self.assertNotIn("private/source",json.dumps(record))
        data[1][AFTER] = "更正说明"
        self.assertEqual(refresh()["changed_count"], 1)
        self.assertEqual(self.read(code="PCN-01",query="B")["records"][0]["details"][AFTER], "更正说明")
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,"select reason,state from product_change_notice where id=?",local_id),
                             {"reason":"独立审核","state":"待评估"})

    def test_source_can_remove_and_restore_material_mapping(self):
        a = notice("P","A",2)
        b = notice("P","B",2)
        for batch, count, changed in (([a,b], 2, 2), ([notice("P","B",1)],1,1), ([a,b],2,1)):
            result = sync(self.database, fetch=lambda page:batch)
            self.assertEqual((result["status"],result["changed_count"],self.read()["total"]), ("success",changed,count))

    def test_pages_include_final_full_page(self):
        for total in (50,51,100):
            with self.subTest(total=total):
                pages=[]
                def fetch(page):
                    pages.append(page)
                    return [notice("P", str(i), total) for i in range((page-1)*50,min(page*50,total))]
                result=sync(self.database,fetch=fetch)
                self.assertEqual(result["record_count"],total)
                self.assertEqual(pages, list(range(1, (total+49)//50+1)))

    def test_total_changed_restarts_once_and_publishes_only_the_complete_read(self):
        first=[notice("OLD",str(i),51) for i in range(50)]
        changed=[notice("PARTIAL","A",52)]
        second=[notice("NEW",str(i),52) for i in range(52)]
        calls=[]
        def run(pages):
            calls.clear()
            def fetch(page):
                calls.append(page)
                return pages[len(calls)-1]
            return sync(self.database,fetch=fetch)

        result=run([first,changed,second[:50],second[50:]])
        self.assertEqual((result["status"],result["record_count"],calls),("success",52,[1,2,1,2]))
        before=self.read(page_size=100)["records"]
        self.assertEqual({r["code"] for r in before},{"NEW"})
        failed=run([first,changed,first,changed])
        self.assertEqual((failed["status"],calls),("failed",[1,2,1,2]))
        self.assertEqual(self.read(page_size=100)["records"],before)
        self.assertEqual(run([[notice("X","A",2),notice("X","B",3)]])["status"],"failed")
        self.assertEqual(calls,[1])

    def test_total_change_retry_shares_original_time_budget(self):
        times=[0]
        calls=[]
        def fetch(page):
            calls.append(page)
            times[0] += 3
            if len(calls)==1:
                return [notice("OLD",str(i),51) for i in range(50)]
            return [notice("NEW","A",52 if page==2 else 1)]
        with patch("mes_pcn_sync._BUDGET",8), patch("mes_pcn_sync.time.monotonic",side_effect=lambda:times[0]):
            failed=sync(self.database,fetch=fetch)
        self.assertEqual((failed["status"],calls),("failed",[1,2,1]))
        self.assertIn("超时",failed["message"])
        self.assertEqual(self.read()["total"],0)

    @patch("mes_pcn_sync.time.sleep")
    def test_temporary_failure_restarts_and_only_publishes_complete_pages(self, sleep):
        import mes_pcn_sync as mes
        first = [notice("PARTIAL", str(i), 51) for i in range(50)]
        calls = []
        def fetch(page):
            calls.append(page)
            if len(calls) == 1:
                return first
            if page == 2:
                raise mes._TemporaryFailure("MES 查询返回 HTTP 503。")
            return [notice("OK", "A", 1)]
        self.assertEqual(sync(self.database, fetch=fetch)["status"], "success")
        self.assertEqual(calls, [1, 2, 1])
        sleep.assert_called_once_with(3)
        self.assertEqual([r["code"] for r in self.read()["records"]], ["OK"])

    @patch("mes_pcn_sync._QUERY_FILE")
    @patch.dict(os.environ, {"ENV_MES_PCN_USER_CODE":"test-user"})
    @patch("mes_pcn_sync.http.client.HTTPConnection")
    @patch("mes_pcn_sync.time.sleep")
    def test_null_data_is_not_an_empty_snapshot_and_retries_are_bounded(self, sleep, http, config):
        sync(self.database, fetch=lambda page:[notice("OK","A",1)])
        config.read_text.return_value = "00000000-0000-4000-8000-000000000001"
        response = http.return_value.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b'{"code":0,"message":"SECRET","ObjectData":null}'
        result = sync(self.database)
        self.assertEqual(result["status"], "failed")
        self.assertIn("ObjectData=null", result["message"])
        self.assertNotIn("SECRET", result["message"])
        self.assertEqual(http.return_value.request.call_count, 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [3, 12])
        self.assertEqual([r["code"] for r in self.read()["records"]], ["OK"])
        response.read.return_value = b'{"code":0,"Data":[]}'
        self.assertIn("缺少 ObjectData", sync(self.database)["message"])
        self.assertEqual(http.return_value.request.call_count, 4)

    def test_invalid_or_partial_page_cannot_hide_previous_data(self):
        old = sync(self.database,fetch=lambda page:[notice("OK","A",1)])
        self.assertEqual(old["status"],"success")
        batch=[notice("P", str(i),51) for i in range(50)]
        duplicate=notice("P","0",51, **{AFTER:"互相冲突"})
        for label, sequence in {"wrong schema":[[{"单号":"wrong"}]], "null":[None], "empty":[[]],
                "short then more":[[notice("P","1",2)]], "ended early":[batch,[]],
                "changing total":[batch,[notice("P","51",52)]], "duplicate":[batch,[batch[0]]],
                "conflicting":[batch,[duplicate]], "bad date":[[notice("P","A",1,**{"申请日期":"unknown"})]]}.items():
            with self.subTest(label=label):
                result=sync(self.database,fetch=lambda page:sequence[page-1])
                self.assertEqual(result["status"],"failed")
                found=self.read()
                self.assertEqual([r["code"] for r in found["records"]],["OK"])
                self.assertEqual(found["last_success"]["started_at"],old["started_at"])
        self.assertEqual(sync(self.database,fetch=lambda page:[notice("OK","A",1)])["status"], "success")

    def test_empty_new_store_and_overlapping_run(self):
        calls=[]
        def fetching(page):
            second = sync(self.database, fetch=lambda unused:self.fail("overlapping run queried MES"))
            self.assertEqual(second["status"], "running")
            calls.append(second["started_at"])
            return []
        result=sync(self.database,fetch=fetching)
        self.assertEqual((result["status"],result["record_count"]), ("success",0))
        self.assertEqual(calls, [result["started_at"]])


class TransportTests(TestCase):
    @patch.dict(os.environ, {"ENV_MES_PCN_USER_CODE":"test-user"})
    @patch("mes_pcn_sync.http.client.HTTPConnection")
    @patch("mes_pcn_sync._QUERY_FILE")
    def test_missing_or_invalid_query_id_does_not_connect(self, config, http):
        config.read_text.side_effect = FileNotFoundError()
        with self.assertRaisesRegex(SyncError,"尚未配置"):
            fetch_page(1)
        config.read_text.side_effect = None
        config.read_text.return_value = "invalid&untrusted"
        with self.assertRaisesRegex(SyncError,"格式无效"):
            fetch_page(1)
        http.assert_not_called()

    @patch("mes_pcn_sync._QUERY_FILE")
    @patch.dict(os.environ, {"ENV_MES_PCN_USER_CODE":"test-user"})
    @patch("mes_pcn_sync.http.client.HTTPConnection")
    def test_verified_date_request_and_response(self, http, config):
        config.read_text.return_value = "00000000-0000-4000-8000-000000000001\n"
        response = http.return_value.getresponse.return_value.__enter__.return_value
        response.status=200
        response.read.return_value=b'{"code":0,"ObjectData":[]}'
        self.assertEqual(fetch_page(2), [])
        args=http.return_value.request.call_args.args
        self.assertEqual((http.call_args.args, args[0]), (("api.megmeet.com",9080),"POST"))
        self.assertTrue(args[1].endswith("sqlid=00000000-0000-4000-8000-000000000001"))
        self.assertEqual(json.loads(args[2]), {"module":"query_pcn_env_impact", "user_code":"test-user",
                        "filters":[{"field":"create_time","operator":"between","value":["2026-10-01","now"]}],
                        "page":2, "page_size":50})
        self.assertEqual(fetch_page(1,approval_only=True),[])
        body=json.loads(http.return_value.request.call_args.args[2])
        self.assertEqual(body["filters"],[
            {"field":"create_time","operator":"between","value":["2026-10-01","now"]},
            {"field":"flow_status","operator":"eq","value":"流程审批中"}])
        for status, body in [(302,b""), (500,b"SECRET"),(200,b"secret"), (200,b'{"code":false,"ObjectData":[]}'),
                             (200,b'{"code":1,"message":"SECRET"}')]:
            response.status,response.read.return_value=status,body
            with self.assertRaises(SyncError) as error:
                fetch_page(1)
            self.assertNotIn("SECRET",str(error.exception))
        http.return_value.request.side_effect=TimeoutError()
        with self.assertRaisesRegex(SyncError,"超时"):
            fetch_page(1)
