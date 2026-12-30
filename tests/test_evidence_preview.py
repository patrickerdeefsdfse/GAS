"""Offline original PDF and browser preview access checks, using synthetic PDFs."""

from contextlib import closing
from hashlib import sha256
from unittest.mock import patch

from pypdf.constants import UserAccessPermissions

from core import connect
from test_report_vision import protected_report
from test_workflows import WorkbenchCase


class EvidencePreviewTests(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.setup_material()
        self.report=self.upload("TEST","ROHS-PREVIEW",{"Pb":125})
        self.url=f"/api/evidence/{self.report}"
        self.browser={"Accept":"text/html,application/xhtml+xml,*/*;q=0.8"}

    def fixture(self,raw):
        self.sha=sha256(raw).hexdigest()
        with closing(connect(self.database)) as db,db:
            db.execute("update evidence set data=?,sha=? where id=?",(raw,self.sha,self.report))

    def test_printable_pdf_browser_shell_on_demand_and_exact_original(self):
        raw=protected_report(UserAccessPermissions.PRINT,pages=13)
        self.fixture(raw)
        with patch("report_vision._request_json") as remote:
            shell=self.clients["review"].get(self.url+"?inline=1",headers=self.browser)
            self.assertEqual(shell.mimetype,"text/html")
            self.assertIn(b'id="root"',shell.data)
            self.assertNotIn(raw,shell.data)
            shell.close()
            meta=self.get(self.url,{"preview":"info"},user="vendor").json
            self.assertEqual((meta["pages"],meta["sha"]),(13,self.sha))
            for page,user in ((1,"review"),(13,"vendor")):
                png=self.get(self.url,{"preview":"page","page":page,"sha":self.sha},user=user)
                self.assertEqual(png.mimetype,"image/png")
                self.assertTrue(png.data.startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertEqual(png.headers["Cache-Control"],"no-store")
            remote.assert_not_called()
        for args,accept,disposition in (("",self.browser,"attachment"),
                ("?inline=1&native=1",self.browser,"inline"),("?inline=1",{},"inline")):
            source=self.clients["vendor"].get(self.url+args,headers=accept)
            self.assertEqual(source.mimetype,"application/pdf")
            self.assertEqual(source.data,raw)
            self.assertTrue(source.headers["Content-Disposition"].startswith(disposition+";"))

    def test_material_ownership_and_authentication_checked_for_every_request(self):
        self.fixture(protected_report(UserAccessPermissions.PRINT))
        anonymous=self.app.test_client()
        with patch("report_vision._render_image") as render:
            for query in ("","?inline=1","?preview=info","?preview=page&page=1&sha="+self.sha,"?inline=1&native=1"):
                for user in ("other","erp"):
                    self.assertEqual(self.clients[user].get(self.url+query,headers=self.browser).status_code,400)
                self.assertEqual(anonymous.get(self.url+query,headers=self.browser).status_code,401)
            render.assert_not_called()

    def test_no_preview_when_locked_restricted_stale_or_damaged(self):
        raw=protected_report(UserAccessPermissions.EXTRACT)
        self.fixture(raw)
        denied=self.get(self.url,{"preview":"page","page":1,"sha":self.sha},status=400)
        self.assertIn("权限",denied.json["error"])
        old=self.sha
        locked=protected_report(UserAccessPermissions.PRINT,password="fixture-password")
        self.fixture(locked)
        self.get(self.url,{"preview":"page","page":1,"sha":old},status=400)
        self.get(self.url,{"preview":"info"},status=400)
        denied=self.get(self.url,{"preview":"page","page":1,"sha":self.sha},status=400)
        self.assertIn("密码",denied.json["error"])
        self.assertEqual(self.get(self.url).data,locked)
        with closing(connect(self.database)) as db,db:
            db.execute("update evidence set data=? where id=?",(raw,self.report))
        with patch("report_vision._render_image") as render:
            self.get(self.url,{"preview":"page","page":1,"sha":self.sha},status=400)
            render.assert_not_called()

    def test_reject_invalid_or_out_of_range_page_without_returning_pdf(self):
        self.fixture(protected_report(UserAccessPermissions.PRINT))
        for n in ("0","-1","１","1/2","2","129"):
            self.get(self.url,{"preview":"page","page":n,"sha":self.sha},status=400)
        self.get(self.url,{"preview":"page","page":1},status=400)
        self.get(self.url,{"preview":"unknown"},status=400)
        with patch("report_vision._render_slot") as slot:
            slot.acquire.return_value=False
            self.get(self.url,{"preview":"info"},status=429)
            slot.release.assert_not_called()
