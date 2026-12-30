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
# Per-glyph caps on contrast-weighted loss of the original strokes. Protect
# digits, punctuation and symbols more strictly than alphabetic or CJK text.
MAX_LETTER_INK_LOSS = 0.40
MAX_SYMBOL_INK_LOSS = 0.15
_pdf_worker_slot = BoundedSemaphore(1)


class ComparisonUnavailable(RuntimeError):
    """The local PDF worker could not complete the requested operation."""


class InvalidOfficialPDF(ValueError):
    """The uploaded issuer file itself could not be opened for comparison."""


def _check_blob(data):
    if not report_pdf_signature(data) or len(data) > MAX_REPORT_BYTES:
        raise ValueError("请选择 20 MB 以内的 PDF 原件")


def _run_worker(mode, *files, dimensions=None):
    for pdf in files:
        _check_blob(pdf)
    if not _pdf_worker_slot.acquire(blocking=False):
        raise ComparisonUnavailable("本地 PDF 核验正在处理另一份报告，请稍后重试。")
    try:
        message = b"".join(struct.pack(">I", len(pdf)) + pdf for pdf in files)
        if mode=="visible":
            message += json.dumps(dimensions).encode("ascii")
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


def _zoom(page, scale):
    rect = page.rect
    extent = max(rect.width, rect.height)
    if rect.is_empty or not 0 < extent <= 1_000_000:
        raise ValueError("PDF 页面尺寸不适合核验")
    return min(scale, (MAX_RASTER_EDGE - 2) / extent)


def _raster(fitz, page, scale, colorspace, *, alpha=False):
    zoom = _zoom(page, scale)
    return page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), colorspace=colorspace,
                           alpha=alpha, annots=True)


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


def _red_stamp(image):
    """A complete elliptical border plus distinct interior markings, on white."""
    import math
    from PIL import Image, ImageChops, ImageFilter

    w, h = image.size
    if not (55 <= w <= 430 and 40 <= h <= 430 and 0.75 <= w/h <= 2.4):
        return False
    red, green, blue = image.split()
    if red.getextrema()[0] < 120 or ImageChops.difference(green, blue).getextrema()[1] > 55:
        return False
    # A transparent red bitmap can have a nearly white, neutral antialiased
    # fringe. Tolerate it only within one pixel of strong red ink.
    chroma = ImageChops.subtract(red, ImageChops.lighter(green, blue))
    coverage = ImageChops.invert(ImageChops.darker(red, ImageChops.darker(green, blue)))
    fringe = ImageChops.multiply(coverage, chroma.point(lambda value: 0 if value else 255))
    if fringe.getextrema()[1] > 16:
        return False
    if fringe.getbbox() and ImageChops.multiply(
            fringe, chroma.filter(ImageFilter.MaxFilter(3)).point(lambda value: 0 if value >= 64 else 255)).getbbox():
        return False
    # Normalise to a circle. A red box, underline, empty ring, filled disk or
    # isolated red numbers do not count as a seal.
    small = chroma.resize((96, 96), Image.Resampling.BILINEAR)
    sectors, inside = set(), []
    ink = 0
    for i, value in enumerate(small.tobytes()):
        if value < 32:
            continue
        x, y = i % 96 - 47.5, i // 96 - 47.5
        radius = math.hypot(x, y)
        if radius > 50:
            return False
        ink += 1
        if radius >= 44:
            sectors.add(int((math.atan2(y, x)+math.pi)*48/math.tau))
        elif radius <= 37:
            inside.append((x, y))
    if len(sectors) != 48 or not 110 <= len(inside) <= 2300 or ink > 3700:
        return False
    xs, ys = zip(*inside)
    return max(xs)-min(xs) >= 30 and max(ys)-min(ys) >= 12


