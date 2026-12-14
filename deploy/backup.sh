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
# Dump full schema + business tables excluding static public.chemical* data (<2 MB, ~1s),
# and hardlink-deduplicate public.chemical* data whenever the CAS dictionary has not changed.
runuser -u envworkbench --preserve-environment -- \
    pg_dump --format=custom --exclude-table-data='public.chemical*' "$ENV_DATABASE_URL" > "$backup_dir/database.dump"
runuser -u envworkbench --preserve-environment -- psql -X -qAt "$ENV_DATABASE_URL" <<'SQL' > "$backup_dir/chemical-dictionary.fingerprint"
SELECT json_build_object(
  'tables', (
    SELECT json_agg(json_build_object(
      'name', c.relname,
      'pages', c.relpages,
      'tuples', c.reltuples::bigint,
      'ins', coalesce(s.n_tup_ins, 0),
      'upd', coalesce(s.n_tup_upd, 0),
      'del', coalesce(s.n_tup_del, 0)
    ) ORDER BY c.relname)
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
    WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relname LIKE 'chemical%'
  ),
  'chem_audit_max', coalesce((
    SELECT max(id) FROM audit WHERE action IN ('补录CAS中英文名称', '导入CAS物质字典', '新增CAS物质字典')
  ), 0),
  'chem_count', (SELECT count(*) FROM chemical),
  'labels_count', (SELECT count(*) FROM chemical_labels),
  'source_count', (SELECT count(*) FROM chemical_source)
)::text;
SQL
previous_chemical=$(python3 - "$backup_root" "$backup_dir" <<'PY'
import hashlib, sys
from pathlib import Path

root, current = (Path(value).resolve() for value in sys.argv[1:])
target_fp = (current / "chemical-dictionary.fingerprint").read_text(encoding="utf-8").strip()
candidates = []
for entry in root.iterdir():
    if entry.is_symlink() or not entry.is_dir() or entry.resolve() == current or not entry.name.startswith("backup-"):
        continue
    try:
        if (entry / "status").read_text(encoding="utf-8").strip() != "COMPLETE":
            continue
        fp = (entry / "chemical-dictionary.fingerprint").read_text(encoding="utf-8").strip()
        dump = entry / "chemical-dictionary.dump"
        sums = entry / "SHA256SUMS"
        if fp == target_fp and dump.is_file() and sums.is_file():
            candidates.append(entry)
    except OSError:
        continue
for entry in sorted(candidates, key=lambda item: item.name, reverse=True):
    dump = entry / "chemical-dictionary.dump"
    expected = None
    for line in (entry / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[1].strip() == "chemical-dictionary.dump":
            expected = parts[0].strip()
            break
    if not expected:
        continue
    digest = hashlib.sha256()
    with dump.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    if digest.hexdigest() == expected:
        print(dump.resolve())
        break
PY
)
if [ -n "$previous_chemical" ]; then
    ln "$previous_chemical" "$backup_dir/chemical-dictionary.dump"
else
    runuser -u envworkbench --preserve-environment -- \
        pg_dump --format=custom --data-only --table='public.chemical*' "$ENV_DATABASE_URL" > "$backup_dir/chemical-dictionary.dump"
fi
cat > "$backup_dir/RESTORE.txt" <<'RESTORE'
Restore steps into an empty PostgreSQL database "$TARGET_DB":
  1. pg_restore --section=pre-data --no-owner --dbname="$TARGET_DB" database.dump
  2. pg_restore --data-only --no-owner --dbname="$TARGET_DB" chemical-dictionary.dump
  3. pg_restore --section=data --section=post-data --no-owner --dbname="$TARGET_DB" database.dump
RESTORE
chmod 600 "$backup_dir/chemical-dictionary.fingerprint" "$backup_dir/RESTORE.txt"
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
# Preserve the installed units and their overrides, including the report-vision setting.
for unit in env-workbench.service env-workbench-{backup,notifications,mes-pcn}.{service,timer}; do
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
tar -C /opt/env-workbench --exclude=.venv --exclude=data --exclude=__pycache__ --exclude=node_modules --exclude=.git -czf "$backup_dir/source.tar.gz" .
/opt/env-workbench/.venv/bin/python -m pip freeze > "$backup_dir/requirements.lock.txt"
pg_restore --list "$backup_dir/database.dump" > "$backup_dir/database-contents.txt"
(
    cd "$backup_dir"
    sha256sum database.dump chemical-dictionary.dump chemical-dictionary.fingerprint RESTORE.txt application.env session.key nginx.conf source.tar.gz requirements.lock.txt originals-check.json > SHA256SUMS
    for optional in mes-pcn-sql-id iam-client-secret iam-ca.pem erp-token.json erp-v2-token.json nginx-tuning.conf postgresql-tuning.conf; do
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
    find attachments -type f -print0 | sort -z | xargs -0 -r sha256sum >> SHA256SUMS
    sha256sum --check SHA256SUMS > checks.log
)
printf 'COMPLETE\n' > "$backup_dir/status"
publish_backup_status complete
python3 "$(dirname "$0")/prune_backups.py" "$backup_root" "$backup_dir"
printf 'BACKUP_DIRECTORY=%s\n' "$backup_dir"
