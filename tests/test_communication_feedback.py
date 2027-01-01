import base64
from contextlib import closing
from datetime import datetime, timezone

from core import connect, notify
from test_workflows import SUPPLIER, WorkbenchCase


class CommunicationFeedbackTests(WorkbenchCase):
    def test_company_component_types_follow_the_unique_contact_in_both_portals(self):
        expected = {
            "张勤": "被动件、绝缘材料、化工辅料",
            "彭迪凯": "定制件、配套件、线路板、包装辅材",
            "皮丹": "磁性件、结构件、机加件、导热材料",
            "刘敏": "半导体、线缆连接器、低压电器",
        }
        endpoint = "/api/admin/company_contact"
        for index, name in enumerate(expected):
            self.post(endpoint, {"operation":"add", "name":name, "email":f"contact{index}@example.test"})
        for user in ("review", "vendor"):
            overview = self.get("/api/overview", {"slim":"1"}, user=user).json
            self.assertEqual({c["name"]:c["component_types"] for c in overview["company_contacts"]}, expected)
            self.assertNotIn("component_types", overview["company_contact"])
        self.post(endpoint, {"operation":"add", "name":"张勤", "email":"another@example.test"})
        contacts = self.get("/api/overview", user="vendor").json["company_contacts"]
        self.assertTrue(all("component_types" not in c for c in contacts if c["name"]=="张勤"))

    def test_directory_is_per_contact_preserves_legacy_primary_and_has_optional_phone(self):
        primary={"name":"第一联系人","email":"first@example.test","phone":""}
        second={"name":"第二联系人","email":"second@example.test","phone":""}
        endpoint="/api/admin/company_contact"
        first_id=self.post(endpoint, {k:v for k,v in primary.items() if k!="phone"}).json["id"]
        second_id=self.post(endpoint, {**second,"operation":"add"}).json["id"]
        self.post(endpoint, {**second,"operation":"add","email":"SECOND@example.test"},status=400)
        self.post(endpoint, {**second,"operation":"update","id":second_id,"email":"invalid"},status=400)
        self.post(endpoint, {"operation":"remove","id":second_id},user="vendor",status=403)
        self.post(endpoint, {**primary,"phone":"010-00000001"})
        self.post(endpoint, {**second,"operation":"update","id":second_id,"name":"已更新"})
        overview=self.get("/api/overview",user="vendor").json
        self.assertEqual(overview["company_contact"],{**primary,"phone":"010-00000001"})
        self.assertEqual(overview["company_contacts"],[
            {**primary,"phone":"010-00000001","id":first_id},{**second,"name":"已更新","id":second_id}])
        self.post(endpoint,{"operation":"remove","id":first_id})
        self.assertEqual(self.get("/api/overview",user="vendor").json["company_contact"]["name"],"已更新")
        self.post("/api/supplier/role-contact",{**primary,"role":"环保负责人"},user="vendor",status=400)

    def test_legacy_directory_migrates_once(self):
        from database import initialize
        with closing(connect(self.database)) as db, db:
            db.execute("delete from workbench_migration where name='company_contact_directory_v1'")
            db.execute("insert into company_environment_contact(id,name,email,phone) values(1,?,?,?)",
                       ("原负责人","old@example.test","010-00000001"))
        initialize(self.database)
        public=self.get("/api/overview",user="vendor").json
        self.assertEqual(public["company_contact"]["name"],"原负责人")
        self.post("/api/admin/company_contact",{"operation":"remove","id":public["company_contacts"][0]["id"]})
        initialize(self.database)
        self.assertEqual(self.get("/api/overview",user="vendor").json["company_contacts"],[])

    def test_announcement_visibility_atomic_upload_and_unpublish(self):
        data = b"\x00mock archived drawing\xff"
        attachment = {"filename":"操作指引.dwg", "data":base64.b64encode(data).decode()}
        fields = {"title":"流程说明","content":"打开附件查看","published":False}
        record = self.post("/api/admin/announcement", {**fields,"new_attachments":[attachment]}).json
        draft = self.get("/api/admin/workspace").json["announcements"][0]
        url = draft["attachments"][0]["url"]
        self.assertEqual(self.get(url).data,data)
        self.get(url,user="vendor",status=404)
        self.get(url,user="erp",status=403)
        self.assertFalse(self.get("/api/overview",user="vendor").json["announcements"])
        self.post("/api/admin/announcement",{**fields,**record,"published":True,"new_attachments":[{**attachment,"data":"bad!"}]},status=400)
        self.get(url,user="vendor",status=404)
        self.post("/api/admin/announcement",{**fields,**record,"published":True})
        public = self.get("/api/overview",user="vendor").json["announcements"][0]
        self.assertEqual(public["attachments"],draft["attachments"])
        download = self.get(url,user="vendor")
        self.assertEqual(download.data,data)
        self.assertEqual(download.mimetype,"application/octet-stream")
        self.assertTrue(download.headers["Content-Disposition"].startswith("attachment;"))
        self.post("/api/admin/announcement",{**fields,**record},user="vendor",status=403)
        self.post("/api/admin/announcement",{**fields,**record})
        self.get(url,user="vendor",status=404)

    def test_contacts_visible_to_own_supplier_and_notifications_deduplicated(self):
        person={"name":"QA负责人","email":"contact@example.test","phone":"010-12345678"}
        self.post("/api/admin/company_contact",person,user="vendor",status=403)
        self.post("/api/admin/company_contact",person)
        self.assertEqual(self.get("/api/overview",user="vendor").json["company_contact"],person)
        for index,role in enumerate(("环保负责人","业务负责人","公司负责人")):
            self.post("/api/supplier/role-contact",{**person,"role":role,"email":f"person{index}@example.test"},user="vendor")
        self.post("/api/supplier/role-contact",{**person,"role":"环保负责人","supplier":"other"},user="vendor",status=400)
        self.assertFalse(self.get("/api/overview",user="other").json["role_contacts"])
        self.assertEqual(len(self.get("/api/overview").json["role_contacts"]),3)
        self.assertFalse(self.post("/api/supplier/contact-confirmation",{},user="vendor").json["due"])
        with closing(connect(self.database)) as db, db:
            notify(db,"任务下发",17,SUPPLIER)
            self.assertEqual([r["recipient"] for r in db.execute("select recipient from notice")],["person0@example.test"])

    def test_announcement_read_tracks_revision_and_account_and_expiry_archives_attachment(self):
        from communications import announcement_deadline, expire_announcements

        fields = {"title":"演练公告", "content":"第一版", "published":True}
        record = self.post("/api/admin/announcement", {**fields, "new_attachments":[{
            "filename":"survey.txt", "data":"VEVTVA=="}]}).json
        current = self.get("/api/overview", user="vendor").json["announcements"][0]
        receipt = {**record, "revision":current["updated_at"]}
        self.assertTrue(current["unread"])
        self.assertTrue(self.post("/api/announcements/read", receipt, "vendor").json["read"])
        self.assertFalse(self.get("/api/overview", user="vendor").json["announcements"][0]["unread"])
        self.assertTrue(self.get("/api/overview", user="other").json["announcements"][0]["unread"])
        self.post("/api/admin/announcement", {**fields, **record, "content":"第二版"})
        self.post("/api/announcements/read", receipt, "vendor", 409)
        self.assertTrue(self.get("/api/overview", user="vendor").json["announcements"][0]["unread"])
        endpoint = "/api/admin/announcement_retention"
        self.assertEqual(self.get("/api/admin/workspace").json["announcement_retention_months"], 6)
        self.post(endpoint, {"months":1}, "vendor", 403)
        self.post(endpoint, {"months":0}, status=400)
        self.post(endpoint, {"months":1})
        self.assertEqual(self.get("/api/admin/workspace").json["announcement_retention_months"], 1)
        published = "2024-01-31T08:00:00+00:00"
        self.assertEqual(announcement_deadline(published, 1).isoformat(), "2024-02-29T16:00:00+08:00")
        with closing(connect(self.database)) as db, db:
            db.execute("update announcement set published_at=? where id=?", (published, record["id"]))
        self.assertEqual(self.get("/api/overview", user="vendor").json["announcements"], [])
        self.get(current["attachments"][0]["url"], user="vendor", status=404)
        with closing(connect(self.database)) as db, db:
            expire_announcements(db, datetime(2024, 2, 29, 8, tzinfo=timezone.utc))
            for table in ("announcement", "announcement_attachment", "announcement_receipt"):
                self.assertEqual(db.execute(f"select count(*) from {table}").fetchone()[0], 1)
            expire_announcements(db, datetime.now(timezone.utc))
            self.assertEqual(db.execute("select count(*) from announcement_archive_blob").fetchone()[0],1)
        self.post(endpoint, {"months":36})
        self.assertEqual(self.get("/api/overview",user="vendor").json["announcements"],[])
        self.assertEqual(self.get("/api/admin/workspace").json["announcements"],[])
        self.post("/api/admin/announcement",{**record, **fields},status=400)
        archive="/api/admin/announcement-archive"
        self.get(archive,user="vendor",status=403)
        self.get(archive,user="erp",status=403)
        self.get(archive,{"page":"0"},status=400)
        data=self.get(archive).json
        self.assertEqual(data["total"],2)
        self.assertCountEqual([(r["content"],r["read_count"],r["reason"]) for r in data["rows"]],
                              [("第一版",1,"修订"),("第二版",0,"到期")])
        for entry in data["rows"]:
            url=entry["attachments"][0]["url"]
            self.assertEqual(self.get(url).data,b"TEST")
            self.get(url,user="vendor",status=403)
            self.get(url,user="erp",status=403)

    def test_announcement_retention_prevents_revival_or_redelivery_between_worker_runs(self):
        from datetime import timedelta
        endpoint="/api/admin/announcement_retention"
        fields=dict(title="合成公告",content="原始正文",published=True)
        record=self.post("/api/admin/announcement",fields).json
        received=self.get("/api/overview",user="vendor").json["announcements"][0]
        backdate=(datetime.now(timezone.utc)-timedelta(days=68)).isoformat()
        with closing(connect(self.database)) as db,db:
            db.execute("update announcement set published_at=? where id=?", (backdate,record['id']))
            db.execute("insert into notice(kind,ref,recipient,status) values('新公告',?,?,'待投递')",
                       (str(record["id"])+"@"+SUPPLIER,"idle@example.invalid"))
        self.post(endpoint, {"months":1})
        self.post(endpoint, {"months":12})
        self.assertFalse(self.get("/api/overview",user="vendor").json["announcements"])
        self.post("/api/announcements/read",{**record,"revision":received["updated_at"]},"vendor",404)
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select status from notice where kind='新公告'").fetchone()[0],"已失效")
        self.assertEqual(self.get("/api/admin/announcement-archive").json["total"],1)

    def test_manual_withdrawal_preserves_published_content_and_rolls_back_failed_edit(self):
        action="/api/admin/announcement"
        archive="/api/admin/announcement-archive"
        fields={"title":"已发布","content":"撤下前","published":True}
        record=self.post(action,{**fields,"new_attachments":[{"filename":"demo.txt","data":"VEVTVA=="}]}).json
        item=self.get("/api/overview",user="vendor").json["announcements"][0]
        digest=item["attachments"][0]["url"].split("/")[-1]
        update={**fields,**record,"content":"未发布的修改","published":False,"remove_attachments":[digest]}
        self.post(action,{**update,"new_attachments":[{"filename":"bad","data":"bad!"}]},status=400)
        self.assertEqual(self.get(archive).json["total"],0)
        self.post(action,update)
        self.assertFalse(self.get("/api/overview",user="vendor").json["announcements"])
        self.assertEqual(self.get("/api/admin/workspace").json["announcements"][0]["content"],update["content"])
        archived,=self.get(archive).json["rows"]
        self.assertEqual((archived["content"],archived["reason"]),("撤下前","撤下"))
        self.assertEqual(self.get(archived["attachments"][0]["url"]).data,b"TEST")

    def test_relaxed_supplier_phone_formats_and_batch_receive(self):
        from communications import supplier_phone_valid
        for valid in ("13800138000", "400-800-1234", "800-810-1234", "0755–86600500",
                      "0755—86600500(801)", "(+86) 0755-2699-0500-801", "(+852) 2345-6789", "(+886) 2-2345-6789"):
            self.assertTrue(supplier_phone_valid(valid), valid)
        for bad in ("abc", "12345", "00000000", "4000000000", "+86+13800138000", "0755--86600500"):
            self.assertFalse(supplier_phone_valid(bad), bad)
        with closing(connect(self.database)) as db, db:
            ids=[]
            for code in ("BR-1","BR-2"):
                db.execute("insert into item(code,description) values(?,?)",(code,"desc "+code))
                tid=db.execute("""insert into task(item,supplier,mpn,brand,kind,state,issued,due,account_hold)
                                  values(?,?,'M','B','首次认证','OPEN','2026-12-01','2027-01-31',0)""",(code,SUPPLIER)).lastrowid
                ids.append(tid)
        res=self.act("batch_receive",{"task_ids":ids},"vendor")
        self.assertEqual((res["received_count"],res["already_received"]),(2,0))
        res2=self.act("batch_receive",{"task_ids":ids},"vendor")
        self.assertEqual((res2["received_count"],res2["already_received"]),(0,2))
        self.act("batch_receive",{"task_ids":ids},"other",400)
