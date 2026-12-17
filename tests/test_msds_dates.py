"""SDS document-control dates are independent from the analysis and expiry dates."""
import unittest
from datetime import date, timedelta

from msds_dates import read_dates
from report_vision import validated_response, _merge_drafts
from supplier_draft import extract_draft
from test_supplier_draft import MSDS, text_pdf


class SDSDates(unittest.TestCase):
    def test_current_effective_date_wins_in_control_block(self):
        for label, value in [
            ("生 效 日 期", "２０２３ 年 ０４ 月 １８ 日"),
            ("有效期自", "2023-4-18"),
            ("Effective date", "2023/04/18."),
            ("Valid from", "Apr. 18, 2023"),
            ("Date effective", "18-Apr-2023"),
        ]:
            with self.subTest(label=label):
                pages=[(1,"","Issue Date: 2022/03/31\nRevision Date: 2023-04-17"),
                       (2,"",f"{label}：{value}\nPrevious  Issue date: 2021-01-01")]
                result=read_dates(pages)
                self.assertEqual(list(result),["issued"])
                self.assertEqual(result["issued"]["value"],"2023-04-18")
                self.assertEqual(result["issued"]["page"],2)

    def test_document_labels_numeric_dates_and_multiline(self):
        for line in ("发行日期：2023年4月18日","簽發日期 2023.04.18","Date of issuance: 18/04/2023",
                     "Date issued: 04/18/2023","Issue date 2023-04-18","发布日期：\n2023/4/18",
                     "Date of issue: 2023 / 04 / 18","Version 1.1  Issue Date : 2023-04-18"):
            with self.subTest(line=line):
                self.assertEqual(read_dates([(3,"",line)])["issued"]["value"],"2023-04-18")

    def test_other_dates_never_auto_fill(self):
        for line in ("Print date: 2023-04-18","Expiry date: 2023-04-18","Date: 2023-04-18",
                     "Initial issue date: 2023-04-18","前次签发日期：2023-04-18","Original  issue date: 2023-04-18",
                     "Date of previous issue: 2023-04-18","Test Date: 2023-04-18","生效日期：2023-02-30",
                     "Issue date 03/04/2023","Issue date: 2023-04-18.123",
                     f"生效日期：{date.today()+timedelta(days=2)}"):
            with self.subTest(line=line):
                result=read_dates([(1,"",line)])
                self.assertNotIn("issued",result)
                self.assertNotIn("date_candidate",result)

    def test_prepared_and_revised_require_user_confirmation_in_both_readers(self):
        for label, basis in (("修订版日期","revision"),("制表日期","preparation"),
                             ("编写日期","preparation"),("REVISE DATE","revision"),
                             ("Date Form Completed","preparation")):
            with self.subTest(label=label):
                raw="2023/4/18"
                local=read_dates([(2,"",f"{label}：{raw}")])
                _,model=validated_response({"fields":{"issued_label":label,"issued":raw}},"MSDS",2)
                for result in (local,model):
                    self.assertEqual(list(result),["date_candidate"])
                    self.assertEqual(result["date_candidate"]["value"],"2023-04-18")
                    self.assertEqual(result["date_candidate"]["basis"],basis)
                    self.assertEqual(result["date_candidate"]["label"],label)
        fields=read_dates([(5,"","· 修定日期    REVISE DATE  ·  2023 年 4 月 18 日, 18 APR, 2023")])
        self.assertEqual(fields["date_candidate"]["value"],"2023-04-18")

    def test_conflict_does_not_become_an_issue_date_on_single_page_reread(self):
        local=read_dates([(1,"","Issue date 2021-11-01"),(2,"","Issue date 2022-04-05")])
        self.assertEqual(local,{"msds_date_conflict":True})
        _,fields=validated_response({"rows":[],"fields":{"issued_label":"Issue date","issued":"2021-11-01"}},"MSDS",1)
        self.assertEqual(fields["issued"]["value"],"2021-11-01")
        merged,_=_merge_drafts({**local,"records":[],"fields":{}},[{"records":[],"fields":fields}],"MSDS")
        self.assertNotIn("issued",merged["fields"])

    def test_actual_pdf_worker_and_scope(self):
        source=text_pdf(["Issue date 2023-01-12","Effective date: 2023-02-28. Print date: 2024-09-01.",*MSDS])
        result=extract_draft(source,"MSDS")
        self.assertEqual(result["fields"]["issued"]["value"],"2023-02-28")
        self.assertTrue(result["records"])
        generic=text_pdf(["Date: 2023-01-12",*MSDS])
        self.assertNotIn("issued",extract_draft(generic,"MSDS")["fields"])
        self.assertEqual(extract_draft(generic,"TEST")["fields"]["issued"]["value"],"2023-01-12")
