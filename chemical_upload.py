"""Read one gateway-delivered CSV or pasted CSV for the existing employee import."""
import csv
import io

from core import Problem, require

MAX_CSV_BYTES = 2_000_000
SIZE_ERROR = "CAS 导入仅接受 2 MB 以内的 UTF-8 CSV"


def chemical_import_data(request):
    """Called after employee authorization. Never return document text to the client."""
    if request.mimetype == "multipart/form-data":
        files = request.files.getlist("file")
        require(len(files) == 1 and set(request.files) == {"file"} and not request.form,
                "请只上传一份 CSV 文件，不要同时提交其他内容")
        upload = files[0]
        require((upload.filename or "").lower().endswith(".csv"), "请选择 CSV 文件")
        # Validate the actual body, not the reported size before gateway processing.
        raw = upload.stream.read(MAX_CSV_BYTES + 1)
        require(len(raw) <= MAX_CSV_BYTES, SIZE_ERROR)
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise Problem("未能读取 CSV 文件，请检查安全网关处理结果和 UTF-8 编码") from None
    else:
        data = request.get_json()
        text = data.get("csv") if isinstance(data, dict) else None
        require(isinstance(text, str) and len(text) <= MAX_CSV_BYTES, SIZE_ERROR)
        try:
            require(len(text.encode("utf-8")) <= MAX_CSV_BYTES, SIZE_ERROR)
        except UnicodeEncodeError:
            raise Problem("CSV 内容须为 UTF-8 编码") from None
    require(text.strip(), "CSV 文件为空")
    require("\x00" not in text, "请检查 CSV 文件格式与 UTF-8 编码")
    # The importer materializes its records before checking the row count.
    # Fail early for small files containing an excessive number of short rows.
    try:
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        next(reader, None)
        count = 0
        for row in reader:
            if row:
                count += 1
                require(count <= 5000, "每批请提供 1 至 5000 条 CAS")
    except csv.Error:
        raise Problem("CAS CSV 列格式无效") from None
    return {"csv": text}
