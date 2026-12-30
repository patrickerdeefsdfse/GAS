"""Employee supplier directory export. Only values shown on the management grid."""
from datetime import datetime, timedelta, timezone
from io import BytesIO
import re

from flask import send_file
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from core import require
from erp_catalog import page


HEADERS = (("供应商编码",19), ("供应商名称",39), ("活跃状态",21), ("最近登录",20),
           ("最近业务操作",20), ("地址",50), ("来源",15), ("同步时间",20),
           ("供应商状态",15), ("联系人",34), ("账号状态",15), ("联系方式确认日期",21))
STATES = {"missing":"未建账号","disabled":"账号已停用","pending_activation":"待激活",
          "activated_no_login":"已激活未登录","active_30d":"近 30 天活跃",
          "inactive_30d":"超过 30 天未活跃","zombie":"长期未活跃"}
BEIJING = timezone(timedelta(hours=8))
INVALID_XML = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _time(value):
    if value is None or value=="":
        return ""
    try:
        if isinstance(value,(int,float)):
            dt=datetime.fromtimestamp(value,timezone.utc)
        else:
            dt=datetime.fromisoformat(value.replace("Z","+00:00"))
            if len(value)==10:
                return dt.strftime("%y-%m-%d")
            if dt.tzinfo is None:
                dt=dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(BEIJING).strftime("%y-%m-%d %H:%M")
    except (ValueError,OverflowError,OSError):
        return str(value)


def _values(row):
    state=row["activity_status"]
    account="未创建" if state=="missing" else "已停用" if state=="disabled" else "已启用"
    return (row["code"],row["name"],STATES[state],_time(row["login"]) or "从未登录",
            _time(row["action_at"]),row["address"],row["source"],_time(row["synced_at"]),
            "有效" if row["active"] else "停用",row["contact_names"] or "未登记",account,
            _time(row["confirmed_on"]) or "待首次确认")


def _text(sheet, value):
    clean=INVALID_XML.sub("",str(value)) if value is not None else ""
    cell=WriteOnlyCell(sheet,value=clean if clean.strip() else "—")
    # Keep leading zeroes and formula-looking values as literal strings.
    cell.data_type="s"
    return cell


def export_supplier_directory(db, query):
    allowed={"q","active","contact","contact_state","account","activity","directory","columns",
             "login","login_from","login_to"}
    require(isinstance(query,dict) and query.keys()<=allowed and
            all(isinstance(v,str) and len(v)<=4096 and "\x00" not in v for v in query.values()),
            "供应商导出条件无效，请重新筛选")
    require(query.get("active","") in ("","1","0"),"供应商状态无效")
    # Older clients used directory=1. Preserve the full ERP roster but keep
    # internal fixtures out of unfiltered downloads regardless of client version.
    records=page(db,"suppliers",{**query,"directory":"management"},manage=True,export=True)
    book=Workbook(write_only=True)
    book.properties.creator="麦格米特"
    sheet=book.create_sheet("供应商管理")
    sheet.freeze_panes="C2"
    sheet.row_dimensions[1].height=26
    header=[]
    for column,(title,width) in enumerate(HEADERS,1):
        sheet.column_dimensions[get_column_letter(column)].width=width
        cell=_text(sheet,title)
        cell.fill=PatternFill("solid",fgColor="315B4C")
        cell.font=Font(bold=True,color="FFFFFF")
        cell.alignment=Alignment(vertical="center",horizontal="center")
        header.append(cell)
    sheet.append(header)
    count=0
    for count,row in enumerate(records,1):
        require(count<1048576,"超过工作表行数上限，请缩小筛选范围")
        sheet.append([_text(sheet,v) for v in _values(row)])
    sheet.auto_filter.ref=f"A1:{get_column_letter(len(HEADERS))}{count+1}"
    content=BytesIO()
    book.save(content)
    content.seek(0)
    response=send_file(content,as_attachment=True,download_name="supplier-directory.xlsx",
                       mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response.headers["X-Supplier-Count"]=str(count)
    return response
