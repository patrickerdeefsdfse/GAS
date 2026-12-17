"""Synthetic, read-only inspections. Never run maintenance or touch the host release tree."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import unittest
from unittest.mock import patch

from deploy import release_inventory as inventory


class ReleaseInventoryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(inventory, "OWNER_UID", self.root.stat().st_uid))
        self.now = time.time() + 45 * inventory.DAY

    def make_stage(self, seq):
        path = self.root / f"gpm-system-release-{seq:08d}"
        (path / "candidate/tests").mkdir(parents=True)
        content = b"# synthetic source"
        for name in ("candidate/app.py", "candidate/tests/test_one.py", "system.py", "pg-qa.log",
                     "guide-state", "release.zip"):
            (path / name).write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        plan = json.dumps({"scope": "prepare", "files": {"app.py": {"new": digest}},
                           "checks": {"tests/test_one.py": digest}, "test_names": ["test_one"]}).encode()
        (path / "release-plan.json").write_bytes(plan)
        (path / "backup-path").write_bytes(
            b"/var/lib/env-workbench/config-backups/system-optimization-20260101T000000000000Z")
        for key in ("passed", "published"):
            (path / key).write_bytes(hashlib.sha256(plan).hexdigest().encode())
        self.stamp(path / "published", 40 - seq)
        return path

    def stamp(self, path, days):
        stamp = self.now - days * inventory.DAY
        os.utime(path, (stamp, stamp))

    def preview(self, mounted=()):
        return inventory.stages(self.root, set(mounted), self.now)

    def test_preview_only_keeps_two_newest_and_skips_unverified(self):
        first, second, third, fourth, fifth = [self.make_stage(i) for i in range(5)]
        (second / "published").write_text("missing")
        self.stamp(third / "candidate/app.py", 7)
        (self.root / "gpm-system-release-too-short").mkdir()
        (self.root / "gpm-prepush-12345678").mkdir()
        output = io.StringIO()
        with patch.object(inventory, "STAGING", self.root), patch.object(inventory, "STATIC", self.root / "none"), \
                patch.object(inventory, "mounts", return_value=set()), patch.object(time, "time", return_value=self.now), \
                patch.object(inventory, "remove_stage") as remove, redirect_stdout(output):
            inventory.main([])
            remove.assert_not_called()
        summary = json.loads(output.getvalue())
        self.assertEqual(summary["mode"], "preview")
        self.assertEqual(summary["assets"]["reason"], "unverified")
        result = summary["staging"]
        self.assertEqual([r["name"] for r in result["eligible"]], [first.name])
        self.assertEqual({r["name"]: r["reason"] for r in result["keep"]},
                         {second.name: "unverified", third.name: "recent_change",
                          fourth.name: "most_recent", fifth.name: "most_recent"})
        (first / "candidate/app.py").write_bytes(b"# changed")
        self.assertEqual(self.preview()["eligible"], [])

    def test_no_mount_unknown_data_or_hard_links(self):
        first, second, third, fourth, fifth = [self.make_stage(i) for i in range(5)]
        (second / "candidate/attachments").mkdir()
        try:
            os.link(third / "candidate/app.py", self.root / "outside")
        except OSError:
            self.skipTest("Hard links unavailable")
        self.assertEqual(self.preview([first / "candidate/tests"])["eligible"], [])
        self.assertEqual(len(self.preview()["eligible"]), 1)

    def test_reject_links_and_unknown_suffixes(self):
        first, second, third = [self.make_stage(i) for i in range(3)]
        (second / "candidate/tests/unexpected.bin").write_bytes(b"unknown")
        alias = first / "candidate/tests/alias.py"
        try:
            alias.symlink_to(third / "candidate/app.py")
        except OSError:
            # Windows without permission to create symlinks: simulate lstat's link mode.
            alias.write_bytes(b"synthetic")
            original = Path.lstat
            def fake_lstat(path):
                actual = original(path)
                if path != alias:
                    return actual
                return os.stat_result((stat.S_IFLNK | 0o777, *actual[1:]))
            self.enterContext(patch.object(Path, "lstat", fake_lstat))
        result = self.preview()
        self.assertEqual({row["name"] for row in result["keep"] if row["reason"] == "unverified"},
                         {first.name, second.name})

    def test_assets_protect_live_recent_previous_and_lazy_dependencies(self):
        bundle = self.root / "bundle"
        bundle.mkdir()
        (self.root / "index.html").write_text('<script src="/assets/bundle/index-00000000.js"></script>')
        chunks = {
            "index-00000000.js": "import('./Pages-00000000.js')",
            "Pages-00000000.js": '["/assets/bundle/Foo-00000000.css"]',
            "Foo-00000000.css": "",
            "index-00000001.js": "import('./Old-00000000.js')",
            "Old-00000000.js": "",
            "index-00000002.js": "", "index-00000003.js": "",
            "Fresh-00000000.js": "import('./Recent-00000000.js')", "Recent-00000000.js": "",
        }
        for name, content in chunks.items():
            (bundle / name).write_text(content)
        self.stamp(bundle / "index-00000001.js", 31)
        self.stamp(bundle / "index-00000002.js", 32)
        self.stamp(bundle / "index-00000003.js", 33)
        self.stamp(bundle / "Fresh-00000000.js", 1)
        summary = inventory.assets(self.root, set(), self.now)
        self.assertTrue(summary["report_only"])
        self.assertEqual(summary["review"], ["index-00000003.js"])
        (bundle / "Pages-00000000.js").write_text("import('./Missing-12345678.js')")
        with self.assertRaises(inventory.Uncertain):
            inventory.assets(self.root, set(), self.now)
