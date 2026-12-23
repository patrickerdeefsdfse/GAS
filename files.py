"""Immutable report originals, addressed by SHA-256 and referenced from the database."""
import base64
import binascii
import hashlib
import os
import re
import tempfile
from pathlib import Path


REPORT_RETENTION_POLICY = "permanent"
MAX_REPORT_BYTES = 20 * 1024 * 1024
MAX_ROHS_PAGES = 128


def report_pdf_signature(data):
    if not isinstance(data,bytes):
        return False
    # PDF readers tolerate a short prefix. The parser still validates the original bytes.
    header=data[:1024].removeprefix(b"\xef\xbb\xbf")
    for line in re.split(rb"[\r\n]+",header):
        line=line.lstrip(b"\x00\t\f ")
        if line.startswith(b"%PDF-"):
            return re.match(rb"%PDF-\d\.\d",line) is not None
        if line and (not line.startswith(b"%") or len(line)>161):
            return False
    return False


def decode_report_pdf(encoded):
    if not isinstance(encoded,str) or not encoded:
        raise ValueError("请选择 PDF 原件")
    if len(encoded) > 4*((MAX_REPORT_BYTES+2)//3):
        raise ValueError("单份 PDF 原件最大 20 MB")
    try:
        data=base64.b64decode(encoded,validate=True)
    except (binascii.Error,ValueError):
        raise ValueError("PDF 附件编码无效，请重新选择原件") from None
    if len(data)>MAX_REPORT_BYTES:
        raise ValueError("单份 PDF 原件最大 20 MB")
    if not report_pdf_signature(data):
        raise ValueError("文件内容不是可识别的 PDF，请打开并另存为 PDF 后重新上传")
    return data


def retention_metadata():
    """Validity dates govern business use, never deletion of an uploaded original."""
    return {"retention_policy": REPORT_RETENTION_POLICY, "delete_after": None,
            "original_immutable": True, "expiry_deletes_original": False, "history_retained": True}


def attachment_root(db):
    configured = os.environ.get("ENV_ATTACHMENT_DIR")
    if configured:
        return Path(configured)
    if isinstance(db, __import__("sqlite3").Connection):
        database = db.execute("PRAGMA database_list").fetchone()[2]
        if database:
            return Path(database).resolve().parent / "attachments"
    raise ValueError("请配置 ENV_ATTACHMENT_DIR 附件存储目录")


def _sync_directory(directory):
    if hasattr(os, "O_DIRECTORY"):
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _read_original(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_REPORT_BYTES + 1)
    if len(data)>MAX_REPORT_BYTES:
        raise ValueError("报告原件大小超出归档上限，请联系管理员核实")
    return data


def store_file(db, data):
    if len(data)>MAX_REPORT_BYTES:
        raise ValueError("附件需为 20 MB 以内的 PDF")
    digest = hashlib.sha256(data).hexdigest()
    directory = attachment_root(db) / digest[:2]
    directory.mkdir(mode=0o750, parents=True, exist_ok=True)
    target = directory / (digest + ".pdf")
    if target.exists():
        if hashlib.sha256(_read_original(target)).hexdigest() != digest:
            raise ValueError("附件摘要校验失败")
        _sync_directory(directory)
        _sync_directory(directory.parent)
        return digest
    fd, temporary = tempfile.mkstemp(dir=directory, suffix=".pending")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # Publish a completed file without ever replacing a previously saved original.
        # A concurrent upload of the same digest is safe only if that original verifies.
        try:
            os.link(temporary, target)
        except FileExistsError:
            if hashlib.sha256(_read_original(target)).hexdigest() != digest:
                raise ValueError("附件摘要校验失败") from None
        # The database may commit only after both the file name and a new shard's
        # entry in the attachment root survive a power loss on POSIX filesystems.
        _sync_directory(directory)
        _sync_directory(directory.parent)
    finally:
        # Only this upload's staging file may be cleaned up, including on DB rollback.
        Path(temporary).unlink(missing_ok=True)
    return digest


def evidence_bytes(db, evidence_id):
    record = db.execute("select data,sha from evidence where id=?", (evidence_id,)).fetchone()
    if not record:
        raise ValueError("附件不存在")
    digest = record["sha"]
    if not record["data"]:
        return stored_file_bytes(db,digest)
    if len(record["data"])>MAX_REPORT_BYTES:
        raise ValueError("报告原件大小超出归档上限，请联系管理员核实")
    data = bytes(record["data"])
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("报告原件摘要不一致，请联系管理员核实")
    return data


def stored_file_bytes(db, digest):
    if not re.fullmatch(r"[a-f0-9]{64}", digest or ""):
        raise ValueError("附件索引无效")
    target = attachment_root(db) / digest[:2] / (digest + ".pdf")
    try:
        data = _read_original(target)
    except FileNotFoundError:
        raise ValueError("报告原件缺失，请联系管理员恢复") from None
    except OSError:
        raise ValueError("报告原件不可读，请联系管理员核实") from None
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("报告原件摘要不一致，请联系管理员核实")
    return data
