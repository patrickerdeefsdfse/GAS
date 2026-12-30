import json
from unittest import TestCase
from unittest.mock import Mock, patch

import mes_vendor_reader as reader


def record(item="R1", count=1, **changes):
    row = {"物料编码": item, "厂家": "甲", "厂家型号": "/", "供应商编号": "00123", "供应商": "测试甲公司",
           "供应商地点": "地点一", "业务实体": "组织一", "是否停用": "N", "业务类型": "分销商",
           "变更时间": "2026-12-29", "总条数": count}
    row.update(changes)
    return row


def listing(count, prefix="R"):
    return [record(prefix + str(i), str(count)) for i in range(count)]


class VendorReaderTests(TestCase):
    def setUp(self):
        for key, value in (("_GAP", 0), ("_next_start", 0)):
            p = patch.object(reader, key, value)
            p.start()
            self.addCleanup(p.stop)

    def test_groups_mixed_sites_by_name_maker_and_model(self):
        changes = [{}, {"厂家型号": None}, {"是否停用": "Y", "供应商地点": "地点二"},
                   {"业务实体": "组织二"}, {"供应商": "同代码异名"}, {"厂家型号": "M1"},
                   {"厂家": "乙"}, {"是否停用": "Y", "厂家": "丙"}]
        rows = [record(count=len(changes), **x) for x in changes]
        snap = reader.read_vendor("00123", fetch=lambda code, page: rows)
        self.assertEqual((snap.supplier, snap.total, len(snap.groups)), ("00123", 8, 5))
        mixed = snap.groups["R1", "甲", "", "测试甲公司"]
        self.assertEqual(mixed.rows, 4)
        self.assertEqual(mixed.enabled, {("组织一", "地点一"), ("组织二", "地点一")})
        self.assertEqual(mixed.disabled, {("组织一", "地点二")})
        self.assertFalse(snap.groups["R1", "丙", "", "测试甲公司"].enabled)
        self.assertEqual(snap.digest, reader.read_vendor("00123", fetch=lambda c, p: rows[::-1]).digest)
        rows[2]["是否停用"] = "N"
        self.assertNotEqual(snap.digest, reader.read_vendor("00123", fetch=lambda c, p: rows).digest)

    def test_partial_and_full_last_pages_and_empty(self):
        for n in (0, 1, 200, 201, 400, 401):
            with self.subTest(n=n):
                data = listing(n)
                calls = []

                def fetch(code, page):
                    calls.append(page)
                    self.assertEqual(code, "00123")
                    return data[(page - 1) * 200:page * 200]

                result = reader.read_vendor("00123", fetch=fetch)
                self.assertEqual((result.total, len(result.groups)), (n, n))
                self.assertEqual(calls.count(1), 2 if n > 200 else 1)
                self.assertEqual(set(calls), set(range(1, max(1, (n + 199) // 200) + 1)))

    def test_vendor_role_status_counts_and_missing_fields_fail_closed(self):
        for fields in ({"供应商编号": "123"}, {"供应商编号": "00124"}, {"业务类型": "制造商"},
                       {"是否停用": ""}, {"是否停用": "0"}, {"是否停用": None}, {"总条数": True},
                       {"总条数": "2.0"}, {"总条数": "500001"}, {"总条数": -1}, {"厂家": []},
                       {"厂家": "坏\x00字符"}, {"厂家型号": "\ud800"}):
            with self.subTest(fields=fields), self.assertRaises(reader.VendorReadError):
                reader.read_vendor("00123", fetch=lambda c, p: [record(**fields)])
        for bad in (None, {}, [None], [{}], [record(count=2)], [record(count=2), record()], listing(201)):
            with self.assertRaises(reader.VendorReadError):
                reader.read_vendor("00123", fetch=lambda c, p: bad)
        for code in ("", " 00123", "00123 ", "00\n123", None, 123):
            with self.assertRaises(reader.VendorReadError):
                reader.read_vendor(code, fetch=lambda c, p: [])

    def test_changed_or_missing_page_and_repeated_page_are_not_published(self):
        data = listing(400)
        for second in ([], data[:200], data[:200][::-1], data[200:-1], listing(401)[200:400]):
            with self.assertRaises(reader.VendorReadError):
                reader.read_vendor("00123", fetch=lambda c, p: data[:200] if p == 1 else second)
        wrong = data[200:]
        wrong[-1]["供应商编号"] = "OTHER"
        with self.assertRaises(reader.VendorReadError):
            reader.read_vendor("00123", fetch=lambda c, p: data[:200] if p == 1 else wrong)

    def test_changed_first_page_restarts_without_retaining_previous_groups(self):
        data = listing(201)
        sequence = [data[:200], data[200:], listing(201, "CHANGED")[:200], [record("NEW")]]
        fetch = Mock(side_effect=sequence)
        result = reader.read_vendor("00123", fetch=fetch)
        self.assertEqual([c.args[1] for c in fetch.call_args_list], [1, 2, 1, 1])
        self.assertEqual(list(result.groups), [("NEW", "甲", "", "测试甲公司")])
        with self.assertRaises(reader.VendorReadError):
            reader.read_vendor("00123", fetch=Mock(side_effect=sequence[:3] * 2))

    def test_retry_uses_original_deadline_and_releases_slots(self):
        with patch.object(reader.time, "monotonic", return_value=100), patch.object(reader.time, "sleep") as sleep:
            fetch = Mock(side_effect=[reader._RetryPage("temporary"), [record()]])
            snap = reader.read_vendor("00123", deadline=110, fetch=fetch)
            self.assertEqual(snap.total, 1)
            sleep.assert_called_once_with(1)
            with self.assertRaisesRegex(reader.VendorReadError, "超时"):
                reader.read_vendor("00123", deadline=100, fetch=fetch)
        tick = [100]

        def late_result(code, page):
            tick[0] = 102
            return []

        with patch.object(reader.time, "monotonic", side_effect=lambda: tick[0]):
            with self.assertRaisesRegex(reader.VendorReadError, "超时"):
                reader.read_vendor("00123", deadline=101, fetch=late_result)

    @patch.dict(reader.os.environ, {"ENV_MES_PCN_USER_CODE": "test-user"})
    @patch.object(reader, "query_path", return_value="/configured-mes-query")
    @patch.object(reader.http.client, "HTTPConnection")
    def test_only_request_exact_vendor_and_all_distributor_statuses(self, connect, path):
        conn = connect.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = json.dumps({"code": 0, "ObjectData": [record(**{"是否停用": "Y"})]}).encode()
        result = reader.read_vendor("00123")
        self.assertTrue(next(iter(result.groups.values())).disabled)
        self.assertEqual(connect.call_args.args, (reader._HOST, 9080))
        method, url, body, headers = conn.request.call_args.args
        self.assertEqual((method, url, headers), ("POST", path.return_value, {"Content-Type": "application/json"}))
        self.assertEqual(json.loads(body), {
            "module": "query_item", "sub": "vendor", "user_code": "test-user", "page": 1, "page_size": 200,
            "filters": [{"field": "vendor_code", "operator": "eq", "value": "00123"},
                        {"field": "vendor_business_type", "operator": "eq", "value": "分销商"}]})
        conn.close.assert_called_once()

    @patch.dict(reader.os.environ, {"ENV_MES_PCN_USER_CODE": "test-user"})
    @patch.object(reader, "query_path", return_value="/configured-mes-query")
    @patch.object(reader.http.client, "HTTPConnection")
    @patch.object(reader.time, "sleep")
    def test_failed_responses_do_not_look_like_empty_lists(self, sleep, connect, path):
        response = connect.return_value.getresponse.return_value.__enter__.return_value
        for status, body, attempts in [
            (200, b'{"code":false,"ObjectData":[]}', 1), (200, b'{"code":3,"ObjectData":[]}', 1),
            (200, b'{"code":0}', 3), (200, b'{"code":0,"ObjectData":null}', 3),
            (200, b'{"code":0,"ObjectData":{}}', 3), (200, b"private text", 3),
            (200, b"x" * (reader._BYTE_LIMIT + 1), 1), (403, b"", 1), (503, b"", 3)
        ]:
            with self.subTest(status=status, attempts=attempts):
                connect.reset_mock()
                response.status = status
                response.read.return_value = body
                with self.assertRaises(reader.VendorReadError) as error:
                    reader.read_vendor("00123")
                self.assertNotIn("private", str(error.exception))
                self.assertEqual(connect.call_count, attempts)
        with patch.dict(reader.os.environ, {"ENV_MES_PCN_USER_CODE": ""}), self.assertRaises(reader.VendorReadError):
            reader.read_vendor("00123")
