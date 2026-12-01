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
    if os.environ.get("OP_SERVICE_ACCOUNT_TOKEN") == "revoked":
        sys.exit(1)
    if os.environ.get("FAKE_OP_READ_FAIL"):
        sys.exit(1)
    args = [a for a in args[1:] if a != "--no-newline"]
    path = os.path.join(root, args[0][len("op://"):])
    if not os.path.isfile(path):
        sys.exit(1)
    sys.stdout.write(open(path).read())
    sys.exit(0)
if args[:2] == ["item", "list"]:
    if os.environ.get("FAKE_OP_LIST_FAIL"):
        sys.exit(1)
    vault = os.path.join(root, args[args.index("--vault") + 1])
    titles = sorted(os.listdir(vault)) if os.path.isdir(vault) else []
    titles += [t for t in [os.environ.get("FAKE_OP_LIST_EXTRA")] if t]
    print(json.dumps([{{"title": t}} for t in titles]))
    sys.exit(0)
if args[:2] == ["item", "create"] and args[-1] == "-":
    text = sys.stdin.read()
    if os.environ.get("FAKE_OP_CREATE_FAIL"):
        print("fake op: create refused: " + text, file=sys.stderr)
        sys.exit(1)
    item = json.loads(text)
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
FAKE_SECURITY = ("#!/bin/sh\n[ \"${FAKE_SECURITY_RC:-44}\" = 0 ] || exit \"${FAKE_SECURITY_RC:-44}\"\n"
                 "case \" $* \" in *\" -w \"*) echo \"${FAKE_SECURITY_TOKEN:-sa}\" ;; esac\n")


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

    def store(self, name, value="v", vault="system-tools"):
        path = self.op / vault / name / "credential"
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
        self.dotenv("pager", f"NTFY_TOKEN={VALUE}\nNTFY_TOPIC=alerts\n"
                              "EMPTY_TOKEN=\nTEMPLATE_KEY=change-me\nREF_TOKEN=@secret:x\n")
        self.dotenv("cmd", "CMD_TOKEN=$(security find-generic-password -w)\n")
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
        self.assertIn(f"{self.config}/pager/.env:1 NTFY_TOKEN -> mail-api-key", out)
        # The write step leaves env.sh alone, so the dry run says so.
        self.assertIn(f"{shell}/env.sh:1 GH_TOKEN -> shell-gh-token", out)
        self.assertIn("listed only", out)
        # A tool with a raw reader lends no name and takes none.
        self.dotenv("notify", f"NTFY_TOKEN={VALUE}\n")
        self.assertIn(f"{self.config}/notify/.env:1 NTFY_TOKEN -> notify-ntfy-token",
                      self.run_verb("import").stdout)
        for name in ("NTFY_TOPIC", "EMPTY_TOKEN", "TEMPLATE_KEY", "REF_TOKEN", "CMD_TOKEN"):
            self.assertNotIn(name, out)
        # One value in two files is named as a duplicate, by place only.
        self.assertIn(f"same value as {self.config}/mail/.env:1", out)
        self.assertIn("nothing written", out)
        self.assertEqual((self.config / "pager/.env").read_text().count(VALUE), 1)


