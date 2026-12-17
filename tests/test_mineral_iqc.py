"""Synthetic IQC responses. Never send requests to the company endpoint."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from io import BytesIO, StringIO
import json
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
