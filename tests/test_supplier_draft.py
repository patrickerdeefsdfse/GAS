"""Supplier text-layer previews, sample selection, and frozen evidence provenance."""
import base64
from contextlib import closing
from datetime import date
from io import BytesIO
import subprocess
from unittest.mock import patch

from pypdf import PdfReader, PdfWriter
from pypdf.constants import UserAccessPermissions
from pypdf.generic import NameObject,DecodedStreamObject,DictionaryObject
from core import connect,one
from supplier_draft import report_fields,rohs_draft
from test_workflows import WorkbenchCase,MATERIAL


def text_pdf(lines):
    pdf=PdfWriter()
    page=pdf.add_blank_page(width=600,height=800)
    font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),
                           NameObject('/BaseFont'):NameObject('/Courier')})
    page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):pdf._add_object(font)})})
    stream=DecodedStreamObject()
    text='BT /F1 9 Tf 12 TL 14 740 Td\n'
    for line in lines:
        line=line.replace('\\','\\\\').replace('(','\\(').replace(')','\\)')
        text+=f'({line}) Tj T*\n'
    stream.set_data((text+'ET').encode('ascii'))
    page[NameObject('/Contents')]=pdf._add_object(stream)
    out=BytesIO()
    pdf.write(out)
    return out.getvalue()


HEAD="Test Item(s)                   Limit  Unit(s)  MDL  A1   A2"
VALUES="Lead (Pb)                      1000   mg/kg    2    300  12"
MSDS=["3. Composition / information on ingredients","Chemical name      CAS number     Content (%)",
      "Lead               7439-92-1      10% - 20%","4. First aid measures"]


