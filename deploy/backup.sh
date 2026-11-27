#!/usr/bin/env bash
set -euo pipefail
umask 077
test "$(id -u)" = 0 || { echo 'Run as root.'; exit 1; }
backup_dir=''
publish_backup_status() {
    python3 - "$1" "$backup_dir" <<'PY'
import grp,json,os,tempfile,sys
from datetime import datetime,timezone
from pathlib import Path
target=Path(os.environ.get('ENV_BACKUP_STATUS_FILE','/var/lib/env-workbench-monitoring/backup-status.json'))
directory=target.parent
directory.mkdir(mode=0o750,exist_ok=True)
gid=grp.getgrnam('envworkbench').gr_gid
os.chown(directory,0,gid)
directory.chmod(0o750)
status=sys.argv[1]
record=dict(status=status,finished_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
            backup_id=Path(sys.argv[2]).name if sys.argv[2] else None,
            message='备份完成并通过校验' if status=='complete' else '备份失败，请管理员查看备份任务日志')
fd,temporary=tempfile.mkstemp(prefix='.status-',dir=directory)
try:
    with os.fdopen(fd,'w',encoding='utf-8') as stream:
        json.dump(record,stream,ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.chown(temporary,0,gid)
    os.chmod(temporary,0o640)
    os.replace(temporary,target)
finally:
    Path(temporary).unlink(missing_ok=True)
PY
}
backup_exit() {
    result=$?
    if [ "$result" != 0 ]; then
        set +e
        if [ -n "$backup_dir" ]; then printf 'FAILED\n' > "$backup_dir/status"; fi
        publish_backup_status failed
    fi
    exit "$result"
}
trap backup_exit EXIT
configuration="${ENV_BACKUP_CONFIG_FILE:-/etc/env-workbench.env}"
set -a
source "$configuration"
set +a
backup_root="${1:-/var/lib/env-workbench/backups}"
if [ "$#" = 0 ] && mountpoint -q /data; then
    backup_root=/data/env-workbench/backups
fi
install -d -m 700 "$backup_root"
backup_dir="$(mktemp -d "$backup_root/backup-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")"
printf 'IN_PROGRESS\n' > "$backup_dir/status"

# Originals are immutable. Copy after the DB snapshot so every referenced file exists in the backup.
runuser -u envworkbench --preserve-environment -- pg_dump --format=custom "$ENV_DATABASE_URL" > "$backup_dir/database.dump"
install -d -m 700 "$backup_dir/attachments"
previous_attachments=$(python3 - "$backup_root" "$backup_dir" <<'PY'
from pathlib import Path
import sys
root,current=(Path(value).resolve() for value in sys.argv[1:])
candidates=[]
for entry in root.iterdir():
    if entry.is_symlink() or not entry.is_dir() or entry.resolve()==current or not entry.name.startswith('backup-'):
        continue
    try:
        if (entry/'status').read_text().strip()=='COMPLETE' and (entry/'attachments').is_dir():
            candidates.append(entry)
    except OSError:
        continue
if candidates:
    print((max(candidates,key=lambda entry:entry.name)/'attachments').resolve())
PY
)
attachment_options=(-a --checksum --exclude='*.pending' --exclude='.exports/')
if [ -n "$previous_attachments" ]; then attachment_options+=(--link-dest="$previous_attachments"); fi
rsync "${attachment_options[@]}" "$ENV_ATTACHMENT_DIR/" "$backup_dir/attachments/"
pg_restore --data-only --table=evidence --file=- "$backup_dir/database.dump" |
    python3 "$(dirname "$0")/verify_originals.py" "$backup_dir/attachments" > "$backup_dir/originals-check.json"
install -m 600 "$configuration" "$backup_dir/application.env"
install -m 600 "$ENV_SECRET_FILE" "$backup_dir/session.key"
if [ -n "${ENV_IAM_CLIENT_SECRET_FILE:-}" ]; then
    install -m 600 "$ENV_IAM_CLIENT_SECRET_FILE" "$backup_dir/iam-client-secret"
fi
if [ -n "${ENV_ERP_TOKEN_CONFIG_FILE:-}" ]; then
    install -m 600 "$ENV_ERP_TOKEN_CONFIG_FILE" "$backup_dir/erp-token.json"
fi
if [ -n "${ENV_IAM_CA_FILE:-}" ]; then
    install -m 600 "$ENV_IAM_CA_FILE" "$backup_dir/iam-ca.pem"
fi
if [ -n "${ENV_TLS_DIRECTORY:-}" ]; then
    install -d -m 700 "$backup_dir/tls"
    install -m 600 "$ENV_TLS_DIRECTORY/fullchain.pem" "$backup_dir/tls/fullchain.pem"
    install -m 600 "$ENV_TLS_DIRECTORY/private-key.pem" "$backup_dir/tls/private-key.pem"
fi
install -m 600 /etc/nginx/sites-available/env-workbench "$backup_dir/nginx.conf"
tar -C /opt/env-workbench --exclude=.venv --exclude=data --exclude=__pycache__ --exclude=node_modules --exclude=.git -czf "$backup_dir/source.tar.gz" .
/opt/env-workbench/.venv/bin/python -m pip freeze > "$backup_dir/requirements.lock.txt"
pg_restore --list "$backup_dir/database.dump" > "$backup_dir/database-contents.txt"
(
    cd "$backup_dir"
    sha256sum database.dump application.env session.key nginx.conf source.tar.gz requirements.lock.txt originals-check.json > SHA256SUMS
    for optional in iam-client-secret iam-ca.pem erp-token.json; do
        if [ -f "$optional" ]; then
            sha256sum "$optional" >> SHA256SUMS
        fi
    done
    if [ -d tls ]; then
        sha256sum tls/fullchain.pem tls/private-key.pem >> SHA256SUMS
    fi
    find attachments -type f -print0 | sort -z | xargs -0 -r sha256sum >> SHA256SUMS
    sha256sum --check SHA256SUMS > checks.log
)
printf 'COMPLETE\n' > "$backup_dir/status"
publish_backup_status complete
printf 'BACKUP_DIRECTORY=%s\n' "$backup_dir"
