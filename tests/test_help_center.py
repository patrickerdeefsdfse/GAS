"""The manual is static, session-bound and readable even before onboarding."""
from help_center import manual_sections, manual_path
from test_workflows import WorkbenchCase


class HelpCenterTests(WorkbenchCase):
    def test_session_scope_is_separate_and_stable(self):
        def scope(user):
            return self.get("/api/overview",user=user).get_json()["user"]["help_history_scope"]
        reviewer=scope("review")
        self.assertRegex(reviewer,r"^[a-f0-9]{64}$")
        self.assertEqual(scope("review"),reviewer)
        self.assertNotEqual(scope("vendor"),reviewer)

    def test_parallel_language_and_training_chapters(self):
        for lang in ("zh","en"):
            query={"lang":lang,"role":"employee"}
            data=self.get("/api/help",query,"vendor").get_json()
            self.assertEqual(data["role"],"supplier")
            chapters=data["sections"]
            self.assertEqual([s["anchor"] for s in chapters],[s.anchor for s in manual_sections("supplier")])
            self.assertGreater(len(chapters),10)
            self.assertTrue(chapters[0]["keywords"])
            self.assertIn("activation" if lang=="en" else "厂商代码",chapters[0]["keywords"])
            for section in chapters:
                self.assertNotRegex(section["text"],r"(?m)^(?:关键词|Keywords)[:：]")
            self.assertEqual([dict(id=s["anchor"],title=s["title"],text=s["text"]) for s in chapters],
                             self.get("/api/learning",query,"vendor").get_json()["knowledge"])
            if lang=="en":
                self.assertNotRegex(str(data),r"[\u4e00-\u9fff]")
            self.assertNotIn("MCP 插件平台",str(data))
            self.assertNotIn("关键词：",str(data))

    def test_review_guides_cover_uploaded_reports_only(self):
        for role,lang in (("employee","zh"),("supplier","zh"),("supplier","en")):
            with self.subTest(role=role,lang=lang):
                guide=manual_path(role,lang).read_text(encoding="utf-8")
                self.assertNotRegex(guide,r"(?i)真伪核验|验真|二维码|机构原件|机构原档|QR (?:check|code)|official original")
                self.assertIn("RoHS",guide)
                self.assertIn("MSDS",guide)
                if role=="employee":
                    self.assertIn("打开 RoHS 原件",guide)
                    self.assertIn("报告与历史版本",guide)

    def test_manual_and_section_are_bound_to_the_current_session(self):
        for user,role,lang in (("review","employee","en"),("vendor","supplier","zh"),("vendor","supplier","en")):
            with self.subTest(user=user,lang=lang):
                query={"role":"employee" if user=="vendor" else "supplier","lang":lang}
                meta=self.get("/api/help",query,user).get_json()
                self.assertEqual(meta["role"],role)
                self.assertIn("format=pdf",meta["manual_url"])
                self.assertTrue(self.get("/api/overview",user=user).get_json()["user"]["help_enabled"])
                path=manual_path(role,lang)
                with self.get("/api/help/manual",query,user) as md:
                    self.assertEqual(md.get_data(),path.read_bytes())
                with self.get(meta["manual_url"]+"&role="+query["role"],user=user) as pdf:
                    self.assertEqual(pdf.mimetype,"application/pdf")
                    self.assertIn("attachment",pdf.headers["Content-Disposition"])
                    self.assertIn("no-store",pdf.headers["Cache-Control"])
                    self.assertTrue(pdf.get_data().startswith(b"%PDF-"))
                    self.assertEqual(pdf.get_data(),path.with_suffix(".pdf").read_bytes())
                first=meta["sections"][0]
                section=self.get("/api/help/manual",dict(query,section=first["anchor"]),user).get_data(as_text=True)
                self.assertEqual(section,first["title"]+"\n\n"+first["text"])
                self.get("/api/help/manual",dict(query,section="s999"),user,status=404)

    def test_anonymous_and_integration_cannot_access_manual(self):
        for url in ("/api/help","/api/help/manual","/api/help/manual?format=pdf"):
            self.get(url,user="erp",status=403)
            self.assertEqual(self.app.test_client().get(url).status_code,401)

    def test_legacy_chat_and_screenshot_route_retired(self):
        self.assertNotIn("/api/help/ask",{rule.rule for rule in self.app.url_map.iter_rules()})
        for user in ("vendor","review"):
            self.post("/api/help/ask",{"question":"test"},user,status=404)
