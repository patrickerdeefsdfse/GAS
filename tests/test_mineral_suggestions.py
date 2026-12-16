"""ERP identity-only suggestions stop at the survey picker."""
from datetime import datetime, timedelta, timezone

from database import connect, initialize
from erp_record_details import store_reference
from mineral_manufacturers import manufacturer_rows
from mineral_bom import product_rows
from test_workflows import DatabaseCase


class ManufacturerSuggestions(DatabaseCase):
    def setUp(self):
        super().setUp()
        initialize(self.database)
        self.db = connect(self.database)
        self.addCleanup(self.db.close)
        self.today = datetime.now(timezone(timedelta(hours=8))).date()
        for s in ("A","B"):
            self.db.execute("insert into supplier_master(code,name,source,address,synced_at,active) values(?,?,'ERP','','',1)",(s,s))
        self.db.execute("insert into item values('I','Example')")
        self.db.execute("insert into bom values('P','B','I')")
        self.key=("I","A","model","旧 ERP 厂家编码 · M")
        self.db.execute("insert into relation values(?,?,?,?,1,'')",self.key)
        self.source()

    def source(self,active=True,**details):
        data=dict(zip(("item","supplier","mpn","brand"),self.key))
        ref=dict(manufacturer_code="M",manufacturer_id="001",model_id="7")
        store_reference(self.db,"sources",self.key,dict(data,active=active,details={**ref,**details}))

    def maker(self,item,name="First",code="M",ident="001",model="8",active=True):
        store_reference(self.db,"manufacturers",[item,code,model],dict(item=item,manufacturer_name=name,
            manufacturer_id=ident,manufacturer_code=code,model_id=model,model_code=model,active=active))

    def suggestions(self,**opts):
        return manufacturer_rows(self.db,self.today,**opts)

    def test_unique_identity_is_suggestion_only(self):
        self.maker("OTHER")
        self.maker("ANOTHER")
        self.maker("IGNORED",name="Wrong",ident="1")
        self.maker("WRONG",name="Wrong",code="MM")
        self.assertEqual(self.suggestions(codes=["A"]),[dict(code="A",name="First",origin="erp")])
        self.assertEqual(self.suggestions(search="fir"),[dict(code="A")])
        self.assertEqual(self.suggestions(codes=["B"]),[])
        self.assertEqual(self.suggestions(search="Wrong"),[])
        self.assertEqual(self.suggestions(codes=[]),[])
        rows=product_rows(self.db,"P","B",[dict(supplier="A",factory="First",kind="CMRT",cid="CID000001")])
        self.assertNotEqual(rows[0]["factory"],"First")
        self.assertNotEqual(rows[0]["cid"],"CID000001")
        self.maker("CONFLICT",name="Different")
        self.assertEqual(self.suggestions(search="first"),[])
        self.assertEqual(self.suggestions(),[])

    def test_same_item_evidence_must_not_be_bypassed(self):
        self.maker("OTHER")
        self.maker("I",active=False)
        self.assertEqual(self.suggestions(),[])
        self.maker("I")
        self.assertEqual(self.suggestions(),[])
        self.maker("I",model="7",ident="002")
        self.assertEqual(self.suggestions(),[])
        self.maker("I",model="7",ident="001",name="Direct")
        self.assertEqual(self.suggestions(),[dict(code="A",name="Direct",origin="erp")])

    def test_require_active_unambiguous_recent_source(self):
        self.maker("OTHER",active=False)
        self.assertEqual(self.suggestions(),[])
        self.maker("OTHER")
        for props in (dict(active=False),dict(manufacturer_code=""),dict(manufacturer_id=""),
                      dict(manufacturer_id="1"),dict(manufacturer_name="Different")):
            self.source(**props)
            self.assertEqual(self.suggestions(),[])
        self.source()
        self.assertEqual(len(self.suggestions()),1)
        self.db.execute("update relation set active=0")
        self.assertEqual(self.suggestions(),[])
        self.db.execute("update relation set active=1")
        self.db.execute("update supplier_master set active=0 where code='A'")
        self.assertEqual(self.suggestions(),[])
        self.db.execute("update supplier_master set active=1 where code='A'")
        self.db.execute("update erp_reference set updated_at='2000-01-01' where kind='sources'")
        self.assertEqual(self.suggestions(),[])
