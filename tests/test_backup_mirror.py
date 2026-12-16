"""EXCLUSIVELY synthetic backups. No live disks, keys, network or database."""
from contextlib import nullcontext
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("mirror_backup", Path(__file__).parents[1]/"deploy/mirror_backup.py")
mb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mb)
GIB = 1024 ** 3


class BackupMirrorTest(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = base / "primary"
        self.root = base / "secondary"
        self.root.mkdir(mode=0o700)
        self.source.mkdir(mode=0o700)
        self.distinct = self.enterContext(patch.object(mb, "_distinct", return_value=True))
        self.private = self.enterContext(patch.object(mb, "_private", return_value=True))
        if os.name != "posix":
            self.enterContext(patch.object(mb, "_lock", return_value=nullcontext()))
            self.enterContext(patch.object(mb, "_sync"))
        self.disk = self.enterContext(patch.object(shutil, "disk_usage", return_value=self.usage(200, 85)))
        self.one = self.snapshot(1)

    @staticmethod
    def usage(total, free):
        return SimpleNamespace(total=total*GIB, free=free*GIB)

    def snapshot(self, day):
        path = self.source / f"backup-202612{day:02}T093000Z-ABC123"
        path.mkdir(mode=0o700)
        (path/"status").write_bytes(b"COMPLETE\n")
        (path/"checks.log").write_bytes(b"test\n")
        (path/"attachments"/"aa").mkdir(parents=True)
        (path/"empty").mkdir()
        lines = []
        for name in ("database.dump", "application.env", "source.tar.gz", "session.key", "attachments/aa/one.pdf"):
            data = f"synthetic {name} {day}".encode()
            (path/name).write_bytes(data)
            lines.append(hashlib.sha256(data).hexdigest()+"  "+name+"\n")
        (path/"SHA256SUMS").write_bytes(''.join(lines).encode())
        return path

    def test_independent_atomically_published_copy_and_idempotent_retry(self):
        final = self.root / self.one.name
        original = shutil.copyfileobj
        def copy(*args, **kwargs):
            self.assertFalse(final.exists())
            return original(*args, **kwargs)
        with patch.object(shutil,"copyfileobj", side_effect=copy):
            result=mb.mirror(self.one, self.root)
        self.assertTrue(result["created"])
        self.assertTrue((final/"empty").is_dir())
        self.assertEqual((final/"status").read_bytes(),b"COMPLETE\n")
        self.assertTrue((final/mb.MARKER).is_file())
        self.assertFalse(mb.mirror(self.one,self.root)["created"])
        for item in self.one.rglob("*"):
            if item.is_file():
                dest = final/item.relative_to(self.one)
                self.assertEqual(dest.read_bytes(),item.read_bytes())
                self.assertFalse(item.samefile(dest))
        (self.one/"database.dump").write_bytes(b"bad")
        self.assertNotEqual((final/"database.dump").read_bytes(),b"bad")

    def test_untrusted_broken_or_partial_snapshots_never_published(self):
        sums=(self.one/"SHA256SUMS").read_bytes()
        for path,data in [
            ("status",b"IN_PROGRESS\n"),("status",b"FAILED\n"),("database.dump",b"changed"),
            ("SHA256SUMS",b""),("SHA256SUMS",sums+sums),("SHA256SUMS",sums.replace(b"session.key",b"../session.key")),
            ("SHA256SUMS",sums.replace(b"session.key",b"/tmp/example")),("unlisted",b"unknown"),
            (mb.MARKER,b"reserved")]:
            with self.subTest(path=path):
                target=self.one/path
                before=target.read_bytes() if target.exists() else None
                target.write_bytes(data)
                with self.assertRaises(mb.MirrorError):
                    mb.mirror(self.one,self.root)
                self.assertEqual(list(self.root.iterdir()),[])
                if before is None:
                    target.unlink()
                else:
                    target.write_bytes(before)

    def test_low_disk_space_absolute_relative_and_mid_copy(self):
        for usage in (self.usage(70,30),self.usage(200,50)):
            self.disk.return_value=usage
            with self.assertRaisesRegex(mb.MirrorError,"insufficient"):
                mb.mirror(self.one,self.root)
        self.disk.side_effect=[self.usage(200,70),self.usage(200,25)]
        with self.assertRaisesRegex(mb.MirrorError,"insufficient"):
            mb.mirror(self.one,self.root)
        self.assertEqual(list(self.root.iterdir()),[])

    def test_directory_safety(self):
        self.assertTrue(mb._name_ok(self.one.name))
        self.assertFalse(mb._name_ok("backup-20261299T093000Z-OOPS"))
        with self.assertRaises(mb.MirrorError):
            mb.mirror(self.one,self.root/".."/"secondary")
        self.distinct.return_value=False
        with self.assertRaisesRegex(mb.MirrorError,"different filesystem"):
            mb.mirror(self.one,self.root)
        self.private.return_value=False
        with self.assertRaisesRegex(mb.MirrorError,"0700"):
            mb.mirror(self.one,self.root)

    def test_symlinks_refused(self):
        path=self.one/"attachments"/"link"
        try:
            path.symlink_to(self.source,target_is_directory=True)
        except OSError:
            # A standard Windows user may lack the CreateSymbolicLink privilege.
            real=Path.lstat
            def fake_lstat(p):
                if p.name=="session.key":
                    return SimpleNamespace(st_dev=real(p).st_dev,st_mode=stat.S_IFLNK)
                return real(p)
            with patch.object(Path, "lstat", fake_lstat), self.assertRaises(mb.MirrorError):
                mb.mirror(self.one,self.root)
            return
        with self.assertRaises(mb.MirrorError):
            mb.mirror(self.one,self.root)
        path.unlink()
        link=self.source/"secondary-link"
        link.symlink_to(self.root,target_is_directory=True)
        with self.assertRaises(mb.MirrorError):
            mb.mirror(self.one,link)

    def test_rotate_only_own_copies_after_reverification(self):
        two,three=self.snapshot(2),self.snapshot(3)
        for path in (self.one,two):
            mb.mirror(path,self.root)
        first=self.root/self.one.name
        foreign=self.root/"backup-20260101T100000Z-Abc123"
        shutil.copytree(first,foreign)
        manual=self.root/"backup-20260102T100000Z-Abc123"
        manual.mkdir()
        (manual/"untouched").write_bytes(b"manual")
        original=shutil.copyfileobj
        def corrupt(src,dest,**kwargs):
            original(src,dest,**kwargs)
            dest.write(b"bad")
        with patch.object(shutil,"copyfileobj",side_effect=corrupt),self.assertRaises(mb.MirrorError):
            mb.mirror(three,self.root)
        self.assertTrue(first.exists())
        self.assertFalse((self.root/three.name).exists())
        self.assertFalse(list(self.root.glob(".mirror-pending-*")))
        self.assertEqual(mb.mirror(three,self.root)["pruned"],1)
        self.assertEqual(set(self.root.iterdir()),{self.root/two.name,self.root/three.name,manual,foreign})
        self.assertEqual((manual/"untouched").read_bytes(),b"manual")
        self.assertTrue((foreign/"database.dump").exists())
        self.assertTrue((self.one/"database.dump").exists())

    def test_damaged_existing_copy_not_replaced_and_does_not_count_for_rotation(self):
        two,three=self.snapshot(2),self.snapshot(3)
        for path in (self.one,two):
            mb.mirror(path,self.root)
        damaged=self.root/two.name/"database.dump"
        damaged.write_bytes(b"changed")
        with self.assertRaises(mb.MirrorError):
            mb.mirror(two,self.root)
        self.assertEqual(damaged.read_bytes(),b"changed")
        self.assertEqual(mb.mirror(three,self.root)["pruned"],0)
        self.assertTrue((self.root/self.one.name).exists())


class StrictDefaultsTest(unittest.TestCase):
    def test_no_relaxed_defaults(self):
        def info(uid=0,mode=0o700,device=1):
            return SimpleNamespace(st_uid=uid,st_mode=mode,st_dev=device)
        self.assertTrue(mb._private(info()))
        self.assertFalse(mb._private(info(uid=7)))
        self.assertFalse(mb._private(info(mode=0o755)))
        self.assertFalse(mb._distinct(info(),info()))
        self.assertTrue(mb._distinct(info(),info(device=2)))

class LongTermBackupTest(unittest.TestCase):
    def test_years_of_month_ends_are_kept_alongside_daily_copies(self):
        from datetime import datetime, timezone
        spec=importlib.util.spec_from_file_location("prune",Path(__file__).parents[1]/"deploy"/"prune_backups.py")
        prune=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(prune)
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        for date in ("20230114","20230117","20230201","20260105","20261201","20261202"):
            d=root/("backup-"+date+"T010000Z-ABC123")
            d.mkdir()
            (d/"status").write_text("COMPLETE")
        expired,count=prune.select_expired(root,now=datetime(2026,12,3,tzinfo=timezone.utc),keep_min=1,keep_monthly=True)
        self.assertEqual(count,5)
        self.assertEqual([p.name[:15] for p in expired],["backup-20230114"])

    def test_backup_and_mirror_have_separate_outcomes(self):
        from monitoring import backup_status, utc_now
        import json
        p=Path(self.enterContext(tempfile.TemporaryDirectory()))/"status.json"
        with patch.dict(os.environ,{"ENV_BACKUP_STATUS_FILE":str(p)}):
            for state,overall in (("failed","degraded"),("complete","complete"),("off","complete")):
                p.write_text(json.dumps(dict(status="complete",finished_at=utc_now(),backup_id="backup-123",
                                              mirror=state,message="untrusted message")),encoding="utf-8")
                res=backup_status()
                self.assertEqual(res["status"],overall)
                self.assertNotIn("untrusted",res["message"])
