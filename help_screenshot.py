"""Validate and re-encode the reviewed screenshot before visual inference."""
import base64
import binascii
import io
import subprocess
import sys
from pathlib import Path
from threading import BoundedSemaphore

MAX_IMAGE_BYTES = 5 * 1024**2
MAX_IMAGE_PIXELS = 12_000_000
MAX_IMAGE_EDGE = 8192
MAX_OUTPUT_EDGE = 1600
IMAGE_FORMATS = {
    "data:image/png;base64": "PNG",
    "data:image/jpeg;base64": "JPEG",
    "data:image/webp;base64": "WEBP",
}
INVALID_IMAGE = "请选择 5 MB 以内可读取的 PNG、JPG 或 WebP 截图。"
_worker_slot = BoundedSemaphore(1)


class ScreenshotUnavailable(RuntimeError):
    """The isolated raster worker could not prepare the image."""


def _decode(image_data_url):
    if not isinstance(image_data_url,str) or len(image_data_url)>32+4*((MAX_IMAGE_BYTES+2)//3):
        raise ValueError(INVALID_IMAGE)
    header, separator, text = image_data_url.partition(",")
    format_name = IMAGE_FORMATS.get(header)
    if not separator or not format_name:
        raise ValueError(INVALID_IMAGE)
    try:
        payload = base64.b64decode(text,validate=True)
    except (binascii.Error,ValueError):
        raise ValueError(INVALID_IMAGE) from None
    if not 0<len(payload)<=MAX_IMAGE_BYTES:
        raise ValueError(INVALID_IMAGE)
    return format_name,payload


def prepare_screenshot(image_data_url):
    """Preserve the visible pixels in a smaller PNG without image metadata."""
    format_name,payload = _decode(image_data_url)
    if not _worker_slot.acquire(blocking=False):
        raise ScreenshotUnavailable()
    try:
        worker=subprocess.run([sys.executable,str(Path(__file__).resolve()),format_name],input=payload,
                              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=8,check=False)
    except (OSError,subprocess.TimeoutExpired):
        raise ScreenshotUnavailable() from None
    finally:
        _worker_slot.release()
    if worker.returncode==2:
        raise ValueError(INVALID_IMAGE)
    if worker.returncode or not worker.stdout.startswith(b"\x89PNG\r\n\x1a\n") or len(worker.stdout)>MAX_IMAGE_BYTES:
        raise ScreenshotUnavailable()
    return "data:image/png;base64,"+base64.b64encode(worker.stdout).decode("ascii")


def _clean_png(source, format_name):
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(source),formats=[format_name]) as image:
            width,height=image.size
            if (not 0<min(width,height) or max(width,height)>MAX_IMAGE_EDGE
                    or width*height>MAX_IMAGE_PIXELS or getattr(image,"n_frames",1)!=1):
                raise ValueError(INVALID_IMAGE)
            raster=ImageOps.exif_transpose(image)
            raster.thumbnail((MAX_OUTPUT_EDGE,MAX_OUTPUT_EDGE),Image.Resampling.LANCZOS)
            pixels=raster.convert("RGBA")
            canvas=Image.new("RGB",pixels.size,"white")
            canvas.paste(pixels,mask=pixels.getchannel("A"))
            for edge in (MAX_OUTPUT_EDGE,1100):
                canvas.thumbnail((edge,edge), Image.Resampling.LANCZOS)
                output=io.BytesIO()
                canvas.save(output,"PNG")
                if output.tell()<=MAX_IMAGE_BYTES:
                    return output.getvalue()
    except (OSError,SyntaxError,OverflowError,Image.DecompressionBombError):
        raise ValueError(INVALID_IMAGE) from None
    raise ValueError(INVALID_IMAGE)


def _main(format_name):
    if sys.platform.startswith("linux"):
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,512*1024**2))
        resource.setrlimit(resource.RLIMIT_CPU,(6,7))
    try:
        source=sys.stdin.buffer.read(MAX_IMAGE_BYTES+1)
        if not 0<len(source)<=MAX_IMAGE_BYTES:
            return 2
        sys.stdout.buffer.write(_clean_png(source,format_name))
        return 0
    except ValueError:
        return 2
    except (OSError,MemoryError,ImportError,RuntimeError):
        return 1


if __name__=="__main__" and len(sys.argv)==2 and sys.argv[1] in IMAGE_FORMATS.values():
    sys.exit(_main(sys.argv[1]))
