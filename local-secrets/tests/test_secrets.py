"""secrets.sh against a temp config folder and fake `op` and `security`.

No test reads the real config, Keychain or 1Password: SYSTEM_TOOLS_CONFIG
and HOME point at a temp folder, and PATH starts with the fakes.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
ENTRYPOINT = FOLDER / "secrets.sh"
VALUE = "plaintext-value-never-printed"

# `op read op://v/i/f` prints <FAKE_OP>/v/i/f; no file is no item.
# `op item create --vault V ... -` stores the JSON template on stdin at
# <FAKE_OP>/V/<title>/credential. Each argv goes to op-argv.log, so a test
# can tell no value reached an argument list.
FAKE_OP = f"""#!{sys.executable}
import json, os, sys
root = os.environ["FAKE_OP"]
with open(os.path.join(os.path.dirname(root), "op-argv.log"), "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if args[:1] == ["read"]:
    args = [a for a in args[1:] if a != "--no-newline"]
    path = os.path.join(root, args[0][len("op://"):])
    if not os.path.isfile(path):
        sys.exit(1)
    sys.stdout.write(open(path).read())
    sys.exit(0)
if args[:2] == ["item", "create"] and args[-1] == "-":
    if os.environ.get("FAKE_OP_CREATE_FAIL"):
        print("fake op: create refused", file=sys.stderr)
        sys.exit(1)
    item = json.load(sys.stdin)
    value = [f["value"] for f in item["fields"] if f["id"] == "credential"][0]
    if os.environ.get("FAKE_OP_CREATE_MANGLE"):
        value += "-mangled"
    path = os.path.join(root, args[args.index("--vault") + 1], item["title"], "credential")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as out:
        out.write(value)
    print("{{}}")
    sys.exit(0)
sys.exit(64)
"""
FAKE_SECURITY = "#!/bin/sh\nexit 44\n"


class Fixture(unittest.TestCase):
    """A temp config folder and the fakes; no tests of its own."""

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
                    "OP_SERVICE_ACCOUNT_TOKEN": "sa", "PYTHON": sys.executable}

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

    def stored(self, name, vault="system-tools"):
        path = self.op / vault / name / "credential"
        return path.read_text() if path.is_file() else None

    def argv_log(self):
        log = self.tmp / "op-argv.log"
        return log.read_text() if log.is_file() else ""


class Secrets(Fixture):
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
        self.assertIn(f"{self.config}/mail/.env:1 API_KEY -> mail-api-key", out)
        # Equal values share one secret, the first place's name (sd:11641).
        self.assertIn(f"{self.config}/notify/.env:1 NTFY_TOKEN -> mail-api-key", out)
        # The write step leaves env.sh alone, so the dry run says so.
        self.assertIn(f"{shell}/env.sh:1 GH_TOKEN -> shell-gh-token", out)
        self.assertIn("listed only", out)
        for name in ("NTFY_TOPIC", "EMPTY_TOKEN", "TEMPLATE_KEY", "REF_TOKEN", "CMD_TOKEN"):
            self.assertNotIn(name, out)
        # One value in two files is named as a duplicate, by place only.
        self.assertIn(f"same value as {self.config}/mail/.env:1", out)
        self.assertIn("nothing written", out)
        self.assertEqual((self.config / "notify/.env").read_text().count(VALUE), 1)


class ImportWrite(Fixture):
    """`import --write` (sd:11641), one test per failure table row of
    docs/work/2026-11-30-secrets-one-reader/design.md."""

    def setUp(self):
        super().setUp()
        self.dotenv("notify", f"# notify\nexport NTFY_TOKEN='{VALUE}'  # the token\n"
                              "NTFY_TOPIC=alerts\n")
        self.notify = self.config / "notify/.env"
        self.notify.chmod(0o600)
        self.before = self.notify.read_text()

    def write(self, **extra):
        self.env.update(extra)
        done = self.run_verb("import", "--write")
        self.assertNotIn(VALUE, done.stdout + done.stderr)
        self.assertNotIn(VALUE, self.argv_log())
        return done

    def registry_text(self):
        path = self.config / "secrets/secrets.list"
        return path.read_text() if path.is_file() else ""

    def creates(self):
        return self.argv_log().count("item create")

    def test_write_stores_the_value_and_leaves_a_reference(self):
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.notify.read_text(),
                         "# notify\nexport NTFY_TOKEN=@secret:notify-ntfy-token  # the token\n"
                         "NTFY_TOPIC=alerts\n")
        self.assertEqual(self.notify.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.stored("notify-ntfy-token"), VALUE)
        self.assertIn("notify-ntfy-token op://system-tools/notify-ntfy-token/credential"
                      " notify personal -\n", self.registry_text())
        self.assertEqual(self.run_verb("doctor").returncode, 0)

    def test_a_failed_store_changes_no_file(self):
        done = self.write(FAKE_OP_CREATE_FAIL="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("notify-ntfy-token", done.stdout + done.stderr)
        self.assertEqual(self.notify.read_text(), self.before)
        self.assertNotIn("notify-ntfy-token", self.registry_text())

    def test_a_read_back_mismatch_changes_no_file(self):
        done = self.write(FAKE_OP_CREATE_MANGLE="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("MISMATCH notify-ntfy-token", done.stdout)
        self.assertEqual(self.notify.read_text(), self.before)
        self.assertNotIn("notify-ntfy-token", self.registry_text())

    def test_an_item_holding_another_value_stops(self):
        self.store("notify-ntfy-token", "another-value")
        done = self.write()
        self.assertEqual(done.returncode, 1)
        self.assertIn("EXISTS notify-ntfy-token", done.stdout)
        self.assertEqual(self.notify.read_text(), self.before)
        self.assertEqual(self.creates(), 0)

    def test_a_kill_between_write_and_rename_keeps_the_old_file(self):
        import contextlib
        import io
        from unittest import mock
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import secrets_import
        with mock.patch.object(secrets_import.os, "replace", side_effect=SystemExit(9)), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                secrets_import.main(["--write"], dict(self.env))
        self.assertEqual(self.notify.read_text(), self.before)
        # Killed after the registry line: doctor warns UNUSED, never fails.
        self.assertIn("notify-ntfy-token", self.registry_text())
        self.assertEqual(self.run_verb("doctor").returncode, 0)
        # The rerun finds the item stored and finishes without a second one.
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("@secret:notify-ntfy-token", self.notify.read_text())
        self.assertEqual(self.creates(), 1)
        self.assertEqual(self.registry_text().count("notify-ntfy-token "), 1)
        self.assertEqual(sorted(p.name for p in self.notify.parent.iterdir()), [".env"])

    def test_a_file_changed_after_the_plan_is_not_rewritten(self):
        import contextlib
        import io
        from unittest import mock
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import secrets_import
        real = secrets_import.op_create

        def create_and_edit(*args, **kwargs):
            with self.notify.open("a") as out:
                out.write("EDITED=1\n")
            return real(*args, **kwargs)

        out = io.StringIO()
        with mock.patch.object(secrets_import, "op_create", side_effect=create_and_edit), \
                contextlib.redirect_stdout(out):
            rc = secrets_import.main(["--write"], dict(self.env))
        self.assertEqual(rc, 1)
        self.assertIn("CHANGED", out.getvalue())
        self.assertEqual(self.notify.read_text(), self.before + "EDITED=1\n")

    def test_a_rerun_moves_nothing(self):
        self.assertEqual(self.write().returncode, 0)
        after = self.notify.read_text()
        registry = self.registry_text()
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("0 plaintext value(s)", done.stdout)
        self.assertEqual(self.notify.read_text(), after)
        self.assertEqual(self.registry_text(), registry)
        self.assertEqual(self.creates(), 1)

    def test_a_name_with_two_values_stops_before_any_write(self):
        self.dotenv("tool", "API_TOKEN=one-value\nAPI_TOKEN=two-value\n")
        tool = (self.config / "tool/.env").read_text()
        done = self.write()
        self.assertEqual(done.returncode, 1)
        self.assertIn("COLLISION tool-api-token", done.stdout)
        self.assertNotIn("one-value", done.stdout)
        self.assertEqual((self.config / "tool/.env").read_text(), tool)
        self.assertEqual(self.notify.read_text(), self.before)
        self.assertEqual(self.argv_log(), "")

    def test_a_case_branch_takes_its_label(self):
        text = ('case "$MEZMO_TARGET" in\n'
                '    prod)\n        SERVICE_KEY=prod-value\n        ;;\n'
                '    dev)\n        SERVICE_KEY="dev-value"\n        ;;\n'
                'esac\n')
        self.dotenv("mezmo-pipeline", text)
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.config / "mezmo-pipeline/.env").read_text(),
                         text.replace("SERVICE_KEY=prod-value",
                                      "SERVICE_KEY=@secret:mezmo-pipeline-prod-service-key")
                             .replace('SERVICE_KEY="dev-value"',
                                      "SERVICE_KEY=@secret:mezmo-pipeline-dev-service-key"))
        self.assertEqual(self.stored("mezmo-pipeline-prod-service-key"), "prod-value")
        self.assertEqual(self.stored("mezmo-pipeline-dev-service-key"), "dev-value")
        self.assertIn(" mezmo-pipeline work -\n", self.registry_text())

    def test_equal_values_share_one_secret(self):
        self.dotenv("mail", f"API_KEY={VALUE}\n")
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.config / "mail/.env").read_text(), "API_KEY=@secret:mail-api-key\n")
        self.assertIn("NTFY_TOKEN=@secret:mail-api-key", self.notify.read_text())
        self.assertEqual(self.creates(), 1)
        self.assertIn("mail-api-key op://system-tools/mail-api-key/credential mail,notify personal -",
                      self.registry_text())

    def test_files_outside_tool_env_files_stay_as_they_are(self):
        shell = self.tmp / ".config/shell"
        shell.mkdir(parents=True)
        outside = {shell / "env.sh": f'export GH_TOKEN="{VALUE}-gh"\n',
                   shell / "env.sh.bak-1": f'export GH_TOKEN="{VALUE}-gh"\n',
                   self.config / "shared.env": f"SHARED_TOKEN={VALUE}-shared\n",
                   self.config / "notify/other.env": f"OTHER_TOKEN={VALUE}-other\n",
                   self.tmp / "elsewhere.env": f"LINK_TOKEN={VALUE}-link\n"}
        for path, text in outside.items():
            path.write_text(text)
        (self.config / "linked").mkdir()
        (self.config / "linked/.env").symlink_to(self.tmp / "elsewhere.env")
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for path, text in outside.items():
            self.assertEqual(path.read_text(), text, path)
        self.assertTrue((self.config / "linked/.env").is_symlink())
        self.assertEqual(self.creates(), 1)

    def test_a_value_that_is_no_literal_stays(self):
        self.dotenv("tool", 'A_TOKEN="$OTHER"\nB_TOKEN="a\\"b"\nC_TOKEN=two words\n'
                            "D_TOKEN='quoted-literal'\n")
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.config / "tool/.env").read_text(),
                         'A_TOKEN="$OTHER"\nB_TOKEN="a\\"b"\nC_TOKEN=two words\n'
                         "D_TOKEN=@secret:tool-d-token\n")
        self.assertIn("B_TOKEN skipped", done.stdout)
        self.assertIn("C_TOKEN skipped", done.stdout)


if __name__ == "__main__":
    unittest.main()
