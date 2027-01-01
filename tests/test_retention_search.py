"""Report lifetime and chemical reverse lookup, using synthetic originals and catalog data."""
import hashlib
import json
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import call, patch

from core import connect
from delivery import impact
from files import attachment_root, retention_metadata, store_file
from substances import list_chemicals
from test_workflows import BOM, CAS, ITEM, MATERIAL, WorkbenchCase, future_clock, pdf_fixture


class ReportRetentionTest(WorkbenchCase):
    def test_expired_and_superseded_reports_remain_downloadable_after_revision(self):
        self.setup_material()
        original_report = self.publish(life=1)
        self.act("link", self.link(), "vendor")
        self.standard()
        with patch("core.date", future_clock(3)):
            self.assertEqual(self.judge()["verdict"], "PENDING")
            self.assertEqual(self.get(f"/api/evidence/{original_report}", user="vendor").data,
                             pdf_fixture("TEST-1"))
        self.act("revise", {"material": MATERIAL}, "vendor")
        self.publish(rev=2, lead=200)
        self.act("link", self.link(), "vendor")
        archive = self.get("/api/material", {"material": MATERIAL}, "vendor").get_json()
        self.assertEqual(len(archive["reports"]), 4)
        self.assertEqual({report["revision"] for report in archive["reports"]}, {1, 2})
        for report in archive["reports"]:
            self.assertEqual(self.get(f"/api/evidence/{report['id']}", user="vendor").data,
                             pdf_fixture(report["number"]))
        self.assertEqual(retention_metadata(), {
            "retention_policy": "permanent", "delete_after": None, "original_immutable": True,
            "expiry_deletes_original": False, "history_retained": True,
        })
        self.template("RETENTION-CUSTOMER")
        self.standard("RETENTION-CUSTOMER")
        exported = self.post("/api/delivery", {**BOM, "customers": ["RETENTION-CUSTOMER"], "preview": False})
        from io import BytesIO
        with zipfile.ZipFile(BytesIO(exported.data)) as bundle:
            manifest = json.loads(bundle.read("交付索引.json"))
            self.assertTrue(manifest[0]["reports"])
            for report in manifest[0]["reports"]:
                self.assertEqual(report["retention"], retention_metadata())
                self.assertEqual(report["revision"], 2)

    def test_storage_never_replaces_an_existing_original_and_cleans_only_its_staging(self):
        first = pdf_fixture("ORIGINAL-KEEP")
        second = pdf_fixture("UPLOAD-FAILURE")
        with closing(connect(self.database)) as db:
            first_digest = store_file(db, first)
            first_target = attachment_root(db) / first_digest[:2] / (first_digest + ".pdf")
            second_digest = hashlib.sha256(second).hexdigest()
            second_target = attachment_root(db) / second_digest[:2] / (second_digest + ".pdf")
            with patch("files.os.link", side_effect=OSError("synthetic storage failure")):
                with self.assertRaises(OSError):
                    store_file(db, second)
            self.assertEqual(first_target.read_bytes(), first)
            self.assertFalse(second_target.exists())
            self.assertFalse(list(attachment_root(db).rglob("*.pending")))

            def competing_original(staging, target):
                Path(target).write_bytes(b"SYNTHETIC CORRUPTION")
                raise FileExistsError("synthetic concurrent publication")

            with patch("files.os.link", side_effect=competing_original):
                with self.assertRaisesRegex(ValueError, "摘要校验失败"):
                    store_file(db, second)
            self.assertEqual(second_target.read_bytes(), b"SYNTHETIC CORRUPTION")
            self.assertEqual(first_target.read_bytes(), first)
            self.assertFalse(list(attachment_root(db).rglob("*.pending")))

    def test_valid_concurrent_publication_is_reused_without_replacement(self):
        data = pdf_fixture("SAME-SYNTHETIC-CONTENT")
        with closing(connect(self.database)) as db:
            def competing_identical_original(staging, target):
                Path(target).write_bytes(data)
                raise FileExistsError("synthetic concurrent publication")

            with patch("files.os.link", side_effect=competing_identical_original):
                digest = store_file(db, data)
            target = attachment_root(db) / digest[:2] / (digest + ".pdf")
            self.assertEqual(target.read_bytes(), data)
            with patch("files.os.link") as publisher:
                self.assertEqual(store_file(db, data), digest)
                publisher.assert_not_called()

    def test_directory_sync_failure_refuses_success_without_deleting_original(self):
        data = pdf_fixture("SYNTHETIC-DIRECTORY-SYNC")
        digest = hashlib.sha256(data).hexdigest()
        with closing(connect(self.database)) as db:
            target = attachment_root(db) / digest[:2] / (digest + ".pdf")
            with patch("files._sync_directory", side_effect=OSError("synthetic directory sync failure")):
                with self.assertRaises(OSError):
                    store_file(db, data)
            self.assertEqual(target.read_bytes(), data)
            self.assertFalse(list(attachment_root(db).rglob("*.pending")))
            # Retrying an already published file must also persist the target and shard entries.
            with patch("files._sync_directory") as sync:
                self.assertEqual(store_file(db, data), digest)
            self.assertEqual(sync.call_args_list, [call(target.parent), call(target.parent.parent)])


