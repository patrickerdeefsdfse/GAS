from contextlib import closing

import erp_catalog
from core import connect, one, Problem
from supplier_directory_import import plan, apply_plan, fingerprint
from test_workflows import WorkbenchCase


class ReviewDirectoryTest(WorkbenchCase):
    def test_mask_only_the_contested_reference_fields(self):
        with closing(connect(self.database)) as db,db:
            codes = ["612001","612002","612003","612004","612005","612006","612007"]
            db.executemany("insert into supplier_master(code,name,address,source,synced_at,active) values(?,?,'','ERP','',1)",
                           [(x,"合成"+x) for x in codes])
            db.executemany("""insert into supplier_reference_contact(supplier,supplier_name,name,email,phone,batch)
                              values(?,?,?,?,?,'old')""",[
                ("612001","合成612001","甲","First@example.org","13800138000"),
                ("612002","合成612002","乙","second@example.org","13800138001"),
                ("612003","合成612003","丙","third@example.org","13800138002"),
                ("612004","合成612004","丁","other@example.org",""),
            ])
            db.execute("""insert into supplier_directory_supplement(supplier,supplier_name,name,email,phone,origin,batch)
                          values('612005','合成612005','戊','extra@example.org','13800138003','MES','old')""")
            db.execute("insert into contact(supplier,name,email,job) values('612006','登记','formal@example.org','质量')")
            roster={
                "612007":dict(company="合成612007",reason="",contacts=[
                    ("多人","+86 13800138001；13800138002",
                     "first@example.org、third@example.org;extra@example.org;formal@example.org","MES")]),
                "612004":dict(company="合成612004",reason="",contacts=[("丁","","other@example.org","MES")]),
                "612003":dict(company="名称不匹配",reason="",contacts=[("某人","","other@example.org","MES")]),
            }
            change=plan(db,roster)
            self.assertEqual(change["counts"]["conflict_suppliers"],4)
            self.assertEqual(change["counts"]["conflict_fields"],5)
            self.assertEqual(change["contacts"],[])
            with self.assertRaises(Problem):
                apply_plan(db,dict(change,conflicts=[]),"a"*64,fingerprint(change))
            apply_plan(db,change,"a"*64,fingerprint(change))
            self.assertFalse(plan(db,roster)["conflicts"])
            def directory(**kwargs):
                return erp_catalog.page(db,"directory-contacts",dict(directory="management",**kwargs),manage=True)["rows"]
            details={r["supplier"]:(r["email"],r["phone"]) for r in directory() if r["supplier"] in codes}
            self.assertEqual(details["612001"],("","13800138000"))
            self.assertEqual(details["612002"],("second@example.org",""))
            self.assertNotIn("612003",details)
            self.assertEqual(details["612004"][0],"other@example.org")
            self.assertEqual(details["612005"],("","13800138003"))
            self.assertEqual(details["612006"][0],"formal@example.org")
            for term in ("first@example.org","13800138001","extra@example.org"):
                self.assertFalse(directory(q=term))
                q=dict(directory="management",contact=term)
                self.assertEqual(erp_catalog.page(db,"suppliers",q,manage=True)["total"],0)
                self.assertFalse(list(erp_catalog.page(db,"suppliers",q,manage=True,export=True)))
            db.execute("delete from supplier_directory_conflict where batch=?",("a"*64,))
            self.assertEqual(directory(supplier="612003")[0]["phone"],"13800138002")
            self.assertEqual(directory(supplier="612005")[0]["email"],"extra@example.org")

    def test_multi_value_references_are_independent_and_conflicts_are_ignored(self):
        with closing(connect(self.database)) as db,db:
            def row(code, *contacts, reason=""):
                name="合成"+code
                db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values(?,?,'','ERP','',1)",
                           (code,name))
                return dict(company=name,reason=reason,contacts=contacts)
            roster={
                "611001":row("611001",
                    ("甲、乙","13800138000，13800138001","A@example.org; b@example.org、a@example.org\nc@example.org","MES"),
                    ("甲","","named@example.org","MES"),
                    ("乙","","named@example.org","MES")),
                "611002":row("611002",("丙","+86 13800138000","C@example.org","MES"),reason="近两年无送检记录"),
                "611003":row("611003",("丁","13800138007,分机2","unknown;z@example.org","SCM档案")),
                "611004":row("611004",("戊","13800138007","Z@example.org","MES")),
                "611005":row("611005",("己","","x@example.org；y@example.org","MES")),
            }
            db.execute("insert into contact(supplier,name,email,job) values('611005','已登记','old@example.org','质量')")
            change=plan(db,roster)
            self.assertCountEqual(change["contacts"],[
                ("611001","合成611001","",mail,tel,"MES")
                for mail,tel in (("a@example.org",""),("b@example.org",""),("named@example.org",""),("","13800138001"))
            ])
            apply_plan(db,change,"a"*64,fingerprint(change))
            self.assertFalse(plan(db,roster)["contacts"])
            self.assertFalse(one(db,"select 1 from supplier_recovery_mailbox where supplier='611001'"))
            visible=erp_catalog.page(db,"directory-contacts",dict(supplier="611001",directory="management"),manage=True)
            self.assertEqual(visible["total"],4)
            self.assertTrue(all(c["origin"].endswith("待核实") and not c["name"] for c in visible["rows"]))
            self.assertEqual(erp_catalog.page(db,"directory-contacts",dict(supplier="611001"))["total"],0)

    def test_supplemental_references_remain_management_only_and_never_send(self):
        from core import business_mail_contacts
        with closing(connect(self.database)) as db, db:
            db.execute("""insert into supplier_master(code,name,address,source,synced_at,active)
                          values('611009','合成厂','','业务补录','',1)""")
            contact=[("测试","13800138008","example@example.org","MES")]
            data=plan(db,{"611009":dict(company="合成厂",reason="",contacts=contact)})
            self.assertEqual(len(data["contacts"]),1)
            apply_plan(db,data,"a"*64,fingerprint(data))
            query=dict(supplier="611009",directory="management")
            self.assertEqual(erp_catalog.page(db,"directory-contacts",query,manage=True)["total"],1)
            self.assertEqual(erp_catalog.page(db,"directory-contacts",dict(supplier="611009"))["total"],0)
            self.assertFalse(business_mail_contacts(db,"611009"))
            db.execute("update supplier_master set name='其他厂' where code='611009'")
            self.assertEqual(erp_catalog.page(db,"directory-contacts",query,manage=True)["total"],0)

    def test_incremental_additions_do_not_duplicate_existing_single_values(self):
        with closing(connect(self.database)) as db,db:
            db.execute("insert into supplier_master(code,name,address,source,synced_at,active) values('611006','合成厂','','ERP','',1)")
            old={"611006":dict(company="合成厂",reason="",contacts=[("测试","13800138007","known@example.org","MES")])}
            change=plan(db,old)
            apply_plan(db,change,"a"*64,fingerprint(change))
            old["611006"]["contacts"]=[("多人","+86 13800138007","KNOWN@example.org；new@example.org","MES")]
            change=plan(db,old)
            self.assertEqual(change["contacts"],[("611006","合成厂","","new@example.org","","MES")])
            self.assertFalse(change["excluded"])
            apply_plan(db,change,"a"*64,fingerprint(change))
            self.assertFalse(plan(db,old)["contacts"])
            self.assertEqual(one(db,"select count(*) n from supplier_directory_supplement where supplier='611006'")["n"],2)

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
            self.assertEqual(managed["total"],7)
            self.assertEqual(len(list(erp_catalog.page(db,"suppliers",query,manage=True,export=True))),7)
            self.assertEqual(one(db,"select count(*) n from supplier_directory_review")["n"],2)
            db.execute("insert into contact(supplier,name,email,job) values('621002','测试员','registered@example.org','质量')")
            self.assertEqual(erp_catalog.page(db,"directory-contacts",dict(directory="management",supplier="621002"),manage=True)["total"],1)
            self.assertEqual(erp_catalog.page(db,"suppliers",{"q":"62100"})["total"],7)
            self.assertEqual(erp_catalog.page(db,"suppliers",dict(query,contact_state="reference"),manage=True)["total"],1)
            self.assertEqual(erp_catalog.page(db,"directory-contacts",dict(supplier="621005"),manage=True)["total"],1)
            self.assertEqual(erp_catalog.page(db,"directory-contacts",dict(supplier="621005"))["total"],0)
            self.assertFalse(one(db,"select 1 from supplier_recovery_mailbox where supplier='621005'"))
            db.execute("insert into contact(supplier,name,email,job) values('621005','联系人','new@example.org','质量')")
            self.assertEqual(erp_catalog.page(db,"suppliers",dict(query,contact_state="reference"),manage=True)["total"],0)