class ImportWrite(Fixture):
    """`import --write` (sd:11641), one test per failure table row of
    docs/work/2026-11-30-secrets-one-reader/design.md."""

    def setUp(self):
        super().setUp()
        self.dotenv("alerts", f"# alerts\nexport NTFY_TOKEN='{VALUE}'  # the token\n"
                              "NTFY_TOPIC=alerts\n")
        self.alerts = self.config / "alerts/.env"
        self.alerts.chmod(0o600)
        # The Keychain service-account item exists, as setup leaves it.
        self.env["FAKE_SECURITY_RC"] = "0"
        self.before = self.alerts.read_text()

    def write(self, *tools, **extra):
        self.env.update(extra)
        done = self.run_verb("import", "--write", *(tools or ("alerts",)))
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
        self.assertEqual(self.alerts.read_text(),
                         "# alerts\nexport NTFY_TOKEN=@secret:alerts-ntfy-token  # the token\n"
                         "NTFY_TOPIC=alerts\n")
        self.assertEqual(self.alerts.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.stored("alerts-ntfy-token"), VALUE)
        self.assertIn("alerts-ntfy-token op://system-tools/alerts-ntfy-token/credential"
                      " alerts personal -\n", self.registry_text())
        self.assertEqual(self.run_verb("doctor").returncode, 0)

    def test_a_failed_store_changes_no_file(self):
        done = self.write(FAKE_OP_CREATE_FAIL="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("alerts-ntfy-token", done.stdout + done.stderr)
        self.assertEqual(self.alerts.read_text(), self.before)
        self.assertNotIn("alerts-ntfy-token", self.registry_text())

    def test_a_read_back_mismatch_changes_no_file(self):
        done = self.write(FAKE_OP_CREATE_MANGLE="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("MISMATCH alerts-ntfy-token", done.stdout)
        self.assertEqual(self.alerts.read_text(), self.before)
        self.assertNotIn("alerts-ntfy-token", self.registry_text())

    def test_an_item_holding_another_value_stops(self):
        self.store("alerts-ntfy-token", "another-value")
        done = self.write()
        self.assertEqual(done.returncode, 1)
        self.assertIn("EXISTS alerts-ntfy-token", done.stdout)
        self.assertEqual(self.alerts.read_text(), self.before)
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
                secrets_import.main(["--write", "alerts"], dict(self.env))
        self.assertEqual(self.alerts.read_text(), self.before)
        # Killed after the registry line: doctor warns UNUSED, never fails.
        self.assertIn("alerts-ntfy-token", self.registry_text())
        self.assertEqual(self.run_verb("doctor").returncode, 0)
        # The rerun finds the item stored and finishes without a second one.
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("@secret:alerts-ntfy-token", self.alerts.read_text())
        self.assertEqual(self.creates(), 1)
        self.assertEqual(self.registry_text().count("alerts-ntfy-token "), 1)
        self.assertEqual(sorted(p.name for p in self.alerts.parent.iterdir()), [".env"])

    def test_a_file_changed_after_the_plan_is_not_rewritten(self):
        import contextlib
        import io
        from unittest import mock
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import secrets_import
        real = secrets_import.op_create

        def create_and_edit(*args, **kwargs):
            with self.alerts.open("a") as out:
                out.write("EDITED=1\n")
            return real(*args, **kwargs)

        out = io.StringIO()
        with mock.patch.object(secrets_import, "op_create", side_effect=create_and_edit), \
                contextlib.redirect_stdout(out):
            rc = secrets_import.main(["--write", "alerts"], dict(self.env))
        self.assertEqual(rc, 1)
        self.assertIn("CHANGED", out.getvalue())
        self.assertEqual(self.alerts.read_text(), self.before + "EDITED=1\n")

    def test_a_rerun_moves_nothing(self):
        self.assertEqual(self.write().returncode, 0)
        after = self.alerts.read_text()
        registry = self.registry_text()
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("0 plaintext value(s)", done.stdout)
        self.assertEqual(self.alerts.read_text(), after)
        self.assertEqual(self.registry_text(), registry)
        self.assertEqual(self.creates(), 1)

    def test_a_name_with_two_values_stops_before_any_write(self):
        self.dotenv("tool", "API_TOKEN=one-value\nAPI_TOKEN=two-value\n")
        tool = (self.config / "tool/.env").read_text()
        done = self.write("alerts", "tool")
        self.assertEqual(done.returncode, 1)
        self.assertIn("COLLISION tool-api-token", done.stdout)
        self.assertNotIn("one-value", done.stdout)
        self.assertEqual((self.config / "tool/.env").read_text(), tool)
        self.assertEqual(self.alerts.read_text(), self.before)
        self.assertEqual(self.argv_log(), "")

    def test_a_case_branch_takes_its_label(self):
        text = ('case "$MEZMO_TARGET" in\n'
                '    prod)\n        SERVICE_KEY=prod-value\n        ;;\n'
                '    dev)\n        SERVICE_KEY="dev-value"\n        ;;\n'
                'esac\n')
        self.dotenv("mezmo-pipeline", text)
        done = self.write("mezmo-pipeline")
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
        done = self.write("alerts", "mail")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.config / "mail/.env").read_text(), "API_KEY=@secret:alerts-ntfy-token\n")
        self.assertIn("NTFY_TOKEN=@secret:alerts-ntfy-token", self.alerts.read_text())
        self.assertEqual(self.creates(), 1)
        self.assertIn("alerts-ntfy-token op://system-tools/alerts-ntfy-token/credential alerts,mail personal -",
                      self.registry_text())

    def test_files_outside_tool_env_files_stay_as_they_are(self):
        shell = self.tmp / ".config/shell"
        shell.mkdir(parents=True)
        outside = {shell / "env.sh": f'export GH_TOKEN="{VALUE}-gh"\n',
                   shell / "env.sh.bak-1": f'export GH_TOKEN="{VALUE}-gh"\n',
                   self.config / "shared.env": f"SHARED_TOKEN={VALUE}-shared\n",
                   self.config / "alerts/other.env": f"OTHER_TOKEN={VALUE}-other\n",
                   self.tmp / "elsewhere.env": f"LINK_TOKEN={VALUE}-link\n"}
        for path, text in outside.items():
            path.write_text(text)
        (self.config / "linked").mkdir()
        (self.config / "linked/.env").symlink_to(self.tmp / "elsewhere.env")
        done = self.write("alerts", "linked")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for path, text in outside.items():
            self.assertEqual(path.read_text(), text, path)
        self.assertTrue((self.config / "linked/.env").is_symlink())
        self.assertEqual(self.creates(), 1)

    def test_a_value_that_is_no_literal_stays(self):
        self.dotenv("tool", 'A_TOKEN="$OTHER"\nD_TOKEN=\'quoted-literal\'\n')
        done = self.write("tool")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.config / "tool/.env").read_text(),
                         'A_TOKEN="$OTHER"\nD_TOKEN=@secret:tool-d-token\n')
        # An escaped quote or a bare space is no PLAIN line: the file stays
        # whole (round 8), and the line is named as no literal.
        for line in ('B_TOKEN="a\\"b"\n', "C_TOKEN=two words\n"):
            with self.subTest(line=line):
                text = line + "D_TOKEN='quoted-literal'\n"
                self.dotenv("other", text)
                done = self.write("other")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("skipped", done.stdout)
                self.assertEqual((self.config / "other/.env").read_text(), text)

    # The class of review round 1 (sd:11641): a step that trusts what it
    # cannot see. Each test below is one instance.

    def test_write_moves_only_the_tools_named(self):
        self.dotenv("jev", f"JEV_COMPARE_ANTHROPIC_KEY={VALUE}-jev\n")
        jev = (self.config / "jev/.env").read_text()
        none = self.run_verb("import", "--write")
        self.assertEqual(none.returncode, 2)
        self.assertEqual(self.notify_text(), self.before)
        self.assertEqual(self.argv_log(), "")
        done = self.write("alerts")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.config / "jev/.env").read_text(), jev)
        self.assertIn("@secret:", self.notify_text())

    def test_a_tool_whose_reader_does_not_resolve_is_refused(self):
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import secrets_import
        self.assertIn("graphiti-mcp", secrets_import.RAW_READERS)
        for tool in secrets_import.RAW_READERS:
            with self.subTest(tool=tool):
                self.dotenv(tool, "OPENAI_API_KEY=raw-reader-value\n")
                done = self.write(tool)
                self.assertEqual(done.returncode, 1)
                self.assertIn(f"KEPT {tool}", done.stdout)
                self.assertEqual((self.config / tool / ".env").read_text(),
                                 "OPENAI_API_KEY=raw-reader-value\n")
                self.assertEqual(self.argv_log(), "")

    def test_a_failed_item_lookup_creates_nothing(self):
        done = self.write(FAKE_OP_LIST_FAIL="1")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.creates(), 0)
        self.assertEqual(self.notify_text(), self.before)

    def test_a_stored_item_that_does_not_read_creates_no_second(self):
        self.store("alerts-ntfy-token", VALUE)
        done = self.write(FAKE_OP_READ_FAIL="1")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.creates(), 0)
        self.assertEqual(self.notify_text(), self.before)

    def test_two_items_of_one_name_stop(self):
        self.store("alerts-ntfy-token", VALUE)
        done = self.write(FAKE_OP_LIST_EXTRA="alerts-ntfy-token")
        self.assertEqual(done.returncode, 1)
        self.assertIn("DUPLICATE alerts-ntfy-token", done.stdout)
        self.assertEqual(self.notify_text(), self.before)

    def test_a_registry_ref_to_another_item_stops(self):
        self.registry("alerts-ntfy-token op://other/alerts-ntfy-token/credential alerts personal -\n")
        self.store("alerts-ntfy-token", "another-value", vault="other")
        done = self.write()
        self.assertEqual(done.returncode, 1)
        self.assertIn("RESOLVES alerts-ntfy-token", done.stdout)
        self.assertEqual(self.notify_text(), self.before)

    def test_a_failed_create_prints_no_diagnostic(self):
        self.dotenv("alerts", "export NTFY_TOKEN='left\"right-secret-part'\n")
        done = self.write(FAKE_OP_CREATE_FAIL="1")
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("right-secret-part", done.stdout + done.stderr)
        self.assertIn("FAILED alerts-ntfy-token", done.stdout)

    # The class of review round 3 (sd:11641): one name must stand for one
    # value, checked over the lines that move, not assumed.

    def test_a_name_never_stands_for_two_values(self):
        # A tool that stays holds one name with two values; the tool that
        # moves holds those two values under two names of its own.
        self.dotenv("aaa", "API_KEY=one-value\nAPI_KEY=two-value\n")
        self.dotenv("bbb", "FIRST_TOKEN=one-value\nSECOND_TOKEN=two-value\n")
        done = self.write("bbb")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.config / "bbb/.env").read_text(),
                         "FIRST_TOKEN=@secret:bbb-first-token\n"
                         "SECOND_TOKEN=@secret:bbb-second-token\n")
        self.assertEqual(self.stored("bbb-first-token"), "one-value")
        self.assertEqual(self.stored("bbb-second-token"), "two-value")
        self.assertEqual((self.config / "aaa/.env").read_text(),
                         "API_KEY=one-value\nAPI_KEY=two-value\n")

    def test_a_file_whose_lines_join_is_kept_whole(self):
        # Rounds 4-5 (sd:11641): a quote, a trailing backslash, a here-doc
        # or a command substitution joins physical lines, so text shaped
        # like an assignment may sit inside another value. Rewriting such a
        # line corrupts that value; the whole file is kept instead.
        bodies = {
            "quote": "NOTE='first line\nAPI_KEY=literal\nlast line'\n",
            "escaped-quote": 'MSG="a \\" quote\nOTHER_TOKEN=inside\n"\n',
            "continuation": "PREFIX=prefix\\\nAPI_KEY=sts_example\n",
            "heredoc": "X=$(cat <<EOF\nAPI_KEY=inside\nEOF\n)\n",
            "substitution": "X=$(printf %s \\\nAPI_KEY=inside)\n",
            "default-expansion": "NOTE=${NOTE:-\nAPI_KEY=inside\n}\n",
            "comment-in-substitution": "NOTE=$( # )\nAPI_KEY=inside\n)\n",
        }
        for case, body in bodies.items():
            with self.subTest(case=case):
                text = body + "REAL_TOKEN=real-value\n"
                self.dotenv("bbb", text)
                done = self.write("bbb")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("KEPT", done.stdout + done.stderr)
                self.assertEqual((self.config / "bbb/.env").read_text(), text)
                self.assertIsNone(self.stored("bbb-api-key"))
                self.assertIsNone(self.stored("bbb-real-token"))

    def test_a_crlf_file_is_kept_whole(self):
        # Round 7 (sd:11641): sh keeps the \r of an unquoted CRLF value;
        # the parser would drop it, so the reference would read back short.
        text = "REAL_TOKEN=real-value\r\n"
        self.dotenv("bbb", text)
        done = self.write("bbb")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("KEPT", done.stdout)
        self.assertEqual((self.config / "bbb/.env").read_bytes(), text.encode())
        self.assertIsNone(self.stored("bbb-real-token"))

    def test_an_edit_saved_during_the_rewrite_is_kept(self):
        # Round 7 (sd:11641): an edit saved after the first comparison, while
        # the temp file is written, must not be replaced by the old snapshot.
        from unittest import mock
        sys.path.insert(0, str(ENTRYPOINT.parent))
        import secrets_import as si
        path = self.config / "alerts/.env"
        before = path.read_bytes()
        entry = si.Entry(path, 2, "NTFY_TOKEN", VALUE, "alerts-ntfy-token",
                         "export ", "  # the token", True)
        real_fsync = os.fsync

        def edit_then_fsync(fd):
            path.write_text("EDITED=yes\n")
            real_fsync(fd)
        with mock.patch.object(si.os, "fsync", edit_then_fsync):
            self.assertFalse(si.rewrite(path, before, [entry]))
        self.assertEqual(path.read_text(), "EDITED=yes\n")
        self.assertFalse(path.with_name(".env.import-tmp").exists())

    def test_a_run_the_reader_cannot_authenticate_creates_nothing(self):
        # Round 6 (sd:11641): op may answer the import's own calls (the
        # app) while st_secret, with no terminal, no service token and no
        # Keychain item, cannot read the item back; stop before any create.
        del self.env["OP_SERVICE_ACCOUNT_TOKEN"]
        done = self.write("alerts")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("op-service-account", done.stdout + done.stderr)
        self.assertIsNone(self.stored("alerts-ntfy-token"))
        self.assertEqual(self.registry_text(), "")
        self.assertEqual(self.alerts.read_text(), self.before)

    def test_a_keychain_token_alone_does_not_start_a_write(self):
        # Round 9 (sd:11641): the import's own op calls never get the
        # Keychain token, and that read-only account cannot create items;
        # --write needs a terminal or an exported token.
        del self.env["OP_SERVICE_ACCOUNT_TOKEN"]
        done = self.write("alerts", FAKE_SECURITY_RC="0")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIsNone(self.stored("alerts-ntfy-token"))
        self.assertEqual(self.alerts.read_text(), self.before)

    def test_no_keychain_item_for_unattended_reads_writes_nothing(self):
        # Round 10 (sd:11641): a terminal signs this run in, but a launchd
        # job reads the moved key through the Keychain service account; with
        # no item there it would lose the key. Refuse before any create.
        done = self.write("alerts", FAKE_SECURITY_RC="44")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("system-tools/op-service-account", done.stdout)
        self.assertIsNone(self.stored("alerts-ntfy-token"))
        self.assertEqual(self.alerts.read_text(), self.before)

    def test_a_key_a_job_cannot_read_back_keeps_its_line(self):
        # Round 11 (sd:11641): the read-back runs as a launchd job reads,
        # no terminal and the Keychain token; a revoked one must stop the
        # run before the plaintext goes.
        done = self.write("alerts", FAKE_SECURITY_TOKEN="revoked")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("RESOLVES", done.stdout)
        self.assertEqual(self.alerts.read_text(), self.before)

    def test_a_secret_used_by_another_line_keeps_its_file(self):
        # Round 9 (sd:11641): sourcing expands $API_KEY before references
        # resolve, so OTHER would hold the reference text, not the key.
        text = 'API_KEY=example-key\nOTHER="prefix-$API_KEY"\n'
        self.dotenv("bbb", text)
        done = self.write("bbb")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("KEPT", done.stdout)
        self.assertEqual((self.config / "bbb/.env").read_text(), text)
        self.assertIsNone(self.stored("bbb-api-key"))

    def test_a_plain_file_still_moves_beside_comments_and_quotes(self):
        text = "# a comment with a ' quote\nURL='https://x.example.test/a#b'\nREAL_TOKEN=real-value\n"
        self.dotenv("bbb", text)
        done = self.write("bbb")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.config / "bbb/.env").read_text(),
                         text.replace("real-value", "@secret:bbb-real-token"))

    def test_a_shared_name_comes_only_from_a_tool_that_moves(self):
        self.dotenv("aaa", f"API_KEY={VALUE}\n")
        self.dotenv("graphiti-mcp", f"OPENAI_API_KEY={VALUE}\n")
        done = self.write("alerts")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("NTFY_TOKEN=@secret:alerts-ntfy-token", self.alerts.read_text())
        self.assertEqual(self.stored("alerts-ntfy-token"), VALUE)
        self.assertIsNone(self.stored("aaa-api-key"))

    def test_every_reference_reads_back_as_its_own_line_value(self):
        import itertools
        values = ["v-one", "v-two", "v-three"]
        for case, combo in enumerate(itertools.product(values, repeat=4)):
            with self.subTest(combo=combo):
                tools = (f"s{case}", f"t{case}")
                # The tool that stays may hold one name with two values.
                self.dotenv(tools[0], f"A_KEY={combo[0]}\nA_KEY={combo[1]}\n")
                self.dotenv(tools[1], f"A_KEY={combo[2]}\nB_KEY={combo[3]}\n")
                done = self.write(tools[1])
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                lines = (self.config / tools[1] / ".env").read_text().splitlines()
                for line, value in zip(lines, combo[2:]):
                    self.assertEqual(self.stored(line.split("@secret:")[1]), value, line)
            for tool in tools:  # each case starts from its own two tools
                shutil.rmtree(self.config / tool)

    def test_an_item_title_in_another_case_is_the_same_item(self):
        done = self.write(FAKE_OP_LIST_EXTRA="ALERTS-NTFY-TOKEN")
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.creates(), 0)
        self.assertEqual(self.notify_text(), self.before)

    def notify_text(self):
        return self.alerts.read_text()


if __name__ == "__main__":
    unittest.main()
