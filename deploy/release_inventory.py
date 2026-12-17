#!/usr/bin/env python3
"""Read-only release inventory by default. No service, DB, backup or attachment access.

Only the legacy system.py staging layout is eligible. An optional removal takes
one exact name and its preview fingerprint, under the publisher's existing lock.
Static assets are ALWAYS report-only: open tabs and rollbacks may still need them.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time


STAGING = Path("/var/tmp")
STATIC = Path("/opt/env-workbench/static")
LOCK = Path("/run/lock/env-workbench-release.lock")
RELEASE = re.compile(r"gpm-system-release-[A-Za-z0-9]{8}")
ASSET = re.compile(r"[A-Za-z0-9_-]+-[A-Za-z0-9_-]{8}\.(?:js|css)")
DAY = 86400
OWNER_UID = 0
LAYOUT = {"candidate", "release.zip", "release-plan.json", "system.py", "passed", "published",
          "backup-path", "pg-qa.log", "guide-state"}
SOURCE_DIRS = {
    "static": {".js", ".css", ".html", ".ico"},
    "prompts": {".md"},
    "help_guides": {".md", ".pdf"},
    "deploy": {".sql", ".py", ".sh", ".service", ".timer", ".conf", ".cjs"},
    "tests": {".py", ".cjs", ".mjs", ".json", ".md"},
    "references": {".md", ".json", ".pdf", ".csv", ".docx", ".xls"},
    "frontend": {".jsx", ".js", ".css", ".json", ".html"},
}


class Uncertain(ValueError):
    pass


def check(condition):
    if not condition:
        raise Uncertain("Unverified release or filesystem layout")


def mounts():
    # os.path.ismount alone misses bind mounts on the same filesystem.
    result = set()
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = line.split()
        check(len(fields) > 6 and fields[4].startswith("/"))
        result.add(Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])))
    check(Path("/") in result)
    return result


def metadata(path, mounted, device=None, *, staging_root=False):
    check(path not in mounted)
    st = path.lstat()
    check(st.st_uid == OWNER_UID and (device is None or st.st_dev == device))
    check(stat.S_ISDIR(st.st_mode) or (stat.S_ISREG(st.st_mode) and st.st_nlink == 1))
    if os.name == "posix":
        check(not (st.st_mode & 0o022) or (staging_root and st.st_mode & stat.S_ISVTX))
    return st


def read_small(path, limit):
    check(path.lstat().st_size <= limit)
    with path.open("rb") as stream:
        content = stream.read(limit + 1)
    check(len(content) <= limit)
    return content


def inspect_stage(stage, mounted, device):
    check(RELEASE.fullmatch(stage.name))
    stats = {}

    def visit(path):
        st = metadata(path, mounted, device)
        key = path.relative_to(stage).as_posix()
        stats[key] = st
        check(len(stats) <= 20000 and len(Path(key).parts) <= 15)
        if stat.S_ISDIR(st.st_mode):
            for child in path.iterdir():
                if path == stage:
                    check(child.name in LAYOUT)
                else:
                    check(not child.name.startswith(".") and child.name.lower() not in {
                        "attachments", "data", "exports", "secrets", "backups", "credentials"})
                visit(child)

    visit(stage)
    check(all(k in stats and stat.S_ISREG(stats[k].st_mode) for k in LAYOUT - {"candidate"}))
    check("candidate/app.py" in stats and stat.S_ISREG(stats["candidate/app.py"].st_mode))
    for name, st in stats.items():
        parts = Path(name).parts
        if len(parts) == 2 and parts[0] == "candidate":
            check(parts[1] in SOURCE_DIRS if stat.S_ISDIR(st.st_mode) else
                  bool(re.fullmatch(r"[a-zA-Z0-9_]+\.py|schema[.a-z]*\.sql|requirements\.txt|"
                                    r"rohs_catalog_2026-11-19\.json|supplemental_catalog\.json", parts[1])))
        elif len(parts) > 2 and stat.S_ISREG(st.st_mode):
            check(Path(name).suffix in SOURCE_DIRS.get(parts[1], set()) or
                  name == "candidate/tests/fixtures/synthetic-blank.xls")
            if parts[1] == "static":
                check(name in {"candidate/static/index.html", "candidate/static/favicon.ico"} or
                      (len(parts) == 4 and parts[2] == "bundle" and ASSET.fullmatch(parts[3])))

    plan_bytes = read_small(stage / "release-plan.json", 4 << 20)
    digest = hashlib.sha256(plan_bytes).hexdigest().encode()
    check(all(read_small(stage / name, 64) == digest for name in ("passed", "published")))
    plan = json.loads(plan_bytes)
    check(isinstance(plan, dict) and plan.get("scope") == "prepare")
    check(isinstance(plan.get("files"), dict) and plan["files"] and
          isinstance(plan.get("checks"), dict) and plan["checks"] and plan.get("test_names"))
    for group in ("checks", "files"):
        for key, record in plan[group].items():
            check(group == "checks" or isinstance(record, dict))
            expected = record if group == "checks" else record.get("new")
            relative = "candidate/" + key
            check(relative in stats and stat.S_ISREG(stats[relative].st_mode))
            check(hashlib.sha256(read_small(stage / relative, 16 << 20)).hexdigest() == expected)
    # The rollback path is checked as inert text only. Never follow it.
    check(re.fullmatch(rb"/var/lib/env-workbench/config-backups/system-optimization-[0-9]{8}T[0-9]{12}Z",
                       read_small(stage / "backup-path", 128)))
    signature = [(k, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                 for k, s in sorted(stats.items())]
    fingerprint = hashlib.sha256(digest + json.dumps(signature).encode()).hexdigest()
    return {"name": stage.name, "fingerprint": fingerprint,
            "published": stats["published"].st_mtime_ns,
            "last_change": max(max(st.st_mtime, st.st_ctime) for st in stats.values()),
            "bytes": sum(s.st_size for s in stats.values() if stat.S_ISREG(s.st_mode))}


def stages(root, mounted, now):
    check(root.resolve(strict=True) == root)
    device = metadata(root, mounted, staging_root=True).st_dev
    kept, verified = [], []
    for stage in root.iterdir():
        if not RELEASE.fullmatch(stage.name):
            continue
        try:
            verified.append(inspect_stage(stage, mounted, device))
        except (OSError, ValueError, RecursionError):
            kept.append({"name": stage.name, "reason": "unverified"})
    verified.sort(key=lambda row: row["published"], reverse=True)
    eligible = []
    for row in verified:
        if len(verified) <= 2 or row["published"] >= verified[1]["published"]:
            reason = "most_recent"
        elif row["last_change"] >= now - 7 * DAY:
            reason = "recent_change"
        else:
            eligible.append(row)
            continue
        kept.append({"name": row["name"], "reason": reason})
    return {"eligible": eligible, "keep": kept}


def assets(root, mounted, now):
    """Only count unreferenced candidates. Do not infer permission to remove."""
    check(root.resolve(strict=True) == root)
    index, bundle = root / "index.html", root / "bundle"
    device = metadata(root, mounted).st_dev
    metadata(index, mounted, device)
    metadata(bundle, mounted, device)
    entries = {}
    for path in bundle.iterdir():
        check(ASSET.fullmatch(path.name))
        st = metadata(path, mounted, device)
        check(stat.S_ISREG(st.st_mode))
        entries[path.name] = st
    active = set(ASSET.findall(read_small(index, 1 << 20).decode()))
    check(any(re.fullmatch(r"index-.{8}\.js", n) for n in active))
    protected = {n for n, st in entries.items() if max(st.st_mtime, st.st_ctime) >= now - 30 * DAY}
    for suffix in (".js", ".css"):
        old = sorted((n for n in entries if n not in active and n.startswith("index-") and n.endswith(suffix)),
                     key=lambda n: entries[n].st_mtime_ns, reverse=True)
        if old:
            cutoff = entries[old[1] if len(old) > 1 else old[0]].st_mtime_ns
            protected.update(n for n in old if entries[n].st_mtime_ns >= cutoff)
    todo, visited = list(protected | active), set()
    while todo:
        name = todo.pop()
        if name in visited:
            continue
        check(name in entries)
        visited.add(name)
        content = read_small(bundle / name, 16 << 20).decode()
        check(not re.search(r"\bimport\s*\(\s*[^'\x22\s]", content))
        todo.extend(set(ASSET.findall(content)) - visited)
    review = sorted(entries.keys() - visited)
    return {"report_only": True, "protected": len(visited), "review": review,
            "review_bytes": sum(entries[name].st_size for name in review)}


def remove_stage(name, fingerprint):
    import fcntl
    import shutil
    check(RELEASE.fullmatch(name) and re.fullmatch(r"[a-f0-9]{64}", fingerprint))
    check(sys.platform == "linux" and os.geteuid() == 0 and shutil.rmtree.avoids_symlink_attacks)
    check(STAGING == Path("/var/tmp") and LOCK.resolve(strict=True) == LOCK)
    with LOCK.open("rb") as lock:
        check(os.path.samestat(metadata(LOCK, mounts()), os.fstat(lock.fileno())))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        approved = stages(STAGING, mounts(), time.time())["eligible"]
        check(any(row["name"] == name and row["fingerprint"] == fingerprint for row in approved))
        fd = os.open(STAGING, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            mounted = mounts()
            root = metadata(STAGING, mounted, staging_root=True)
            check(os.path.samestat(root, os.fstat(fd)))
            current = inspect_stage(STAGING / name, mounted, root.st_dev)
            check(current["fingerprint"] == fingerprint and current["last_change"] < time.time() - 7 * DAY)
            shutil.rmtree(name, dir_fd=fd)
        finally:
            os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove-stage", nargs=2, metavar=("EXACT_NAME", "PREVIEW_FINGERPRINT"))
    args = parser.parse_args(argv)
    if args.remove_stage:
        remove_stage(*args.remove_stage)
        print(json.dumps({"removed": args.remove_stage[0]}))
        return
    mounted, now = mounts(), time.time()
    report = {"mode": "preview", "staging": stages(STAGING, mounted, now)}
    try:
        report["assets"] = assets(STATIC, mounted, now)
    except (OSError, ValueError):
        report["assets"] = {"report_only": True, "reason": "unverified"}
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
