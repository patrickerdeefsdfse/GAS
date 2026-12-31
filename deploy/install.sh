#!/usr/bin/env bash
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
cd "$(dirname "$0")/.."
source_dir="$PWD"
test "$(id -u)" = 0 || { echo 'Run as root.'; exit 1; }
if [ "${ENV_OFFLINE_PACKAGES:-0}" != 1 ]; then
    apt-get update
    apt-get install -y python3 python3-venv postgresql nginx rsync
fi
id envworkbench >/dev/null 2>&1 || useradd --system --user-group --home-dir /var/lib/env-workbench --shell /usr/sbin/nologin envworkbench
attachment_dir=/var/lib/env-workbench/attachments
export_dir=/var/lib/env-workbench/exports
if mountpoint -q /data; then
    attachment_dir=/data/env-workbench/attachments
    export_dir=/data/env-workbench/exports
fi
install -d -m 750 -o envworkbench -g envworkbench /var/lib/env-workbench "$attachment_dir" "$export_dir"
install -d -m 750 -o root -g envworkbench /var/lib/env-workbench-monitoring
install -d -m 700 -o root -g root /var/lib/env-workbench/backups
if mountpoint -q /data; then install -d -m 700 -o root -g root /data/env-workbench/backups /var/backups/env-workbench; fi
install -d -m 755 /opt/env-workbench
if [ "$source_dir" != /opt/env-workbench ]; then
    # Only application files may receive mode 0644. Keep local secrets, test
    # fixtures and business data out of the copy; leave existing files alone.
    # Keep the source exclusions in sync with backup.sh (different root syntax).
    source_excludes=(
        --exclude=/data --exclude=/tmp --exclude=/attachments --exclude=/backups
        --exclude=/credentials --exclude=/secrets --exclude=/tests
        --exclude=.git --exclude=.idea --exclude=.vscode --exclude=.venv --exclude=venv
        --exclude=node_modules --exclude=__pycache__ --exclude='.pytest_cache' --exclude='.coverage*'
        --exclude='.env' --exclude='.env.*' --exclude='*.env' --exclude='*.key' --exclude='*.session-key'
        --exclude='*.pem' --exclude='*.p12' --exclude='*.pfx' --exclude='*.py[cod]'
        --exclude='*.sqlite*' --exclude='*.db' --exclude='*.dump' --exclude='*.log' --exclude='*.bak'
    )
    rsync -a --chown=root:root --chmod=D755,F644 "${source_excludes[@]}" "$source_dir/" /opt/env-workbench/
fi
# Lazy-loaded pages and tabs open during an upgrade still request their original hashed assets.
# Build artifacts are cleaned in staging. Keep deployed generations available for those clients.
(
    # These are public runtime packages. The unprivileged website user must read them.
    umask 022
    python3 -m venv /opt/env-workbench/.venv
    if [ -n "${ENV_WHEELHOUSE:-}" ]; then
        /opt/env-workbench/.venv/bin/pip install --no-index --find-links "$ENV_WHEELHOUSE" -r /opt/env-workbench/requirements.txt
    else
        /opt/env-workbench/.venv/bin/pip install -r /opt/env-workbench/requirements.txt
    fi
)
runuser -u envworkbench -- /opt/env-workbench/.venv/bin/python -c 'from pypdf import PdfReader; from cryptography.hazmat.primitives.ciphers import Cipher; from PIL import Image; import flask, psycopg, pymupdf, zxingcpp'
systemctl start postgresql
if [ ! -e /etc/env-workbench.env ]; then
    role_exists="$(runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='envworkbench'")"
    database_exists="$(runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_database WHERE datname='envworkbench'")"
    if [ -n "$role_exists$database_exists" ]; then
        echo 'Existing envworkbench role or database found. Set ENV_DATABASE_URL in /etc/env-workbench.env to use it.'
        exit 1
    fi
    runuser -u postgres -- createuser --no-superuser --no-createdb --no-createrole envworkbench
    runuser -u postgres -- createdb -O envworkbench envworkbench
    install -m 600 /dev/null /etc/env-workbench.env
    printf '%s\n' 'ENV_DATABASE_URL=postgresql:///envworkbench' "ENV_ATTACHMENT_DIR=$attachment_dir" "ENV_EXPORT_DIR=$export_dir" 'ENV_SECRET_FILE=/var/lib/env-workbench/session.key' > /etc/env-workbench.env
