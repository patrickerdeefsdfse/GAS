"""Verify production source filters against disposable synthetic directories."""
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path, PurePosixPath

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
INCLUDE = {
    "app.py", "schema.postgres.sql", "requirements.txt", "static/bundle/index.js",
    "frontend/package-lock.json", "deploy/backup.sh", "deploy/env-workbench-erp-retry.service",
    "help_guides/employee.pdf", "references/standard-a18.docx", "references/standard-a17.pdf",
    "references/customer-boss-blank.docx", "references/customer-huawei-mcd-v3.9-blank.xls",
    "references/data/public.csv",
}
EXCLUDE = {
    "data/one", "tmp/temporary", "attachments/file.pdf", "backups/2026.json",
    "tests/private_fixtures/a.pdf", "credentials/active.json", "secrets/model.json",
    "frontend/node_modules/dependency/a.js", ".venv/lib/a.py", "venv/lib/a.py", ".git/config",
    ".idea/workspace.xml", ".vscode/settings.json", "frontend/.env.local", ".env", "env-workbench.env",
    "session.key", "db.session-key", "tls/private.pem", "cert.p12", "cert.pfx",
    "work.sqlite-wal", "old.db", "snapshot.dump", "events.log", "config.bak", "__pycache__/a.pyc",
}


def options(text):
    body = re.search(r"(?ms)^\s*source_excludes=\(\n(.+?)^\s*\)$", text)[1]
    args = shlex.split(body)
    if not args or not all(arg.startswith("--exclude=") for arg in args):
        raise AssertionError("Only source exclusions are allowed")
    return args


class DeploySourceTest(unittest.TestCase):
    def setUp(self):
        self.install = (DEPLOY / "install.sh").read_text(encoding="utf8")
        self.backup = (DEPLOY / "backup.sh").read_text(encoding="utf8")

    def fixture(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = root / "source"
        for name in INCLUDE | EXCLUDE:
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
        return source

    def test_install_and_backup_use_matching_non_destructive_filters(self):
        self.assertEqual(options(self.install), [s.replace("--exclude=./", "--exclude=/")
                                                 for s in options(self.backup)])
        self.assertIn('"${source_excludes[@]}" "$source_dir/" /opt/env-workbench/', self.install)
        self.assertNotIn("--delete", self.install)
        self.assertIn('tar -C /opt/env-workbench "${source_excludes[@]}" -czf "$backup_dir/source.tar.gz" .',
                      self.backup)
        self.assertIn('install -m 600 "$configuration" "$backup_dir/application.env"', self.backup)
        self.assertIn('install -m 600 "$ENV_SECRET_FILE" "$backup_dir/session.key"', self.backup)
        self.assertIn('"$ENV_ATTACHMENT_DIR/" "$backup_dir/attachments/"', self.backup)

    @unittest.skipUnless(shutil.which("tar"), "tar not installed")
    def test_source_archive_preserves_controlled_documents_and_omits_local_data(self):
        source = self.fixture()
        archive = source.parent / "source.tar.gz"
        tar_bin = Path(shutil.which("tar"))
        # GNU tar is used on Ubuntu. Windows' default BSD tar drops the "./"
        # anchor, so use Git for Windows' GNU tar when it is available.
        git = shutil.which("git")
        if git and Path(git).suffix.lower() == ".exe":
            bundled = Path(git).resolve().parents[1] / "usr" / "bin" / "tar.exe"
            if bundled.is_file():
                tar_bin = bundled
        if b"GNU tar" not in subprocess.check_output([tar_bin, "--version"]):
            self.skipTest("Production uses GNU tar root-relative patterns")
        subprocess.run([tar_bin, "-C", "source", *options(self.backup), "-czf", archive.name, "."],
                       cwd=source.parent, check=True,
                       env={**os.environ, 'PATH': str(tar_bin.parent) + os.pathsep + os.defpath})
        with tarfile.open(archive) as tar:
            names = {str(PurePosixPath(member.name)) for member in tar if member.isfile()}
        self.assertEqual(names, INCLUDE)

    @unittest.skipUnless(shutil.which("rsync"), "rsync not installed")
    def test_upgrade_leaves_existing_data_and_secrets_untouched(self):
        source = self.fixture()
        dest = source.parent / "dest"
        for name in (".env", "data/db", "secrets/local.json"):
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"original")
        subprocess.run(["rsync", "-a", *options(self.install), str(source) + "/", str(dest) + "/"], check=True)
        self.assertEqual({p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()},
                         INCLUDE | {".env", "data/db", "secrets/local.json"})
        for name in (".env", "data/db", "secrets/local.json"):
            self.assertEqual((dest / name).read_bytes(), b"original")
