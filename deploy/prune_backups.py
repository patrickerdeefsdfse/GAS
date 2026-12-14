#!/usr/bin/env python3
"""Apply daily + weekly backup retention without ever touching active or minimum-kept backups."""
import os
import re
import shutil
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


def select_expired(root, *, current=None, now=None, keep_daily=14, keep_weekly=8, keep_min=7, keep_failed_days=7):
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
            state = (entry / "status").read_text(encoding="utf-8").strip()
        except OSError:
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
    expired, kept_count = select_expired(
        root, current=current, now=now,
        keep_daily=keep_daily, keep_weekly=keep_weekly, keep_min=keep_min, keep_failed_days=keep_failed_days,
    )
    removed = []
    for entry in expired:
        shutil.rmtree(entry)
        removed.append(entry.name)
    return {"kept": kept_count, "removed": removed}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: prune_backups.py BACKUP_ROOT [CURRENT_BACKUP_DIR]")
    result = prune(sys.argv[1], current=sys.argv[2] if len(sys.argv) > 2 else None)
    print(f"BACKUP_RETENTION kept={result['kept']} pruned={len(result['removed'])}")