def _seal_over_text(page, old, added, mask, seal, box):
    """Separate red ink from legible text. Any unexplained mark stays a mismatch."""
    from PIL import Image, ImageChops
    from pymupdf import Rect

    # Keep the original page for legibility checks, including glyphs that
    # extend past the edge of the seal. Only visible text may be underneath.
    base = old.crop(box)
    ink = ImageChops.multiply(ImageChops.invert(base.convert("L")), seal)
    if not ink.getbbox():
        return added
    touched = ImageChops.multiply(ink.point(lambda v: 255 if v else 0), mask)
    red, green, blue = added.split()
    chroma = ImageChops.subtract(red, ImageChops.lighter(green, blue))
    covered = touched
    if touched.getbbox():
        # An erased letter also leaves the PDF text layer intact. Require
        # positive red contrast at every changed original pixel, not just a
        # stamp-like outline around the edit.
        def affected(channel):
            return ImageChops.multiply(channel, touched)

        r, g, b = base.split()
        if (affected(ImageChops.difference(r, g)).getbbox() or affected(ImageChops.difference(r, b)).getbbox()
                or affected(chroma.point(lambda v: 0 if v else 255)).getbbox()
                or affected(ImageChops.difference(green, blue)).getextrema()[1] > 55):
            return None
        # Faintly tinted whiteouts and near-black substitutions are not red ink.
        delta = ImageChops.lighter(ImageChops.difference(red, r),
                                  ImageChops.lighter(ImageChops.difference(green, g), ImageChops.difference(blue, b)))
        if affected(ImageChops.subtract(delta, chroma.point(lambda v: min(255, 2*v+2)))).getbbox():
            return None
        covered = ImageChops.multiply(ink, affected(ImageChops.lighter(chroma, delta)))
        white = Image.new("L", added.size, 255)
        tint = ImageChops.invert(chroma)
        added = Image.composite(Image.merge("RGB", (white, tint, tint)), added, touched)

    # Check each glyph separately. A single covered decimal point or changed
    # reading must not be averaged away over a whole page or word.
    remaining = ink.copy()
    transform = page.rotation_matrix * _zoom(page, 2)
    region = Rect(box)
    screen = Rect(0, 0, *old.size).irect
    offset = (box[0], box[1], box[0], box[1])
    for span in page.get_texttrace():
        if span["type"] != 0 or span["opacity"] < 0.9 or not region.intersects(Rect(span["bbox"]) * transform):
            continue
        for code, _, _, bounds in span["chars"]:
            char = chr(code)
            if char.isspace() or char == "\ufffd":
                continue
            glyph = (Rect(bounds) * transform).irect & screen
            if not region.intersects(glyph):
                continue
            local = tuple((glyph & region.irect) - offset)
            loss = sum(covered.crop(local).tobytes())
            if loss:
                total = sum(ImageChops.invert(old.crop(tuple(glyph)).convert("L")).tobytes())
                if loss > total * (MAX_LETTER_INK_LOSS if char.isalpha() else MAX_SYMBOL_INK_LOSS):
                    return None
            remaining.paste(0, local)
    return None if remaining.getbbox() else added


def _only_red_stamps(old, new, page):
    """Account for every changed pixel, including diagonally adjacent seals."""
    from PIL import Image, ImageChops, ImageDraw, ImageOps
    if old.size != new.size:
        return False
    red, green, blue = ImageChops.difference(old, new).split()
    mask = ImageChops.lighter(red, ImageChops.lighter(green, blue)).point(lambda v: 255 if v else 0)
    if not 0 < mask.histogram()[255] <= 180_000:
        return False
    for _ in range(4):
        bound = mask.getbbox()
        if not bound:
            return True
        # The topmost changed pixel must belong to a closed outline. Fill
        # its exterior separately to isolate the content enclosed by the ring.
        y = bound[1]
        x = mask.crop((0, y, mask.width, y+1)).getbbox()[0]
        ImageDraw.floodfill(mask, (x, y), 128)
        outline = mask.point(lambda v: 255 if v == 128 else 0)
        box = outline.getbbox()
        if not box:
            return False
        left, top, right, bottom = box
        w, h = right-left, bottom-top
        if w > 430 or h > 430:
            return False
        seal = ImageOps.expand(outline.crop(box), 1)
        ImageDraw.floodfill(seal, (0, 0), 128)
        seal = seal.crop((1, 1, w+1, h+1)).point(lambda v: 0 if v == 128 else 255)
        changed = ImageChops.multiply(mask.crop(box).point(lambda v: 255 if v else 0), seal)
        added = Image.composite(new.crop(box), Image.new("RGB", (w, h), "white"), changed)
        stamp = _seal_over_text(page, old, added, changed, seal, box)
        if stamp is None or not _red_stamp(stamp):
            return False
        mask.paste(0, box, seal)
    return not mask.getbbox()


