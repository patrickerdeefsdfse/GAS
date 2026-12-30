"""Short-lived row buffers for replaying an expansion without retaining every path."""
import json
import shutil
import tempfile

from core import require


class Warnings(dict):
    """Preserve first occurrence order instead of one message per duplicate path."""
    def append(self, message):
        self[message] = None

    def extend(self, messages):
        for message in messages:
            self.append(message)


class Rows:
    """Small jobs stay in memory. Larger jobs spill to an anonymous temporary file."""
    def __init__(self):
        self.file = tempfile.SpooledTemporaryFile(max_size=256 * 1024)
        self.count = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.file.close()

    def append(self, row):
        self.count += 1
        require(self.count <= 1048575, "明细超过 Excel 工作表行数上限，请按子件分别导出。")
        if self.count % 2048 == 0:
            require(shutil.disk_usage(tempfile.gettempdir()).free >= 128*1024*1024,
                    "临时存储空间不足，请稍后重新导出。")
        self.file.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")

    def __iter__(self):
        self.file.seek(0)
        for line in self.file:
            yield json.loads(line)


def quiet_progress(stage, count=0):
    pass
