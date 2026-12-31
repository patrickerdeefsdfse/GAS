#!/usr/bin/env bash
set -euo pipefail
umask 077
test "$(id -u)" = 0 || { echo 'Run as root.'; exit 1; }
backup_dir=''
mirror=off
primary_ok=0
publish_backup_status() {
    python3 - "$1" "$backup_dir" "$mirror" <<'PY'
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
record=dict(status=status,mirror=sys.argv[3],finished_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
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
    if [ "$result" != 0 ] && [ "$primary_ok" = 0 ]; then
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
# A missing data mount must never appear to be an empty collection of originals.
if [[ "$ENV_ATTACHMENT_DIR" == /data/* ]]; then mountpoint -q /data; fi
test -d "$ENV_ATTACHMENT_DIR"
install -d -m 700 "$backup_root"
exec 9<"$backup_root"
flock -n 9 || { trap - EXIT; echo 'Another backup is running' >&2; exit 1; }
backup_dir="$(mktemp -d "$backup_root/backup-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")"
printf 'IN_PROGRESS\n' > "$backup_dir/status"

# All tables, including the CAS dictionary, must come from one MVCC snapshot.
# PostgreSQL statistics do not prove that a reused dictionary matches the data.
runuser -u envworkbench --preserve-environment -- \
    pg_dump --format=custom --compress=6 "$ENV_DATABASE_URL" > "$backup_dir/database.dump"
cat > "$backup_dir/RESTORE.txt" <<'RESTORE'
GPM full snapshot v2 (includes all chemical tables). Keep this directory private.
Verify SHA256SUMS with sha256sum --check before using this backup.
Always use a NEW, empty PostgreSQL 18 database, isolated from production and outbound mail.
  pg_restore --exit-on-error --no-privileges --no-owner --dbname="$TARGET_DB" database.dump
Restore the attachments directory, including all original filenames and subdirectories.
Set ownership of the restored working copy of attachments to envworkbench, not of this backup.
If product-bom.sqlite is present, restore the verified file before starting the application.
  install -d -o root -g envworkbench -m 750 /data/env-workbench/gpcm-reference
  install -o root -g envworkbench -m 440 product-bom.sqlite /data/env-workbench/gpcm-reference/bom.sqlite
Recover code, configuration, units and required credentials from the same snapshot.
The runtime/ folder maps to the corresponding files in /etc/, with root-only access except
for the envworkbench group where required. Do not start notification and ERP jobs in a drill.
Compare originals-check.json against the restored data before permitting new traffic.
Earlier split snapshots still require the three steps in their own RESTORE.txt.
RESTORE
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
# This immutable supplemental database is outside both PostgreSQL and uploads.
# Share only a previous verified backup's copy, never a link to the live file.
product_db=/data/env-workbench/gpcm-reference/bom.sqlite
if [ -d "${product_db%/*}" ]; then
    test -s "$product_db" && test ! -L "$product_db" || exit 1
    previous_product="${previous_attachments%/*}/product-bom.sqlite"
    if [ -n "$previous_attachments" ] && [ -f "$previous_product" ] && [ ! -L "$previous_product" ] &&
            cmp -s "$product_db" "$previous_product"; then
        ln "$previous_product" "$backup_dir/product-bom.sqlite"
    else
        install -m 600 "$product_db" "$backup_dir/product-bom.sqlite"
    fi
fi
pg_restore --data-only --schema=public --table=evidence --table=material_file_version \
    --table=material_staged_pdf --table=rohs_claim_review --table=rohs_clause_review_config \
    --table=material_draft_form --file=- "$backup_dir/database.dump" |
    python3 "$(dirname "$0")/verify_originals.py" --strict --drafts "$backup_dir/attachments" > "$backup_dir/originals-check.json"
install -m 600 "$configuration" "$backup_dir/application.env"
if [ -f /etc/env-workbench-secrets/mes-pcn-sql-id ]; then
    install -m 600 /etc/env-workbench-secrets/mes-pcn-sql-id "$backup_dir/mes-pcn-sql-id"
fi
install -m 600 "$ENV_SECRET_FILE" "$backup_dir/session.key"
if [ -n "${ENV_IAM_CLIENT_SECRET_FILE:-}" ]; then
    install -m 600 "$ENV_IAM_CLIENT_SECRET_FILE" "$backup_dir/iam-client-secret"
fi
if [ -n "${ENV_ERP_TOKEN_CONFIG_FILE:-}" ]; then
    install -m 600 "$ENV_ERP_TOKEN_CONFIG_FILE" "$backup_dir/erp-token.json"
fi
if [ -n "${ENV_ERP_V2_TOKEN_CONFIG_FILE:-}" ] && [ "$ENV_ERP_V2_TOKEN_CONFIG_FILE" != "${ENV_ERP_TOKEN_CONFIG_FILE:-}" ]; then
    install -m 600 "$ENV_ERP_V2_TOKEN_CONFIG_FILE" "$backup_dir/erp-v2-token.json"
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
if [ -f /etc/nginx/conf.d/env-workbench-tuning.conf ]; then
    install -m 600 /etc/nginx/conf.d/env-workbench-tuning.conf "$backup_dir/nginx-tuning.conf"
fi
if [ -f /etc/postgresql/18/main/conf.d/90-env-workbench.conf ]; then
    install -m 600 /etc/postgresql/18/main/conf.d/90-env-workbench.conf "$backup_dir/postgresql-tuning.conf"
fi
# Keep the currently deployed, named service files only. No wildcard copy of /etc.
install -d -m 700 "$backup_dir/runtime"
save_runtime_file() {
    if [ -f "$1" ]; then
        install -D -m 600 "$1" "$backup_dir/runtime/$2"
    fi
}
save_runtime_file /etc/env-workbench-iam-origin env-workbench-iam-origin
save_runtime_file "${ENV_IAM_DIRECTORY_CONFIG_FILE:-/etc/env-workbench-secrets/iam-directory.json}" env-workbench-secrets/iam-directory.json
save_runtime_file "${ENV_COMPANY_MODEL_KEY_FILE:-/etc/env-workbench-secrets/company-gateway.key}" env-workbench-secrets/company-gateway.key
save_runtime_file "${ENV_COMPANY_MODEL_GUIDE_FILE:-/etc/env-workbench-secrets/company-gateway-guide.json}" env-workbench-secrets/company-gateway-guide.json
# Preserve the installed units and their overrides, including the report-vision setting.
for unit in env-workbench.service env-workbench-{backup,notifications,bulk,mes-pcn,mes-vendor,iam-directory,erp-retry,issuer,iqc,certification}.{service,timer}; do
    unit_path="/etc/systemd/system/$unit"
    if [ -f "$unit_path" ]; then
        install -D -m 600 "$unit_path" "$backup_dir/systemd/$unit"
    fi
    for override in "$unit_path.d/"*.conf; do
        if [ -f "$override" ]; then
            install -D -m 600 "$override" "$backup_dir/systemd/$unit.d/${override##*/}"
        fi
    done
done
# Keep install.sh's source exclusions here too, including for in-place installs.
# Credentials and originals are backed up separately above with private access.
source_excludes=(
    --exclude=./data --exclude=./tmp --exclude=./attachments --exclude=./backups
    --exclude=./credentials --exclude=./secrets --exclude=./tests
    --exclude=.git --exclude=.idea --exclude=.vscode --exclude=.venv --exclude=venv
    --exclude=node_modules --exclude=__pycache__ --exclude='.pytest_cache' --exclude='.coverage*'
    --exclude='.env' --exclude='.env.*' --exclude='*.env' --exclude='*.key' --exclude='*.session-key'
    --exclude='*.pem' --exclude='*.p12' --exclude='*.pfx' --exclude='*.py[cod]'
    --exclude='*.sqlite*' --exclude='*.db' --exclude='*.dump' --exclude='*.log' --exclude='*.bak'
)
tar -C /opt/env-workbench "${source_excludes[@]}" -czf "$backup_dir/source.tar.gz" .
/opt/env-workbench/.venv/bin/python -m pip freeze > "$backup_dir/requirements.lock.txt"
pg_restore --list "$backup_dir/database.dump" > "$backup_dir/database-contents.txt"
# Read and decompress every data block, including all database-backed file stores.
pg_restore --exit-on-error --file=/dev/null "$backup_dir/database.dump"
(
    cd "$backup_dir"
    sha256sum database.dump RESTORE.txt application.env session.key nginx.conf source.tar.gz requirements.lock.txt originals-check.json > SHA256SUMS
    for optional in product-bom.sqlite mes-pcn-sql-id iam-client-secret iam-ca.pem erp-token.json erp-v2-token.json nginx-tuning.conf postgresql-tuning.conf; do
        if [ -f "$optional" ]; then
            sha256sum "$optional" >> SHA256SUMS
        fi
    done
    if [ -d tls ]; then
        sha256sum tls/fullchain.pem tls/private-key.pem >> SHA256SUMS
    fi
    if [ -d systemd ]; then
        find systemd -type f -print0 | sort -z | xargs -0 -r sha256sum >> SHA256SUMS
    fi
    find runtime -type f -print0 | sort -z | xargs -0 -r sha256sum >> SHA256SUMS
    find attachments -type f -print0 | sort -z | xargs -0 -r sha256sum >> SHA256SUMS
    sha256sum --check SHA256SUMS > checks.log
)
sync -f "$backup_dir"
printf 'COMPLETE\n' > "$backup_dir/status"
sync -f "$backup_dir"
primary_ok=1
# A failed secondary copy must not invalidate a verified primary snapshot.
if [ "$backup_root" = /data/env-workbench/backups ] && [ -n "${ENV_BACKUP_MIRROR_ROOT:-}" ]; then
    mirror=failed
    if ! python3 "$(dirname "$0")/mirror_backup.py" "$backup_dir" "$ENV_BACKUP_MIRROR_ROOT"; then
        publish_backup_status complete
        echo 'Primary complete. Secondary copy failed, previous backups retained.' >&2
        exit 1
    fi
    mirror=complete
fi
publish_backup_status complete
# Pin a verified snapshot for every month, in addition to the usual short-term rotation.
ENV_BACKUP_KEEP_MONTHLY=1 python3 "$(dirname "$0")/prune_backups.py" "$backup_root" "$backup_dir"
printf 'BACKUP_DIRECTORY=%s\n' "$backup_dir"