def _stamp_only(fitz, submitted, official, changed):
    """Check original content streams, links and visible additions on every page."""
    from PIL import Image, ImageChops

    def render(page):
        # Keep identical compositing paths on both pages. A transparent stamp
        # would otherwise change the renderer's antialiasing on unrelated text.
        pix = _raster(fitz, page, 2, fitz.csRGB, alpha=True)
        r, g, b, alpha = Image.frombytes("RGBA", (pix.width, pix.height), pix.samples).split()
        white = ImageChops.invert(alpha)  # PyMuPDF uses premultiplied channels.
        return Image.merge("RGB", [ImageChops.add(channel, white) for channel in (r, g, b)])

    if any(doc.embfile_count() or doc.get_ocgs() for doc in (submitted, official)):
        return False
    for index in range(official.page_count):
        before, after = official[index], submitted[index]
        # A visually unchanged verification link can still point elsewhere.
        annotations = before.annot_xrefs()
        if (annotations != after.annot_xrefs() or before.get_links() != after.get_links() or
                any(official.xref_object(ref) != submitted.xref_object(ref) for ref, *_ in annotations)):
            return False
        # Require intact original drawing instructions even when a page looks
        # identical. A retyped, flattened or rescanned page is inconclusive.
        original = before.read_contents()
        updated = after.read_contents()
        if index+1 not in changed:
            if original != updated:
                return False
            continue
        if (not original.strip() or original not in updated or
                (before.rect, before.cropbox, before.mediabox, before.rotation) !=
                (after.rect, after.cropbox, after.mediabox, after.rotation)):
            return False
        if not _only_red_stamps(render(before), render(after), before):
            return False
    return True


def _stamp_fields(official):
    """Additional evidence for an automatic seal decision, never a fuzzy match.

    Called only after full text equality (including readings and qualifiers),
    matching page geometry and a check for red seals with legible underlying text.
    Image-only or poorly decoded reports stay with the reviewer.
    """
    texts = [page.get_text("text",sort=True) for page in official]
    if any(not t.strip() or "\ufffd" in t or len(t)>MAX_TEXT_CHARS for t in texts):
        return None
    text = "\n".join(texts)
    number = re.search(r"(?:报告编?号|Report\s*(?:No\.?|Number))[\s:：#]*([A-Z0-9][A-Z0-9./_-]{4,64})",texts[0],re.I)
    if (not number or not re.search(r"样品名称|样品描述|Sample\s*(?:Name|Description)|Product\s*Name",text,re.I)
            or not re.search(r"结论|Conclusion|测试结果|Test\s*Results?",text,re.I)
            or not re.search(r"\b(?:Pb|Cd|Lead|Cadmium)\b|铅|镉",text,re.I)
            or not re.search(r"mg\s*/\s*kg|\bppm\b",text,re.I)):
        return None
    dates = re.findall(r"(?<!\d)(20\d{2})[\s./年-]+(\d{1,2})[\s./月-]+(\d{1,2})(?!\d)",text)
    return dict(number=number[1],dates=sorted({f"{y}-{int(m):02}-{int(d):02}" for y,m,d in dates})[:32]) if dates else None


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
            stamp_pages = []
            fields = None
            if not incomplete and 0 < len(differences) <= 6 and all(row["kind"] == "VISUAL" for row in differences):
                changed = [row["page"] for row in differences]
                try:
                    if _stamp_only(fitz, submitted, official, changed):
                        stamp_pages = changed
                        fields = _stamp_fields(official)
                except (ImportError, RuntimeError, ValueError, OSError, TypeError, OverflowError, MemoryError):
                    # The underlying mismatch remains valid when shape analysis fails.
                    pass
    visible_pages = sum(row["kind"] != "UNREADABLE" for row in differences)
    summary = f"PDF 文件指纹不同。已定位 {visible_pages} 页差异。" if visible_pages else (
        "PDF 文件指纹不同。已检查的页面未定位到文字或画面差异。"
    )
    if incomplete:
        summary += "部分页面超出检查范围或无法读取，请对照原件。"
    if stamp_pages:
        pages = "、".join(map(str, stamp_pages))
        summary = (f"第 {pages} 页疑似仅加盖红章。逐页文字一致，未发现其他可见差异。"
                   "请对照机构原件核实印章及报告内容后再确认。")
    return dict(status="DIFFERENT", summary=summary, submitted_sha=submitted_sha, official_sha=official_sha,
                page_count=page_count, differences=differences, detail_complete=not incomplete, checked_pages=checked,
                **({"stamp_candidate":True, "stamp_pages":stamp_pages} if stamp_pages else {}),
                **({"stamp_fields":fields} if fields else {}))


