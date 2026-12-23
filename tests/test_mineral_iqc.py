"""Synthetic IQC responses. Never send requests to the company endpoint."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import mineral_iqc as iqc
from core import connect, initialize, one, rows
from mineral_bom import product_rows
from mineral_manufacturers import manufacturer_rows
from test_workflows import DatabaseCase


def table(text):
    return {"content":[{"type":"text","text":text}]}


def result(*data):
    return {"structuredContent":{"data":{"rows":list(data),"total":len(data)}}}


class Response(BytesIO):
    def __init__(self, ident, value=None, status=200, *, stream=False):
        self.status = status
        self.headers = {"Content-Type":"application/json"}
        body = json.dumps(dict(id=ident,result=value,jsonrpc="2.0")).encode()
        if ident==1:
            self.headers["Mcp-Session-Id"]="session"
        if stream:
            self.headers["Content-Type"]="text/event-stream; charset=utf-8"
            body = b": heartbeat\n\nevent: message\ndata: "+body+b"\n\n"
        super().__init__(body)

    def getheader(self,key,default=None):
        return self.headers.get(key,default)


class IQCTransport(unittest.TestCase):
    def setUp(self):
        self.day = iqc._today()
        self.enterContext(patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"0"}))
        self.https = self.enterContext(patch("mineral_iqc.http.client.HTTPSConnection"))
        self.enterContext(patch("mineral_iqc._secret",return_value="never-log-this"))

    def test_fixed_tls_destination_date_only_and_sse(self):
        client = self.https.return_value
        payload = table("synthetic")
        client.getresponse.side_effect = [
            Response(1,{"protocolVersion":"2025-03-26"}),Response(None,status=202),Response(2,payload,stream=True)]
        self.assertEqual(iqc.fetch(self.day),payload)
        self.assertEqual(self.https.call_count,3)
        for call in self.https.call_args_list:
            self.assertEqual(call.args,("platformai.megmeet.com",443))
        for call in client.request.call_args_list:
            self.assertEqual(call.args[:2],("POST",iqc._PATH))
            self.assertEqual(call.args[3]["X-MCP-Key"],"never-log-this")
        _,notify,query=client.request.call_args_list
        self.assertNotIn("id",json.loads(notify.args[2]))
        self.assertEqual(query.args[3]["Mcp-Session-Id"],"session")
        self.assertEqual(json.loads(query.args[2])["params"],{
            "name":"query_iqc_abnormality_improvement_record",
            "arguments":{"create_time_start":str(self.day),"create_time_end":str(self.day)}})

    def test_no_redirect_no_values_in_errors_or_inspection(self):
        client = self.https.return_value
        client.getresponse.side_effect=[
            Response(1,"secret-payload",status=307),Response(1,"secret-payload",status=403)]
        for attempt in (1,2):
            output = StringIO()
            with redirect_stdout(output),redirect_stderr(output):
                self.assertEqual(iqc.main(["--date",str(self.day),"--inspect"]),1)
            self.assertEqual(client.request.call_count,attempt)
            self.assertNotIn("secret-payload",output.getvalue())
            self.assertNotIn("never-log-this",output.getvalue())
        output = StringIO()
        with patch("mineral_iqc.fetch",return_value=result(dict(
                create_time="private",vendor_code="Company",manuf_name="Factory",unknown="private"))), \
                redirect_stdout(output),patch("mineral_iqc.connect",side_effect=AssertionError("no database")):
            self.assertEqual(iqc.main(["--date",str(self.day),"--inspect"]),0)
        self.assertEqual(json.loads(output.getvalue()),{"fields":["create_time","manuf_name","vendor_code"]})

    def test_reject_unbounded_dates_before_network(self):
        for n in (-365,1):
            with self.assertRaises(iqc.IQCError):
                iqc.fetch(self.day+timedelta(days=n))
        self.https.assert_not_called()


def inspection(day, number, total, **updates):
    return {"组织":"ORG","检验编号":number,"送检时间":f"{day} 09:01:02",
            "供应商名称":"甲公司","供应商代码":"001","厂家":"原厂A","总条数":total,
            "原供应商":"不可替代供应商","采购员":"不得输出","品牌":"不采信品牌",**updates}


class MESInspectionTransport(unittest.TestCase):
    def setUp(self):
        self.day = iqc._today()-timedelta(days=1)
        self.enterContext(patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"1","ENV_MES_PCN_USER_CODE":"synthetic"}))
        self.enterContext(patch("mes_pcn_sync.query_path",return_value="/mock/iqc"))
        self.http = self.enterContext(patch("mineral_iqc.http.client.HTTPConnection"))
        self.wait = self.enterContext(patch("mineral_iqc.time.sleep"))
        self.enterContext(patch("mineral_iqc._MES_PAGE",2))

    @staticmethod
    def response(data, code=0, status=200):
        res = BytesIO(json.dumps({"code":code,"message":"private response","ObjectData":data}).encode())
        res.status = status
        return res

    def test_fixed_query_authorized_identity_pagination_and_midnight_boundary(self):
        tomorrow = self.day+timedelta(days=1)
        self.http.return_value.getresponse.side_effect = [
            self.response([inspection(self.day,"A",3),inspection(self.day,"B","3")]),
            self.response([inspection(tomorrow,"C",3,送检时间=f"{tomorrow} 00:00:00")])]
        data = iqc.records(iqc.fetch(self.day))
        self.assertEqual(len(data),2)
        self.assertEqual(set(data[0]),{"供应商名称","供应商代码","厂家","送检时间"})
        self.wait.assert_called_once_with(0.5)
        for page,call in enumerate(self.http.return_value.request.call_args_list,1):
            self.assertEqual(call.args[:2],("POST","/mock/iqc"))
            self.assertEqual(json.loads(call.args[2]),dict(user_code="synthetic",module="query_iqc",
                filters=[dict(field="receive_date",operator="between",value=[str(self.day),str(tomorrow)])],
                page=page,page_size=2))

    def test_small_midnight_spill_is_counted_for_pagination_but_not_imported(self):
        batch=[inspection(self.day,str(i),50) for i in range(49)]
        batch.insert(0,inspection(self.day+timedelta(days=1),"next",50))
        self.http.return_value.getresponse.return_value=self.response(batch)
        with patch("mineral_iqc._MES_PAGE",50):
            answer=iqc.fetch(self.day)
        self.assertEqual(answer["adjacent_excluded"],1)
        self.assertEqual(len(iqc.records(answer)),49)
        self.assertTrue(all(row["送检时间"].startswith(str(self.day)) for row in iqc.records(answer)))

    def test_receipt_without_manufacturer_field_does_not_break_the_page(self):
        row = inspection(self.day,"A",2)
        del row["厂家"]
        self.http.return_value.getresponse.return_value = self.response([row,inspection(self.day,"B",2)])
        data = iqc.records(iqc.fetch(self.day))
        self.assertEqual(data[0],dict(供应商代码="001",供应商名称="甲公司",送检时间=row["送检时间"],厂家=None))
        self.assertEqual(data[1]["厂家"],"原厂A")

    def test_never_accept_partial_duplicate_unauthorized_or_unbounded_records(self):
        row = inspection(self.day,"A",3)
        first = [row,inspection(self.day,"B",3)]
        for bad in (None, [], [row], [inspection(self.day,"C",4)], [inspection(self.day,"C",3,厂家="a",送检时间="")],
                    [inspection(self.day+timedelta(days=1),"C",3)]):
            self.http.return_value.getresponse.side_effect = [self.response(first),self.response(bad)]
            with self.assertRaises(iqc.IQCError):
                iqc.fetch(self.day)
        for response in (self.response([],code=400),self.response([],status=302),self.response([row])):
            self.http.return_value.getresponse.side_effect = [response]
            with self.assertRaises(iqc.IQCError) as error:
                iqc.fetch(self.day)
            self.assertNotIn("private response",str(error.exception))
        self.http.reset_mock()
        with patch.dict(os.environ,{"ENV_MES_PCN_USER_CODE":""}),self.assertRaises(iqc.IQCError):
            iqc.fetch(self.day)
        self.http.assert_not_called()

    def test_empty_is_retryable_but_null_is_an_integrity_error(self):
        omitted = BytesIO(b'{"code":0}')
        omitted.status = 200
        self.http.return_value.getresponse.side_effect = [omitted,self.response([]),self.response(None)]
        for _ in range(2):
            self.assertEqual(iqc.records(iqc.fetch(self.day)),[])
        with self.assertRaises(iqc.IQCError):
            iqc.fetch(self.day)

    def test_direct_retries_only_one_transient_read_without_duplicating_page(self):
        good = self.response([inspection(self.day,"A",1)])
        self.http.return_value.getresponse.side_effect = [TimeoutError(), good]
        self.assertEqual(len(iqc.records(iqc.fetch(self.day))),1)
        calls = self.http.return_value.request.call_args_list
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0],calls[1])
        self.assertEqual([c.kwargs["timeout"] for c in self.http.call_args_list],[30,60])
        self.wait.assert_called_once_with(5)
        self.http.return_value.getresponse.side_effect = [self.response([],status=503),TimeoutError()]
        with self.assertRaisesRegex(iqc.IQCError,"第 1 页连接"):
            iqc.fetch(self.day)
        self.assertEqual(self.http.return_value.request.call_count,4)

    def test_page_diagnostics_do_not_disclose_identifiers(self):
        first = [inspection(self.day,"A-private",3),inspection(self.day,"B",3)]
        for bad,reason in (([first[0]],"编号重复"),([], "缺页"),([inspection(self.day,"C",4)],"总条数")):
            self.http.return_value.getresponse.side_effect = [self.response(first),self.response(bad)]
            with self.assertRaisesRegex(iqc.IQCError,"第 2 页.*"+reason) as error:
                iqc.fetch(self.day)
            self.assertNotIn("private",str(error.exception))


class IQCSuggestions(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.day = iqc._today()
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        with self.db as db:
            for code,name,active in [("001","甲公司",1),("002","乙公司",1),("003","乙公司",1),
                                     ("004","停用公司",0),("QA-S","测试公司",1)]:
                db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                              values(?,?,'','ERP','',?)""",(code,name,active))

    def record(self,**kwargs):
        return dict({"manuf_name":"芯片厂","create_time":str(self.day)},**kwargs)

    def test_direct_mes_needs_both_erp_code_and_name_and_explicit_manufacturer(self):
        sample = result(inspection(self.day,"A",7),inspection(self.day,"B",7,供应商代码=""),
                        inspection(self.day,"C",7,供应商代码="1"),inspection(self.day,"D",7,供应商名称="乙公司"),
                        inspection(self.day,"E",7,厂家=""),inspection(self.day,"F",7,供应商代码="004",供应商名称="停用公司"),
                        inspection(self.day,"G",7,供应商代码=1))
        counts = iqc.synchronize(self.db,self.day,{**sample,"source":"query_iqc"},preview=False)
        self.assertEqual((counts["written"],counts["skipped"],len(counts["skip_reasons"])),(1,6,6))
        self.assertEqual(rows(self.db,"select supplier,factory from mineral_iqc_candidate"),
                         [{"supplier":"001","factory":"原厂A"}])
        self.assertNotIn("甲公司",str(counts))
        self.assertNotIn("不得输出",str(counts))
        self.assertEqual(counts["unmatched"],4)
        self.assertEqual({(r["supplier"],r["supplier_name"],r["factory"]) for r in rows(
            self.db,"select supplier,supplier_name,factory from mineral_iqc_unmatched")},
            {("001","乙公司","原厂A"),("1","甲公司","原厂A"),("001","甲公司",""),("004","停用公司","原厂A")})

    def test_optional_manufacturer_only_applies_to_direct_mes_receipts(self):
        missing = self.record(supplier_code="001",supplier_name="甲公司")
        del missing["manuf_name"]
        for row in (missing, {**missing,"厂家":12345}):
            with self.assertRaises(iqc.IQCError):
                iqc.synchronize(self.db,self.day,result(row),preview=False)
            counts = iqc.synchronize(self.db,self.day,{**result(row),"source":"query_iqc"},preview=False)
            self.assertEqual(counts["unmatched"],1)
        self.assertEqual(rows(self.db,"select supplier,factory from mineral_iqc_unmatched"),
                         [{"supplier":"001","factory":""}])
        self.assertFalse(one(self.db,"select 1 from mineral_iqc_candidate"))

    def test_unmatched_candidate_never_writes_erp_and_resolves_on_exact_match_only(self):
        sample = {**result(inspection(self.day,"A",1,供应商代码="0007",供应商名称="新供方")),"source":"query_iqc"}
        self.assertEqual(iqc.synchronize(self.db,self.day,sample)["unmatched"],1)
        self.assertFalse(one(self.db,"select 1 from mineral_iqc_unmatched"))
        for _ in range(2):
            iqc.synchronize(self.db,self.day,sample,preview=False)
        self.assertEqual(one(self.db,"select count(*) n from mineral_iqc_unmatched")["n"],1)
        self.assertFalse(one(self.db,"select 1 from supplier_master where code='0007'"))
        self.assertFalse(one(self.db,"select 1 from mineral_iqc_candidate"))
        self.assertFalse(one(self.db,"select 1 from notice"))
        with self.db as db:
            db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                          values('0007','新供方','','ERP','',1)""")
        iqc.synchronize(self.db,self.day,sample,preview=False)
        self.assertFalse(one(self.db,"select 1 from mineral_iqc_unmatched"))
        self.assertEqual(one(self.db,"select supplier from mineral_iqc_candidate")["supplier"],"0007")

    def test_integrity_backoff_and_one_time_unmatched_checkpoint_migration(self):
        path = Path(os.environ["ENV_SECRET_FILE"]).parent/"iqc-migration.json"
        days = [str(self.day-timedelta(days=i)) for i in range(1,365)]
        key = days[2]
        path.write_text(json.dumps(dict(completed=[],retry=dict.fromkeys(days,9000000),erp_retries={key:2})))
        with patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"1","ENV_MES_IQC_STATE_FILE":str(path)}), \
                patch("mineral_iqc.fetch",side_effect=iqc._PageError(17,"缺页")), \
                patch("mineral_iqc.time.time",return_value=1000) as clock:
            for hours in [6,24,72,72]:
                progress=iqc._backfill(self.database,1,preview=False)
                self.assertEqual(progress["days"][0]["retry_hours"],hours)
                self.assertEqual(progress["days"][0]["page"],17)
                self.assertEqual(iqc._backfill(self.database,1,preview=False)["days"],[])
                clock.return_value+=hours*3600

    def test_old_completed_days_recheck_receipts_once_at_normal_rate(self):
        path=Path(os.environ["ENV_SECRET_FILE"]).parent/"iqc-receipts.json"
        days=[str(self.day-timedelta(days=i)) for i in range(1,365)]
        path.write_text(json.dumps(dict(unmatched_version=1,completed=days[1:],retry={days[0]:9000000},
                                       day_failures={days[0]:2})))
        with patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"1","ENV_MES_IQC_STATE_FILE":str(path)}), \
                patch("mineral_iqc.fetch",return_value=result()) as fetch,patch("mineral_iqc.time.sleep"), \
                patch("mineral_iqc.time.time",return_value=1000):
            self.assertEqual(len(iqc._backfill(self.database,2,preview=True)["days"]),2)
            self.assertEqual(json.loads(path.read_text())["unmatched_version"],1)
            fetch.reset_mock()
            for i in (1,3):
                batch=iqc._backfill(self.database,2,preview=False)
                self.assertEqual([r["day"] for r in batch["days"]],days[i:i+2])
            self.assertEqual(fetch.call_count,4)
            saved=json.loads(path.read_text())
            self.assertEqual(saved["unmatched_version"],2)
            self.assertEqual(saved["retry"][days[0]],9000000)
            self.assertEqual(len(saved["completed"]),4)

    def test_backfill_resumes_after_last_committed_day_and_preview_does_not_advance(self):
        path = Path(os.environ["ENV_SECRET_FILE"]).parent/"iqc-checkpoint.json"
        day1, day2 = self.day-timedelta(days=1), self.day-timedelta(days=2)
        def sample(day):
            return result(self.record(vendor_code="001",create_time=str(day)))
        with patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"1","ENV_MES_IQC_STATE_FILE":str(path)}), \
                patch("mineral_iqc.fetch") as fetch,patch("mineral_iqc.time.sleep"):
            fetch.side_effect = [sample(day1),iqc.IQCError("模拟中断")]
            with self.assertRaises(iqc.IQCError):
                iqc._backfill(self.database,2,preview=False)
            self.assertEqual(json.loads(path.read_text())["completed"],[str(day1)])
            fetch.side_effect = sample
            preview = iqc._backfill(self.database,1,preview=True)
            self.assertEqual(preview["days"][0]["day"],str(day2))
            self.assertEqual(json.loads(path.read_text())["completed"],[str(day1)])
            iqc._backfill(self.database,1,preview=False)
            self.assertEqual(json.loads(path.read_text())["completed"],[str(day2),str(day1)])
            self.assertEqual(one(self.db,"select count(*) n from mineral_iqc_candidate")["n"],2)
            with self.assertRaises(iqc.IQCError):
                iqc._backfill(self.database,8,preview=False)

    def test_backfill_defers_empty_and_invalid_days_and_prioritizes_yesterday(self):
        path = Path(os.environ["ENV_SECRET_FILE"]).parent/"iqc-retry.json"
        yesterday, day2, day3, day4, day5 = [self.day-timedelta(days=i) for i in range(1,6)]
        def sample(day):
            return result(self.record(vendor_code="001",create_time=str(day)))
        with patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"1","ENV_MES_IQC_STATE_FILE":str(path),
                                    "ENV_DATABASE_URL":str(self.database)}), \
                patch("mineral_iqc.fetch") as fetch,patch("mineral_iqc.time.sleep"), \
                patch("mineral_iqc.time.time",return_value=1000) as clock:
            fetch.side_effect = [result(),iqc.IQCError(iqc._INCOMPLETE),sample(day3)]
            with redirect_stdout(StringIO()) as output:
                self.assertEqual(iqc.main(["--backfill","3","--apply"]),1)
            progress = json.loads(output.getvalue())
            self.assertEqual(progress["pending_retry"],2)
            self.assertEqual(progress["days"][1]["error"],iqc._INCOMPLETE)
            self.assertEqual(json.loads(path.read_text())["completed"],[str(day3)])
            fetch.side_effect = sample
            progress = iqc._backfill(self.database,1,preview=False)
            self.assertEqual(progress["days"][0]["day"],str(day4))
            clock.return_value += 6*3600
            progress = iqc._backfill(self.database,3,preview=False)
            self.assertEqual([r["day"] for r in progress["days"]],list(map(str,[yesterday,day5,day2])))
            self.assertEqual(progress["pending_retry"],0)
            self.assertEqual(one(self.db,"select count(*) n from mineral_iqc_candidate")["n"],5)

    def test_empty_older_days_complete_but_incomplete_responses_remain_pending(self):
        path = Path(os.environ["ENV_SECRET_FILE"]).parent/"iqc-empty.json"
        with patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"1","ENV_MES_IQC_STATE_FILE":str(path)}), \
                patch("mineral_iqc.fetch",side_effect=[result(),result(),iqc.IQCError(iqc._INCOMPLETE)]), \
                patch("mineral_iqc.time.sleep"):
            reply = iqc._backfill(self.database,3,preview=False)
        state = json.loads(path.read_text())
        self.assertEqual(state["completed"],[str(self.day-timedelta(days=2))])
        self.assertEqual(set(state["retry"]),{str(self.day-timedelta(days=n)) for n in (1,3)})
        self.assertEqual(reply["pending_retry"],2)
        self.assertIn("error",reply["days"][2])

    def test_erp_retries_preserve_fresh_dates_and_reconcile_partial_days(self):
        path = Path(os.environ["ENV_SECRET_FILE"]).parent/"iqc-erp.json"
        yesterday = self.day-timedelta(days=1)
        def sample(day):
            if day != yesterday:
                return result()
            return result(self.record(vendor_code="001",create_time=str(day)),
                          self.record(vendor_code="005",create_time=str(day)))
        with patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"1","ENV_MES_IQC_STATE_FILE":str(path)}), \
                patch("mineral_iqc.fetch",side_effect=sample),patch("mineral_iqc.time") as clock:
            clock.time.return_value = 100
            first = iqc._backfill(self.database,1,preview=False)
            self.assertEqual(first["pending_erp"],1)
            self.assertEqual(first["days"][0]["retry_hours"],24)
            self.assertEqual(first["days"][0]["written"],1)
            clock.time.return_value += 24*3600
            fresh = iqc._backfill(self.database,1,preview=False)
            self.assertEqual(fresh["days"][0]["day"],str(self.day-timedelta(days=2)))
            second = iqc._backfill(self.database,2,preview=False)
            self.assertEqual(second["days"][0]["retry_hours"],72)
            with self.db as db:
                db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                              values('005','新增供方','','ERP','',1)""")
            clock.time.return_value += 72*3600
            resolved = iqc._backfill(self.database,2,preview=False)
            self.assertEqual(resolved["pending_erp"],0)
            self.assertIn(str(yesterday),json.loads(path.read_text())["completed"])
            self.assertEqual(one(self.db,"select count(*) n from mineral_iqc_candidate")["n"],2)

    def test_connection_retry_overtakes_old_rechecks_preserving_daily_slot(self):
        path = Path(os.environ["ENV_SECRET_FILE"]).parent/"network-retry.json"
        days=[str(self.day-timedelta(days=i)) for i in range(1,365)]
        path.write_text(json.dumps(dict(unmatched_version=2,completed=[],retry=dict.fromkeys(days[1:],0))))
        with patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"1","ENV_MES_IQC_STATE_FILE":str(path)}), \
                patch("mineral_iqc.fetch") as fetch,patch("mineral_iqc.time.sleep"), \
                patch("mineral_iqc.time.time",return_value=1000) as clock:
            fetch.side_effect=[result(),iqc._ConnectionError("连接未完成")]
            first=iqc._backfill(self.database,3,preview=False)
            self.assertEqual((fetch.call_count,first["pending_connection"],first["pending_integrity"]),(2,1,0))
            self.assertEqual(json.loads(path.read_text())["connection_retry"],[days[1]])
            fetch.side_effect=[result(),result()]
            self.assertEqual(iqc._backfill(self.database,1,preview=False)["days"][0]["day"],days[2])
            clock.return_value += 3601
            next_run=iqc._backfill(self.database,1,preview=False)
            self.assertEqual(next_run["days"][0]["day"],days[1])
            self.assertEqual(next_run["pending_connection"],0)

    def test_local_identity_recheck_without_replaying_mes_or_issuing_tasks(self):
        path = Path(os.environ["ENV_SECRET_FILE"]).parent/"local-match.json"
        days=[str(self.day-timedelta(days=i)) for i in range(1,365)]
        path.write_text(json.dumps(dict(unmatched_version=2,completed=[],retry=dict.fromkeys(days,9000000))))
        day=self.day-timedelta(days=2)
        supplied=[inspection(day,str(n),5,供应商代码=code,供应商名称=name,厂家=factory)
                  for n,(code,name,factory) in enumerate([("005","新甲","原厂甲"),("006","新乙",""),
                        ("007","新丙","原厂丙"),("007","同码异名","原厂丁"),("004","停用公司","原厂戊")])]
        iqc.synchronize(self.db,day,dict(structuredContent=supplied,source="query_iqc"),preview=False)
        self.assertEqual(iqc.iqc_status(self.db)["latest_receipt"],days[1])
        with self.db as db:
            db.executemany("""insert into supplier_master(code,name,address,source,synced_at,active)
                              values(?,?,'','ERP','',1)""",[("005","新甲"),("006","新乙"),("007","新丙")])
        with patch.dict(os.environ,{"ENV_MES_IQC_ENABLED":"1","ENV_MES_IQC_STATE_FILE":str(path)}), \
                patch("mineral_iqc.fetch") as fetch,patch("mineral_iqc.time.time",return_value=1000):
            for preview,expected in [(True,0),(False,2),(False,0)]:
                self.assertEqual(iqc._backfill(self.database,3,preview=preview)["reconciled_from_cache"],expected)
            fetch.assert_not_called()
        self.assertEqual(rows(self.db,"select supplier,factory from mineral_iqc_candidate"),
                         [dict(supplier="005",factory="原厂甲")])
        self.assertEqual(one(self.db,"select reason from mineral_iqc_unmatched where supplier='006'")["reason"],
                         iqc.NO_FACTORY)
        self.assertEqual(iqc.iqc_status(self.db)["suppliers_to_check"],3)
        self.assertFalse(one(self.db,"select 1 from notice"))

    def test_supplier_mutation_between_read_and_write_does_not_publish_stale_candidate(self):
        original = iqc._match
        def rename(*args,**kw):
            matched = original(*args,**kw)
            with self.db as db:
                db.execute("begin immediate")
                db.execute("update supplier_master set name='已更名' where code='001'")
            return matched
        with patch("mineral_iqc._match",side_effect=rename), self.assertRaisesRegex(iqc.IQCError,"资料已变化"):
            iqc.synchronize(self.db,self.day,result(self.record(vendor_code="001")),preview=False)
        self.assertEqual(one(self.db,"select count(*) n from mineral_iqc_candidate")["n"],0)

    def test_only_exact_active_unique_matches_never_infer_from_other_supplier(self):
        sample = result(self.record(vendor_code="甲公司"),self.record(vendor_code="001"),
                        self.record(vendor_name="乙公司"),self.record(vendor_name="甲"),
                        self.record(vendor_code="停用公司"),self.record(vendor_code="测试公司"),
                        self.record(supplier_code="002",vendor_name="乙公司"),
                        self.record(supplier_code="001",vendor_name="乙公司"),
                        self.record(supplier_code="1",vendor_name="甲公司"),
                        self.record(vendor_name="甲公司",manuf_name="未获取"))
        counts = iqc.synchronize(self.db,self.day,sample)
        self.assertEqual((counts["records"],counts["skipped"],counts["candidates"],counts["written"]),(10,7,2,0))
        self.assertFalse(iqc.iqc_status(self.db)["ready"])
        for _ in range(2):
            iqc.synchronize(self.db,self.day,sample,preview=False)
        self.assertTrue(iqc.iqc_status(self.db)["ready"])
        self.assertEqual(rows(self.db,"select supplier,matched_by from mineral_iqc_candidate order by supplier"),
                         [dict(supplier=k,matched_by="code") for k in ("001","002")])
        self.assertEqual(manufacturer_rows(self.db,self.day,search="芯片"),[dict(code=k) for k in ("001","002")])
        for table_name in ("notice","mineral_task","mineral_factory","erp_reference","relation"):
            self.assertEqual(one(self.db,f"select count(*) n from {table_name}")["n"],0)

    def test_markdown_tsv_and_name_becomes_ambiguous_or_stale(self):
        for text in ("|供应商名称|原厂|创建日期|\n|---|---|---|\n|甲公司|原厂A|"+str(self.day)+"|",
                     "vendor_code\tmanuf_name\tcreate_time\n甲公司\t原厂A\t"+str(self.day)):
            iqc.synchronize(self.db,self.day,table(text),preview=False)
        self.assertEqual(manufacturer_rows(self.db,self.day,codes=["001"]),[
            dict(code="001",name="原厂A",origin="iqc")])
        self.assertEqual(manufacturer_rows(self.db,self.day+timedelta(days=365)),[])
        with self.db as db:
            db.execute("update supplier_master set name='甲公司' where code='003'")
        self.assertEqual(manufacturer_rows(self.db,self.day,search="原厂"),[])
        with self.db as db:
            db.execute("update supplier_master set name='丙公司' where code in ('001','003')")
        self.assertEqual(manufacturer_rows(self.db,self.day,codes=["001"]),[])

    def test_reject_bad_dates_overflow_mixed_and_partial_keep_previous(self):
        good = self.record(vendor_code="001")
        iqc.synchronize(self.db,self.day,table(json.dumps([good])),preview=False)
        for bad in [result(self.record(vendor_code="001",create_time="")),
                    result(self.record(vendor_code="001",create_time=str(self.day-timedelta(days=1)))),
                    result(self.record(vendor_code="001",manuf_name="a\nb")),
                    result({"unknown":"value"}),table("private response"),
                    table(json.dumps({"data":[good],"hasMore":True})),
                    table(json.dumps({"data":[good],"total":2})),
                    {"isError":True,"content":[]}]:
            with self.assertRaises(iqc.IQCError):
                iqc.synchronize(self.db,self.day,bad,preview=False)
        iqc.synchronize(self.db,self.day,result(),preview=False)
        self.assertEqual(one(self.db,"select count(*) n from mineral_iqc_candidate")["n"],1)

    def test_supplier_candidate_does_not_populate_product_export(self):
        iqc.synchronize(self.db,self.day,result(self.record(vendor_code="001")),preview=False)
        with self.db as db:
            db.execute("insert into item values('X','Component')")
            db.execute("insert into relation values('X','001','model','brand',1,'')")
            db.execute("insert into bom values('P','B','X')")
        export = product_rows(self.db,"P","B",[dict(supplier="001",factory="芯片厂",kind="CMRT",cid="CID000001")])
        self.assertEqual((export[0]["factory"],export[0]["cid"]),("未获取","未获取"))
