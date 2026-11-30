"""Validate published customer workbooks without changing or executing the file."""
import base64
import hashlib
import io
import re
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

from template_preview import MAX_BYTES, check_archive

HUAWEI_BLANK = Path(__file__).parent / "references" / "customer-huawei-mcd-v3.9-blank.xls"
WORKBOOK_MIME = {"xls":"application/vnd.ms-excel",
                 "xlsx":"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def inspect_workbook(raw, extension):
    if extension == "xlsx":
        from openpyxl import load_workbook
        check_archive(raw)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = [n.lower() for n in archive.namelist()]
            if "xl/workbook.xml" not in names or archive.testzip() is not None:
                raise ValueError("工作簿无效")
            if any(n.startswith(("xl/macrosheets/", "xl/activex/", "xl/embeddings/")) for n in names):
                raise ValueError("请使用不含宏、活动控件或嵌入对象的空白 Excel。")
            if b"spreadsheetml.sheet.main+xml" not in archive.read("[Content_Types].xml"):
                raise ValueError("请上传标准 .xlsx 工作簿。")
        book = load_workbook(io.BytesIO(raw), read_only=True, keep_links=False)
        try:
            if not any(s.sheet_state == "visible" for s in book.worksheets):
                raise ValueError("工作簿没有可见的工作表。")
        finally:
            book.close()
        return

    import xlrd
    from xlrd.compdoc import CompDoc
    compound = CompDoc(raw, logfile=io.StringIO())
    active = {"_vba_project_cur", "vba", "macros", "objectpool", "ctls", "ole10native"}
    if any(d.etype in (1,2) and d.name.lstrip("\x01").casefold() in active for d in compound.dirlist):
        raise ValueError("请使用不含宏、活动控件或嵌入对象的空白 Excel。")
    workbook = compound.get_named_stream("Workbook") or compound.get_named_stream("Book")
    if not workbook or len(workbook)<8 or workbook[:2] != b"\x09\x08":
        raise ValueError("请上传标准 Excel 97–2003 工作簿。")
    position = 0
    while position+4 <= len(workbook):
        code,length = struct.unpack_from("<HH",workbook,position)
        position += 4
        if position+length > len(workbook):
            raise ValueError("工作簿记录不完整。")
        if code == 0x85 and length >= 6 and workbook[position+5] in (1,6):
            raise ValueError("请使用不含宏的空白 Excel。")
        if code == 0x0A:
            break
        position += length
    book = xlrd.open_workbook(file_contents=raw, on_demand=True, logfile=io.StringIO())
    try:
        if not any(book.sheet_by_index(i).visibility == 0 for i in range(book.nsheets)):
            raise ValueError("工作簿没有可见的工作表。")
    finally:
        book.release_resources()


def checked_original(data,customer):
    from core import Problem, require
    require(isinstance(data,dict) and data.get("confirmed_blank") is True,
            "请确认所选文件是可供员工下载的客户空白原模板。")
    filename = data.get("filename")
    require(isinstance(filename,str) and len(filename) <= 220 and filename == filename.strip()
            and not re.search(r'[\x00-\x1f\x7f<>:"/\\|?*]',filename), "空白原模板文件名无效。")
    extension = Path(filename).suffix.lower().lstrip(".")
    require(extension in WORKBOOK_MIME, "请上传 .xls 或 .xlsx 空白原模板。")
    encoded = data.get("data")
    require(isinstance(encoded,str) and 0<len(encoded)<=4*((MAX_BYTES+2)//3), "空白原模板最多 4 MB。")
    try:
        raw = base64.b64decode(encoded,validate=True)
    except ValueError:
        raise Problem("空白原模板编码无效。") from None
    magic = b"PK\x03\x04" if extension=="xlsx" else bytes.fromhex("d0cf11e0a1b11ae1")
    require(raw.startswith(magic) and len(raw)<=MAX_BYTES, "文件内容与 Excel 扩展名不符，或文件超过 4 MB。")
    known_copy = (customer=="华为" and extension=="xls" and HUAWEI_BLANK.is_file()
                  and HUAWEI_BLANK.read_bytes()==raw)
    if not known_copy:
        try:
            proc=subprocess.run([sys.executable,__file__,extension],input=raw,capture_output=True,timeout=12)
        except (OSError, subprocess.TimeoutExpired):
            raise Problem("空白原模板未能在限定时间内完成验证。") from None
        require(proc.returncode==0,proc.stdout.decode("utf-8",errors="replace")[:160] or "无法读取空白原模板。")
    return filename,hashlib.sha256(raw).hexdigest(),raw


if __name__=="__main__":
    if sys.platform!="win32":
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(512*1024*1024,512*1024*1024))
        resource.setrlimit(resource.RLIMIT_CPU,(7,7))
    try:
        inspect_workbook(sys.stdin.buffer.read(MAX_BYTES+1),sys.argv[1])
    except Exception as error:
        message=str(error)
        if not message.startswith(("请", "工作簿", "此工作簿")):
            message="无法读取空白原模板，请检查文件格式、加密状态和文件完整性。"
        sys.stdout.buffer.write(message.encode("utf-8"))
        sys.exit(1)
