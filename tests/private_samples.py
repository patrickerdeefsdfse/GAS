"""Load optional local expectations for reports and customer templates."""
import json
import os
from pathlib import Path


def private_sample_manifest():
    configured = os.environ.get("ENV_LOCAL_TEST_MANIFEST")
    path = Path(configured) if configured else Path(__file__).with_name("private_fixtures") / "manifest.json"
    if not configured and not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))
