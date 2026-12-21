from contextlib import closing

import erp_catalog
from core import connect, one, Problem
from supplier_directory_import import plan, apply_plan, fingerprint
from test_workflows import WorkbenchCase


class ReviewDirectoryTest(WorkbenchCase):
    def test_exclusions_registration_and_reference_isolation(self):
        with closing(connect(self.database)) as db, db:
            codes=["621001","621002","621003","621004","621005","621006","621007"]
            db.executemany("insert into supplier_master(code,name,address,source,synced_at,active) values(?,?,'','ERP','',1)",
                           [(x,"合成"+x) for x in codes])
            db.execute("insert into contact(supplier,name,email,job) values('621004','已登记','old@example.org','质量')")
            roster={x:dict(company="合成"+x,reason="",contacts=[("测试","","m"+x+"@example.org","MES")]) for x in codes}
            roster["621001"]["reason"]="近两年无送检记录"
            roster["621002"]["reason"]="编码非标准，MES未匹配到记录"
            roster["621003"]["company"]="重名异厂"
            roster["621006"]["contacts"]=roster["621007"]["contacts"]
            batch="d"*64
            change=plan(db,roster)
            self.assertEqual(change["counts"]["unmatched"],1)
            self.assertEqual(change["counts"]["exclusions"],2)
            self.assertEqual([x[0] for x in change["contacts"]],["621005"])
            with self.assertRaises(Problem):
                apply_plan(db,change,batch,"bad")
            apply_plan(db,change,batch,fingerprint(change))
            self.assertFalse(plan(db,roster)["contacts"])
            self.assertFalse(plan(db,roster)["excluded"])
            query=dict(directory="management",q="62100")
            managed=erp_catalog.page(db,"suppliers",query,manage=True)
            self.assertEqual(managed["total"],5)
            self.assertEqual(len(list(erp_catalog.page(db,"suppliers",query,manage=True,export=True))),5)
            self.assertEqual(erp_catalog.page(db,"suppliers",{"q":"62100"})["total"],7)
            self.assertEqual(erp_catalog.page(db,"suppliers",dict(query,contact_state="reference"),manage=True)["total"],1)
            self.assertEqual(erp_catalog.page(db,"directory-contacts",dict(supplier="621005"),manage=True)["total"],1)
            self.assertEqual(erp_catalog.page(db,"directory-contacts",dict(supplier="621005"))["total"],0)
            self.assertFalse(one(db,"select 1 from supplier_recovery_mailbox where supplier='621005'"))
            db.execute("insert into contact(supplier,name,email,job) values('621005','联系人','new@example.org','质量')")
            self.assertEqual(erp_catalog.page(db,"suppliers",dict(query,contact_state="reference"),manage=True)["total"],0)
