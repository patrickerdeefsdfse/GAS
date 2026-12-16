#!/usr/bin/env python3
"""Rotate daily and weekly backups only after verifying the month's retained snapshot."""
import hashlib
import os
import re
import shutil
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKUP_PATTERN = re.compile(r"^backup-(\d{8}T\d{6}Z)-[A-Za-z0-9_-]+$")


def parse_backup_time(name):
    match = BACKUP_PATTERN.fullmatch(name)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _env_int(name, default, minimum=0):
    raw = os.environ.get(name, str(default)).strip()
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _mounts():
    # st_dev and is_mount() cannot identify Linux same-device bind mounts.
    if not sys.platform.startswith("linux"):
        return set()
    paths = set()
    with open("/proc/self/mountinfo", encoding="utf8", errors="surrogateescape") as stream:
        for line in stream:
            fields = line.split()
            if len(fields) < 6:
                raise ValueError("Invalid mount information")
            paths.add(Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])))
    if not paths:
        raise ValueError("Missing mount information")
    return paths


def _identity(folder, device, mounts):
    if any(folder == mount or folder in mount.parents for mount in mounts):
        raise ValueError("Mounted backup tree")
    info = folder.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_dev != device or folder.is_mount()
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Unsafe backup directory")
    state = _status(folder)
    if state not in ("COMPLETE", "FAILED"):
        raise ValueError("Unexpected backup state")
    return info.st_ino, info.st_mtime_ns, state


def _files(folder, device, mounts):
    _identity(folder, device, mounts)
    pending = [folder]
    while pending:
        directory = pending.pop()
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_dev != device or directory.is_mount()
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("Unsafe backup directory")
        with os.scandir(directory) as files:
            for item in files:
                # Windows DirEntry.stat may omit st_dev; lstat consults the filesystem.
                info = os.lstat(item.path)
                if info.st_dev != device or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError("Nested filesystem or junction")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(item.path))
                elif stat.S_ISREG(info.st_mode):
                    yield Path(item.path)
                else:
                    raise ValueError("Unsupported backup entry")


def _verify_month(folder, device, mounts):
    # Only the selected retention point is read in full. Never follow a file
    # path from a checksum list unless independently found inside that backup.
    inventory = {p.relative_to(folder).as_posix() for p in _files(folder, device, mounts)}
    required = {"database.dump", "session.key", "application.env", "source.tar.gz"}
    if "SHA256SUMS" not in inventory or _status(folder) != "COMPLETE":
        raise ValueError("Missing monthly backup")
    if ("chemical-dictionary.fingerprint" in inventory or "chemical-dictionary.dump" in inventory
            or ("RESTORE.txt" in inventory and b"chemical-dictionary.dump" in (folder/"RESTORE.txt").read_bytes())):
        required.update(("chemical-dictionary.dump","chemical-dictionary.fingerprint"))
    hashes = {}
    with (folder/"SHA256SUMS").open(encoding="utf8") as stream:
        for line in stream:
            match = re.fullmatch(r"([0-9a-f]{64}) [ *]([^\r\n\\]+)\n?", line)
            if not match or match[2] not in inventory or match[2] in hashes:
                raise ValueError("Invalid backup checksum entry")
            hashes[match[2]] = match[1]
    if (not required <= hashes.keys() or
            inventory - hashes.keys() - {"status","SHA256SUMS","checks.log","database-contents.txt"}):
        raise ValueError("Incomplete backup checksum list")
    for name, expected in hashes.items():
        with (folder / name).open("rb") as stream:
            if name in required and os.fstat(stream.fileno()).st_size == 0:
                raise ValueError("Empty critical backup file")
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError("Monthly backup checksum mismatch")


def _status(entry):
    data = entry / "status"
    info = data.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 64:
        return ""
    return data.read_text(encoding="utf-8").strip()