class ChemicalContentSearchTest(WorkbenchCase):
    def setUp(self):
        super().setUp()
        self.setup_material()
        self.act("composition", {"material": MATERIAL, "cas": CAS, "ppm": 100}, "vendor")
        self.act("link", self.link(), "vendor")

    def test_name_alias_partial_cas_and_full_width_text_find_material_project(self):
        for query in ("铅", "ＥＡＤ", "９２－１", "leAD"):
            with self.subTest(query=query):
                found = self.get("/api/cas", {"q": query}).get_json()
                self.assertEqual(len(found), 1)
                match = found[0]
                self.assertEqual((match["cas"], match["material"], match["item"], match["project"]),
                                 (CAS, MATERIAL, ITEM, BOM["project"]))
                self.assertTrue(match["matched_by"])
                self.assertEqual(match["composition_source"], "current_revision")
                self.assertIsNone(match["history_note"])
        with closing(connect(self.database)) as db, db:
            db.execute("insert into chemical(cas,name) values(?,?)", ("7440-43-9", "Cadmium 物质内容说明"))
            db.execute("insert into composition values(?,?,?,?)", (MATERIAL, 1, "7440-43-9", 5))
        match = self.get("/api/cas", {"q": "内容说明"}).get_json()[0]
        self.assertEqual(match["cas"], "7440-43-9")
        self.assertEqual(match["matched_by"], ["name"])
        with closing(connect(self.database)) as db, db:
            db.execute("update chemical set name=? where cas=?", ("待核对 CAS "+CAS, CAS))
        self.post("/api/chemical-labels", {"cas": CAS, "name_zh": "铅", "name_en": "Lead"})
        for query in (CAS, "铅", "Lead"):
            found = self.get("/api/cas", {"q": query}).get_json()[0]
            self.assertEqual((found["cas"], found["substance"]), (CAS, "铅"))

    def test_sql_wildcards_are_literal_and_queries_are_validated(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into alias values(?,?)", (r"literal%_\marker", CAS))
        for query in ("al%", "al%_", r"\marker"):
            with self.subTest(query=query):
                matches = self.get("/api/cas", {"q": query}).get_json()
                self.assertEqual([match["cas"] for match in matches], [CAS])
                self.assertEqual(matches[0]["matched_by"], ["alias"])
        self.assertEqual(self.get("/api/cas", {"q": "' OR 1=1 --"}).get_json(), [])
        for query in ("", "　 ", "x" * 201, "x\x00y", "-", "  1 ", "%", "_", "\\", "--", " _- "):
            with self.subTest(query=query):
                self.get("/api/cas", {"q": query}, status=400)

    def test_preview_discloses_more_and_export_never_silently_truncates(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into chemical(cas,name) values(?,?)", ("7440-43-9","镉"))
            db.execute("insert into composition values(?,?,?,?)", (MATERIAL, 1, "7440-43-9", 5))
        query={"q":"74","preview":"1"}
        with patch("delivery.IMPACT_PREVIEW_ROWS",1):
            result=self.get("/api/cas",query).get_json()
            self.assertTrue(result["more"])
            self.assertEqual(len(result["records"]),1)
            self.assertEqual(len(self.get("/api/cas",{"q":"74"}).get_json()),2)
            with patch("delivery.IMPACT_EXPORT_ROWS",1):
                error=self.get("/api/cas",{**query,"export":"1"},status=400)
                self.assertIn("超过 1 行",error.get_json()["error"])

    def test_revision_fallback_is_explicit_and_current_content_wins(self):
        self.publish()
        self.act("revise", {"material": MATERIAL}, "vendor")
        fallback = self.get("/api/cas", {"q": "铅"}).get_json()[0]
        self.assertTrue(fallback["history"])
        self.assertEqual(fallback["composition_source"], "previous_revision_fallback")
        self.assertIn("不代表当前已认证", fallback["history_note"])
        self.act("composition", {"material": MATERIAL, "cas": CAS, "ppm": 2}, "vendor")
        current = self.get("/api/cas", {"q": "铅"}).get_json()
        self.assertEqual(len(current), 1)
        self.assertEqual((current[0]["revision"], current[0]["ppm"]), (2, 2))
        self.assertFalse(current[0]["history"])

    def test_dictionary_lookup_preserves_literal_partial_matches_and_exact_cas(self):
        with closing(connect(self.database)) as db, db:
            db.execute("insert into chemical(cas,name) values(?,?)", ("7440-43-9", "Cadmium 无机镉盐"))
            db.executemany("insert into alias(term,cas) values(?,?)", [
                ("alternate LEAD form", CAS), (r"specific%_\alias!", "7440-43-9"),
            ])
            cases = [("ＥＡＤ", CAS), ("铅", CAS), ("镉盐", "7440-43-9"),
                     (r"%_\alias!", "7440-43-9"), ("７４４０－４３－９", "7440-43-9"),
                     ("40-43", "7440-43-9")]
            for term, cas in cases:
                with self.subTest(term=term):
                    self.assertEqual([entry["cas"] for entry in list_chemicals(db, term)], [cas])
            self.assertEqual(list_chemicals(db, "%_nonexistent"), [])
            self.assertEqual(list_chemicals(db, "lead\x00salt"), [])

    def test_numeric_fragment_suggests_only_matching_cas_and_prioritizes_prefix(self):
        import substances
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into chemical(cas,name) values(?,?)", [
                ("7440-50-8", "Copper"), ("17440-51-8", "Synthetic"),
                ("1317-38-0", "Ref 7440-5")])
            db.execute("insert into alias(term,cas) values(?,?)", ("7440-5", "1317-38-0"))
            with patch.object(substances, "exact_chemical_names", side_effect=AssertionError):
                partial = substances.resolve_chemical(db, "７４４０－５")
                self.assertEqual(partial["exact_cas"], [])
                self.assertEqual([r["cas"] for r in partial["chemicals"]], ["7440-50-8", "17440-51-8"])
                self.assertEqual([r["cas"] for r in list_chemicals(db,"7440-5",1)], ["7440-50-8"])
                self.assertEqual(list_chemicals(db, "4444444-1"), [])
                self.assertEqual(substances.resolve_chemical(db, "7440-50-8")["exact_cas"], ["7440-50-8"])

    def test_partial_name_search_checks_exact_names_only_once(self):
        import substances
        with patch.object(substances, "exact_chemical_names", wraps=substances.exact_chemical_names) as exact:
            found=self.get("/api/chemicals",{"q":"ＥＡＤ","resolve":"1"},"vendor").json
            self.assertEqual(found["exact_cas"], [])
            self.assertEqual([c["cas"] for c in found["chemicals"]],[CAS])
            self.assertEqual(exact.call_count, 1)
            exact.reset_mock()
            missing=self.get("/api/chemicals",{"q":"３０２３１－４９－３","resolve":"1"},"vendor").json
            self.assertTrue(missing["missing_cas"])
            exact.assert_not_called()

    def test_missing_cas_resolves_after_review_and_preserves_same_name_choices(self):
        def lookup(query):
            return self.get("/api/chemicals",{"q":query,"resolve":"1"},"vendor").json
        number="30231-49-3"
        self.assertEqual(lookup(number),dict(missing_cas=True,exact_cas=[],chemicals=[]))
        name="Synthetic polymer"
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into chemical(cas,name) values(?,?)",[
                (number,name),("7440-50-8",name+" [CAS 7440-50-8]"),("1317-38-0",name+" alternate")])
        self.assertEqual(lookup(number)["exact_cas"],[number])
        self.assertCountEqual(lookup(name)["exact_cas"],[number,"7440-50-8"])

    def test_supplier_resolves_names_from_display_labels_and_keeps_ambiguity(self):
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into chemical(cas,name) values(?,?)", [
                ("7440-50-8","待核对 CAS 7440-50-8"),("1317-38-0","Synthetic blend")])
            db.executemany("insert into chemical_labels(cas,name_zh,name_en,source) values(?,?,?,?)", [
                ("7440-50-8","铜","copper","QA"),("1317-38-0","氧化铜","Copper oxide","QA")])
            db.execute("insert into alias(term,cas) values(?,?)",("synthetic blend","7440-50-8"))
        def lookup(q):
            return self.get("/api/chemicals",{"q":q,"resolve":"1"},"vendor").get_json()
        for name in ("铜"," ＣｏＰｐｅｒ ","7440-50-8"):
            result=lookup(name)
            self.assertEqual(result["exact_cas"],["7440-50-8"])
            self.assertEqual(result["chemicals"][0]["name_zh"],"铜")
        self.assertCountEqual(lookup("synthetic blend")["exact_cas"],["1317-38-0","7440-50-8"])
        self.assertEqual(lookup("化铜")["exact_cas"],[])
        self.assertEqual([c["cas"] for c in lookup("化铜")["chemicals"]],["1317-38-0"])
        self.assertEqual(lookup("no such chemical"),{"exact_cas":[],"chemicals":[]})

    def test_dictionary_preview_and_alias_results_are_bounded(self):
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into alias(term,cas) values(?,?)",
                           [(f"unique LEAD test alias {index:02}", CAS) for index in range(40)])
            result = list_chemicals(db, "lead", limit=1)
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["cas"], CAS)
            self.assertEqual(len(result[0]["aliases"]), 24)
            self.assertEqual(list_chemicals(db, "test alias 39")[0]["aliases"][0], "unique LEAD test alias 39")
            self.assertEqual(len(list_chemicals(db, "", limit=1)), 1)

    def test_exact_dictionary_names_and_aliases_outrank_more_than_fifty_derivatives(self):
        derivatives = [(f"9000{index:03}-00-0", f"aaa caffeine derivative {index:03}")
                       for index in range(70)]
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into chemical values(?,?)", derivatives + [
                ("58-08-2", "caffeine [CAS 58-08-2]"),
                ("74-82-8", "zzz alias-only specimen"),
                ("64-17-5", "aaa direct name specimen"),
                ("50-00-0", "Caffeine [CAS 67-64-1]"),
            ])
            db.execute("insert into alias(term,cas) values(?,?)", ("Caffeine", "74-82-8"))
            self.assertEqual([row["cas"] for row in list_chemicals(db, "CaFfEiNe", limit=1)], ["58-08-2"])
            results = list_chemicals(db, "CaFfEiNe")
            self.assertEqual(len(results), 50)
            self.assertEqual([row["cas"] for row in results[:2]], ["58-08-2", "74-82-8"])
            db.execute("update chemical set name=? where cas=?", ("CAFFEINE", "64-17-5"))
            self.assertEqual([row["cas"] for row in list_chemicals(db, "caffeine")[:3]],
                             ["64-17-5", "58-08-2", "74-82-8"])

    def test_large_catalog_is_joined_in_batches_without_per_material_queries(self):
        catalog = []
        for index in range(501):
            stem = str(10000 + index) + "00"
            check = sum(i * int(digit) for i, digit in enumerate(reversed(stem), 1)) % 10
            cas = stem[:-2] + "-00-" + str(check)
            catalog.append((cas, "合成批量物质 " + str(index)))
        with closing(connect(self.database)) as db, db:
            db.executemany("insert into chemical values(?,?)", catalog)
            db.executemany("insert into composition values(?,?,?,?)",
                           [(MATERIAL, 1, cas, 1) for cas, _ in catalog])
            db.executemany("insert into chemical values(?,?)",
                           [(f"9000{index:04}-00-0", f"未用于组成的批量物质 {index}") for index in range(1000)])

            class CountingDB:
                def __init__(self, source):
                    self.source, self.queries = source, 0

                def execute(self, sql, parameters=()):
                    self.queries += 1
                    result = self.source.execute(sql, parameters)
                    if self.queries == 1:
                        candidates = list(result)
                        self.candidate_rows = len(candidates)
                        return candidates
                    return result

            counted = CountingDB(db)
            found = impact(counted, "批量物质")
            self.assertEqual(len(found), 501)
            self.assertLess(counted.candidate_rows, 510)
            self.assertEqual(counted.queries, 3)
            preview = impact(db,"批量物质",preview=True)
            self.assertEqual(len(preview["records"]),500)
            self.assertTrue(preview["more"])
            self.assertEqual(impact(db,"批量物质",export=True),found)
            with patch("delivery.IMPACT_EXPORT_ROWS",500):
                with self.assertRaisesRegex(ValueError,"超过 500 行"):
                    impact(db,"批量物质",export=True)