class DraftTests(WorkbenchCase):
    endpoint='/api/supplier/report-draft'

    def test_chromium_negative_retains_sample_and_original_in_text_and_vision(self):
        from report_vision import validate_rows
        inline=rohs_draft([(1,"Cr6+: Negative\nPb: Negative","")])
        self.assertEqual([(r["key"],r["value"]) for r in inline["records"]],[("Cr6+","Negative")])
        layout="\n".join([HEAD,"Hexavalent Chromium (Cr(VI))   -   ug/cm2   -   Negative   0.1",
                          "Lead (Pb)   -   ppm   2   ND   Negative"])
        rows=rohs_draft([(2,layout,layout)])["records"]
        self.assertEqual([(r["key"],r["sample"],r["value"]) for r in rows],
                         [("Cr6+","A1","Negative"),("Cr6+","A2",0.1),("Pb","A1","ND"),("Pb","A2",None)])
        self.assertEqual((rows[0]["raw"],rows[0]["unit"],rows[0]["page"]),("Negative","µg/cm²",2))
        table={"headers":["Test Item(s)","Result"],"rows":[["Chromium(VI)","Negative"],["Lead (Pb)","Negative"],
                                                           ["Lead (Pb)","52"],["Chromium(III)","Negative"]]}
        row,=validate_rows({"test_tables":[table]},"TEST",3,whole_report=True)
        self.assertEqual((row["key"],row["value"],row["unit"],row["raw"],row["page"]),("Cr6+","Negative","","Negative",3))

    def test_empty_text_and_pdf_permission_are_distinguished(self):
        for protected in (False,True):
            pdf=PdfWriter()
            if protected:
                pdf.append(PdfReader(BytesIO(text_pdf(MSDS))))
                pdf.encrypt("",owner_password="synthetic-owner",permissions_flag=UserAccessPermissions.PRINT)
            else:
                pdf.add_blank_page(width=600,height=800)
            out=BytesIO()
            pdf.write(out)
            payload={"kind":"MSDS","data":base64.b64encode(out.getvalue()).decode()}
            result=self.post(self.endpoint,payload,"vendor").get_json()
            self.assertEqual(result["read_status"],"TEXT_RESTRICTED" if protected else "NO_TEXT_LAYER")
            self.assertFalse(result["records"])
            self.assertTrue(result["warning"])

    def test_ownership_and_ranges_from_unsaved_and_archived_pdf(self):
        self.setup_material()
        data=base64.b64encode(text_pdf(MSDS)).decode()
        result=self.post(self.endpoint,dict(kind='MSDS',data=data),'vendor').json
        record=result['records'][0]
        self.assertEqual((record['cas'],record['content'],record['page']),('7439-92-1','10% - 20%',1))
        self.assertEqual(result['chemicals'][0]['cas'],record['cas'])
        self.assertEqual(self.post(self.endpoint,dict(kind='MSDS',data=data),'review').json['records'],result['records'])
        self.post(self.endpoint,dict(kind='MSDS',data=data),'erp',403)
        self.post(self.endpoint,dict(kind='MSDS',data='QUJD'),'vendor',400)
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,'select count(*) as n from evidence')['n'],0)
        document=dict(material=MATERIAL,kind='MSDS',number='draft-test',filename='msds.pdf',data=data,issued=date.today().isoformat())
        rid=self.act('evidence',document,'vendor')['id']
        self.post(self.endpoint,dict(kind='MSDS',evidence_id=rid),'other',404)
        self.assertEqual(self.post(self.endpoint,dict(kind='MSDS',evidence_id=rid),'vendor').json['records'],result['records'])
        self.assertEqual(self.post(self.endpoint,dict(kind='MSDS',evidence_id=rid),'review').json['records'],result['records'])

    def test_sample_column_roundtrip_and_wrong_sample_rejection(self):
        self.setup_material()
        data=base64.b64encode(text_pdf([HEAD,VALUES])).decode()
        result=self.post(self.endpoint,dict(kind='TEST',data=data),'vendor').json
        self.assertEqual(result['samples'],['A1','A2'])
        self.assertEqual([(r['sample'],r['value'],r['unit'],r['page']) for r in result['records']],
                         [('A1',300,'mg/kg',1),('A2',12,'mg/kg',1)])
        document=dict(material=MATERIAL,kind='TEST',number='multi',filename='rohs.pdf',data=data,
                      issued=date.today().isoformat(),values={'Pb':12})
        self.act('evidence',document,'vendor',400)
        self.act('evidence',{**document,'sample':'A3'},'vendor',400)
        self.assertEqual(self.post(self.endpoint,dict(kind='TEST',data=data),'review').json['samples'],['A1','A2'])
        self.act('evidence',document,'review',400)
        item=self.act('evidence',{**document,'sample':'A2'},'review')['id']
        self.assertEqual(self.act('evidence',{**document,'sample':'A2'},'vendor')['id'],item)
        self.act('evidence',{**document,'sample':'A1'},'vendor',400)
        self.assertEqual(self.post(self.endpoint,dict(kind='TEST',evidence_id=item),'vendor').json['selected_sample'],'A2')

    def test_blank_incompatible_units_and_conflicts_stay_manual(self):
        data=base64.b64encode(text_pdf([])).decode()
        out=self.post(self.endpoint,dict(kind='TEST',data=data),'vendor').json
        self.assertFalse(out['records'])
        self.assertTrue(out['warning'])
        layout='\n'.join([HEAD,VALUES,VALUES.replace('300','500'),"Cadmium (Cd)  1000  ug/cm2  0.1  ND  0.1"])
        read=rohs_draft([(1,layout,layout)])
        conflicted=[r for r in read['records'] if r['key']=='Pb' and r['sample']=='A1']
        self.assertTrue(conflicted and all(r['value'] is None and r['issue'] for r in conflicted))
        self.assertTrue(all(r['value'] is None for r in read['records'] if r['key']=='Cd'))

    def test_sgs_blank_cells_keep_their_sample_positions(self):
        def line(label,limit,unit,mdl,*readings):
            return f"{label:<28}{limit:<9}{unit:<10}{mdl:<9}"+"".join(f"{value:<14}" for value in readings)

        table=[
            line("Test Item(s)","Limit","Unit(s)","MDL","A1","A2","A3"),
            line("Lead (Pb)","1000","mg/kg","2","19","ND",""),
            line("Mercury (Hg)","1000","mg/kg","2","","3","11"),
            line("Cadmium (Cd)","100","mg/kg","2","8","","14"),
            line("Dibutyl phthalate (DBP)","1000","mg/kg","2","","",""),
            line("Diisobutyl phthalate (DIBP)","1000","mg/kg","2")+"       99",
            line("Butyl benzyl phthalate (BBP)","1000","mg/kg","","","","99"),
        ]
        layout="\n".join(table)
        draft=rohs_draft([(1,layout,layout)])
        self.assertEqual(draft["samples"],["A1","A2","A3"])
        by_sample={(r["key"],r["sample"]):(r["raw"],r["value"]) for r in draft["records"]}
        self.assertEqual(by_sample,{
            ("Pb","A1"):("19",19), ("Pb","A2"):("ND","ND"), ("Pb","A3"):(None,None),
            ("Hg","A1"):(None,None), ("Hg","A2"):("3",3), ("Hg","A3"):("11",11),
            ("Cd","A1"):("8",8), ("Cd","A2"):(None,None), ("Cd","A3"):("14",14),
            ("DBP","A1"):(None,None), ("DBP","A2"):(None,None), ("DBP","A3"):(None,None),
        })
        self.assertTrue(all("结果栏为空" in r["issue"] for r in draft["records"] if r["raw"] is None))

    def test_cti_area_result_and_group_headings_explain_items_requiring_review(self):
        heading="Tested Item(s)                  Result    MDL          Limit"
        layout="\n".join([heading," "*heading.index("Result")+"003",
                          "Lead (Pb)                       4 mg/kg   2 mg/kg      1000 mg/kg",
                          "Hexavalent Chromium (Cr(VI))    N.D.      0.1   μg/cm²   1000 mg/kg",
                          "Polybrominated Biphenyls (PBBs)",
                          "Monobromobiphenyl               N.D.      2 mg/kg",
                          "Polybrominated Diphenyl Ethers (PBDEs)",
                          "Monobromodiphenyl ether         N.D.      2 mg/kg"])
        draft=rohs_draft([(3,layout,layout)])
        self.assertEqual(draft["samples"],["003"])
        records={row["key"]:row for row in draft["records"]}
        self.assertEqual(records["Pb"]["value"],4)
        self.assertEqual(set(records),{"Pb","Cr6+","PBB","PBDE"})
        for key in ("PBB","PBDE"):
            self.assertIsNone(records[key]["value"])
            self.assertEqual(records[key]["page"],3)
        self.assertEqual((records["Cr6+"]["value"],records["Cr6+"]["unit"],records["Cr6+"]["page"]),("ND","µg/cm²",3))
        missing_prefix=rohs_draft([(3,layout,layout.replace("μg/cm²","g/cm²"))])
        uncertain=next(row for row in missing_prefix["records"] if row["key"]=="Cr6+")
        self.assertIsNone(uncertain["value"])
        self.assertIn("面积计量",uncertain["issue"])
        self.assertIn("组别总值",records["PBB"]["issue"])
        self.assertIn("核对",draft["warning"])

        later=layout+"\nPolybrominated Biphenyls (PBBs)  N.D.      2 mg/kg      1000 mg/kg"
        group=[row for row in rohs_draft([(3,later,later)])["records"] if row["key"]=="PBB"]
        self.assertEqual([r["value"] for r in group],["ND"])

    def test_unambiguous_labeled_metadata_and_sgs_without_limit(self):
        dates="Revision Date: 2023-06-07\nEffective Date: 8 NOV, 2021"
        self.assertEqual(report_fields([(1,"",dates)])["issued"]["value"],"2021-11-08")
        self.assertEqual(report_fields([(1,"","Date: 31-Jul-2024")])["issued"]["value"],"2024-07-31")
        layout="Test Item(s)    Unit(s)  MDL    A1\nLead (Pb)    mg/kg  2   9"
        self.assertEqual(rohs_draft([(3,layout,layout)])['records'][0]['value'],9)
        page1="Report No.: DEMO-2024-R7\nDate of Issue: 2024/03/05\nSample Received: 2024/02/23\nValid until: 2025-03-05"
        page2="Test Report       No.: DEMO-2024-R7\nTest Date: 2024/03/04"
        self.assertEqual(report_fields([(2,'',page2)])['number']['value'],'DEMO-2024-R7')
        self.assertEqual(report_fields([(1,'',page1),(2,'',page2)]),{
            'number':dict(value='DEMO-2024-R7',page=1,raw='DEMO-2024-R7'),
            'issued':dict(value='2024-03-05',page=1,raw='2024/03/05'),
            'expires':dict(value='2025-03-05',page=1,raw='2025-03-05')})
        conflicting="报告编号: DEMO-2024-R8\n生效日期: 2024-03-06"
        self.assertEqual(report_fields([(1,'',page1),(2,'',conflicting)]),{'expires':dict(value='2025-03-05',page=1,raw='2025-03-05')})
        historic="Previous  Issue date: 2023/01/01\nOriginal Report No.: OLD-7011\nReport No.: ABC12 - 77"
        self.assertEqual(report_fields([(1,'',historic)]),{})

    def test_signed_rohs_covers_keep_issuer_and_date_separate_from_client_and_testing_period(self):
        sgs=("Test Report      No.:  SGS-SAMPLE-12        Date:     Apr 23, 2026     Page 1 of 7\n"
             "Client Name: Client Ltd.\nSample Receiving Date: Apr 10, 2026\nTesting Period: Apr 10, 2026 to Apr 13, 2026\n"
             "Signed for and on behalf of\nSGS-CSTC Standards Technical Services Co., Ltd. Guangzhou Branch\nSigned Name")
        cti=("Test Report\nReport No.    A225019999999    Page 1 of 7\nCompany Name    Client Inc.\n"
             "Sample Received Date    Mar. 11, 2025\nApproved by    Date    Mar. 14, 2025\nName\n"
             "Centre Testing International Test (Shanghai) Co., Ltd.     Local office address")
        private_font={i:0xF000+i for i in range(33,127)}
        for text,number,issued,issuer in [
                (sgs,"SGS-SAMPLE-12","2026-04-23","SGS-CSTC Standards Technical Services Co., Ltd. Guangzhou Branch"),
                (cti.translate(private_font),"A225019999999","2025-03-14","Centre Testing International Test (Shanghai) Co., Ltd.")]:
            fields=report_fields([(1,"",text)])
            self.assertEqual({k:v["value"] for k,v in fields.items()},dict(number=number,issued=issued,issuer=issuer))
            self.assertTrue(all(v["page"]==1 for v in fields.values()))
        self.assertFalse(report_fields([(1,"","Company Name    Client Inc.\nTesting Period    Mar. 14, 2025\n"
                                              "Centre Testing International Test (Shanghai) Co., Ltd.")]))

    def test_chinese_columns_keep_results_in_the_named_sample_and_report_unit(self):
        table="检测项目    限值     单位      方法检出限    A1    A2\n铅(Pb)       1000    mg/kg     2            17    N.D.\n六价铬        -       µg/cm²    0.10         0.18  ND"
        draft=rohs_draft([(2,table,table)])
        self.assertEqual({(r["key"],r["sample"]):(r["value"],r["unit"]) for r in draft["records"]},
                         {("Pb","A1"):(17,"mg/kg"),("Pb","A2"):("ND","mg/kg"),
                          ("Cr6+","A1"):(0.18,"µg/cm²"),("Cr6+","A2"):("ND","µg/cm²")})

    def test_pdf_validation_timeout_is_retryable_and_writes_no_original(self):
        self.setup_material()
        doc=dict(material=MATERIAL,kind='MSDS',number='busy',filename='material.pdf',
                 data=base64.b64encode(text_pdf(MSDS)).decode(),issued=date.today().isoformat())
        with patch('reports.subprocess.run',side_effect=subprocess.TimeoutExpired('pdf validation',6)):
            response=self.post('/api/action/evidence',doc,'vendor',503)
        self.assertEqual(response.headers['Retry-After'],'5')
        self.assertIn('重试',response.json['error'])
        with closing(connect(self.database)) as db:
            self.assertEqual(one(db,'select count(*) as n from evidence')['n'],0)
        self.assertTrue(self.act('evidence',doc,'vendor')['id'])

    def test_rejected_pdf_still_fails_closed_with_bounded_windows_timeout(self):
        from reports import validate_pdf
        rejected=subprocess.CompletedProcess([],1,stdout=b'')
        with patch('reports.sys.platform','win32'),patch('reports.subprocess.run',return_value=rejected) as validate:
            self.assertFalse(validate_pdf(b'%PDF-invalid'))
        self.assertEqual(validate.call_args.kwargs['timeout'],20)
