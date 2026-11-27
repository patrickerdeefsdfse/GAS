#!/usr/bin/env bash
set -euo pipefail
set -a
source /etc/env-workbench.env
set +a
cd /opt/env-workbench
exec runuser -u envworkbench --preserve-environment -- /opt/env-workbench/.venv/bin/python manage.py "$@"