def _visible_compare(fitz, submitted_pdf, dimensions):
    # All page hashes must agree. Text-only matches never grant approval.
    from PIL import Image
    with closing(_open_pdf(fitz,submitted_pdf)) as doc:
        if not 1<=doc.page_count<=MAX_COMPARE_PAGES or len(dimensions)!=doc.page_count:
            return {}
        prints=[]
        for page,(w,h) in zip(doc,dimensions):
            if any(type(v) is not int or not 620<=v<=2500 for v in (w,h)):
                return {}
            text=re.sub(r"\s+","",page.get_text("text"))
            if (not text or "\ufffd" in text or len(text)>MAX_TEXT_CHARS or page.rect.is_empty
                    or abs(page.rect.width/page.rect.height-w/h)>.005):
                return {}
            pix=page.get_pixmap(matrix=fitz.Matrix(w/page.rect.width,h/page.rect.height),
                                colorspace=fitz.csRGB,alpha=False,annots=True)
            if pix.is_unicolor:
                return {}
            rgba=Image.frombytes("RGB",(pix.width,pix.height),pix.samples).crop((0,0,w,h)).convert("RGBA")
            prints.append([hashlib.sha256(text.encode()).hexdigest(),hashlib.sha256(rgba.tobytes()).hexdigest(),w,h])
        return dict(verdict="match",pages=len(prints),prints=prints,number=_preview_number(doc))


def _preview_number(doc):
    first=doc[0].get_text("text",sort=True)[:8192]
    numbers=set(re.findall(r"(?:报告编?号|Report\s*(?:No\.?|Number)|Test Report\s+No\.)"
                           r"[\s:：#]*([A-Z0-9][A-Z0-9./_-]{4,64})",first,re.I))
    return numbers.pop() if len(numbers)==1 else None


def _online_compare(fitz, submitted_pdf, preview_pdf):
    """Compare an in-memory preview. Never label visual equality as byte identity."""
    result = _compare(fitz, submitted_pdf, preview_pdf)
    count = result["page_count"]["official"]
    if not result["detail_complete"] or count > MAX_COMPARE_PAGES:
        return dict(verdict="incomplete")
    with closing(_open_pdf(fitz, preview_pdf)) as original:
        # Render every page even for byte-identical files. Broken, blank or
        # image-only previews are not sufficient for an automatic verdict.
        for page in original:
            text = page.get_text("text", sort=True)
            if not text.strip() or "\ufffd" in text or len(text)>MAX_TEXT_CHARS:
                return dict(verdict="incomplete")
            if result["status"]=="IDENTICAL":
                pix = _raster(fitz,page,2,fitz.csGRAY)
                if pix.is_unicolor:
                    return dict(verdict="incomplete")
        number=_preview_number(original)
        if not number:
            return dict(verdict="incomplete")
        if result["differences"] and not result.get("stamp_fields"):
            # An unreadable page, reflow, annex, or visual-only change (e.g.
            # an unrecognised seal) is not a confirmed content discrepancy.
            with closing(_open_pdf(fitz, submitted_pdf)) as supplied:
                if any(not p.get_text().strip() or "\ufffd" in p.get_text() for p in supplied):
                    return dict(verdict="incomplete")
            changed=[d["page"] for d in result["differences"]][:10]
            mismatch=any(d["kind"]=="TEXT_AND_VISUAL" for d in result["differences"])
            return dict(verdict="difference" if mismatch else "review",pages=count,number=number,changed=changed)
        return dict(verdict="stamp" if result.get("stamp_fields") else "match",
                    pages=count,number=number,stamp_pages=result.get("stamp_pages",[]),
                    dates=(result.get("stamp_fields") or {}).get("dates",[]))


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


def _qr(fitz, zxing, pdf, *, issuer_only=False):
    links = []
    has_web_code = False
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
                if issuer_only:
                    # Only the internal lookup worker receives query parameters.
                    # The public /qr API continues to return host metadata alone.
                    from issuer_transport import approved_url
                    # A decoded non-URL QR is unsupported, not an absent QR.
                    has_web_code = has_web_code or bool(decoded)
                    page_links.update(qr.text for qr in decoded if approved_url(qr.text))
                    if not page_links and decoded:
                        continue
                else:
                    page_links.update(link for qr in decoded if (link := _qr_link(qr.text)))
                if page_links:
                    break
            if issuer_only:
                for address in sorted(page_links):
                    if address not in links:
                        links.append(address)
                    if len(links)>1:
                        return dict(links=links,has_web_code=True)
                continue
            for scheme,host in sorted(page_links):
                links.append(dict(page=index+1,scheme=scheme,host=host))
                if len(links) == MAX_QR_RESULTS:
                    return links
    return dict(links=links,has_web_code=has_web_code) if issuer_only else links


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
        elif mode == "online":
            result = _online_compare(pymupdf, _read_pdf(), _read_pdf())
        elif mode == "visible":
            result = _visible_compare(pymupdf,_read_pdf(),json.loads(sys.stdin.buffer.read(2048)))
        elif mode in ("qr","issuer"):
            import zxingcpp
            result = _qr(pymupdf, zxingcpp, _read_pdf(),issuer_only=mode=="issuer")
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
