"""Static installation checks. Never install units, reload Nginx or touch service data."""
from pathlib import Path
import unittest

from deploy.erp_nginx_errors import BEGIN, END, ERP_LOCATION, render


DEPLOY = Path(__file__).resolve().parents[1]/"deploy"


def source(filename):
    return (DEPLOY/filename).read_text(encoding="utf8")


class DeployEntryTests(unittest.TestCase):
    def test_http_and_https_erp_handlers_reflect_current_proxy_headers(self):
        tls = source("enable-https.sh").split("<<'NGINX'\n",1)[1].split("\nNGINX\n",1)[0]
        for text in (source("nginx.conf"),tls):
            with self.subTest(tls="443 ssl" in text):
                updated = render(text)
                self.assertEqual(render(updated),updated)
                self.assertEqual(updated.count(ERP_LOCATION),1)
                block = updated.split(BEGIN,1)[1].split(END,1)[0]
                self.assertIn("access_log /var/log/nginx/access.log gpm_path_only;",block)
                header = "proxy_set_header X-GPM-Entry-Port $server_port;"
                self.assertIn(header,block)
                stale = updated.replace(block,block.replace(header,""))
                self.assertEqual(render(stale),updated)
                self.assertEqual(updated.count("proxy_intercept_errors off;"),1)

    def test_unknown_directives_and_damaged_managed_blocks_are_rejected(self):
        config = source("nginx.conf")
        updated = render(config)
        for bad in (config.replace("location / {","location / {\n        rewrite ^ /;"),
                    config.replace("gpm_path_only;","combined;"),
                    updated.replace(END,""),updated.replace(BEGIN,BEGIN+"\n"+BEGIN),
                    updated.replace(END,"location /other { return 404; }\n"+END)):
            with self.assertRaises(ValueError):
                render(bad)

    def test_optional_business_timers_require_explicit_enablement_and_are_backed_up(self):
        install,backup = source("install.sh"),source("backup.sh")
        for job,flag in [("iqc","ENV_MES_IQC_ENABLED"),("mes-vendor","ENV_MES_VENDOR_ENABLED"),("certification","ENV_CERTIFICATION_AUTO_ENABLED")]:
            for kind in ("service","timer"):
                self.assertIn(f"deploy/env-workbench-{job}.{kind}",install)
            enable=f"systemctl enable --now env-workbench-{job}.timer"
            self.assertEqual(install.count(enable),1)
            self.assertIn(f"if grep -qx '{flag}=1' /etc/env-workbench.env; then\n    {enable}\nfi",install)
            unitlist=backup.split("for unit in env-workbench.service env-workbench-{",1)[1].split("}.{service,timer}",1)[0]
            self.assertIn(job,unitlist.split(","))
        self.assertIn("pg_dump --format=custom --compress=6",backup)
        self.assertIn("pg_restore --exit-on-error --file=/dev/null",backup)
        self.assertIn("sha256sum --check SHA256SUMS",backup)

    def test_empty_systemd_conditions_stay_a_single_argument(self):
        for name,key in (("issuer","ENV_ISSUER_AFTER_ID"),("mes-pcn","ENV_MES_PCN_USER_CODE")):
            unit=source(f"env-workbench-{name}.service")
            self.assertIn('ExecCondition=/usr/bin/test -n "$'+'{'+key+'}"',unit.splitlines())