fi
if ! grep -q '^ENV_EXPORT_DIR=' /etc/env-workbench.env; then
    printf 'ENV_EXPORT_DIR=%s\n' "$export_dir" >> /etc/env-workbench.env
fi
install -m 644 deploy/env-workbench.service deploy/env-workbench-notifications.service deploy/env-workbench-notifications.timer /etc/systemd/system/
install -m 644 deploy/env-workbench-bulk.service deploy/env-workbench-bulk.timer /etc/systemd/system/
install -m 644 deploy/env-workbench-backup.service deploy/env-workbench-backup.timer /etc/systemd/system/
install -m 644 deploy/env-workbench-mes-pcn.service deploy/env-workbench-mes-pcn.timer /etc/systemd/system/
install -m 644 deploy/env-workbench-mes-vendor.service deploy/env-workbench-mes-vendor.timer /etc/systemd/system/
install -m 644 deploy/env-workbench-iqc.service deploy/env-workbench-iqc.timer /etc/systemd/system/
install -m 644 deploy/env-workbench-certification.service deploy/env-workbench-certification.timer /etc/systemd/system/
site_config="${ENV_NGINX_CONFIG:-deploy/nginx.conf}"
if [ -z "${ENV_NGINX_CONFIG:-}" ] && [ -f /etc/nginx/sites-available/env-workbench ]; then
    site_config=/etc/nginx/sites-available/env-workbench
fi
if ! cmp -s "$site_config" /etc/nginx/sites-available/env-workbench; then
    if [ -f /etc/nginx/sites-available/env-workbench ]; then
        install -d -m 700 /var/lib/env-workbench/config-backups
        install -m 600 /etc/nginx/sites-available/env-workbench "/var/lib/env-workbench/config-backups/nginx-$(date -u +%Y%m%dT%H%M%SZ).conf"
    fi
    install -m 644 "$site_config" /etc/nginx/sites-available/env-workbench
fi
ln -sfn /etc/nginx/sites-available/env-workbench /etc/nginx/sites-enabled/env-workbench
rm -f /etc/nginx/sites-enabled/default
if [ -f /etc/nginx/nginx.conf ]; then
    sed -i -E 's/^[[:space:]]*server_tokens[[:space:]]+[^;]+;/\tserver_tokens off;/' /etc/nginx/nginx.conf
    sed -i -E 's/^[[:space:]]*worker_connections[[:space:]]+768;/\tworker_connections 2048;/' /etc/nginx/nginx.conf
fi
if [ -f deploy/nginx_tuning.conf ]; then
    install -m 644 deploy/nginx_tuning.conf /etc/nginx/conf.d/env-workbench-tuning.conf
fi
nginx -t
systemctl daemon-reload
systemctl enable env-workbench.service
systemctl restart env-workbench.service
systemctl enable --now env-workbench-notifications.timer
systemctl enable --now env-workbench-bulk.timer
systemctl enable --now env-workbench-backup.timer
if grep -q '^ENV_MES_PCN_USER_CODE=.' /etc/env-workbench.env; then
    systemctl enable --now env-workbench-mes-pcn.timer
fi
if grep -qx 'ENV_MES_VENDOR_ENABLED=1' /etc/env-workbench.env; then
    systemctl enable --now env-workbench-mes-vendor.timer
fi
if grep -qx 'ENV_MES_IQC_ENABLED=1' /etc/env-workbench.env; then
    systemctl enable --now env-workbench-iqc.timer
fi
# Installing the timer must not itself enable automatic business approvals.
if grep -qx 'ENV_CERTIFICATION_AUTO_ENABLED=1' /etc/env-workbench.env; then
    systemctl enable --now env-workbench-certification.timer
fi
systemctl start nginx
systemctl reload nginx
python3 - <<'PY'
import json
import time
from urllib.error import URLError
from urllib.request import urlopen

for attempt in range(20):
    try:
        with urlopen("http://127.0.0.1:8765/health", timeout=3) as response:
            if json.load(response).get("status") == "ok":
                break
    except (URLError, ValueError):
        pass
    time.sleep(1)
else:
    raise SystemExit("Health check failed. See journalctl -u env-workbench.service")
PY
echo 'Application health verified. The browser entry follows the existing Nginx site configuration.'
