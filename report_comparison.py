"""Local QR decoding and strict PDF comparison in a bounded subprocess."""
from __future__ import annotations

import hashlib
import json
import re
import struct
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import urlsplit

from files import MAX_REPORT_BYTES, report_pdf_signature


MAX_COMPARE_PAGES = 40
MAX_QR_FIRST_PAGES = 16
MAX_QR_LAST_PAGES = 4
MAX_QR_RESULTS = 32
MAX_RASTER_EDGE = 2048
MAX_TEXT_CHARS = 250_000
MAX_WORKER_OUTPUT = 128 * 1024
_pdf_worker_slot = BoundedSemaphore(1)


class ComparisonUnavailable(RuntimeError):
    """The local PDF worker could not complete the requested operation."""


class InvalidOfficialPDF(ValueError):
    """The uploaded issuer file itself could not be opened for comparison."""


def _check_blob(data):
    if not report_pdf_signature(data) or len(data) > MAX_REPORT_BYTES:
        raise ValueError("请选择 20 MB 以内的 PDF 原件")


def _run_worker(mode, *files):
    for pdf in files:
        _check_blob(pdf)
    if not _pdf_worker_slot.acquire(blocking=False):
        raise ComparisonUnavailable("本地 PDF 核验正在处理另一份报告，请稍后重试。")
    try:
        message = b"".join(struct.pack(">I", len(pdf)) + pdf for pdf in files)
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), mode],
            input=message, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=30 if sys.platform == "win32" else 20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ComparisonUnavailable("本地 PDF 核验暂未完成，请稍后重试。") from None
    finally:
        _pdf_worker_slot.release()
    if result.returncode == 4:
        raise InvalidOfficialPDF("这份机构 PDF 损坏或需要打开密码，未完成验真。请换传可正常打开的机构原件。")
    if result.returncode == 2:
        raise ValueError("PDF 损坏、加密或没有可读取的页面，请重新取得原件。")
    if result.returncode != 0 or not 0 < len(result.stdout) <= MAX_WORKER_OUTPUT:
        raise ComparisonUnavailable("本地 PDF 核验暂不可用，请稍后重试。")
    try:
        return json.loads(result.stdout)
    except (UnicodeError, ValueError):
        raise ComparisonUnavailable("本地 PDF 核验未返回有效结果。") from None


def compare_pdfs(submitted: bytes, official: bytes) -> dict:
    return _run_worker("compare", submitted, official)


def find_qr(pdf_bytes: bytes) -> list[dict]:
    return _run_worker("qr", pdf_bytes)


def _open_pdf(fitz, pdf):
    try:
        document = fitz.open(stream=pdf, filetype="pdf")
        if not document.needs_pass and not document.is_repaired and document.page_count > 0:
            return document
        document.close()
    except (fitz.FileDataError, RuntimeError):
        pass
    raise ValueError("PDF 文件无法读取")


def _raster(fitz, page, scale, colorspace):
    rect = page.rect
    extent = max(rect.width, rect.height)
    if rect.is_empty or not 0 < extent <= 1_000_000:
        raise ValueError("PDF 页面尺寸不适合核验")
    zoom = min(scale, (MAX_RASTER_EDGE - 2) / extent)
    return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=colorspace,
                           alpha=False, annots=True)


def _page_print(fitz, page):
    text = page.get_text("text", sort=True)
    pixmap = _raster(fitz, page, 2, fitz.csRGB)
    box = (tuple(page.rect), tuple(page.cropbox), tuple(page.mediabox), page.rotation)
    rendered = (box, pixmap.width, pixmap.height, hashlib.sha256(pixmap.samples_mv).digest())
    return text, rendered


def _excerpt(text, offset):
    start, stop = max(0, offset - 36), min(len(text), offset + 90)
    snippet = "".join(
        "↵" if char == "\n" else "⇥" if char == "\t" else char if char.isprintable() else f"\\u{ord(char):04x}"
        for char in text[start:stop]
    )
    return ("…" if start else "") + snippet + ("…" if stop < len(text) else "")


def _difference(fitz, submitted, official, page_number):
    try:
        submitted_text, submitted_render = _page_print(fitz, submitted)
        official_text, official_render = _page_print(fitz, official)
    except (ValueError, RuntimeError, OverflowError):
        return {"page":page_number, "kind":"UNREADABLE"}
    visual = submitted_render != official_render
    if submitted_text == official_text:
        return {"page":page_number, "kind":"VISUAL"} if visual else None
    offset = next((index for index, values in enumerate(zip(submitted_text,official_text))
                   if values[0] != values[1]), min(len(submitted_text),len(official_text)))
    # Compare every character but keep only a bounded excerpt around the first difference.
    if offset > MAX_TEXT_CHARS:
        return {"page":page_number, "kind":"TEXT_AND_VISUAL" if visual else "TEXT"}
    return {"page":page_number, "kind":"TEXT_AND_VISUAL" if visual else "TEXT",
            "submitted":_excerpt(submitted_text,offset), "official":_excerpt(official_text,offset)}


