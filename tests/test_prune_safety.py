"""Production retention must keep a verified restore point for each month."""
import hashlib
import importlib.util
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("prune", Path(__file__).parents[1] / "deploy" / "prune_backups.py")
pruner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pruner)


class PruneSafetyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"ENV_BACKUP_KEEP_MONTHLY": "1"}))

    def snapshot(self, day, split=False, status="COMPLETE", clock="010000"):
        folder = self.root / ("backup-" + day + "T" + clock + "Z-ABC123")
        folder.mkdir()
        (folder / "status").write_text(status + "\n", encoding="utf8")
        if status != "COMPLETE":
            return folder
        names = ["database.dump", "session.key", "application.env", "source.tar.gz", "attachments/aa/test.pdf"]
        if split:
            names += ["chemical-dictionary.dump", "chemical-dictionary.fingerprint"]
        files = {name: ("content " + name).encode() for name in names}
        files["RESTORE.txt"] = b"restore chemical-dictionary.dump" if split else b"Full snapshot"
        with (folder / "SHA256SUMS").open("w", encoding="utf8") as sums:
            for name, data in files.items():
                path = folder / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                sums.write(hashlib.sha256(data).hexdigest() + "  " + name + "\n")
        return folder

    def prune(self, current=None):
        return pruner.prune(self.root, current=current, now=datetime(2026, 12, 1, tzinfo=timezone.utc),
                            keep_daily=1, keep_weekly=0, keep_min=1, keep_failed_days=1)

    def test_only_affected_month_verified_once_and_legacy_restore_point_accepted(self):
        old = [self.snapshot(day) for day in ("20230101", "20230107")]
        kept = self.snapshot("20230130", split=True)
        untouched = self.snapshot("20230208")
        current = self.snapshot("20230131")
        with patch.object(pruner, "_verify_month", wraps=pruner._verify_month) as verify:
            result = self.prune(current)
            self.assertEqual(set(result["removed"]), {path.name for path in old})
            self.assertEqual(self.prune(current)["removed"], [])
            verify.assert_called_once()
            self.assertEqual(verify.call_args.args[0], kept)
        for path in (kept, untouched, current):
            self.assertTrue(path.exists())

    def test_bad_month_skipped_as_a_whole_but_valid_month_rotates(self):
        protected = [self.snapshot("20230101"), self.snapshot("20230107", status="FAILED"),
                     self.snapshot("20230130"), self.snapshot("20230201", status="IN_PROGRESS")]
        (protected[2] / "attachments/aa/test.pdf").write_bytes(b"bad")
        safe = self.snapshot("20230207")
        self.snapshot("20230228")
        result = self.prune()
        self.assertEqual(result["removed"], [safe.name])
        self.assertEqual(result["skipped_months"], ["202301"])
        self.assertTrue(all(path.exists() for path in protected))

    def test_missing_old_dictionary_incomplete_or_unsafe_manifest_fail_closed(self):
        for month, problem in zip(("01", "02", "03", "04", "05"), ("split", "extra", "traversal", "dup", "empty")):
            self.snapshot("2023" + month + "01")
            kept = self.snapshot("2023" + month + "25", split=problem == "split")
            manifest = kept / "SHA256SUMS"
            if problem == "split":
                (kept / "chemical-dictionary.dump").unlink()
                (kept / "chemical-dictionary.fingerprint").unlink()
                rows = manifest.read_text().splitlines(True)
                manifest.write_text("".join(row for row in rows if "chemical-dictionary" not in row))
            elif problem == "extra":
                (kept / "other").write_bytes(b"unverified")
            elif problem == "traversal":
                with manifest.open("a") as stream:
                    stream.write("0" * 64 + "  ../other\n")
            elif problem == "dup":
                manifest.write_bytes(manifest.read_bytes() * 2)
            elif problem == "empty":
                (kept / "database.dump").write_bytes(b"")
                rows = manifest.read_text().splitlines(True)
                rows[0] = hashlib.sha256(b"").hexdigest() + "  database.dump\n"
                manifest.write_text("".join(rows))
        result = self.prune()
        self.assertEqual(result["removed"], [])
        self.assertEqual(len(result["skipped_months"]), 5)

    def test_reject_bind_mount_on_target_or_kept_copy_even_if_added_during_validation(self):
        target = self.snapshot("20230101")
        kept = self.snapshot("20230130")
        for folder in (target, kept):
            for mounts in ([{folder}], [{folder / "attachments/aa"}], [set(), {folder / "attachments/aa"}]):
                with self.subTest(folder=folder, mounts=mounts), patch.object(pruner, "_mounts", side_effect=mounts):
                    self.assertEqual(self.prune()["skipped_months"], ["202301"])
                    self.assertTrue(target.exists())

    def test_same_device_link_and_unrecoverable_month_remain_untouched(self):
        target = self.snapshot("20230101")
        kept = self.snapshot("20230130")
        failed = self.snapshot("20230201", status="FAILED")
        link = target / "link"
        link.write_bytes(b"placeholder")
        # Simulate an lstat link on Windows runners without symlink privileges.
        original = os.lstat
        def linked(path, *args, **kwargs):
            if Path(path) == link:
                from types import SimpleNamespace
                import stat
                return SimpleNamespace(st_mode=stat.S_IFLNK, st_dev=self.root.stat().st_dev)
            return original(path, *args, **kwargs)
        with patch.object(os, "lstat", side_effect=linked):
            result = self.prune()
        self.assertEqual(result["removed"], [])
        self.assertTrue(target.exists() and failed.exists())

    def test_status_changed_during_validation(self):
        target = self.snapshot("20230101")
        self.snapshot("20230130")
        def changed(*args):
            (target / "status").write_bytes(b"IN_PROGRESS")
        with patch.object(pruner, "_verify_month", side_effect=changed):
            self.assertEqual(self.prune()["skipped_months"], ["202301"])
        self.assertTrue(target.exists())

    def recent(self, current=None, minimum=1):
        return pruner.prune(self.root,current=current,now=datetime(2026,12,5,8,tzinfo=timezone.utc),
                            keep_daily=14,keep_weekly=8,keep_min=minimum)

    def test_beijing_daily_rotation_verifies_only_newer_recovery_points(self):
        prior_day = self.snapshot("20261202",clock="155900")
        early = self.snapshot("20261202",clock="160000")
        midday = self.snapshot("20261203",clock="040000")
        late = self.snapshot("20261203",clock="150000")
        today = [self.snapshot("20261205",clock=clock) for clock in ("010000","020000","030000")]
        with patch.object(pruner,"_verify_month",wraps=pruner._verify_month) as verify:
            result = self.recent(current=today[-1])
        self.assertEqual(set(result["removed"]),{early.name,midday.name,today[0].name})
        self.assertEqual({call.args[0] for call in verify.call_args_list},{late,today[1]})
        self.assertEqual(verify.call_count,2)
        self.assertTrue(all(p.exists() for p in (prior_day,late,today[1],today[2])))
        self.assertEqual(self.recent()["removed"],[])

    def test_same_day_manual_pins_and_minimum_copy_floor(self):
        days = [self.snapshot("20261203",clock=f"{h:02}0000") for h in range(1,8)]
        (days[0]/"KEEP").touch()
        (days[1]/".pin").touch()
        days[2].with_suffix(".keep").touch()
        manual = days[3].rename(days[3].with_name(days[3].name+"-manual"))
        self.assertEqual(self.recent(minimum=3)["removed"],[])
        self.assertEqual(set(self.recent(minimum=2)["removed"]),{days[4].name})
        self.assertTrue(all(p.exists() for p in (*days[:3],manual,*days[-2:])))

    def test_daily_rotation_rejects_bad_newer_copy_even_with_good_monthly_copy(self):
        early = self.snapshot("20261203")
        newest = self.snapshot("20261203",clock="030000")
        self.snapshot("20261204")
        (newest/"database.dump").write_bytes(b"damaged")
        self.assertEqual(self.recent()["skipped_months"],["202612"])
        self.assertTrue(early.exists() and newest.exists())

    def test_daily_unmanaged_files_and_late_pinning_prevent_removal(self):
        early = self.snapshot("20261203")
        self.snapshot("20261203",clock="030000")
        extra = early/"manual-notes.txt"
        extra.touch()
        self.assertEqual(self.recent()["removed"],[])
        extra.unlink()
        original=pruner._verify_month
        def pin(*args):
            original(*args)
            (early/"KEEP").touch()
        with patch.object(pruner,"_verify_month",side_effect=pin):
            self.assertEqual(self.recent()["removed"],[])
        self.assertTrue(early.exists())
