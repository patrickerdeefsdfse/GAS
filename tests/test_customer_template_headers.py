import base64
from contextlib import closing
import io
import zipfile

from openpyxl import Workbook

from core import connect
from template_preview import FIELD_TITLES
from test_workflows import WorkbenchCase
from workflow import MAPPING

URL='/api/templates/preview-headers'

def workbook():
    book=Workbook()
    book.active.title='封面'
    book.active.append(['示范客户'])
    sheet=book.create_sheet('交付清单')
    sheet.append(['客户交付清单'])
    sheet.append(['物料编号','CAS No.','自定义标题','环保结论','=1+1'])
    sheet.append(['示例内容不返回','50-00-0',None,None,None])
    hidden=book.create_sheet('隐藏');hidden.sheet_state='hidden'
    stream=io.BytesIO();book.save(stream);book.close()
    return stream.getvalue()

def payload(raw):
    return {'filename':'客户样表.xlsx','data':base64.b64encode(raw).decode()}

class CustomerTemplateHeaders(WorkbenchCase):
    def test_preview_and_explicit_publication(self):
        self.assertEqual(set(FIELD_TITLES),MAPPING)
        data=payload(workbook())
        cover=self.post(URL,data).get_json()
        self.assertEqual(cover['sheets'],['封面','交付清单'])
        self.assertEqual(cover['columns'],[])
        result=self.post(URL,{**data,'sheet':'交付清单'}).get_json()
        self.assertEqual(result['row'],2)
        self.assertEqual([c['field'] for c in result['columns']],['item','cas','','verdict'])
        self.assertNotIn('示例内容不返回',str(result))
        self.assertEqual([c['field'] for c in self.post(URL,{**data,'row':1}).get_json()['columns']],[''])
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("select count(*) from template").fetchone()[0],0)
        mapping={'物料编号':'item','CAS No.':'cas','自定义标题':'name','环保结论':'verdict'}
        self.act('template',{'customer':'演练客户','version':'A','mapping':mapping,'surveys':[]})
        record=self.get('/api/overview').get_json()['templates'][0]
        import json
        self.assertEqual(json.loads(record['mapping']),mapping)
        self.post(URL,{**data,'sheet':'隐藏'},status=400)
        self.post(URL,{**data,'row':900},status=400)

    def test_permissions_and_workbook_limits(self):
        data=payload(workbook())
        self.post(URL,data,'vendor',403)
        self.post(URL,data,'erp',403)
        self.post(URL,{**data,'filename':'客户样表.xlsm'},status=400)
        self.post(URL,payload(b'not a workbook'),status=400)
        stream=io.BytesIO(workbook())
        with zipfile.ZipFile(stream,'a',compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr('xl/vbaProject.bin',b'synthetic')
        self.post(URL,payload(stream.getvalue()),status=400)
