"""Read a customer workbook's header on the workbench. Nothing is stored by the preview."""
import base64
import binascii
import io
import json
import subprocess
import sys
import unicodedata
import zipfile

MAX_BYTES = 4 * 1024 * 1024
MAX_ROWS, MAX_COLUMNS = 40, 120
FIELD_TITLES = {
    'item': ('物料编码','物料编号','料号','物料号','Item Number','Part Number'),
    'description': ('物料描述','物料名称','Item Description','Part Description'),
    'project': ('项目','项目名称','Project Name'), 'bom': ('BOM','BOM编号'),
    'customer': ('客户','客户名称','Customer Name'), 'version': ('客户模板版本','模板版本'),
    'verdict': ('环保结论','环保判定结果','认证结论'), 'material': ('材料编码','均质材料编码'),
    'name': ('材料名称','均质名称','均质材料名称'), 'supplier': ('填报供应商','供货供应商'),
    'model': ('材料型号','均质材料型号'), 'maker': ('材料自身供应商','原材料厂家'),
    'material_revision': ('材料修订','均质修订'), 'grams': ('总重（g）','总重(g)','总重量(g)'),
    'quantity': ('材料数量',),'weight': ('材料单重',),'unit': ('重量单位',),
    'cas': ('CAS号','CAS No.','CAS Number','CAS RN'), 'composition': ('物质成分及含量（ppm）',),
    'test_values': ('实测物质及数值（ppm）',), 'report': ('测试报告编号','RoHS报告编号'),
    'msds': ('成分报告编号','MSDS报告编号','SDS报告编号','依据 MSDS 编号'),'surveys': ('符合性调查',),
    'pfas_survey': ('是否已登记 PFAS 调查','PFAS 调查登记状态')
}

def normalized(text):
    return ''.join(unicodedata.normalize('NFKC', text).casefold().split())

ALIASES = {normalized(label):field for field,labels in FIELD_TITLES.items() for label in (*labels,field)}

