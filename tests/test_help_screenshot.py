import base64
import io
import subprocess
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from help_screenshot import MAX_IMAGE_EDGE, MAX_OUTPUT_EDGE, ScreenshotUnavailable, prepare_screenshot


def image_data(kind,size=(720,320),metadata=False):
    output=io.BytesIO()
    picture=Image.new("RGB",size,"white")
    if metadata:
        info=PngImagePlugin.PngInfo()
        info.add_text("Comment","private metadata")
        picture.save(output,kind,pnginfo=info)
    else:
        picture.save(output,kind)
    return "data:image/"+kind.lower()+";base64,"+base64.b64encode(output.getvalue()).decode()


class ScreenshotPreparationTests(unittest.TestCase):
    def test_accepts_screenshot_formats_as_a_bounded_plain_png(self):
        for kind in ("PNG","JPEG","WEBP"):
            with self.subTest(kind=kind):
                result=prepare_screenshot(image_data(kind,(2000,800)))
                self.assertEqual(result.partition(",")[0],"data:image/png;base64")
                with Image.open(io.BytesIO(base64.b64decode(result.partition(",")[2]))) as screenshot:
                    self.assertEqual(screenshot.mode,"RGB")
                    self.assertLessEqual(max(screenshot.size),MAX_OUTPUT_EDGE)
                    self.assertEqual(screenshot.getpixel((0,0)),(255,255,255))

    def test_metadata_is_removed(self):
        result=prepare_screenshot(image_data("PNG",metadata=True))
        with Image.open(io.BytesIO(base64.b64decode(result.partition(",")[2]))) as screenshot:
            self.assertNotIn("Comment",screenshot.info)

    def test_invalid_inputs_and_limits(self):
        for payload in ("", "https://example.invalid/report.png", "data:image/png;base64,AA==",
                        image_data("JPEG").replace("image/jpeg","image/png",1),
                        image_data("PNG",(MAX_IMAGE_EDGE+1,2))):
            with self.subTest(data=payload[:40]),self.assertRaises(ValueError):
                prepare_screenshot(payload)

    def test_worker_timeout_can_use_text_fallback(self):
        with patch("help_screenshot.subprocess.run",side_effect=subprocess.TimeoutExpired("worker",1)):
            with self.assertRaises(ScreenshotUnavailable):
                prepare_screenshot(image_data("PNG"))
