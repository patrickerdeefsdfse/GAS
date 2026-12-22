"""Supplier feedback HTTP contract, using synthetic accounts only."""
import io
import json
import zipfile
from unittest.mock import patch
from contextlib import closing

from test_workflows import HEADERS, SUPPLIER, WorkbenchCase, pdf_fixture
from core import connect, one, rows


SUBMIT = "/api/supplier/suggestions"
INBOX = "/api/admin/suggestions"
SUGGESTION = {"category": "platform", "body": "合成建议正文，保留\n第二行", "client_id": "a" * 32}


class SupplierSuggestionTests(WorkbenchCase):
    def submit(self, user="vendor", status=200, **fields):
        return self.post(SUBMIT, {**SUGGESTION, **fields}, user, status).get_json()

    def inbox(self, **query):
        return self.get(INBOX, query).get_json()

    def attach(self,files,status=200,user="vendor",**fields):
        body={**SUGGESTION,**fields,"file":[(io.BytesIO(raw),name) for name,raw in files]}
        response=self.clients[user].post(SUBMIT,data=body,headers=HEADERS)
        self.assertEqual(response.status_code,status,response.get_json(silent=True))
        return response.json

    def test_multiple_attachments_permissions_integrity_and_retries(self):
        from PIL import Image
        from openpyxl import Workbook
        picture,excel,doc=io.BytesIO(),io.BytesIO(),io.BytesIO()
        with Image.new("RGB",(12,12),"blue") as img:
            img.save(picture,"PNG")
        book=Workbook()
        book.active["A1"]="Feedback"
        book.save(excel)
        with zipfile.ZipFile(doc,"w") as z:
            z.writestr("[Content_Types].xml",'<Types><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
            z.writestr("word/document.xml",'<document xmlns="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><body/></document>')
        files=[("截图.png",picture.getvalue()),("report.pdf",pdf_fixture("QA")),("反馈.xlsx",excel.getvalue()),("note.docx",doc.getvalue())]
        self.attach(files,status=403,user="review")
        result=self.attach(files)
        ident=result["id"]
        self.assertEqual(self.attach(files),result)
        self.attach(files[::-1],status=409)
        self.attach([("截图.png",picture.getvalue()),("report.pdf",pdf_fixture("OTHER")),*files[2:]],status=409)
        self.submit(status=409)
        record,=self.inbox()["items"]
        self.assertEqual([a["filename"] for a in record["attachments"]],[name for name,_ in files])
        self.assertTrue(all("content" not in a and "sha" not in a for a in record["attachments"]))
        path=f"{INBOX}/{ident}/attachments/"
        for i,(_,raw) in enumerate(files,1):
            response=self.get(path+str(i))
            self.assertEqual(response.data,raw)
            self.assertIn("attachment",response.headers["Content-Disposition"])
            preview=self.get(path+str(i),{"preview":"1"})
            self.assertIn("inline" if i==1 else "attachment",preview.headers["Content-Disposition"])
        self.assertEqual(self.inbox()["counts"]["unread"],1)
        for user in ("vendor","other","erp"):
            self.get(path+"1",user=user,status=403)
        self.get(path+"5",status=404)
        with closing(connect(self.database)) as db,db:
            db.execute("update supplier_suggestion_attachment set content=? where position=1",(b"changed",))
        self.get(path+"1",status=409)

    def test_malformed_files_do_not_create_a_partial_suggestion(self):
        good=("valid.pdf",pdf_fixture("TEST"))
        for file in (("fake.png",b"garbage"),("wrong.pdf",b"%PDF-1.7"),("bad.xlsx",b"PK"),
                     ("empty.docx",b""),("bad.docx",b"data"),("code.exe",b"bad"),
                     ("too-big.jpg",b"0"*(10*1024*1024+1)),("../file.pdf",good[1])):
            self.attach([file],status=400)
        self.attach([good]*6,status=400)
        self.attach([good,("invalid.jpg",b"fake")],status=400)
        self.attach([("protected.png",b"%TSD-Header-###%01")],status=422)
        self.submit(status=400,attachments=[{"data":"xx"}])
        self.assertEqual(self.inbox()["total"],0)

    def test_permissions_and_request_header(self):
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get(INBOX).status_code, 401)
        self.assertEqual(anonymous.post(SUBMIT, json=SUGGESTION, headers=HEADERS).status_code, 401)
        self.assertEqual(self.clients["vendor"].post(SUBMIT, json=SUGGESTION).status_code, 403)
        for user in ("review", "erp"):
            self.submit(user, status=403)
        self.assertEqual(self.inbox()["total"], 0)
        ident = self.submit()["id"]
        for user in ("vendor", "other", "erp"):
            self.get(INBOX, user=user, status=403)
            self.post(f"{INBOX}/{ident}/read", {}, user, status=403)
        self.assertEqual(self.inbox()["counts"], {"all": 1, "read": 0, "unread": 1})
        with closing(connect(self.database)) as db, db:
            db.execute("update account set role='reader' where name='review'")
        self.get(INBOX, status=403)
        self.post(f"{INBOX}/{ident}/read", {}, status=403)

    def test_supplier_and_name_are_bound_to_the_signed_in_account(self):
        with closing(connect(self.database)) as db, db:
            db.execute("""insert into supplier_master(code,name,address,source,synced_at)
                          values(?,?,'','fixture','') on conflict(code) do update set name=excluded.name""",
                       (SUPPLIER, "合成企业甲"))
        created = self.submit(supplier="合成供应商 B", supplier_name="伪造名称", read_at="2020-01-01",
                              created_at="2020-01-01", reader="review", body="  "+SUGGESTION["body"]+"  ")
        self.assertEqual(set(created), {"id"})
        item, = self.inbox(q="企业甲")["items"]
        self.assertEqual(item["id"], created["id"])
        self.assertEqual(item["supplier"], SUPPLIER)
        self.assertEqual(item["supplier_name"], "合成企业甲")
        self.assertEqual(item["body"], SUGGESTION["body"])
        self.assertIsNone(item["read_at"])
        self.assertNotEqual(item["created_at"], "2020-01-01")
        self.assertNotIn("client_id", item)
        self.assertNotIn("reader", item)
        self.assertEqual(self.inbox(q=SUPPLIER.lower())["total"], 1)
        self.assertEqual(self.inbox(q="伪造名称")["total"], 0)

    def test_submission_and_read_retries_leave_one_audit_entry_each(self):
        created = self.submit()
        ident = created["id"]
        self.assertEqual(self.submit(body="\t"+SUGGESTION["body"]+"\n"), created)
        self.submit(status=409, body="另一个建议")
        self.submit(status=409, category="environment")
        self.assertEqual(self.inbox()["total"], 1)
        self.assertEqual(self.inbox()["items"][0]["body"], SUGGESTION["body"])
        for _ in range(2):
            self.assertEqual(self.post(f"{INBOX}/{ident}/read", {}).get_json(), {"id": ident, "read": True})
        with closing(connect(self.database)) as db:
            record = one(db, "select reader,read_at from supplier_suggestion where id=?", ident)
            self.assertEqual(record["reader"], "review")
            self.assertTrue(record["read_at"])
            history = rows(db, """select actor,action,detail from audit
                                  where action in ('提交供应商建议','查阅供应商建议') order by id""")
        self.assertEqual([(row["actor"], row["action"], json.loads(row["detail"])) for row in history], [
            ("vendor", "提交供应商建议", {"id": ident, "supplier": SUPPLIER, "category": "platform"}),
            ("review", "查阅供应商建议", {"id": ident}),
        ])
        other = self.submit("other", body="其他供应商独立使用相同请求编号")
        self.assertNotEqual(created, other)
        self.assertEqual(self.inbox()["counts"], {"all": 2, "read": 1, "unread": 1})
        self.assertEqual(self.inbox(state="unread")["items"][0]["supplier"], "合成供应商 B")

    def test_hourly_and_daily_limits_exclude_retries_and_other_suppliers(self):
        with patch("supplier_suggestions._now") as clock:
            for hour in range(4):
                clock.return_value=f"2026-12-17T0{hour}:00:00+00:00"
                for i in range(5):
                    self.submit(client_id=f"{hour*5+i:032x}")
                self.submit(client_id=f"{hour*5:032x}")  # Idempotent even when limited.
                reply=self.clients["vendor"].post(SUBMIT,json=SUGGESTION,headers=HEADERS)
                self.assertEqual(reply.status_code,429)
                self.assertEqual(int(reply.headers["Retry-After"]),3600 if hour<3 else 21*3600)
            self.submit("other")
            clock.return_value="2026-12-17T23:59:59+00:00"
            self.submit(status=429)
            clock.return_value="2026-12-18T00:00:00+00:00"
            self.submit()
        self.assertEqual(self.inbox()["total"],22)

    @patch("supplier_suggestions._now",side_effect=[f"2026-12-{17+i//20}T{i%20:02d}:00:00+00:00" for i in range(26)])
    def test_search_literals_state_counts_and_pagination(self,clock):
        ids = [self.submit(client_id=f"{i:032x}", category="environment", body=f"反馈 Aa!_% {i}")["id"]
               for i in range(21)]
        self.submit(category="other", body="反馈 Aa!_%")
        self.submit("other", category="environment", body="反馈 Aa!xy")
        self.post(f"{INBOX}/{ids[0]}/read", {})
        filters = {"category": "environment", "q": " aa!_% "}
        first = self.inbox(**filters)
        self.assertEqual(first["counts"], {"all": 21, "read": 1, "unread": 20})
        self.assertEqual(first["page_size"], 20)
        self.assertEqual([i["id"] for i in first["items"]], ids[:0:-1])
        last = self.inbox(**filters, page=9999)
        self.assertEqual(last["page"], 2)
        self.assertEqual([i["id"] for i in last["items"]], [ids[0]])
        read = self.inbox(**filters, state="read")
        self.assertEqual(read["counts"], first["counts"])
        self.assertEqual(read["total"], 1)
        self.assertEqual(read["items"], last["items"])
        unread = self.inbox(**filters, state="unread")
        self.assertEqual(unread["total"], 20)
        self.assertEqual(unread["items"], first["items"])
        self.assertEqual(self.inbox(q="缺失", page=2)["page"], 1)

    def test_invalid_values_are_rejected_without_creating_feedback(self):
        for invalid in ({"category": "misc"}, {"category": []}, {"client_id": "A"*32},
                        {"client_id": "a"*31}, {"client_id": None}, {"body": None},
                        {"body": " \r\n\t"}, {"body": "a\x00b"}, {"body": "字"*1001}):
            with self.subTest(fields=list(invalid)):
                self.submit(status=400, **invalid)
        for query in ({"category": "misc"}, {"q": "a"*101}, {"state": "unknown"},
                      {"page": "0"}, {"page": "1.1"}, {"page": "100000000"}):
            self.get(INBOX, query, status=400)
        for ident in (1, 2**63):
            self.post(f"{INBOX}/{ident}/read", {}, status=404)
        self.assertEqual(self.inbox()["total"], 0)
        self.submit(body="字"*1000)
        self.assertEqual(self.inbox()["items"][0]["body"], "字"*1000)
