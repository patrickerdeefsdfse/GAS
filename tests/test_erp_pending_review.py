import csv
import io
import json
from datetime import datetime,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import erp_legacy_source

from flask import Flask,g,request

from core import Problem
from database import connect,initialize
from erp_pending_review import _lookup_parts, register_pending_review


class PendingReviewTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"review.sqlite";initialize(self.path)
        self.db=connect(self.path);self.addCleanup(self.db.close)
        app=Flask(__name__)
        @app.before_request
        def begin():
            g.db=self.db;g.user={"role":request.headers.get("Test-Role","reviewer")}
            g.db.execute("pragma query_only=on")
        @app.teardown_request
        def end(_):
            g.db.rollback()
            g.db.execute("pragma query_only=off")
        @app.errorhandler(Problem)
        def handle(err):return {"error":str(err)},400
        register_pending_review(app,lambda:g.user["role"] in ("reader","reviewer"))
        self.client=app.test_client()
        self.stamp=datetime.now(timezone.utc).isoformat()
        self.base="/api/erp-console/pending-review"

    def message(self,kind,msg,rows,reason,*,revision="one"):
        raw=json.dumps({"REQUESTS":rows})
        result=json.dumps({"applied":0,"failed":0,"pending":len(rows),
                           "rows":[{"row":n,"status":"PENDING","reason":reason} for n in range(1,len(rows)+1)]})
        self.db.execute("""insert into erp_legacy_message(kind,message_id,digest,raw_payload,received_at,row_count,result)
                        values(?,?,?,?,?,?,?)""",(kind,msg,revision,raw,self.stamp,len(rows),result))
        self.db.commit()

    def test_old_id_collision_receipts_are_preserved_but_reassessed_by_code(self):
        from erp_legacy import receipt
        from erp_record_details import store_reference
        self.db.execute("insert into item values ('P','Part')")
        for code,erp_id in (("0011","0022"),("0022","0033")):
            self.db.execute("insert into supplier_master(code,name,address,source,synced_at) values(?,?,'','ERP','')",
                            (code,code))
            store_reference(self.db,"suppliers",code,{"code":code,"details":{"erp_id":erp_id}})
        source={"PART":"P","MPN":"MC","MPN_MODEL_ID":"05","SUPPLIER_STATUS":"1"}
        self.message("syncpartsupplierrel","old",[{**source,"SUPPLIER":"0022"}],
                     "该供应商标识对应多家已登记的供应商，请核对源 ID 和编码。")
        self.message("syncflow","old-flow",[{**source,"ID":"1","TYPE":"1","SUPPLIER":"0033"}],
                     "供应商编码或源 ID 尚未对应已同步的供应商，请先同步供应商档案。")
        archived=list(self.db.execute("select result from erp_legacy_message order by id"))
        info=self.client.get(self.base).get_json()
        self.assertEqual(info["recorded"],{"supplier_conflict":1,"supplier":1})
        self.assertEqual({r["kind"]:r["counts"] for r in info["current"]},
                         {"SyncPartSupplierRel":{"ready":1},"SyncFlow":{"supplier":1}})
        self.assertEqual(info["gaps"]["top"][0]["identifier"],"0033")
        self.assertEqual(list(self.db.execute("select result from erp_legacy_message order by id")),archived)
        self.assertEqual(receipt(self.db,{"API_NAME":"SyncPartSupplierRel","MESSAGE_ID":"old"})["DATA"]["TOTAL_STATUS"],0)
        for table in ("relation","task"):
            self.assertEqual(self.db.execute(f"select count(*) from {table}").fetchone()[0],0)

    def test_rechecks_receipt_with_current_masters_and_never_dispatches(self):
        self.db.execute("insert into item values ('P','Parent'),('C','Child')")
        self.db.execute("insert into supplier_master(code,name,address,source,synced_at) values('S','S','','ERP','')")
        self.db.commit()
        parent={"ID":"9","PARENT_PART":"P","ITEMS":[{"PART":"C","NUM":"1"}]}
        self.message("syncbom","1",[parent,{**parent,"PARENT_PART":"=MISSING"}],"物料 P 尚未同步，保留原 BOM。")
        source={"ID":"j","SUPPLIER":"S","PART":"C","MPN":"MC","MPN_MODEL_ID":"5","SUPPLIER_STATUS":"1"}
        self.message("syncpartsupplierrel","2",[source,source],"该料号尚未同步，请先同步物料档案。")
        self.message("syncflow","3",[{**source,"TYPE":"1"}],"该料号尚未同步，请先同步物料档案。")
        result=self.client.get(self.base)
        self.assertEqual(result.status_code,200)
        data=result.json
        self.assertEqual((data["pending_count"],data["recorded"]),(5,{"item":5}))
        self.assertEqual((data["repeated_source_groups"],data["repeated_source_rows"]),(1,2))
        kinds={r["kind"]:r["counts"] for r in data["current"]}
        self.assertEqual(kinds,{"SyncBom":{"ready":1,"item":1},"SyncPartSupplierRel":{"ready":2},"SyncFlow":{"supply":1}})
        with patch("erp_pending_review._snapshot",side_effect=AssertionError("must use cached result")):
            exported=self.client.get(self.base+".csv?snapshot="+data["snapshot"])
            self.assertEqual(exported.status_code,200)
            lines=list(csv.reader(io.StringIO(exported.data.decode("utf-8-sig"))))
            self.assertEqual(len(lines),6)
            self.assertEqual(lines[2][3],"'=MISSING")
            self.assertEqual(self.client.get(self.base+".csv?snapshot=obsolete").status_code,409)
        self.assertEqual(self.db.execute("select count(*) from task").fetchone()[0],0)
        self.assertEqual(self.db.execute("select count(*) from relation").fetchone()[0],0)
        self.assertEqual(self.db.execute("select count(*) from notice").fetchone()[0],0)
        self.assertEqual(self.db.execute("select count(*) from erp_legacy_message").fetchone()[0],3)

    def test_access_old_message_and_date_limits(self):
        self.message("syncflow","99",[{"PART":"P"}],"",revision="one")
        self.message("syncflow","99",[{"PART":"C"}],"",revision="two")
        for role in ("supplier","integration","reader"):
            with self.subTest(role=role):
                for path in (self.base,self.base+".csv",self.base+".csv?view=gaps"):
                    self.assertEqual(self.client.get(path,headers={"Test-Role":role}).status_code,403)
        response=self.client.get(self.base).json
        self.assertEqual(response["current"][0]["counts"],{"replaced":1,"item":1})
        self.assertEqual((response["archived_count"],response["pending_count"]),(2,1))
        self.assertEqual(response["gaps"]["rows"],1)
        self.assertEqual(response["gaps"]["top"][0]["identifier"],"C")
        self.assertEqual(self.client.get(self.base+"?from=2020-01-01&to=2020-05-31").status_code,400)
        self.assertEqual(self.client.get(self.base+"?from=2020-02-30").status_code,400)
        self.assertEqual(self.client.get(self.base+"?from=2020-01-01&to=2020-01-01").json["pending_count"],0)

    def test_later_matching_source_clears_gap_without_changing_original_receipt(self):
        from erp_record_details import store_reference
        self.db.execute("insert into item values('P','part')")
        self.db.execute("insert into supplier_master(code,name,address,source,synced_at) values('S','S','','ERP','')")
        row=dict(ID="1",SUPPLIER="S",PART="P",MPN="MC",MPN_MODEL_ID="5",MPN_MODEL="ABC",SUPPLIER_STATUS="1")
        self.message("syncpartsupplierrel","A",[row],"物料 P 尚未同步")
        self.assertEqual(self.client.get(self.base).json["pending_count"],1)
        ident={"item":"P","supplier":"S","mpn":"ABC","brand":"maker"}
        self.db.execute("insert into relation values('P','S','ABC','maker',1,'')")
        store_reference(self.db,"sources",tuple(ident.values()),{**ident,"details":{"manufacturer_code":"MC","model_id":"5","model_name":"ABC"}})
        store_reference(self.db,erp_legacy_source.LEGACY_IDENTITIES,tuple(ident.values()),
                        {**ident,"manufacturer_code":"MC","model_id":"5","model_name":"ABC","archive_id":2})
        self.db.commit()
        report=self.client.get(self.base+"?refresh=1").json
        self.assertEqual((report["resolved_count"],report["pending_count"],report["gaps"]["total"]),(1,0,0))
        self.assertEqual(json.loads(self.db.execute("select result from erp_legacy_message").fetchone()[0])["pending"],1)

    def test_first_gap_deduplicates_across_interfaces_and_keeps_model_identifiers(self):
        self.db.execute("insert into item values ('P','Parent'),('C','Child')")
        self.db.execute("insert into supplier_master(code,name,address,source,synced_at) values('0009','S','','ERP','')")
        self.db.commit()
        self.message("syncbom","bom",[{"PARENT_PART":"P","ITEMS":[{"PART":"=MISSING","NUM":1}]}],"")
        self.message("syncpartsupplierrel","src",[{"PART":"=MISSING"}],"")
        row={"ID":"1","PART":"C","SUPPLIER":"0009","MPN":"MC","MPN_MODEL_ID":"05","MPN_MODEL":"X","TYPE":"1"}
        self.message("syncflow","+message",[{"PART":"=MISSING"},row,{**row,"ID":"2"},
                     {**row,"MPN_MODEL_ID":"5"},{**row,"MPN_MODEL":"Z"},{**row,"MPN_ID":"002"}],"")
        with patch("erp_legacy_source.identify_supplier",wraps=erp_legacy_source.identify_supplier) as identify:
            info=self.client.get(self.base).json
        self.assertEqual(identify.call_count,1)
        gaps=info["gaps"]
        self.assertEqual((gaps["total"],gaps["rows"],gaps["counts"]),(5,8,{"item":1,"supply":4}))
        self.assertEqual([r["count"] for r in gaps["top"]],[3,2,1,1,1])
        path=self.base+".csv?view=gaps&snapshot="
        with patch("erp_pending_review._snapshot",side_effect=AssertionError("unexpected second assessment")):
            report=self.client.get(path+info["snapshot"])
            self.assertEqual(report.status_code,200)
            self.assertIn("erp-gaps-",report.headers["Content-Disposition"])
            rows=list(csv.DictReader(io.StringIO(report.data.decode("utf-8-sig"))))
            self.assertEqual(len(rows),5)
            self.assertEqual(rows[0]["首个需核对的标识"],"'=MISSING")
            self.assertEqual([rows[0][c] for c in ("BOM 行","供货关系行","认证申请行")],["1","1","1"])
            self.assertEqual(rows[1]["型号 ID"],"05")
            self.assertEqual(rows[1]["供应商标识"],"0009")
            self.assertEqual(rows[1]["示例消息编号"],"'+message")
            self.assertEqual(self.client.get(path+"stale").status_code,409)
        self.assertEqual(self.client.get(self.base+".csv?view=bad").status_code,400)
        for table in ("relation","task","notice"):
            self.assertEqual(self.db.execute(f"select count(*) from {table}").fetchone()[0],0)

    def test_same_source_keeps_each_status_and_invalid_id_separate(self):
        self.db.execute("insert into item values ('P','Parent')")
        self.db.execute("insert into supplier_master(code,name,address,source,synced_at) values('S','S','','ERP','')")
        self.db.commit()
        source={"PART":"P","SUPPLIER":"S","MPN":"MC","MPN_MODEL_ID":"5","SUPPLIER_STATUS":"1"}
        self.message("syncpartsupplierrel","src",[source,{**source,"SUPPLIER_STATUS":"0"},
                     {**source,"SUPPLIER_STATUS":None},{**source,"MPN_MODEL_ID":[]}],"")
        with patch("erp_legacy_source.resolve_source",wraps=erp_legacy_source.resolve_source) as resolve:
            info=self.client.get(self.base).json
        self.assertEqual(resolve.call_count,2)
        self.assertEqual(info["current"][0]["counts"],{"ready":1,"inactive":1,"other":2})
        self.assertEqual(info["gaps"]["total"],0)

    def test_review_accepts_utf8_signature_and_numeric_ids_but_holds_disabled_supplier(self):
        self.db.execute("insert into item values ('001','Part')")
        self.db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                        values('002','Enabled','','ERP','',1),('003','Disabled','','ERP','',0)""")
        source={"ID":7,"PART":"001","PART_ID":15,"MPN":"M","MPN_ID":9,
                "MPN_MODEL_ID":42,"SUPPLIER":"002","SUPPLIER_STATUS":1}
        self.message("syncpartsupplierrel","signed",[source,{**source,"SUPPLIER":"003"}],"")
        self.message("syncflow","flow",[{**source,"TYPE":1}],"")
        self.db.execute("update erp_legacy_message set raw_payload=? || raw_payload",("\ufeff",))
        self.db.commit()
        result=self.client.get(self.base)
        self.assertEqual(result.status_code,200)
        self.assertEqual({r["kind"]:r["counts"] for r in result.json["current"]},
                         {"SyncPartSupplierRel":{"ready":1,"inactive":1},"SyncFlow":{"supply":1}})
        self.assertEqual(self.db.execute("select count(*) from relation").fetchone()[0],0)
        self.assertEqual(self.db.execute("select count(*) from task").fetchone()[0],0)
        self.assertEqual(self.db.execute("select count(*) from notice").fetchone()[0],0)

    def test_small_batch_probes_without_enumerating_previous_parts(self):
        class LookupOnly(dict):
            def keys(self):
                raise AssertionError("must not rescan earlier batches")
            __iter__ = keys
        self.db.execute("insert into item values ('new','Part')")
        known=LookupOnly({"old":True,"missing":False})
        _lookup_parts(self.db,known,{"","old","missing","new","unknown"})
        self.assertEqual(known,{"old":True,"missing":False,"new":True,"unknown":False})
