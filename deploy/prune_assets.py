#!/usr/bin/env python3
"""Preview old Vite assets by default. Never delete staging directories.

Supply absolute paths to bundle-manifest.json files archived by the publisher.
  python3 prune_assets.py --current CURRENT --previous PREVIOUS --retired OLDER
Repeat --retired for additional generations. Apply only the verified preview by
repeating the command with --apply PREVIEW_SHA256. Default age 30 days, minimum 7.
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

if __package__:
    from . import release_inventory as inventory
else:
    import release_inventory as inventory


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unique(pairs):
    result = dict(pairs)
    inventory.check(len(result)==len(pairs))
    return result


def read_manifest(path, mounted):
    inventory.check(path and path.is_absolute() and path.resolve(strict=True)==path)
    inventory.check(stat.S_ISREG(inventory.metadata(path,mounted).st_mode))
    data = json.loads(inventory.read_small(path,1<<20),object_pairs_hook=unique)
    digest = re.compile(r"[a-f0-9]{64}")
    inventory.check(isinstance(data,dict) and data.get("format")==1 and isinstance(data.get("index"),str)
                    and digest.fullmatch(data["index"]) and isinstance(data.get("assets"),dict))
    for name,value in data["assets"].items():
        inventory.check(inventory.ASSET.fullmatch(name) and isinstance(value,str) and digest.fullmatch(value))
    inventory.check(any(re.fullmatch(r"index-.{8}\.js",name) for name in data["assets"]))
    return data


def old_stages(mounted, now):
    # Inventory only. Never pass a temporary directory to the asset remover.
    root = inventory.STAGING
    inventory.check(root.resolve(strict=True)==root)
    device = inventory.metadata(root,mounted,staging_root=True).st_dev
    found = []
    for path in root.iterdir():
        if not inventory.RELEASE.fullmatch(path.name):
            continue
        try:
            info = inventory.metadata(path,mounted,device)
            if stat.S_ISDIR(info.st_mode) and max(info.st_mtime,info.st_ctime)<now-7*inventory.DAY:
                found.append(path.name)
        except (OSError,ValueError):
            continue
    return sorted(found)


def plan(args,mounted,now):
    root = inventory.STATIC
    bundle,index = root/"bundle",root/"index.html"
    inventory.check(root.resolve(strict=True)==root and args.days>=7)
    device = inventory.metadata(root,mounted).st_dev
    inventory.check(stat.S_ISDIR(inventory.metadata(bundle,mounted,device).st_mode))
    inventory.check(stat.S_ISREG(inventory.metadata(index,mounted,device).st_mode))
    html = inventory.read_small(index,1<<20)
    live = read_manifest(args.current,mounted)
    previous = read_manifest(args.previous,mounted)
    inventory.check(live["index"]==sha(html) and previous["index"]!=live["index"])
    refs = set(inventory.ASSET.findall(html.decode()))
    inventory.check(any(re.fullmatch(r"index-.{8}\.js",n) for n in refs) and refs<=live["assets"].keys())
    required = set(live["assets"]) | set(previous["assets"])
    retired = {}
    for path in args.retired:
        older = read_manifest(path,mounted)
        inventory.check(older["index"] not in (live["index"],previous["index"]))
        for name,digest in older["assets"].items():
            inventory.check(retired.setdefault(name,digest)==digest)
    hashes,links,files = {},{},{}
    protected = set(required)
    for path in bundle.iterdir():
        n = path.name
        inventory.check(inventory.ASSET.fullmatch(n))
        info = inventory.metadata(path,mounted,device)
        inventory.check(stat.S_ISREG(info.st_mode))
        data = inventory.read_small(path,16<<20)
        content = data.decode()
        inventory.check(not re.search(r"""\bimport\s*\(\s*[^'"\s]""",content))
        links[n] = set(inventory.ASSET.findall(content))
        hashes[n] = sha(data)
        files[n] = (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,hashes[n])
        if retired.get(n)!=hashes[n] or max(info.st_mtime,info.st_ctime)>=now-args.days*inventory.DAY:
            protected.add(n)
    for generation in (live,previous):
        inventory.check(all(hashes.get(n)==h for n,h in generation["assets"].items()))
    # A still-cached entry can lazy-load much older chunks. Protect the full
    # dependency tree of both releases, recent assets and all unowned files.
    todo = list(protected)
    while todo:
        n = todo.pop()
        inventory.check(n in links)
        todo.extend(links[n]-protected)
        protected.update(links[n])
    eligible = sorted(files.keys()-protected)
    signature = [args.days,live,previous,retired,files,eligible]
    return {"eligible":eligible,"bytes":sum(files[n][2] for n in eligible),"protected":len(protected),
            "fingerprint":sha(json.dumps(signature,sort_keys=True).encode())}


def apply(args):
    import fcntl
    inventory.check(sys.platform=="linux" and os.geteuid()==0 and
                    inventory.STATIC==Path("/opt/env-workbench/static") and
                    inventory.LOCK.resolve(strict=True)==inventory.LOCK)
    with inventory.LOCK.open("rb") as lock:
        inventory.check(os.path.samestat(inventory.metadata(inventory.LOCK,inventory.mounts()),os.fstat(lock.fileno())))
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        directory = inventory.STATIC/"bundle"
        fd = os.open(directory,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
        try:
            mounted = inventory.mounts()
            inventory.check(os.path.samestat(inventory.metadata(directory,mounted),os.fstat(fd)))
            verified = plan(args,mounted,time.time())
            inventory.check(verified["fingerprint"]==args.apply)
            for name in verified["eligible"]:
                inventory.check(inventory.ASSET.fullmatch(name))
                os.unlink(name,dir_fd=fd)
            return {"removed":verified["eligible"],"bytes":verified["bytes"]}
        finally:
            os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current",type=Path)
    parser.add_argument("--previous",type=Path)
    parser.add_argument("--retired",action="append",default=[],type=Path)
    parser.add_argument("--days",type=int,default=30)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run",action="store_true")
    mode.add_argument("--apply",metavar="PREVIEW_SHA256")
    args = parser.parse_args(argv)
    report = {"mode":"apply" if args.apply else "dry-run"}
    try:
        mounted,now = inventory.mounts(),time.time()
        report["staging_report_only"] = old_stages(mounted,now)
        report["assets"] = apply(args) if args.apply else plan(args,mounted,now)
    except (OSError,ValueError,RecursionError,ImportError):
        report["assets"] = {"skipped":"unverified inventory, release manifests or filesystem"}
        print(json.dumps(report,sort_keys=True))
        return 1
    print(json.dumps(report,sort_keys=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
