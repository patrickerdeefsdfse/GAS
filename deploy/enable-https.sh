#!/usr/bin/env bash
# Install a company-issued certificate and switch the existing site to HTTPS.
set -euo pipefail
umask 077
test "$(id -u)" = 0 || { echo 'Run as root.'; exit 1; }
test "$#" = 2 || { echo 'Usage: enable-https.sh fullchain.pem private-key.pem'; exit 1; }
certificate=$(realpath -e -- "$1")
private_key=$(realpath -e -- "$2")
test -f "$certificate" && test -f "$private_key"
openssl verify -purpose sslserver -verify_hostname gpm.megmeet.com -untrusted "$certificate" "$certificate"
openssl x509 -in "$certificate" -noout -checkend 86400
test "$(openssl x509 -in "$certificate" -pubkey -noout | openssl pkey -pubin -outform DER | sha256sum)" = \
     "$(openssl pkey -in "$private_key" -passin pass: -pubout -outform DER | sha256sum)" || {
    echo 'Certificate and private key do not match.'; exit 1;
}

site=/etc/nginx/sites-available/env-workbench
environment=/etc/env-workbench.env
test -f "$site" && test -f "$environment"
install -d -m 750 -o root -g envworkbench /etc/env-workbench
staging=$(mktemp -d /etc/env-workbench/tls-XXXXXXXX)
chmod 700 "$staging"
install -m 644 "$certificate" "$staging/fullchain.pem"
install -m 600 "$private_key" "$staging/private-key.pem"
cp -p "$site" "$staging/previous-nginx.conf"
cp -p "$environment" "$staging/previous-application.env"
rollback() {
    result=$?
    if [ "$result" != 0 ]; then
        set +e
        cp -p "$staging/previous-nginx.conf" "$site"
        cp -p "$staging/previous-application.env" "$environment"
        nginx -t && systemctl reload nginx
        systemctl restart env-workbench.service
        printf 'HTTPS activation failed; previous configuration restored.\n' >&2
    fi
    exit "$result"
}
trap rollback EXIT
cat > "$site" <<'NGINX'
# Keep upload filenames out of access logs. Proxy the original request unchanged.
log_format gpm_path_only '$remote_addr - $remote_user [$time_local] "$request_method $uri $server_protocol" '
                         '$status $body_bytes_sent "-" "$http_user_agent"';
server {
    listen 80;
    listen [::]:80;
    listen 8080;
    server_name "" ~^.+$;
    return 421;
}
server {
    listen 80;
    listen [::]:80;
    listen 8080;
    server_name gpm.megmeet.com;
    if ($http_host !~* "^gpm[.]megmeet[.]com(:[0-9]+)?$") { return 421; }
    return 308 https://gpm.megmeet.com$request_uri;
}
server {
    listen 443 ssl;
    http2 on;
    server_name gpm.megmeet.com;
    if ($http_host !~* "^gpm[.]megmeet[.]com(:[0-9]+)?$") { return 421; }
    if ($ssl_server_name !~* "^gpm[.]megmeet[.]com$") { return 421; }
    ssl_certificate __TLS_DIRECTORY__/fullchain.pem;
    ssl_certificate_key __TLS_DIRECTORY__/private-key.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    add_header Strict-Transport-Security "max-age=31536000" always;
    client_max_body_size 36m;
    include /opt/env-workbench/deploy/nginx_static_assets.conf;
    location = /api/iam/login {
        proxy_pass http://127.0.0.1:8765;
        proxy_set_header X-GPM-Entry-Port $server_port;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 30s;
    }
    location = /api/iam/callback {
        access_log off;
        proxy_pass http://127.0.0.1:8765;
        proxy_set_header X-GPM-Entry-Port $server_port;
        proxy_set_header Host $http_host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 30s;
    }
    location / {
        access_log /var/log/nginx/access.log gpm_path_only;
        proxy_pass http://127.0.0.1:8765;
        proxy_set_header X-GPM-Entry-Port $server_port;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }
}
NGINX
if grep -Fqx '    listen 10.4.56.62:7443 ssl;' "$staging/previous-nginx.conf"; then
    sed -i '/^    listen 443 ssl;$/a\    listen 10.4.56.62:7443 ssl;' "$site"
fi
if grep -Fqx '    listen 10.4.56.62:7442 ssl;' "$staging/previous-nginx.conf"; then
    sed -i '/^    listen 443 ssl;$/a\    listen 10.4.56.62:7442 ssl;' "$site"
fi
sed -i "s|__TLS_DIRECTORY__|$staging|g" "$site"
# Keep the ERP gateway responses when rotating the certificate.
python3 "$(dirname "$0")/erp_nginx_errors.py" "$site" --output "$staging/site-with-erp.conf"
install -m 644 "$staging/site-with-erp.conf" "$site"
chmod 644 "$site"
nginx -t
python3 - "$staging" <<'PY'
import sys
from pathlib import Path
path = Path('/etc/env-workbench.env')
lines = [line for line in path.read_text().splitlines() if line.split('=',1)[0] not in ('ENV_HTTPS','ENV_TLS_DIRECTORY')]
path.write_text('\n'.join([*lines,'ENV_HTTPS=1','ENV_TLS_DIRECTORY='+sys.argv[1]])+'\n')
path.chmod(0o600)
PY
systemctl restart env-workbench.service
systemctl reload nginx
for attempt in {1..20}; do
    if curl --noproxy '*' --resolve gpm.megmeet.com:443:127.0.0.1 --max-time 5 -fsS https://gpm.megmeet.com/health 2>/dev/null |
            python3 -c 'import json,sys
try: healthy = json.load(sys.stdin).get("status") == "ok"
except (ValueError, AttributeError): healthy = False
sys.exit(0 if healthy else 1)'; then
        printf '\nHTTPS_ENABLED=https://gpm.megmeet.com\n'
        exit 0
    fi
    sleep 1
done
exit 1
