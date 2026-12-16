#!/usr/bin/env python3
"""Publish independent, verified GPM recovery copies on a second filesystem.

The source and mirror parent must be private root directories. The CLI has
no switches for bypassing checksum, ownership, filesystem or space checks.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


MARKER = ".gpm-mirror-v1"
META = {"status", "SHA256SUMS", "database-contents.txt", "checks.log"}
REQUIRED = {"database.dump", "application.env", "session.key", "source.tar.gz"}
MIN_FREE = 30 * 1024**3


class MirrorError(ValueError):
    pass


def _name_ok(name):
    match = re.fullmatch(r"backup-(\d{8}T\d{6}Z)-[a-zA-Z0-9_-]+", name)
    if not match:
        return False
    try:
        datetime.strptime(match[1], "%Y%m%dT%H%M%SZ")
        return True
    except ValueError:
        return False


def _private(info):
    return info.st_uid == 0 and stat.S_IMODE(info.st_mode) == 0o700


def _directory(path):
    if not path.is_absolute() or ".." in path.parts or path == path.parent:
        raise MirrorError("invalid directory")
    for parent in (*reversed(path.parents), path):
        if not stat.S_ISDIR(parent.lstat().st_mode):
            raise MirrorError("directory must exist without symbolic links")
    info = path.stat()
    if not _private(info):
        raise MirrorError("directory must be owned by root with mode 0700")
    return info


def _distinct(source, root):
    return source.st_dev != root.st_dev


@contextmanager
def _lock(root):
    import fcntl
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def _sync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _space(root, needed):
    usage = shutil.disk_usage(root)
    if usage.free - needed < max(MIN_FREE, (usage.total + 3) // 4):
        raise MirrorError("insufficient space to preserve 30 GiB and 25% free")


def _walk(folder, device):
    for entry in folder.iterdir():
        info = entry.lstat()
        if info.st_dev != device or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise MirrorError("symlink, special file or nested device rejected")
        if stat.S_ISDIR(info.st_mode):
            if entry.is_mount():
                raise MirrorError("nested mount rejected")
            yield entry, None
            yield from _walk(entry, device)
        else:
            yield entry, info


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _verify(folder, *, marked=False):
    """Return the complete file inventory, including the manifest and logs."""
    device = _directory(folder).st_dev
    dirs, files = [], {}
    for entry, info in _walk(folder, device):
        name = entry.relative_to(folder).as_posix()
        if info is None:
            dirs.append(name)
        elif not marked or name != MARKER:
            files[name] = info.st_size
    if MARKER in dirs or MARKER in files or not {"status", "SHA256SUMS"} <= files.keys():
        raise MirrorError("unexpected or missing backup metadata")
    if (folder / "status").read_bytes() not in (b"COMPLETE", b"COMPLETE\n"):
        raise MirrorError("backup not complete")
    expected = {}
    with (folder / "SHA256SUMS").open(encoding="utf8") as manifest:
        for line in manifest:
            m = re.fullmatch(r"([0-9a-f]{64}) [ *]([^\r\n\\]+)\n?", line)
            # Only an exact member of the enumerated regular files is legal.
            if not m or m[2] not in files or m[2] in expected:
                raise MirrorError("invalid checksum manifest entry")
            expected[m[2]] = m[1]
    if not REQUIRED <= expected.keys() or files.keys() - expected.keys() - META:
        raise MirrorError("incomplete checksum manifest")
    hashes = {}
    for name in sorted(files):
        hashes[name] = _digest(folder / name)
        if name in expected and expected[name] != hashes[name]:
            raise MirrorError("backup checksum mismatch")
    inventory = json.dumps([sorted(dirs), hashes], separators=(",", ":")).encode()
    return dirs, files, hashlib.sha256(inventory).hexdigest()


def _marker(root, folder, name, checksum):
    # Bind rotation authority to this exact local directory and inventory.
    return json.dumps([MARKER, root.stat().st_ino, folder.stat().st_ino, name, checksum]).encode()


def _owned(root, path):
    if _directory(path).st_dev != root.stat().st_dev or path.is_mount():
        raise MirrorError("nested mirror mount")
    marker = path / MARKER
    info = marker.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != root.stat().st_uid or info.st_size > 512:
        raise MirrorError("invalid mirror marker")
    checksum = _verify(path, marked=True)[2]
    if marker.read_bytes() != _marker(root, path, path.name, checksum):
        raise MirrorError("mirror marker does not match")
    return checksum


def _rotate(root, current):
    # Ignore foreign, modified and incomplete copies. Keep this run and at
    # least one other known-good copy, even if an older backup is replayed.
    good = []
    for path in sorted(root.iterdir(), reverse=True):
        if path == current or not _name_ok(path.name):
            continue
        try:
            _owned(root, path)
        except (OSError, ValueError):
            continue
        good.append(path)
    removed = []
    for path in good[1:]:
        if path.name >= current.name:
            continue
        shutil.rmtree(path)
        removed.append(path.name)
    if removed:
        _sync(root)
    return removed


def _publish(source, root, target, dirs, files, checksum):
    needed = sum(files.values()) + (len(files) + len(dirs) + 2) * 8192
    _space(root, needed)
    temp = Path(tempfile.mkdtemp(prefix=".mirror-pending-", dir=root))
    try:
        for name in dirs:
            (temp / name).mkdir(mode=0o700)
        for name, size in files.items():
            with (source / name).open("rb") as src, (temp / name).open("xb") as dest:
                os.chmod(temp / name, 0o600)
                shutil.copyfileobj(src, dest, length=1024 * 1024)
                dest.flush()
                os.fsync(dest.fileno())
            needed -= size + 8192
            _space(root, needed)
        if _verify(temp)[2] != checksum:
            raise MirrorError("copy verification failed")
        with (temp / MARKER).open("xb") as marker:
            marker.write(_marker(root, temp, target.name, checksum))
            marker.flush()
            os.fsync(marker.fileno())
        for name in reversed(dirs):
            _sync(temp / name)
        _sync(temp)
        _space(root, 0)
        if os.path.lexists(target):
            raise MirrorError("mirror destination already exists")
        temp.rename(target)
        _sync(root)
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def mirror(source, root):
    source, root = Path(source), Path(root)
    if not _name_ok(source.name) or source in root.parents or root in source.parents:
        raise MirrorError("invalid source or directory overlap")
    if not _distinct(_directory(source), _directory(root)):
        raise MirrorError("mirror requires a different filesystem")
    target = root / source.name
    with _lock(root):
        dirs, files, checksum = _verify(source)
        exists = os.path.lexists(target)
        if exists:
            if _owned(root, target) != checksum:
                raise MirrorError("mirror destination conflict")
        else:
            _publish(source, root, target, dirs, files, checksum)
        removed = _rotate(root, target)
    return dict(backup_id=source.name, files=len(files), bytes=sum(files.values()),
                created=not exists, pruned=len(removed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("root")
    args = parser.parse_args()
    os.umask(0o077)
    if os.geteuid() != 0:
        parser.error("root is required")
    try:
        print(json.dumps(mirror(args.source, args.root)))
    except (OSError, ValueError) as exc:
        print(str(exc) if isinstance(exc, MirrorError) else type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
