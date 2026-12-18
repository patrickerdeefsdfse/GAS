"""Install ERP-only Nginx error responses in the workbench site.

Preview: python3 deploy/erp_nginx_errors.py SITE --output PREVIEW
Install: python3 deploy/erp_nginx_errors.py /etc/nginx/sites-available/env-workbench --install
The installer keeps a timestamped backup and validates Nginx before reloading.
"""
import argparse
import datetime
import os
from pathlib import Path
import re

import stat
import subprocess
import tempfile

BEGIN = "# BEGIN env-workbench ERP gateway errors"
END = "# END env-workbench ERP gateway errors"
HANDLERS = {
    413: "请求内容过大",
    502: "环保服务暂时无法连接",
    504: "环保服务响应超时",
}
ERP_LOCATION = r"location ~ ^/(?:Authentication/GetToken$|SyncService(?:/|$)|api/erp/v[12](?:/|$))"
CATCHALL = re.compile(r"^(?P<indent>[ \t]*)location[ \t]+/[ \t]*\{[ \t]*\r?\n(?P<body>(?:[^{}]*?))^(?P=indent)\}[ \t]*(?=\r?$)",re.M)


def render(current):
    if BEGIN in current or END in current:
        # Rebuild the generated block from the current catch-all, including
        # any new entry-port headers. Never swallow unrelated locations.
        managed = re.search(r"(?m)^[ \t]*"+re.escape(BEGIN)+r"[ \t]*\r?\n(?P<body>[\s\S]*?)"
                            r"^[ \t]*"+re.escape(END)+r"[ \t]*(?:\r?\n|\Z)",current)
        if not managed or current.count(BEGIN)!=1 or current.count(END)!=1:
            raise ValueError("Incomplete ERP Nginx configuration")
        locations = [s.strip() for s in managed["body"].splitlines() if s.lstrip().startswith("location ")]
        expected = [ERP_LOCATION+" {"]+[f"location @env_workbench_erp_{code} {{" for code in HANDLERS]
        if locations!=expected:
            raise ValueError("Unexpected location in managed ERP Nginx configuration")
        current = current[:managed.start()]+current[managed.end():]
    candidates = [m for m in CATCHALL.finditer(current)
                  if re.search(r"^\s*proxy_pass\s+http://127\.0\.0\.1:8765;\s*$",m["body"],re.M)]
    if len(candidates) != 1:
        raise ValueError("Expected one unambiguous workbench proxy location")
    target = candidates[0]
    # Duplicate the exact effective site proxy directives and keep the original location intact.
    # Abort on unfamiliar routing syntax instead of copying rewrites or an interception policy.
    for raw in target["body"].splitlines():
        directive = raw.split("#",1)[0].strip()
        if re.fullmatch(r"access_log\s+(?:/var/log/nginx/access\.log\s+gpm_path_only|off);",directive):
            continue
        if directive and not re.fullmatch(r"proxy_(?:pass|set_header|read_timeout|send_timeout|connect_timeout|http_version|buffering|request_buffering)\s+[^;]+;",directive):
            raise ValueError("Unrecognized directive in workbench proxy location")
    indent=target["indent"]
    lines = [BEGIN,ERP_LOCATION+" {"]
    for code in HANDLERS:
        lines.append(f"    error_page {code} = @env_workbench_erp_{code};")
    lines += ["    proxy_intercept_errors off;",target["body"].rstrip("\r\n"),"}"]
    # Preserve the copied proxy block's indentation relative to its original location.
    copied=len(lines)-2
    for code,message in HANDLERS.items():
        lines.extend([f"location @env_workbench_erp_{code} {{","    default_type application/json;",
                      f"""    return {code} '{{"STATUSCODE":{code},"MESSAGE":"{message}","DATA":null}}';""","}"])
    lines.append(END)
    block="\n".join(line if i==copied else indent+line for i,line in enumerate(lines))+"\n"
    return current[:target.start()]+block+current[target.start():]


def atomic_write(path, data, reference):
    mode=stat.S_IMODE(reference.st_mode)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staging=Path(temp.name)
        try:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
            os.fchmod(temp.fileno(),mode)
            os.fchown(temp.fileno(),reference.st_uid,reference.st_gid)
            os.replace(staging,path)
        finally:
            staging.unlink(missing_ok=True)


def install(site, output):
    import fcntl
    if os.geteuid()!=0 or site!=Path("/etc/nginx/sites-available/env-workbench"):
        raise ValueError("Install only to the workbench Nginx site as root")
    with Path("/run/lock/env-workbench-nginx-errors.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        original=site.read_bytes()
        if original==output:
            print("ERP configuration already installed")
            return
        if render(original.decode()).encode()!=output:
            raise RuntimeError("The site changed during validation")
        reference=site.stat()
        backup_dir=Path("/var/lib/env-workbench/config-backups")
        backup_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
        suffix=datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup=backup_dir/f"nginx-erp-{suffix}.conf"
        with backup.open("xb") as f:
            os.fchmod(f.fileno(),0o600)
            f.write(original)
        try:
            atomic_write(site,output,reference)
            subprocess.run(["nginx","-t"],check=True)
            subprocess.run(["systemctl","reload","nginx"],check=True)
        except BaseException:
            atomic_write(site,original,reference)
            subprocess.run(["nginx","-t"],check=True)
            subprocess.run(["systemctl","reload","nginx"],check=True)
            raise
        print("Previous site:",backup)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site",type=Path)
    target=parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--output",type=Path)
    target.add_argument("--install",action="store_true")
    args=parser.parse_args()
    site=args.site.resolve(strict=True)
    result=render(site.read_bytes().decode()).encode()
    if args.install:
        install(site,result)
    else:
        if args.output.resolve()==site:raise ValueError("Preview output must be a separate file")
        args.output.write_bytes(result)