def _compare(fitz, submitted_pdf, official_pdf):
    submitted_sha = hashlib.sha256(submitted_pdf).hexdigest()
    official_sha = hashlib.sha256(official_pdf).hexdigest()
    with closing(_open_pdf(fitz, submitted_pdf)) as submitted:
        count = submitted.page_count
        if submitted_pdf == official_pdf:
            return dict(status="IDENTICAL", summary="供应商 PDF 与机构原件逐字节一致。",
                        submitted_sha=submitted_sha, official_sha=official_sha,
                        page_count={"submitted":count, "official":count}, differences=[],
                        detail_complete=True, checked_pages=0)
        try:
            issuer_document = _open_pdf(fitz, official_pdf)
        except ValueError as exc:
            raise InvalidOfficialPDF() from exc
        with closing(issuer_document) as official:
            page_count = {"submitted":count, "official":official.page_count}
            total_pages = max(page_count.values())
            checked = min(total_pages, MAX_COMPARE_PAGES)
            differences = []
            incomplete = checked < total_pages
            for index in range(checked):
                if index >= count:
                    row = {"page":index+1, "kind":"MISSING_PAGE"}
                elif index >= official.page_count:
                    row = {"page":index+1, "kind":"EXTRA_PAGE"}
                else:
                    row = _difference(fitz, submitted[index], official[index], index+1)
                if row:
                    differences.append(row)
                    incomplete |= row["kind"] == "UNREADABLE"
    visible_pages = sum(row["kind"] != "UNREADABLE" for row in differences)
    summary = f"PDF 文件指纹不同。已定位 {visible_pages} 页差异。" if visible_pages else (
        "PDF 文件指纹不同。已检查的页面未定位到文字或画面差异。"
    )
    if incomplete:
        summary += "部分页面超出检查范围或无法读取，请对照原件。"
    return dict(status="DIFFERENT", summary=summary, submitted_sha=submitted_sha, official_sha=official_sha,
                page_count=page_count, differences=differences, detail_complete=not incomplete, checked_pages=checked)


def _qr_link(value):
    if not value or len(value) > 4096 or any(not char.isprintable() for char in value):
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        if parts.scheme in ("https","http") and host and not (parts.username or parts.password) and re.fullmatch(
            r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?",host
        ):
            return parts.scheme, host.lower()
    except ValueError:
        pass
    return None


def _qr(fitz, zxing, pdf):
    links = []
    with closing(_open_pdf(fitz, pdf)) as document:
        max_first = min(MAX_QR_FIRST_PAGES,document.page_count)
        last_start = max(max_first,document.page_count - MAX_QR_LAST_PAGES)
        pages = [*range(max_first), *range(last_start,document.page_count)]
        for index in pages:
            page = document[index]
            page_links = set()
            for scale in (1.8, 2.8):
                try:
                    pixmap = _raster(fitz, page, scale, fitz.csGRAY)
                    view = zxing.ImageView(pixmap.samples_mv, pixmap.width, pixmap.height, zxing.ImageFormat.Lum)
                    decoded = zxing.read_barcodes(view, formats=zxing.BarcodeFormat.QRCode)
                except (OverflowError, ValueError, RuntimeError):
                    break
                page_links.update(link for qr in decoded if (link := _qr_link(qr.text)))
                if page_links:
                    break
            for scheme,host in sorted(page_links):
                links.append(dict(page=index+1,scheme=scheme,host=host))
                if len(links) == MAX_QR_RESULTS:
                    return links
    return links


def _read_pdf():
    header = sys.stdin.buffer.read(4)
    if len(header) != 4:
        raise ValueError()
    size = struct.unpack(">I", header)[0]
    if not 5 <= size <= MAX_REPORT_BYTES:
        raise ValueError()
    data = sys.stdin.buffer.read(size)
    if len(data) != size:
        raise ValueError()
    _check_blob(data)
    return data


def _main(mode):
    try:
        if sys.platform.startswith("linux"):
            import resource
            resource.setrlimit(resource.RLIMIT_AS, (768 * 1024**2, 768 * 1024**2))
            resource.setrlimit(resource.RLIMIT_CPU, (19, 20))
        import pymupdf
        pymupdf.TOOLS.mupdf_display_errors(False)
        pymupdf.TOOLS.mupdf_display_warnings(False)
        if mode == "compare":
            result = _compare(pymupdf, _read_pdf(), _read_pdf())
        elif mode == "qr":
            import zxingcpp
            result = _qr(pymupdf, zxingcpp, _read_pdf())
        else:
            return 1
        sys.stdout.buffer.write(json.dumps(result,ensure_ascii=False).encode("utf-8"))
        return 0
    except InvalidOfficialPDF:
        return 4
    except ValueError:
        return 2
    except (ImportError, MemoryError, OSError, RuntimeError):
        return 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1] if len(sys.argv) == 2 else ""))