def check_archive(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        parts=archive.infolist()
        if len(parts)>500 or sum(p.file_size for p in parts)>16*1024*1024 or any(p.file_size>8*1024*1024 for p in parts):
            raise ValueError('工作簿解压后过大，请另存仅含表头的样表。')
        if len({p.filename for p in parts})!=len(parts) or any(p.flag_bits&1 for p in parts):
            raise ValueError('请使用未加密的标准 .xlsx 文件。')
        for part in parts:
            name=part.filename.lower()
            if 'vbaproject' in name:
                raise ValueError('请另存为不含宏的 .xlsx 样表。')
            if name.endswith(('.xml','.rels')):
                xml=archive.read(part).replace(b'\0',b'').upper()
                if b'<!DOCTYPE' in xml or b'<!ENTITY' in xml:
                    raise ValueError('此工作簿的 XML 格式不受支持。')
                if name=='[content_types].xml' and b'MACROENABLED' in xml:
                    raise ValueError('请另存为不含宏的 .xlsx 样表。')

def read_header(raw,sheet,row_number):
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter
    check_archive(raw)
    book=load_workbook(io.BytesIO(raw),read_only=True,keep_links=False,data_only=False)
    try:
        sheets=[s.title for s in book.worksheets if s.sheet_state=='visible']
        if not sheets or len(sheets)>48 or (sheet and sheet not in sheets):
            raise ValueError('请选用可见工作表，工作簿最多支持 48 张可见表。')
        ws=book[sheet or sheets[0]]
        result={'sheets':sheets,'sheet':ws.title,'row':None,'columns':[]}
        ws.reset_dimensions()
        best=(0,0)
        for idx,cells in enumerate(ws.iter_rows(min_row=row_number or 1,max_row=row_number or MAX_ROWS,
                                                max_col=MAX_COLUMNS),row_number or 1):
            columns=[]
            for col,cell in enumerate(cells,1):
                if cell.data_type not in ('s','inlineStr') or not isinstance(cell.value,str):
                    continue
                title=cell.value.strip()
                if not title or len(title)>140 or any(ord(c)<32 and c not in '\r\n\t' for c in title):
                    continue
                columns.append({'column':get_column_letter(col),'title':title,'field':ALIASES.get(normalized(title),'')})
            hits=sum(bool(c['field']) for c in columns)
            rank=(hits,len(columns))
            if row_number or hits and rank>best:
                best=rank
                result.update(row=idx,columns=columns)
        return result
    finally: book.close()

def preview(data):
    from core import Problem,require
    filename=data.get('filename')
    require(isinstance(filename,str) and filename.lower().endswith('.xlsx'),'请选择 .xlsx 客户样表。')
    encoded=data.get('data')
    require(isinstance(encoded,str) and 0<len(encoded)<=4*((MAX_BYTES+2)//3),'请选择不超过 4 MB 的 .xlsx 样表。')
    try: raw=base64.b64decode(encoded,validate=True)
    except (ValueError,binascii.Error): raise Problem('工作簿编码无效') from None
    require(len(raw)<=MAX_BYTES and raw.startswith(b'PK\x03\x04'),'请使用标准 .xlsx 工作簿。')
    sheet=data.get('sheet','')
    row=data.get('row')
    require(isinstance(sheet,str) and len(sheet)<=31 and '\0' not in sheet,'工作表无效')
    require(row is None or type(row) is int and 1<=row<=MAX_ROWS,'请选择第 1 至 40 行表头')
    try:
        p=subprocess.run([sys.executable,__file__,sheet,str(row or 0)],input=raw,capture_output=True,timeout=10)
        require(p.returncode==0,'工作簿无法读取，请另存仅含表头的 .xlsx 样表。')
        result=json.loads(p.stdout)
    except (OSError,subprocess.TimeoutExpired,ValueError):
        raise Problem('无法在时间限制内读取样表，请精简工作簿后重试。') from None
    if 'error' in result: raise Problem(result['error'])
    return result

def parse_components(raw):
    from openpyxl import load_workbook
    check_archive(raw)
    book=load_workbook(io.BytesIO(raw),read_only=True,keep_links=False,data_only=False)
    try:
        ws=next((s for s in book.worksheets if s.sheet_state=="visible"),None)
        if ws is None: raise ValueError("请使用可见的成分模板工作表")
        ws.reset_dimensions()
        records=[]
        for index,row in enumerate(ws.iter_rows(max_col=4)):
            if index==0:
                if [str(c.value or "").strip() for c in row[:2]]!=["CAS No.","质量百分比（%）"]:
                    raise ValueError("请使用系统下载的成分模板，保留第一行表头")
                continue
            if not any(c.value is not None for c in row): continue
            if index>2000: raise ValueError("请一次导入不超过 2000 条成分")
            if any(c.data_type=="f" for c in row): raise ValueError("请粘贴为数值后导入，成分模板不接受公式")
            cas,percent,remark,name=[c.value if c.value is not None else "" for c in row]
            if isinstance(percent,(int,float)) and "%" in (getattr(row[1],"number_format","") or ""):
                from decimal import Decimal
                percent=Decimal(str(percent))*100
            record=dict(cas=str(cas).strip(),percent=str(percent).strip().rstrip("%"),remark=str(remark).strip())
            if record["cas"]=="/" and str(name).strip():
                record["name"]=str(name).strip()
            records.append(record)
        return records
    finally: book.close()


def component_rows(d):
    from core import require
    raw=d.get("data")
    require(isinstance(raw,str) and len(raw)<=4*((MAX_BYTES+2)//3),"请使用不超过 4 MB 的成分模板")
    try:
        encoded=base64.b64decode(raw,validate=True)
        require(len(encoded)<=MAX_BYTES and encoded.startswith(b"PK"),"请使用标准 .xlsx 文件")
        p=subprocess.run([sys.executable,__file__,"--components"],input=encoded,capture_output=True,timeout=12)
        result=json.loads(p.stdout)
    except (OSError,subprocess.TimeoutExpired,ValueError):
        raise ValueError("成分模板无法读取，请检查文件格式") from None
    if isinstance(result,dict): raise ValueError(result.get("error","无法读取成分表"))
    return result


if __name__=='__main__':
    if sys.platform!='win32':
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(512*1024*1024,512*1024*1024))
        resource.setrlimit(resource.RLIMIT_CPU,(7,7))
    try:
        original=sys.stdin.buffer.read(MAX_BYTES+1)
        output=parse_components(original) if sys.argv[1]=="--components" else read_header(original,sys.argv[1],int(sys.argv[2]))
    except ValueError as exc:
        text=str(exc)
        output={'error':text if text.startswith(('工作簿','请','此工作簿')) else '无法读取表头，请使用有效的 .xlsx 工作簿。'}
    print(json.dumps(output))
