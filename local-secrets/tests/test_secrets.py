"""secrets.sh against a temp config folder and fake `op` and `security`.

No test reads the real config, Keychain or 1Password: SYSTEM_TOOLS_CONFIG
and HOME point at a temp folder, and PATH starts with the fakes.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
ENTRYPOINT = FOLDER / "secrets.sh"
VALUE = "plaintext-value-never-printed"

# `op read op://v/i/f` prints <FAKE_OP>/v/i/f; no file is no item.
FAKE_OP = """#!/bin/sh
[ "$1" = read ] || exit 64
[ "$2" = --no-newline ] && shift
path="$FAKE_OP/${2#op://}"
[ -f "$path" ] || exit 1
cat "$path"
"""
FAKE_SECURITY = "#!/bin/sh\nexit 44\n"


class Secrets(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.config = self.tmp / "config"
        (self.config / "secrets").mkdir(parents=True)
        self.op = self.tmp / "op"
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        for name, text in (("op", FAKE_OP), ("security", FAKE_SECURITY)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        self.env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(self.tmp),
                    "SYSTEM_TOOLS_CONFIG": str(self.config), "FAKE_OP": str(self.op),
                    "OP_SERVICE_ACCOUNT_TOKEN": "sa"}

    def run_verb(self, *args):
        return subprocess.run(["sh", str(ENTRYPOINT), *args], env=self.env,
                              capture_output=True, text=True, timeout=60,
                              stdin=subprocess.DEVNULL)

    def registry(self, text):
        (self.config / "secrets/secrets.list").write_text(text)

    def store(self, name, value="v"):
        path = self.op / "system-tools" / name / "credential"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)

    def dotenv(self, tool, text, name=".env"):
        (self.config / tool).mkdir(exist_ok=True)
        (self.config / tool / name).write_text(text)

    def test_no_arguments_prints_usage_and_exits_1(self):
        done = self.run_verb()
        self.assertEqual(done.returncode, 1)
        self.assertIn("Usage", done.stderr)

    def test_help_exits_0_and_declares_status_codes(self):
        done = self.run_verb("help")
        self.assertEqual(done.returncode, 0)
        self.assertIn("local-health-check reads these codes", done.stdout)

    def test_no_registry_is_nothing_to_check(self):
        (self.config / "secrets").rmdir()
        self.assertEqual(self.run_verb("status").returncode, 3)
        self.assertEqual(self.run_verb("doctor").returncode, 3)

    def test_doctor_reads_through_the_terminal_with_no_service_token(self):
        # The signed-in 1Password app answers `op read` from a terminal; an
        # operator's doctor run has one even with no service account token.
        import os
        import pty
        self.registry("alpha-token - tool personal 2099-01-01\n")
        self.store("alpha-token")
        self.dotenv("tool", "TOKEN=@secret:alpha-token\n")
        env = {k: v for k, v in self.env.items() if k != "OP_SERVICE_ACCOUNT_TOKEN"}
        main, tty = pty.openpty()
        self.addCleanup(os.close, main)
        try:
            done = subprocess.run(["sh", str(ENTRYPOINT), "doctor"], env=env, stdin=tty,
                                  capture_output=True, text=True, timeout=60)
        finally:
            os.close(tty)
        self.assertIn("ok      alpha-token", done.stdout)
        self.assertEqual(done.returncode, 0)

    def test_a_healthy_registry_passes(self):
        self.registry("# name ref used-by scope rotate-by\n"
                      "alpha-token - tool personal 2099-01-01\n")
        self.store("alpha-token")
        self.dotenv("tool", "TOKEN=@secret:alpha-token\n")
        done = self.run_verb("doctor")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("ok      alpha-token", done.stdout)
        self.assertEqual(self.run_verb("status").returncode, 0)

    def test_a_duplicated_name_fails(self):
        self.registry("alpha-token - tool personal -\n"
                      "beta-token - tool work -\n"
                      "alpha-token op://other/alpha/credential tool work -\n")
        self.store("alpha-token")
        self.store("beta-token")
        self.dotenv("tool", "A=@secret:alpha-token\nB=@secret:beta-token\n")
        done = self.run_verb("doctor")
        self.assertEqual(done.returncode, 1)
        self.assertIn("DUPLICATE alpha-token (lines 1 3)", done.stdout)
        self.assertEqual(self.run_verb("status").returncode, 1)

    def test_missing_overdue_and_unregistered_fail_and_unused_warns(self):
        self.registry("gone-token - tool personal -\n"
                      "old-token - tool personal 2000-01-01\n"
                      "idle-token - - personal -\n")
        self.store("old-token")
        self.store("idle-token")
        self.dotenv("tool", "A=@secret:gone-token\nB=@secret:old-token\nC=@secret:new-token\n")
        done = self.run_verb("doctor")
        self.assertEqual(done.returncode, 1)
        self.assertIn("MISSING gone-token", done.stdout)
        self.assertIn("OVERDUE old-token (rotate by 2000-01-01)", done.stdout)
        self.assertIn("UNREGISTERED new-token", done.stdout)
        self.assertIn("UNUSED  idle-token", done.stdout)

    def test_import_lists_names_and_files_never_values(self):
        self.dotenv("notify", f"NTFY_TOKEN={VALUE}\nNTFY_TOPIC=alerts\n"
                              "EMPTY_TOKEN=\nTEMPLATE_KEY=change-me\nREF_TOKEN=@secret:x\n"
                              "CMD_TOKEN=$(security find-generic-password -w)\n")
        self.dotenv("mail", f"export API_KEY='{VALUE}'\n")
        shell = self.tmp / ".config/shell"
        shell.mkdir(parents=True)
        (shell / "env.sh").write_text(f'export GH_TOKEN="{VALUE}"\n')
        done = self.run_verb("import")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(VALUE, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f"{self.config}/notify/.env:1 NTFY_TOKEN -> notify-ntfy-token", out)
        self.assertIn(f"{self.config}/mail/.env:1 API_KEY -> mail-api-key", out)
        self.assertIn(f"{shell}/env.sh:1 GH_TOKEN -> shell-gh-token", out)
        for name in ("NTFY_TOPIC", "EMPTY_TOKEN", "TEMPLATE_KEY", "REF_TOKEN", "CMD_TOKEN"):
            self.assertNotIn(name, out)
        # One value in two files is named as a duplicate, by place only.
        self.assertIn(f"same value as {self.config}/mail/.env:1", out)
        self.assertIn("nothing written", out)
        self.assertEqual((self.config / "notify/.env").read_text().count(VALUE), 1)


if __name__ == "__main__":
    unittest.main()