def select_expired(root, *, current=None, now=None, keep_daily=14, keep_weekly=8, keep_min=7, keep_failed_days=7, keep_monthly=False):
    root = Path(root).resolve()
    current_resolved = Path(current).resolve() if current else None
    now = now or datetime.now(timezone.utc)
    complete = []
    failed = []
    for entry in root.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        resolved = entry.resolve()
        if resolved == current_resolved or resolved.parent != root:
            continue
        stamp = parse_backup_time(entry.name)
        if stamp is None:
            continue
        try:
            state = _status(entry)
        except (OSError, ValueError):
            continue
        if state == "COMPLETE":
            complete.append((stamp, entry))
        elif state == "FAILED":
            failed.append((stamp, entry))
        # Never prune IN_PROGRESS or unrecognized backup directories.

    complete.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    kept = set()
    for _, entry in complete[:max(1, keep_min)]:
        kept.add(entry)
    daily_cutoff = now - timedelta(days=max(0, keep_daily))
    weekly_cutoff = now - timedelta(weeks=max(0, keep_weekly))
    seen_weeks = set()
    for stamp, entry in complete:
        if stamp >= daily_cutoff:
            kept.add(entry)
        elif stamp >= weekly_cutoff:
            week_key = stamp.isocalendar()[:2]
            if week_key not in seen_weeks:
                seen_weeks.add(week_key)
                kept.add(entry)

    if keep_monthly:
        months = set()
        for stamp, entry in complete:
            key = (stamp.year, stamp.month)
            if key not in months:
                kept.add(entry)
                months.add(key)

    expired = [entry for _, entry in complete if entry not in kept]
    failed_cutoff = now - timedelta(days=max(0, keep_failed_days))
    for stamp, entry in failed:
        if stamp < failed_cutoff:
            expired.append(entry)
    return expired, len(kept)


def prune(root, *, current=None, now=None, keep_daily=None, keep_weekly=None, keep_min=None, keep_failed_days=None):
    keep_daily = _env_int("ENV_BACKUP_KEEP_DAILY", 14, 1) if keep_daily is None else keep_daily
    keep_weekly = _env_int("ENV_BACKUP_KEEP_WEEKLY", 8, 0) if keep_weekly is None else keep_weekly
    keep_min = _env_int("ENV_BACKUP_KEEP_MIN", 7, 1) if keep_min is None else keep_min
    keep_failed_days = _env_int("ENV_BACKUP_KEEP_FAILED_DAYS", 7, 0) if keep_failed_days is None else keep_failed_days
    root = Path(root)
    if root.is_symlink():
        raise ValueError("Backup root cannot be a symbolic link")
    root = root.resolve(strict=True)
    if root == root.parent:
        raise ValueError("Unsafe backup root")
    device = root.stat().st_dev
    monthly = os.environ.get("ENV_BACKUP_KEEP_MONTHLY") == "1"
    expired, kept_count = select_expired(
        root, current=current, now=now,
        keep_daily=keep_daily, keep_weekly=keep_weekly, keep_min=keep_min, keep_failed_days=keep_failed_days,
        keep_monthly=monthly,
    )
    groups = {}
    for entry in expired:
        groups.setdefault(entry.name[7:13], []).append(entry)
    anchors = {}
    active = Path(current).resolve() if current else None
    if groups:
        for entry in sorted(root.iterdir(), reverse=True):
            month = entry.name[7:13]
            if (month not in groups or month in anchors or entry == active or
                    not parse_backup_time(entry.name) or entry.is_symlink() or not entry.is_dir()):
                continue
            try:
                if _status(entry) == "COMPLETE":
                    anchors[month] = entry
            except (OSError, ValueError):
                continue
    removed = []
    skipped = []
    for month, entries in groups.items():
        try:
            mounts = _mounts()
            # Validate all target trees first, before pruning even one of them.
            # An old daily-only caller can still rotate empty status markers,
            # but a real backup always needs a verified, surviving replacement.
            before = {entry: _identity(entry, device, mounts) for entry in entries}
            payload = False
            for entry in entries:
                for item in _files(entry, device, mounts):
                    if item != entry / "status":
                        payload = True
            if monthly or payload:
                anchor = anchors.get(month)
                if anchor is None or anchor in entries:
                    raise ValueError("No protected copy for this month")
                before[anchor] = _identity(anchor, device, mounts)
                _verify_month(anchor, device, mounts)
            # Verification of a large database can take minutes. Recheck mounts
            # and completion markers immediately before destructive work.
            latest = _mounts()
            for entry, original in before.items():
                if entry.parent != root or _identity(entry, device, latest) != original:
                    raise ValueError("Backup changed during rotation")
        except (OSError, ValueError):
            skipped.append(month)
            continue
        for entry in entries:
            shutil.rmtree(entry)
            removed.append(entry.name)
    return {"kept": kept_count, "removed": removed, "skipped_months": skipped}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: prune_backups.py BACKUP_ROOT [CURRENT_BACKUP_DIR]")
    os.environ["ENV_BACKUP_KEEP_MONTHLY"] = "1"
    result = prune(sys.argv[1], current=sys.argv[2] if len(sys.argv) > 2 else None)
    print(f"BACKUP_RETENTION kept={result['kept']} pruned={len(result['removed'])}")
    if result["skipped_months"]:
        print("BACKUP_RETENTION skipped unsafe months: "+",".join(result["skipped_months"]), file=sys.stderr)
        raise SystemExit(1)
