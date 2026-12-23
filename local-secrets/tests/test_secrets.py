"""secrets.sh against a temp config folder and fake `op` and `security`.

No test reads the real config, Keychain or 1Password: SYSTEM_TOOLS_CONFIG
and HOME point at a temp folder, and PATH starts with the fakes.
"""

import os
import re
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
    import time
    time.sleep(float(os.environ.get("FAKE_OP_DELAY", "0")))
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
if args[:1] == ["whoami"]:
    if os.environ.get("OP_SERVICE_ACCOUNT_TOKEN") == "revoked":
        print("[ERROR] failed to DecodeSACredentials: unexpected end of JSON input", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)
if args[:1] == ["inject"]:
    import re
    if os.environ.get("FAKE_OP_READ_FAIL"):
        sys.exit(1)
    text = sys.stdin.read()
    def value(m):
        path = os.path.join(root, m.group(1))
        if not os.path.isfile(path):
            print(f"[ERROR] 2026/12/13 10:00:00 could not resolve op://{{m.group(1)}}:"
                  " item not found\x1b[0m", file=sys.stderr)
            sys.exit(1)
        return open(path).read()
    text = re.sub(r"\\x7b\\x7b op://(\\S+) \\x7d\\x7d", value, text)
    if os.environ.get("FAKE_OP_INJECT_SHORT"):
        cut = text.split(" ", 1)[0] + " "
        blocks = text.split(cut)
        text = cut.join(blocks[:-2] + blocks[-1:])  # the last name's block
    sys.stdout.write(text)
    sys.exit(0)
if args[:2] == ["item", "list"]:
    if os.environ.get("FAKE_OP_LIST_FAIL"):
        sys.exit(1)
    if os.environ.get("FAKE_OP_LIST_RAW"):
        print(os.environ["FAKE_OP_LIST_RAW"])
        sys.exit(0)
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

    def test_a_keychain_token_op_rejects_fails_with_no_registry(self):
        # sd:11824: a token cut to 128 characters on entry failed every
        # unattended read, and status said "no registry", exit 3.
        (self.config / "secrets").rmdir()
        self.env.update(FAKE_SECURITY_RC="0", FAKE_SECURITY_TOKEN="revoked")
        done = self.run_verb("doctor")
        self.assertEqual(done.returncode, 1)
        self.assertIn("TOKEN   Keychain item system-tools/op-service-account: op rejects it"
                      " (7 characters): [ERROR] failed to DecodeSACredentials", done.stdout)
        self.assertNotIn("revoked", done.stdout)
        self.assertEqual(self.run_verb("status").returncode, 1)

    def test_a_traced_doctor_never_prints_the_keychain_token(self):
        # Review of sd:11824, class pass: a secret expanded where `sh -x`
        # prints it. The token check held it in a variable and an
        # assignment prefix; both traced it.
        (self.config / "secrets").rmdir()
        for token, rc in (("ops_secret_never_traced", 3), ("revoked", 1)):
            self.env.update(FAKE_SECURITY_RC="0", FAKE_SECURITY_TOKEN=token)
            done = subprocess.run(["sh", "-x", str(ENTRYPOINT), "doctor"], env=self.env,
                                  capture_output=True, text=True, timeout=60,
                                  stdin=subprocess.DEVNULL)
            self.assertEqual(done.returncode, rc, done.stdout)
            self.assertNotIn(token, done.stderr + done.stdout)

    def test_a_keychain_token_op_accepts_changes_nothing(self):
        (self.config / "secrets").rmdir()
        self.env.update(FAKE_SECURITY_RC="0", FAKE_SECURITY_TOKEN="good")
        done = self.run_verb("doctor")
        self.assertEqual(done.returncode, 3)
        self.assertNotIn("TOKEN", done.stdout)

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

    def test_doctor_reads_the_secrets_side_by_side(self):
        # sd:11836: one `op read` per secret, one after another, took the
        # hub's status past the health sweep's 30 s bound. Eight reads of
        # 1 s each must not take 8 s; each line keeps registry order, and
        # a missing one still says why.
        names = [f"name-{i}" for i in range(8)]
        self.registry("".join(f"{n} - shell personal 2099-01-01\n" for n in names)
                      + "gone-token - shell personal 2099-01-01\n")
        for n in names:
            self.store(n)
        self.env["FAKE_OP_DELAY"] = "1"
        import time
        start = time.monotonic()
        done = self.run_verb("doctor")
        took = time.monotonic() - start
        self.assertLess(took, 5, done.stdout)
        lines = [l for l in done.stdout.splitlines() if l.startswith(("ok", "MISSING"))]
        self.assertEqual([l.split()[1].rstrip(":") for l in lines], names + ["gone-token"])
        self.assertIn("MISSING gone-token: st_secret: secret gone-token did not resolve", done.stdout)
        self.assertEqual(done.returncode, 1)

    def test_a_ref_with_a_space_is_bad(self):
        # sd:11502: the registry splits on blanks, so a ref with a space
        # was cut and read another item; doctor names the line instead.
        self.registry("spaced op://vault/My Item/credential tool personal -\n"
                      "# a comment line has words too\n"
                      "alpha-token - tool personal - # trailing comment\n")
        self.store("alpha-token")
        done = self.run_verb("doctor")
        self.assertIn("BAD     spaced: more than five fields", done.stdout)
        self.assertNotIn("BAD     alpha-token", done.stdout)
        self.assertEqual(done.returncode, 1)

    def test_doctor_fails_when_it_cannot_make_its_temp_folder(self):
        # Review of sd:11836: a failed mktemp left no result files, so a
        # missing secret read as ok and the health sweep saw a pass.
        self.registry("gone-token - tool personal 2099-01-01\n")
        # A mktemp that fails, so only the doctor's own folder is missing.
        fake = Path(self.env["PATH"].split(":")[0]) / "mktemp"
        fake.write_text("#!/bin/sh\nexit 1\n")
        fake.chmod(0o755)
        self.dotenv("tool", "TOKEN=@secret:gone-token\n")
        status = self.run_verb("status")
        self.assertEqual(status.returncode, 1, status.stdout + status.stderr)
        done = self.run_verb("doctor")
        self.assertNotIn("ok      gone-token", done.stdout)
        self.assertNotEqual(done.returncode, 0)

    def test_doctor_fails_a_read_that_could_not_write_its_result(self):
        # Review of sd:11836, class pass: any read that leaves no result
        # (a full disk, a folder it cannot write) is a missing secret, not
        # a good one. A mktemp whose folder refuses writes stands in.
        self.registry("alpha-token - tool personal 2099-01-01\n")
        self.store("alpha-token")
        self.dotenv("tool", "TOKEN=@secret:alpha-token\n")
        fake = Path(self.env["PATH"].split(":")[0]) / "mktemp"
        fake.write_text(f"#!/bin/sh\nd={self.tmp}/ro.$$\nmkdir \"$d\" && chmod 500 \"$d\" && echo \"$d\"\n")
        fake.chmod(0o755)
        self.addCleanup(lambda: [d.chmod(0o700) for d in self.tmp.glob("ro.*")])
        status = self.run_verb("status")
        self.assertEqual(status.returncode, 1, status.stdout + status.stderr)
        self.assertEqual(status.stdout, self.HEAD + "MISSING at registry line 1\n")
        # doctor itself died at a failed `cat` before it named the read.
        self.assertIn("MISSING alpha-token: the read left no result", self.run_verb("doctor").stdout)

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

    HEAD = "secrets: broken (secrets.sh doctor lists all): "

    def test_status_names_the_first_problem_past_ok_and_warning_lines(self):
        # sd:15497: status said only "broken; run secrets.sh doctor", so a
        # failure gone by morning left the nightly report no evidence.
        self.registry("alpha-token - tool personal -\n"
                      "idle-token - - personal -\n"
                      "gone-token - tool personal -\n"
                      "lost-token - tool personal -\n")
        self.store("alpha-token")
        self.store("idle-token")
        self.dotenv("tool", "A=@secret:alpha-token\nB=@secret:gone-token\nC=@secret:lost-token\n")
        status = self.run_verb("status")
        self.assertEqual(status.returncode, 1)
        self.assertEqual(status.stdout, self.HEAD + "MISSING at registry line 3\n")

    def test_status_echoes_nothing_it_read(self):
        # Review of sd:15497, twice: the health report keeps this line, and
        # a value pasted into a registry field, a name-shaped one too, or
        # into a `@secret:` reference came back in it. status gives the
        # kind and the registry line; doctor shows the text.
        for registry, dotenv, want in (
                ("pasted-value - tool personal -", "", "MISSING at registry line 1"),
                ("# a comment\n\nalpha-token - tool personal -",
                 "A=@secret:alpha-token\nB=@secret:pasted-value\n", "UNREGISTERED"),
                ("gone-token pasted(é)value tool personal -", "", "MISSING at registry line 1"),
                ("gone-token keychain:pasted-value tool personal -", "A=@secret:gone-token\n",
                 "MISSING at registry line 1"),
                ("# a comment\nalpha-token - tool personal pasted-value", "", "BAD at registry line 2"),
                ("pasted-value$ - tool personal - six", "", "BAD at registry line 1"),
                # Exact: the name with the colon, not the one without it.
                ("alpha-token - tool personal -\nalpha-token: - tool personal -", "",
                 "MISSING at registry line 2"),
                ("pasted-value$ - tool personal -\nalpha-token - tool personal -\n"
                 "pasted-value$ - tool personal -", "", "DUPLICATE at registry line 1"),
                ("alpha-token - tool personal 2000-01-01", "", "OVERDUE at registry line 1")):
            with self.subTest(registry=registry):
                self.registry(registry + "\n")
                self.store("alpha-token")
                self.dotenv("tool", dotenv)
                status = self.run_verb("status")
                self.assertEqual(status.returncode, 1)
                self.assertEqual(status.stdout, self.HEAD + want + "\n")
        self.dotenv("tool", "")
        self.registry("gone-token - tool personal -\n")
        (self.config / "shared.env").write_text("SECRETS_BACKEND=pasted-value\n")
        self.assertEqual(self.run_verb("status").stdout, self.HEAD + "MISSING at registry line 1\n")
        # A file env.sh sources is no registry line, whatever its path.
        (self.config / "shared.env").unlink()
        self.registry("alpha-token - tool personal -\n")
        shell = self.tmp / ".config/shell/env.sh"
        shell.parent.mkdir(parents=True)
        shell.write_text('. "$SYSTEM_TOOLS_CONFIG/shell/pasted-value.sh"\n')
        self.assertIn("MISSING $SYSTEM_TOOLS_CONFIG/shell/pasted-value.sh: env.sh sources it",
                      self.run_verb("doctor").stdout)
        self.assertEqual(self.run_verb("status").stdout, self.HEAD + "MISSING a file env.sh sources\n")

    def test_status_echoes_nothing_op_says(self):
        (self.config / "secrets").rmdir()
        self.env.update(FAKE_SECURITY_RC="0", FAKE_SECURITY_TOKEN="revoked")
        op = Path(self.env["PATH"].split(":")[0]) / "op"
        op.write_text("#!/bin/sh\necho '[ERROR] 2026/12/13 10:00:00 pasted-value' >&2\nexit 1\n")
        self.assertIn("pasted-value", self.run_verb("doctor").stdout)
        self.assertEqual(self.run_verb("status").stdout, self.HEAD + "TOKEN\n")

    def test_status_gives_a_cache_problem_by_its_kind_alone(self):
        # The cache's age moves each night and the health sweep keys its
        # report by this line; a name the cache lacks is registry text.
        self.registry("")
        fake = self.tmp / "bin/python"
        self.env["PYTHON"] = str(fake)
        for said, want in (("stale: filled 3 day(s) ago; run secrets.sh cache", "CACHE stale"),
                           ("lacks pasted-value; run secrets.sh cache", "CACHE lacks a name"),
                           ("pasted-value: a kind status does not know", "CACHE")):
            with self.subTest(said=said):
                fake.write_text(f"#!/bin/sh\n[ \"$2\" = check ] || exit 0\necho 'CACHE   {said}'\nexit 1\n")
                fake.chmod(0o755)
                self.assertIn(said, self.run_verb("doctor").stdout)
                status = self.run_verb("status")
                self.assertEqual(status.returncode, 1)
                self.assertEqual(status.stdout, self.HEAD + want + "\n")

    def test_status_says_so_when_doctor_fails_without_a_problem_line(self):
        self.registry("")
        fake = self.tmp / "bin/python"
        fake.write_text("#!/bin/sh\n[ \"$2\" != check ]\n")
        fake.chmod(0o755)
        self.env["PYTHON"] = str(fake)
        status = self.run_verb("status")
        self.assertEqual(status.returncode, 1)
        self.assertEqual(status.stdout, self.HEAD + "doctor exited 1 and named no problem\n")

    def test_an_unresolved_keychain_ref_nothing_here_reads_is_a_warning(self):
        # sd:15495: the Keychain is per machine and secrets.list is shared,
        # so a machine without the item and without a reader is healthy.
        # The warning names both: a reader outside these files still fails.
        self.dotenv("tool", "KEY=@secret:pager-key-ro\n# my-pager-key\n")
        self.registry("pager-key keychain:pager-item tool work -\n"
                      "pager-key-ro - tool work -\n")
        self.store("pager-key-ro")
        done = self.run_verb("doctor")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("UNRESOLVED pager-key: st_secret: secret pager-key did not"
                      " resolve from keychain:pager-item.", done.stdout)
        self.assertNotIn("MISSING", done.stdout)
        self.assertNotIn("ok      pager-key\n", done.stdout)
        status = self.run_verb("status")
        self.assertEqual(status.returncode, 0, status.stdout)
        self.assertIn("UNRESOLVED", status.stdout)

    def test_an_unresolved_keychain_ref_read_here_is_missing(self):
        self.registry("pager-key keychain:pager-item tool work -\n")
        shell = self.tmp / ".config/shell"
        shell.mkdir(parents=True)
        tool = self.config / "tool"
        real = self.tmp / "elsewhere.env"
        real.write_text("KEY=@secret:pager-key\n")

        def unreadable():
            self.dotenv("tool", "KEY=x\n")
            (tool / ".env").chmod(0)

        readers = {
            "a reference": lambda: self.dotenv("tool", "KEY=@secret:pager-key\n"),
            "a linked .env": lambda: (tool / ".env").symlink_to(real),
            "a file that does not read": unreadable,
            "env.sh, by name": lambda: (shell / "env.sh").write_text(
                'export KEY="$(secrets get pager-key)"\n'),
            "env.sh, from the cache": lambda: (shell / "env.sh").write_text(
                'export KEY="${__st_s_pager_key-}"\n'),
        }
        tool.mkdir()
        for reader, make in readers.items():
            with self.subTest(reader=reader):
                (tool / ".env").unlink(missing_ok=True)
                (shell / "env.sh").unlink(missing_ok=True)
                make()
                done = self.run_verb("doctor")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("MISSING pager-key", done.stdout)
                self.assertEqual(self.run_verb("status").returncode, 1)

    def test_only_an_unread_keychain_item_is_a_warning(self):
        # Unused, yet still MISSING: a 1Password item every machine shares,
        # a ref with no service, and a shell name, which `cache` reads
        # whatever env.sh does and writes nothing without.
        for line in ("pager-key - tool work -", "pager-key keychain: tool work -",
                     "pager-key keychain:pager-item other,shell work -"):
            with self.subTest(line=line):
                self.registry(line + "\n")
                done = self.run_verb("doctor")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("MISSING pager-key", done.stdout)

    def test_status_names_the_problem_past_an_unresolved_warning(self):
        self.registry("pager-key keychain:pager-item tool work -\n"
                      "gone-token - tool personal -\n")
        self.assertRegex(self.run_verb("doctor").stdout, r"(?ms)^UNRESOLVED pager-key.*^MISSING gone-token")
        status = self.run_verb("status")
        self.assertEqual(status.returncode, 1)
        self.assertEqual(status.stdout, self.HEAD + "MISSING at registry line 2\n")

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
        self.assertIn(f"{shell}/env.sh:1 GH_TOKEN -> gh-token", out)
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


    def test_import_names_a_secret_later_on_a_line(self):
        # sd:11502: ASSIGN read only a line's first assignment, so the
        # dry run never named a secret a second one held.
        self.dotenv("pager", f"NTFY_TOPIC=alerts NTFY_TOKEN={VALUE}\n"
                              f"NTFY_USER=me; export PAGER_KEY={VALUE}\n"
                              "# NOTE=x OLD_TOKEN=y\n")
        done = self.run_verb("import")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn(VALUE, done.stdout + done.stderr)
        out = done.stdout + done.stderr
        self.assertIn(f"{self.config}/pager/.env:1 NTFY_TOKEN skipped: not the first", out)
        self.assertIn(f"{self.config}/pager/.env:2 PAGER_KEY skipped: not the first", out)
        self.assertNotIn("OLD_TOKEN", out)

class ImportWrite(Fixture):
    """`import --write` (sd:11641), one test per failure table row of
    docs/work/archive/2026-11/2026-11-30-secrets-one-reader/design.md."""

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

    def test_every_differing_item_reports_in_one_pass(self):
        # sd:11826: the import stopped at the first EXISTS, so each rerun
        # showed one more name. Every check runs before any create.
        self.dotenv("alerts", f"NEW_TOKEN='{VALUE}-new'\nNTFY_TOKEN='{VALUE}'\n"
                              f"PUSH_TOKEN='{VALUE}-push'\n")
        self.store("alerts-ntfy-token", "another-value")
        self.store("alerts-push-token", "another-value")
        before = (self.config / "alerts/.env").read_text()
        done = self.write()
        self.assertEqual(done.returncode, 1)
        self.assertIn("EXISTS alerts-ntfy-token", done.stdout)
        self.assertIn("EXISTS alerts-push-token", done.stdout)
        self.assertEqual(self.creates(), 0)
        self.assertEqual(self.registry_text(), "")
        self.assertEqual((self.config / "alerts/.env").read_text(), before)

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

    def test_a_tool_the_pack_reads_is_no_longer_held(self):
        # sd:11811: the pack's read_env resolves @secret refs (pack
        # sd:11398, sd:11642), so its tools may move.
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import secrets_import
        # sd:13530: graphiti-mcp.sh resolves its .env before compose.
        for tool in ("ha-mcp", "shared-upload", "cron-jobs", "sd-db", "graphiti-mcp"):
            with self.subTest(tool=tool):
                self.assertNotIn(tool, secrets_import.RAW_READERS)

    def test_a_tool_whose_reader_does_not_resolve_is_refused(self):
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import secrets_import
        self.assertIn("kev", secrets_import.RAW_READERS)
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

    # sd:11652: the lookup, the read-back and the summary each say what
    # happened, never a guess or another step's outcome.

    def test_a_malformed_item_list_entry_is_an_inconclusive_lookup(self):
        for raw in ('[{"title": 5}]', '["alerts-ntfy-token"]', '[{"id": "x"}]',
                    '[{"title": "a"}, null]'):
            with self.subTest(raw=raw):
                done = self.write(FAKE_OP_LIST_RAW=raw)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("LOOKUP system-tools", done.stdout)
                self.assertNotIn("Traceback", done.stderr)
                self.assertEqual(self.creates(), 0)
                self.assertEqual(self.alerts.read_text(), self.before)

    def test_a_failed_read_after_create_is_no_mismatch(self):
        done = self.write(FAKE_OP_READ_FAIL="1")
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("MISMATCH", done.stdout)
        self.assertIn("UNREADABLE alerts-ntfy-token: created", done.stdout)
        self.assertEqual(self.alerts.read_text(), self.before)

    def test_the_summary_counts_only_rewritten_lines(self):
        import contextlib
        import io
        from unittest import mock
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import secrets_import
        self.dotenv("relay", "RELAY_TOKEN=relay-value-one\n")
        real = secrets_import.rewrite

        def edit_alerts_first(path, before, entries):
            if path == self.alerts:
                with self.alerts.open("a") as out:
                    out.write("EDITED=1\n")
            return real(path, before, entries)

        out = io.StringIO()
        with mock.patch.object(secrets_import, "rewrite", side_effect=edit_alerts_first), \
                contextlib.redirect_stdout(out):
            rc = secrets_import.main(["--write", "alerts", "relay"], dict(self.env))
        self.assertEqual(rc, 1)
        self.assertIn("CHANGED", out.getvalue())
        self.assertIn("import: 1 plaintext value(s) moved", out.getvalue())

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

    def test_a_leftover_readable_tmp_is_private_before_the_secret_goes_in(self):
        # sd:14045 class pass: O_CREAT keeps a leftover file's mode, so a
        # tmp left readable by a killed run would hold the value readable.
        from unittest import mock
        sys.path.insert(0, str(ENTRYPOINT.parent))
        import secrets_import as si
        path = self.config / "alerts/.env"
        tmp = path.with_name(".env.import-tmp")
        tmp.write_text("left\n")
        os.chmod(tmp, 0o644)
        before = path.read_bytes()
        entry = si.Entry(path, 2, "NTFY_TOKEN", VALUE, "alerts-ntfy-token",
                         "export ", "  # the token", True)
        modes = []
        real_fsync = os.fsync

        def record_then_fsync(fd):
            modes.append(os.fstat(fd).st_mode & 0o777)
            real_fsync(fd)
        with mock.patch.object(si.os, "fsync", record_then_fsync):
            si.rewrite(path, before, [entry])
        self.assertEqual(modes, [0o600])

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


# A Keychain in <bin>/../keychain, one file a service: found from the
# fake's own path, so a clean `env -i` shell finds it too. `-i` takes
# `add-generic-password ... -s S -w V` lines on stdin. Each argv goes to
# op-argv.log beside it.
FAKE_KEYCHAIN = f"""#!{sys.executable}
import os, sys
top = os.path.dirname(os.path.dirname(os.path.abspath(sys.argv[0])))
keys = os.path.join(top, "keychain")
with open(os.path.join(top, "op-argv.log"), "a") as log:
    log.write("security " + " ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if os.path.exists(os.path.join(top, "locked")):
    sys.exit(51)
if args[:1] == ["-i"]:
    for line in sys.stdin.read().splitlines():
        words = line.split()
        if words[:1] != ["add-generic-password"] or os.path.exists(os.path.join(top, "add-fails")):
            sys.exit(1)
        svc, value = words[words.index("-s") + 1], words[words.index("-w") + 1]
        os.makedirs(keys, exist_ok=True)
        open(os.path.join(keys, svc.replace("/", "%")), "w").write(value)
    sys.exit(0)
if args[:1] == ["find-generic-password"]:
    path = os.path.join(keys, args[args.index("-s") + 1].replace("/", "%"))
    if not os.path.isfile(path):
        sys.exit(44)
    if "-w" in args:
        print(open(path).read())
    sys.exit(0)
sys.exit(64)
"""

ENV_SH = f"""#!/bin/sh
# operator shell environment
export PATH_HINT=/usr/local/bin
export GH_TOKEN='{VALUE}'  # the token
GITHUB_TOKEN="{VALUE}"
export GITHUB_TOKEN
case "$WORK_LABEL" in
    work)
        export SERVICE_KEY=work-key-value
        ;;
    *)
        export SERVICE_KEY=home-key-value
        ;;
esac
for d in a b; do export LOOP_$d=1; done
export NOW_SET=$(printf set)
"""


MEZMO_SH = """#!/bin/sh
case "$MEZMO_TARGET" in
    alpha-dev)
        export MEZMO_SERVICE_KEY_RO=alpha-dev-key
        ;;
    beta-dev)
        export MEZMO_SERVICE_KEY_RO=beta-dev-key
        ;;
esac
"""


class ShellCache(Fixture):
    """Slice 4 (sd:11683): `import --write shell`, `cache`, and the env.sh
    that loads it; one test per failure table row of the design."""

    def test_the_readme_stores_a_long_token_whole_and_untraced(self):
        # sd:11824: the README's -w prompt kept 128 characters. Its class
        # pass: the snippet must not expand the token where `sh -x` or a
        # shell's xtrace prints it.
        text = (FOLDER / "README.md").read_text()
        snippet = text.split("Store it once", 1)[1].split("```sh\n", 1)[1].split("```", 1)[0]
        token = "ops_" + "x" * 900
        bin_ = self.tmp / "bin"
        (bin_ / "pbpaste").write_text(f"#!/bin/sh\nprintf %s '{token}'\n")
        (bin_ / "pbcopy").write_text("#!/bin/sh\ncat >/dev/null\n")
        for name in ("pbpaste", "pbcopy"):
            (bin_ / name).chmod(0o755)
        done = subprocess.run(["sh", "-x", "-c", snippet], env=self.env, capture_output=True,
                              text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.keys / "system-tools%op-service-account").read_text(), token)
        self.assertNotIn(token, done.stderr + done.stdout)

    def setUp(self):
        super().setUp()
        (self.tmp / "bin" / "security").write_text(FAKE_KEYCHAIN)
        self.keys = self.tmp / "keychain"
        self.keys.mkdir()
        (self.keys / "system-tools%op-service-account").write_text("sa")
        self.shell = self.tmp / ".config/shell/env.sh"
        self.shell.parent.mkdir(parents=True)
        self.shell.write_text(ENV_SH)
        self.shell.chmod(0o600)
        self.cache = self.tmp / ".local/state/system/secrets/shell-cache.enc"

    def write(self, **extra):
        self.env.update(extra)
        done = self.run_verb("import", "--write", "shell")
        self.assertNotIn(VALUE, done.stdout + done.stderr)
        self.assertNotIn(VALUE, self.argv_log())
        return done

    def source(self, shell="sh", pre="", show="GH_TOKEN SERVICE_KEY"):
        """Source env.sh in a clean shell; print each of `show` as
        name=<value> or name unset."""
        lines = "".join(f'if [ -n "${{{v}+x}}" ]; then printf "%s=%s\\n" {v} "${v}"; '
                        f'else echo {v} unset; fi\n' for v in show.split())
        script = f'{pre}\n. "$1"\n{{ set +x; }} 2>/dev/null\n{lines}'
        argv = [shell, "-f"] if shell == "zsh" else [shell]
        return subprocess.run([*argv, "-c", script, "sh", str(self.shell)],
                              env={"HOME": str(self.tmp), "PATH": self.env["PATH"]},
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)

    def module(self, name):
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        return __import__(name)

    def test_a_leftover_readable_cache_tmp_does_not_publish_its_mode(self):
        # sd:14045 class pass: O_CREAT keeps a leftover file's mode.
        cache = self.module("secrets_cache")
        target = self.tmp / "cache" / "values"
        target.parent.mkdir(mode=0o700)
        leftover = target.with_name("values.tmp")
        leftover.write_bytes(b"old")
        os.chmod(leftover, 0o644)
        cache.replace(target, b"secret")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)

    def registry_shell(self, values):
        self.registry("".join(f"{n} - shell personal -\n" for n in values))
        for n, v in values.items():
            self.store(n, v)

    def test_the_switch_moves_env_sh_to_the_cache(self):
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = self.shell.read_text()
        self.assertNotIn(VALUE, text)
        self.assertNotIn("key-value", text)
        self.assertEqual(self.shell.stat().st_mode & 0o777, 0o600)
        self.assertTrue(text.startswith("#!/bin/sh\n# Secrets come from"))
        self.assertEqual(self.stored("gh-token"), VALUE)
        self.assertEqual(self.stored("service-work-key"), "work-key-value")
        self.assertEqual(self.stored("service-default-key"), "home-key-value")
        self.assertIn("gh-token op://system-tools/gh-token/credential shell personal -",
                      (self.config / "secrets/secrets.list").read_text())
        self.assertEqual(self.cache.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(VALUE.encode(), self.cache.read_bytes())
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "WORK_LABEL=work", "GH_TOKEN GITHUB_TOKEN SERVICE_KEY __st_s_gh_token")
                self.assertEqual(out.stdout, f"GH_TOKEN={VALUE}\nGITHUB_TOKEN={VALUE}\n"
                                 "SERVICE_KEY=work-key-value\n__st_s_gh_token unset\n", out.stderr)
        self.assertEqual(self.run_verb("doctor").returncode, 0, self.run_verb("doctor").stdout)
        # A rerun finds no literal left and moves nothing.
        again = self.write()
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertIn("0 plaintext value(s)", again.stdout)
        self.assertEqual(self.shell.read_text(), text)

    def test_a_continued_line_in_another_branch_keeps_its_meaning(self):
        # Lead review of sd:11683: the switch's env -i check runs only the
        # active branch, so a rewrite must keep every line's shell shape;
        # a guard put before a continued word broke the work) branch.
        self.shell.write_text(ENV_SH.replace(
            "        export SERVICE_KEY=work-key-value\n",
            "        export MODE=work \\\n            SERVICE_KEY=work-key-value\n"))
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "WORK_LABEL=work", "MODE SERVICE_KEY")
                self.assertEqual(out.stdout, "MODE=work\nSERVICE_KEY=work-key-value\n", out.stderr)
                self.assertEqual(out.stderr, "")

    def test_a_1password_token_never_moves(self):
        # Round 6 of sd:11683: a service account token can write another
        # vault (Backups); copying it into the runtime vault hands it to
        # the read-only runtime account.
        line = f"export OP_BACKUP_SERVICE_ACCOUNT_TOKEN='{VALUE}-op'\n"
        self.shell.write_text(ENV_SH + line)
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIsNone(self.stored("op-backup-service-account-token"))
        self.assertIn(line, self.shell.read_text())

    def test_a_deliberate_empty_export_stays_empty(self):
        # Round 6 of sd:11683: only a missing cached name is unset, never a
        # branch that sets the variable empty on purpose.
        self.shell.write_text(ENV_SH.replace("export SERVICE_KEY=home-key-value", "export SERVICE_KEY="))
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "", "SERVICE_KEY")
                self.assertEqual(out.stdout, "SERVICE_KEY=\n", out.stderr)

    def test_a_missing_default_keeps_a_later_deliberate_empty_export(self):
        # sd:14051: the foot unset every name the cache lacked, so a later
        # line that exports it empty on purpose lost its value.
        self.shell.write_text(ENV_SH + 'export SERVICE_KEY=""\n')
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.cache.unlink()
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "", "SERVICE_KEY GH_TOKEN")
                self.assertEqual(out.stdout, "SERVICE_KEY=\nGH_TOKEN unset\n", out.stderr)

    def test_a_missing_default_keeps_a_later_target_override(self):
        # sd:14051: a missing default secret erased a valid override a
        # later line set from another variable.
        self.shell.write_text(ENV_SH + '[ -z "$OVERRIDE" ] || export SERVICE_KEY="$OVERRIDE"\n')
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.cache.unlink()
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "OVERRIDE=target", "SERVICE_KEY")
                self.assertEqual(out.stdout, "SERVICE_KEY=target\n", out.stderr)

    def test_a_skipped_later_override_leaves_a_missing_name_unset(self):
        # Review of sd:14051: a later plain line in a branch not taken
        # left the missing secret exported empty; sd:14094 adds a case arm.
        for extra in ('if [ -n "$OVERRIDE" ]; then\n    export SERVICE_KEY=""\nfi\n',
                      'case "$OVERRIDE" in\n    ?*)\n        export SERVICE_KEY=""\n        ;;\nesac\n'):
            self.cache.unlink(missing_ok=True)
            self.shell.write_text(ENV_SH + extra)
            done = self.write()
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.cache.unlink()
            for shell in ("sh", "zsh"):
                with self.subTest(shell=shell, extra=extra):
                    self.assertEqual(self.source(shell, "", "SERVICE_KEY").stdout, "SERVICE_KEY unset\n")
                    self.assertEqual(self.source(shell, "OVERRIDE=1", "SERVICE_KEY").stdout, "SERVICE_KEY=\n")

    def test_a_guarded_empty_override_on_one_line_stays_empty(self):
        # sd:14092: `[ test ] || export NAME=""` on one line was left
        # unmarked, so its deliberate empty value was unset; a skipped
        # guard still leaves the missing secret unset.
        for extra, taken in (('[ -n "$OVERRIDE" ] || export SERVICE_KEY=""\n', ""),
                             ('[ -n "$OVERRIDE" ] && export SERVICE_KEY=""\n', "OVERRIDE=1")):
            self.cache.unlink(missing_ok=True)
            self.shell.write_text(ENV_SH + extra)
            done = self.write()
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.cache.unlink()
            skipped = "" if taken else "OVERRIDE=1"
            for shell in ("sh", "zsh"):
                with self.subTest(shell=shell, extra=extra):
                    self.assertEqual(self.source(shell, taken, "SERVICE_KEY").stdout, "SERVICE_KEY=\n")
                    self.assertEqual(self.source(shell, skipped, "SERVICE_KEY").stdout, "SERVICE_KEY unset\n")

    def test_a_rerun_marks_a_guarded_override_a_switched_file_left_bare(self):
        # sd:14092: env.sh switched before the guarded form was marked
        # unset the empty override; a rerun marks it, and the switch's
        # check takes that one difference.
        importer = self.module("secrets_import")
        line = '[ -n "$OVERRIDE" ] || export SERVICE_KEY=""\n'
        self.shell.write_text(ENV_SH + line)
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        marked = line.replace('SERVICE_KEY=""', f'SERVICE_KEY={importer.plain_form("SERVICE_KEY")}""')
        self.assertIn(marked, self.shell.read_text())
        self.shell.write_text(self.shell.read_text().replace(marked, line)
                              + "export EXTRA_TOKEN='extra-value-12345'\n")
        self.drop_from_registry("service-default-key")
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("NOTE", done.stdout)
        self.assertIn(marked, self.shell.read_text())
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                self.assertEqual(self.source(shell, "", "SERVICE_KEY").stdout, "SERVICE_KEY=\n")

    def test_a_rerun_with_nothing_to_move_upgrades_a_base_env_sh(self):
        # sd:14092 (lead review of build/sd-3970): an env.sh sd:13900
        # switched, with no plaintext left, kept its old head and foot.
        importer = self.base_env_sh()
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = self.shell.read_text()
        self.assertNotIn("${__st_u_", text)
        self.assertNotIn(importer.PREV_HEAD, text)
        self.assertEqual(text.count(importer.SHELL_HEAD), 1)
        self.assertTrue(text.endswith(importer.SHELL_FOOT))
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "", "GH_TOKEN SERVICE_KEY")
                self.assertEqual(out.stdout, f"GH_TOKEN={VALUE}\nSERVICE_KEY=home-key-value\n", out.stderr)
        again = self.write()
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertEqual(self.shell.read_text(), text)

    def test_text_that_is_no_assignment_never_clears_a_missing_name(self):
        # Review of sd:14051, round 2: a mark on a command's argument, a
        # prefix assignment, a quoted string, a continued line or a
        # here-document cleared the marker with no value set, and the
        # missing secret was exported empty.
        for extra in ('env SERVICE_KEY= true\n', 'SERVICE_KEY= true\n', 'echo "x SERVICE_KEY=" >/dev/null\n',
                      'true \\\n    SERVICE_KEY=\n', 'cat >/dev/null <<EOF\nSERVICE_KEY=\nEOF\n',
                      ': ; SERVICE_KEY=""\n'):
            self.cache.unlink(missing_ok=True)
            self.shell.write_text(ENV_SH + extra)
            done = self.write()
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn(extra, self.shell.read_text())
            self.cache.unlink()
            for shell in ("sh", "zsh"):
                with self.subTest(shell=shell, extra=extra):
                    self.assertEqual(self.source(shell, "", "SERVICE_KEY").stdout, "SERVICE_KEY unset\n")

    def test_a_missing_line_after_a_plain_one_unsets_the_name_again(self):
        # Review of sd:14051, same class: the last line that ran decides.
        self.shell.write_text(ENV_SH.replace(
            "case \"$WORK_LABEL\" in", 'export SERVICE_KEY=""\ncase "$WORK_LABEL" in'))
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.cache.unlink()
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "", "SERVICE_KEY __st_z __st_u_SERVICE_KEY")
                self.assertEqual(out.stdout, "SERVICE_KEY unset\n__st_z unset\n__st_u_SERVICE_KEY unset\n",
                                 out.stderr)

    def test_the_last_line_that_ran_decides_a_missing_name(self):
        # Review of sd:14051: missing, a plain line that ran, missing again
        # leaves the name unset; a cached line after a missing one keeps it.
        importer = self.module("secrets_import")
        miss = 'export K="${__st_s_absent-%s}"\n' % importer.new_form("K")
        hit = 'export K="${__st_s_held-%s}"\n' % importer.new_form("K")
        plain = importer.mark_plain('export K=""', {"K"}) + "\n"
        for body, want in ((miss + plain + miss, "K unset\n"), (miss + plain, "K=\n"),
                           (miss + hit, "K=held\n"), (miss, "K unset\n")):
            self.shell.write_text("#!/bin/sh\n" + importer.SHELL_HEAD + body + importer.SHELL_FOOT)
            for shell in ("sh", "zsh"):
                with self.subTest(shell=shell, body=body):
                    out = self.source(shell, "__st_s_held=held", "K")
                    self.assertEqual(out.stdout, want, out.stderr)

    def test_a_plain_line_is_marked_only_where_it_sets_the_name(self):
        importer = self.module("secrets_import")
        clear = importer.plain_form("K")
        for line, want in (("export K=x", f"export K={clear}x"), ('    K=""', f'    K={clear}""'),
                           ('K="$O"  # why', f'K={clear}"$O"  # why'), ("K=", f"K={clear}")):
            with self.subTest(line=line):
                self.assertEqual(importer.mark_plain(line, {"K"}), want)
        for line, want in (('[ -z "$O" ] || export K=""', f'[ -z "$O" ] || export K={clear}""'),
                           ("test -n \"$O\" && K='x'", f"test -n \"$O\" && K={clear}'x'"),
                           ('[ "$O" = "a b" ] && K="$O"', f'[ "$O" = "a b" ] && K={clear}"$O"')):
            with self.subTest(line=line):
                self.assertEqual(importer.mark_plain(line, {"K"}), want)
        for line in ("# K=x", "echo 1 # K=x", "alias k='K=x cmd'", "OTHER_K=x", "KK=x", "A=1; export K=x",
                     "K=x cmd", "env K=x cmd", 'echo "a K=b"', "K=$(cmd)", 'echo x || K=""',
                     '[ "$(cmd)" ] || K=""', '[ " ] || K=""', '[ a ]; K=""', '[ a ] | K=""',
                     '[ a ] && [ b ] || K=""', '[ `cmd` ] || K=""', '[ a ] || K="" cmd'):
            with self.subTest(line=line):
                self.assertEqual(importer.mark_plain(line, {"K"}), line)
        once = importer.mark_plain("K=x", {"K"})
        self.assertEqual(importer.mark_plain(once, {"K"}), once)
        lines = importer.remark(['export K="${__st_s_k-${__st_u_K=}}"', "K=x"])
        self.assertEqual(lines, ['export K="${__st_s_k-%s}"' % importer.new_form("K"), once])
        self.assertEqual(importer.remark(lines), lines)

    def base_env_sh(self):
        """env.sh as the base (sd:13900) wrote it: its head, its foot and
        its `${__st_u_VAR=}` slots."""
        importer = self.module("secrets_import")
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = self.shell.read_text()
        text = re.sub(r"\$\{__st_z##\*\[!\$\(\(__st_u_(\w+)=1\)\)\]\}", r"${__st_u_\1=}", text)
        text = text.replace(importer.SHELL_HEAD, importer.PREV_HEAD).replace(importer.SHELL_FOOT, importer.PREV_FOOT)
        self.assertIn(importer.PREV_HEAD, text)
        self.assertIn(importer.PREV_FOOT, text)
        self.assertNotIn("__st_z", text)
        self.shell.write_text(text)
        return importer

    def test_a_base_env_sh_with_a_secret_appended_imports_again(self):
        # Review of sd:14051, round 2.
        importer = self.base_env_sh()
        self.shell.write_text(self.shell.read_text() + "export EXTRA_TOKEN='extra-value-12345'\n")
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = self.shell.read_text()
        self.assertNotIn("extra-value-12345", text)
        self.assertNotIn("${__st_u_", text)
        self.assertEqual(text.count(importer.SHELL_HEAD), 1)
        self.assertTrue(text.endswith(importer.SHELL_FOOT))
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "", "GH_TOKEN EXTRA_TOKEN")
                self.assertEqual(out.stdout, f"GH_TOKEN={VALUE}\nEXTRA_TOKEN=extra-value-12345\n", out.stderr)

    def drop_from_registry(self, name):
        path = self.config / "secrets/secrets.list"
        path.write_text("".join(line for line in path.read_text().splitlines(keepends=True)
                                if line.split()[:1] != [name]))

    def test_a_base_env_sh_whose_later_line_sets_a_missing_name_imports_again(self):
        # Review of sd:14051, round 2: the switch's check compared the old
        # file, whose foot unset the name, with the new one, which keeps
        # what the later line set, and refused the rewrite.
        self.base_env_sh()
        text = self.shell.read_text().replace("for d in a b;", 'export SERVICE_KEY=""\nfor d in a b;')
        self.shell.write_text(text + "export EXTRA_TOKEN='extra-value-12345'\n")
        self.drop_from_registry("service-default-key")
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("SERVICE_KEY", done.stdout)
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "", "SERVICE_KEY EXTRA_TOKEN")
                self.assertEqual(out.stdout, "SERVICE_KEY=\nEXTRA_TOKEN=extra-value-12345\n", out.stderr)

    def test_a_base_slot_after_a_plain_line_never_exports_the_marker(self):
        # Review of sd:14051, round 2: a kept `${__st_u_VAR=}` slot read
        # the 0 a marked plain line left, and exported it.
        self.base_env_sh()
        text = self.shell.read_text().replace('case "$WORK_LABEL" in', 'export SERVICE_KEY=""\ncase "$WORK_LABEL" in')
        self.shell.write_text(text + "export EXTRA_TOKEN='extra-value-12345'\n")
        self.drop_from_registry("service-default-key")
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                self.assertEqual(self.source(shell, "", "SERVICE_KEY").stdout, "SERVICE_KEY unset\n")

    def test_a_rerun_replaces_the_foot_before_sd_14051(self):
        importer = self.module("secrets_import")
        before = ("#!/bin/sh\n" + importer.PREV_HEAD + "export A=1\n" + importer.PREV_FOOT).encode()
        after = importer.shell_text(before, []).decode()
        self.assertNotEqual(importer.PREV_FOOT, importer.SHELL_FOOT)
        self.assertNotIn(importer.PREV_FOOT, after)
        self.assertNotIn(importer.PREV_HEAD, after)
        self.assertEqual(after.count(importer.SHELL_HEAD), 1)
        self.assertEqual(after.count(importer.SHELL_FOOT), 1)
        self.assertTrue(after.endswith(importer.SHELL_FOOT))

    def test_a_copy_of_a_missing_secret_reads_it_empty(self):
        # Round 7 of sd:11683 unset a copy (GITHUB_TOKEN="x-$GH_TOKEN") by
        # the mark its value carried; sd:13900 rules out a stand-in value,
        # so the moved name is unset and a copy reads it empty.
        self.shell.write_text(ENV_SH.replace(f'GITHUB_TOKEN="{VALUE}"', 'GITHUB_TOKEN="x-$GH_TOKEN"'))
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.cache.unlink()
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "", "GH_TOKEN GITHUB_TOKEN")
                self.assertEqual(out.stdout, "GH_TOKEN unset\nGITHUB_TOKEN=x-\n", out.stderr)

    def test_a_missing_name_is_unset_with_no_stand_in_value(self):
        # sd:13900: no __st_missing_cached_secret mark in env.sh or in any
        # variable, exported or not.
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("__st_miss", self.shell.read_text())
        self.cache.unlink()
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "", "GH_TOKEN __st_u_GH_TOKEN")
                self.assertEqual(out.stdout, "GH_TOKEN unset\n__st_u_GH_TOKEN unset\n", out.stderr)
                every = subprocess.run([shell, "-c", '. "$1"; set', "sh", str(self.shell)],
                                       env={"HOME": str(self.tmp), "PATH": self.env["PATH"]},
                                       capture_output=True, text=True, timeout=60).stdout
                self.assertNotIn("__st_miss", every)

    def test_env_sh_names_a_key_by_system_target_and_purpose(self):
        # sd:13896 naming: <system>-<target>-<purpose>[-<access>], read
        # back through st_secret.
        self.shell.write_text(MEZMO_SH)
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.stored("mezmo-alpha-dev-service-key-ro"), "alpha-dev-key")
        self.assertEqual(self.stored("mezmo-beta-dev-service-key-ro"), "beta-dev-key")
        self.assertIn("mezmo-alpha-dev-service-key-ro op://system-tools/mezmo-alpha-dev-service-key-ro/credential"
                      " shell work -", (self.config / "secrets/secrets.list").read_text())
        got = self.run_verb("get", "mezmo-beta-dev-service-key-ro")
        self.assertEqual((got.returncode, got.stdout), (0, "beta-dev-key"), got.stderr)

    def test_another_target_never_keeps_the_caller_s_key(self):
        # sd:13896 review B2: MEZMO_TARGET=beta-dev under a shell that
        # exported the alpha-dev key re-derives the key from the target;
        # a target the cache lacks leaves it unset, never the old key.
        self.shell.write_text(MEZMO_SH)
        self.assertEqual(self.write().returncode, 0)
        pre = "export MEZMO_SERVICE_KEY_RO=alpha-dev-key MEZMO_TARGET=beta-dev"
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, pre, "MEZMO_SERVICE_KEY_RO")
                self.assertEqual(out.stdout, "MEZMO_SERVICE_KEY_RO=beta-dev-key\n", out.stderr)
        registry = self.config / "secrets/secrets.list"
        registry.write_text("".join(line for line in registry.read_text().splitlines(keepends=True)
                                    if not line.startswith("mezmo-beta-dev-")))
        self.assertEqual(self.run_verb("cache").returncode, 0)
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell, cache="lacks beta-dev"):
                out = self.source(shell, pre, "MEZMO_SERVICE_KEY_RO")
                self.assertEqual(out.stdout, "MEZMO_SERVICE_KEY_RO unset\n", out.stderr)

    def test_a_shell_name_from_before_moves_to_the_convention_and_still_reads(self):
        # sd:13896 review B3: an env.sh switched before sd:13900 reads
        # shell-* names and the old mark. A rerun stores each value under
        # its new name, keeps the old item, and rewrites the lines; doctor
        # warns about each shell-* name until the operator deletes it.
        importer = self.module("secrets_import")
        self.registry_shell({"shell-alpha-dev-mezmo-service-key-ro": "alpha-dev-key", "shell-gh-token": VALUE})
        self.assertEqual(self.run_verb("cache").returncode, 0)
        self.shell.write_text(
            "#!/bin/sh\n" + importer.LEGACY_HEAD
            + 'export GH_TOKEN="${__st_s_shell_gh_token-$__st_miss}"\n'
            + 'case "$MEZMO_TARGET" in\n    alpha-dev)\n'
            + '        export MEZMO_SERVICE_KEY_RO="${__st_s_shell_alpha_dev_mezmo_service_key_ro-$__st_miss}"\n'
            + '        ;;\nesac\n' + importer.LEGACY_FOOT)
        dry = self.run_verb("import")
        self.assertIn("GH_TOKEN -> gh-token  (switched: --write shell renames it from __st_s_shell_gh_token)",
                      dry.stdout)
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        text = self.shell.read_text()
        self.assertNotIn("__st_miss", text)
        self.assertNotIn("__st_s_shell_", text)
        self.assertEqual(text.count("# Secrets come from"), 1)
        self.assertEqual(self.stored("gh-token"), VALUE)
        self.assertEqual(self.stored("mezmo-alpha-dev-service-key-ro"), "alpha-dev-key")
        self.assertEqual(self.stored("shell-gh-token"), VALUE, "the old item stays until every machine moved")
        out = self.source("sh", "MEZMO_TARGET=alpha-dev", "GH_TOKEN MEZMO_SERVICE_KEY_RO")
        self.assertEqual(out.stdout, f"GH_TOKEN={VALUE}\nMEZMO_SERVICE_KEY_RO=alpha-dev-key\n", out.stderr)
        doctor = self.run_verb("doctor")
        self.assertEqual(doctor.returncode, 0, doctor.stdout)
        self.assertIn("LEGACY  shell-gh-token", doctor.stdout)
        self.assertIn("LEGACY  shell-alpha-dev-mezmo-service-key-ro", doctor.stdout)
        # A rerun finds nothing left to move.
        again = self.write()
        self.assertIn("0 plaintext value(s)", again.stdout)
        self.assertEqual(self.shell.read_text(), text)

    def test_doctor_never_calls_a_shell_name_env_sh_still_reads_legacy(self):
        # Review of sd:13900: `export TOKEN=...` takes the name shell-token,
        # and env.sh reads it after the move; doctor called it LEGACY and
        # told the operator to delete the item env.sh reads.
        self.registry_shell({"shell-token": VALUE, "shell-gone": VALUE})
        self.shell.parent.mkdir(parents=True, exist_ok=True)
        self.shell.write_text('#!/bin/sh\nexport TOKEN="${__st_s_shell_token-}"\n')
        doctor = self.run_verb("doctor")
        self.assertNotIn("LEGACY  shell-token", doctor.stdout)
        self.assertIn("LEGACY  shell-gone", doctor.stdout)

    def test_doctor_reads_the_files_env_sh_sources_from_the_config_root(self):
        # sd:14449: the Mezmo key lines moved to a file env.sh dots from
        # the config root; doctor read env.sh alone and called each LEGACY.
        self.registry_shell({"shell-alpha-dev-mezmo-service-key": VALUE, "shell-gone": VALUE})
        targets = self.config / "shell/mezmo-targets.sh"
        targets.parent.mkdir(parents=True, exist_ok=True)
        targets.write_text('export K="${__st_s_shell_alpha_dev_mezmo_service_key-}"\n')
        self.shell.parent.mkdir(parents=True, exist_ok=True)
        self.shell.write_text(
            '#!/bin/sh\n# . "$HOME/commented-out.sh"\n'
            'if [ -r "${SYSTEM_TOOLS_CONFIG:-$HOME/.config/system}/shell/mezmo-targets.sh" ]; then\n'
            '    . "${SYSTEM_TOOLS_CONFIG:-$HOME/.config/system}/shell/mezmo-targets.sh"\n'
            'fi\n. "$(brew --prefix)/etc/outside-the-root.sh" 2>/dev/null || :\n')
        doctor = self.run_verb("doctor")
        self.assertNotIn("LEGACY  shell-alpha-dev-mezmo-service-key", doctor.stdout)
        self.assertIn("ok      shell-alpha-dev-mezmo-service-key", doctor.stdout)
        self.assertIn("LEGACY  shell-gone", doctor.stdout)
        self.assertNotIn("outside-the-root", doctor.stdout + doctor.stderr)
        # A sourced file that is gone is reported, and doctor fails.
        targets.unlink()
        doctor = self.run_verb("doctor")
        self.assertIn("MISSING ${SYSTEM_TOOLS_CONFIG:-$HOME/.config/system}/shell/mezmo-targets.sh:"
                      " env.sh sources it", doctor.stdout)
        self.assertNotEqual(doctor.returncode, 0, doctor.stdout)

    def test_the_sourced_file_reader_takes_odd_input(self):
        # sd:14449: the dot-line reader meets hand-written shell. A loop,
        # bad quoting, non-ASCII names, a directory and a dot that is an
        # argument each end in a known answer, never a hang or a crash.
        cache = self.module("secrets_cache")
        env = {"HOME": str(self.tmp), "SYSTEM_TOOLS_CONFIG": str(self.config)}
        shell = self.config / "shell"
        shell.mkdir(parents=True, exist_ok=True)
        (shell / "loop.sh").write_text('. "$SYSTEM_TOOLS_CONFIG/shell/loop.sh"\nX="${__st_s_loop-}"\n')
        (shell / "zielwerte-ü.sh").write_text('Y="${__st_s_umlaut-}"\n')
        (shell / "a-dir").mkdir()
        self.shell.parent.mkdir(parents=True, exist_ok=True)
        self.shell.write_text(
            'echo "unbalanced\n'
            'find . -name x; cd .\n'
            'true && . ~/../' + self.tmp.name.lstrip("/").split("/")[-1] + '/nowhere.sh\n'
            '. "$SYSTEM_TOOLS_CONFIG/shell/loop.sh"; . "${SYSTEM_TOOLS_CONFIG}/shell/zielwerte-ü.sh"\n'
            'if true; then source "${UNSET_NAME:-$SYSTEM_TOOLS_CONFIG}/shell/a-dir"; fi\n'
            + "x" * 100000 + "\n")
        self.assertEqual(cache.read_here(env), {"__st_s_loop", "__st_s_umlaut"})
        _, missing = cache.env_sh_text(env)
        self.assertEqual(missing, ["MISSING ${UNSET_NAME:-$SYSTEM_TOOLS_CONFIG}/shell/a-dir:"
                                   " env.sh sources it and it does not read"])

    def test_a_missing_sourced_file_never_prints_an_expanded_value(self):
        # Lead review of sd:14449: a dot path built from a secret's
        # variable expands to its value; doctor names the path as written.
        env = {"HOME": str(self.tmp), "SYSTEM_TOOLS_CONFIG": str(self.config),
               "GH_TOKEN": "dummy-secret-value"}
        (self.config / "shell").mkdir(parents=True, exist_ok=True)
        self.shell.parent.mkdir(parents=True, exist_ok=True)
        self.shell.write_text('. "$SYSTEM_TOOLS_CONFIG/shell/$GH_TOKEN.sh"\n')
        _, missing = self.module("secrets_cache").env_sh_text(env)
        self.assertEqual(missing, ["MISSING $SYSTEM_TOOLS_CONFIG/shell/$GH_TOKEN.sh:"
                                   " env.sh sources it and it does not read"])
        self.assertNotIn("dummy-secret-value", "".join(missing))

    def test_doctor_never_advises_deleting_an_item(self):
        # Review of sd:13900: one machine cannot see what another reads;
        # a name unread here may be another machine's active secret.
        self.registry_shell({"shell-gone": VALUE})
        doctor = self.run_verb("doctor")
        legacy = [line for line in doctor.stdout.splitlines() if line.startswith("LEGACY")]
        self.assertEqual(legacy, ["LEGACY  shell-gone: not read on this machine"], doctor.stdout)

    def test_a_switched_line_whose_name_does_not_read_stops_the_write(self):
        importer = self.module("secrets_import")
        self.registry_shell({"shell-gh-token": VALUE})
        self.assertEqual(self.run_verb("cache").returncode, 0)
        (self.op / "system-tools/shell-gh-token/credential").unlink()
        before = ("#!/bin/sh\n" + importer.LEGACY_HEAD
                  + 'export GH_TOKEN="${__st_s_shell_gh_token-$__st_miss}"\n' + importer.LEGACY_FOOT)
        self.shell.write_text(before)
        done = self.write()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("UNREADABLE", done.stdout)
        self.assertEqual(self.shell.read_text(), before)
        self.assertIsNone(self.stored("gh-token"))

    def test_a_backup_whose_old_name_is_gone_does_not_stop_the_write(self):
        # Review of sd:13900 (advisory): a read-only env.sh.bak-* copy still
        # names a shell-* item the operator deleted; only env.sh moves.
        importer = self.module("secrets_import")
        self.registry_shell({"shell-gh-token": VALUE})
        self.assertEqual(self.run_verb("cache").returncode, 0)
        line = 'export GH_TOKEN="${__st_s_shell_gh_token-$__st_miss}"\n'
        self.shell.write_text("#!/bin/sh\n" + importer.LEGACY_HEAD + line + importer.LEGACY_FOOT)
        backup = self.shell.with_name("env.sh.bak-1")
        backup.write_text("#!/bin/sh\n" + importer.LEGACY_HEAD
                          + 'export OLD="${__st_s_shell_old_token-$__st_miss}"\n' + importer.LEGACY_FOOT)
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertNotIn("UNREADABLE", done.stdout)
        self.assertEqual(self.stored("gh-token"), VALUE)

    def test_verbose_mode_prints_no_cached_value(self):
        # Round 7 of sd:11683: set -v echoes the eval's input, the whole
        # decrypted cache; the load turns verbose off as it does xtrace.
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "set -v", "GH_TOKEN")
                self.assertNotIn(VALUE, out.stderr)
                self.assertNotIn("home-key-value", out.stderr)
                self.assertIn("v", subprocess.run(
                    [shell, "-c", 'set -v; . "$1" 2>/dev/null; echo "$-"', "sh", str(self.shell)],
                    env={"HOME": str(self.tmp), "PATH": self.env["PATH"]},
                    capture_output=True, text=True, timeout=60).stdout)

    def test_a_missing_cache_leaves_moved_variables_unset(self):
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.cache.unlink()
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out = self.source(shell, "WORK_LABEL=work", "GH_TOKEN GITHUB_TOKEN SERVICE_KEY PATH_HINT")
                self.assertEqual(out.stdout, "GH_TOKEN unset\nGITHUB_TOKEN unset\nSERVICE_KEY unset\n"
                                 "PATH_HINT=/usr/local/bin\n", out.stderr)

    # Row 1: store. A store that cannot go on leaves env.sh as it was.
    def test_a_fill_that_fails_after_the_store_leaves_env_sh_byte_equal(self):
        done = self.write(FAKE_OP_INJECT_SHORT="1")
        self.assertEqual(done.returncode, 1)
        self.assertIn("SWITCH", done.stdout)
        self.assertEqual(self.shell.read_text(), ENV_SH)
        self.assertEqual(self.stored("gh-token"), VALUE)
        self.assertFalse(self.cache.exists())

    def test_write_shell_takes_no_other_tool(self):
        done = self.run_verb("import", "--write", "shell", "alerts")
        self.assertEqual(done.returncode, 2)
        self.assertEqual(self.argv_log(), "")

    # Row 2, read: op fails or returns fewer names; the old cache stays.
    def test_a_failed_or_short_read_writes_nothing(self):
        self.registry_shell({"alpha-token": "a1", "beta-token": "b1"})
        self.assertEqual(self.run_verb("cache").returncode, 0)
        old = self.cache.read_bytes()
        self.store("alpha-token", "a2")
        for flag in ("FAKE_OP_READ_FAIL", "FAKE_OP_INJECT_SHORT"):
            with self.subTest(flag=flag):
                env = dict(self.env)
                self.env[flag] = "1"
                done = self.run_verb("cache")
                self.env = env
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("nothing written", done.stdout)
                self.assertEqual(self.cache.read_bytes(), old)

    def test_a_failed_inject_names_ops_error_and_the_ref(self):
        # sd:14032, sd:14033: "op inject exited 1" alone left the nightly
        # refill's cause unknown; one missing item fails the whole batch.
        self.registry_shell({"alpha-token": "a1", "beta-token": "b1"})
        (self.op / "system-tools/beta-token/credential").unlink()
        done = self.run_verb("cache")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("CACHE: op inject exited 1: [ERROR] 2026/12/13 10:00:00 could not"
                      " resolve op://system-tools/beta-token/credential: item not found?[0m;"
                      " nothing written", done.stdout)
        self.assertIn("CACHE beta-token: op://system-tools/beta-token/credential does not"
                      " read: op inject exited 1", done.stdout)
        self.assertNotIn("CACHE alpha-token", done.stdout)
        self.assertNotIn("a1", done.stdout + done.stderr)
        self.assertFalse(self.cache.exists())

    def test_a_name_that_is_no_name_or_shares_a_variable_writes_nothing(self):
        for names in ({"ok-token": "a", "x;touch${IFS}pwned": "b"}, {"a-b": "1", "a.b": "2"}):
            with self.subTest(names=list(names)):
                self.registry("".join(f"{n} op://system-tools/ok-token/credential shell personal -\n"
                                      for n in names))
                self.store("ok-token", "a")
                done = self.run_verb("cache")
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("nothing written", done.stdout)
                self.assertFalse(self.cache.exists())
                self.assertFalse((self.tmp / "pwned").exists())

    # Row 2, write: the Keychain write fails; the old cache stays.
    def test_a_failed_keychain_write_keeps_the_old_cache(self):
        self.registry_shell({"alpha-token": "a1"})
        self.cache.parent.mkdir(parents=True)
        self.cache.write_bytes(b"old cache")
        (self.tmp / "add-fails").write_text("")
        done = self.run_verb("cache")
        self.assertEqual(done.returncode, 1)
        self.assertIn("was not stored", done.stdout)
        self.assertEqual(self.cache.read_bytes(), b"old cache")
        self.assertEqual(sorted(p.name for p in self.cache.parent.iterdir()), ["shell-cache.enc"])

    # Row 2, value: quotes, newlines, `$`, backslashes and empty come back
    # byte-equal through the load, in sh and zsh.
    def test_every_value_loads_byte_equal(self):
        import random
        alphabet = ["'", '"', "\n", "$", "\\", "`", " ", "a", "é", "$(x)", "''", "\t", "#", ";"]
        rng = random.Random(11683)
        values = ["", "'", "\n", "\n\n", "a'b\"c$d\\e`f", "$(touch pwned)", "x" * 3000]
        values += ["".join(rng.choice(alphabet) for _ in range(rng.randint(1, 40))) for _ in range(40)]
        names = {f"v{i}-key": v for i, v in enumerate(values)}
        self.registry_shell(names)
        self.assertEqual(self.run_verb("cache").returncode, 0)
        out = self.tmp / "out"
        self.shell.write_text(f"""\
{self.module("secrets_import").SHELL_HEAD}
for n in {" ".join(f"v{i}_key" for i in range(len(values)))}; do
    eval "printf '%s' \\"\\$__st_s_$n\\"" > "{out}/$n"
done
""")
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell):
                out.mkdir()
                done = self.source(shell, show="X")
                self.assertEqual(done.stderr, "")
                for i, value in enumerate(values):
                    self.assertEqual((out / f"v{i}_key").read_text(), value, i)
                self.assertFalse((self.tmp / "pwned").exists())
                shutil.rmtree(out)

    # Row 3, load: no cache or a locked Keychain prints nothing and leaves
    # the variables unset; xtrace never shows a value.
    def test_no_cache_loads_nothing_silently_and_traces_no_value(self):
        self.assertEqual(self.write().returncode, 0)
        traced = self.source("sh", "set -x")
        self.assertIn(f"GH_TOKEN={VALUE}", traced.stdout)
        self.assertNotIn(VALUE, traced.stderr)
        self.assertIn("+ ", traced.stderr)
        (self.tmp / "locked").write_text("")
        for shell in ("sh", "zsh"):
            with self.subTest(shell=shell, case="locked"):
                done = self.source(shell)
                self.assertEqual((done.stdout, done.stderr), ("GH_TOKEN unset\nSERVICE_KEY unset\n", ""))
        (self.tmp / "locked").unlink()
        self.cache.unlink()
        done = self.source("sh")
        self.assertEqual((done.stdout, done.stderr), ("GH_TOKEN unset\nSERVICE_KEY unset\n", ""))
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_bytes(b"not a cache")
        done = self.source("sh")
        self.assertEqual((done.stdout, done.stderr), ("GH_TOKEN unset\nSERVICE_KEY unset\n", ""))
        status = self.run_verb("status")
        self.assertEqual(status.returncode, 1)
        self.assertIn("CACHE   unreadable", self.run_verb("doctor").stdout)

    # Row 4, stale: an old stamp, a missing cache and a missing name report.
    def test_a_stale_cache_or_a_missing_name_reports(self):
        import time
        self.registry_shell({"alpha-token": "a1"})
        self.shell.write_text('export A="${__st_s_alpha_token-}"\n')
        self.assertIn("CACHE   missing", self.run_verb("doctor").stdout)
        self.assertEqual(self.run_verb("status").returncode, 1)
        self.assertEqual(self.run_verb("cache").returncode, 0)
        self.assertEqual(self.run_verb("status").returncode, 0)
        cache = self.module("secrets_cache")
        self.assertEqual(cache.problems(self.env, time.time() + 86400), [])
        self.assertIn("filled 3 day(s) ago", " ".join(cache.problems(self.env, time.time() + 3 * 86400)))
        self.assertIn("in the future", " ".join(cache.problems(self.env, time.time() - 86400)))
        with (self.config / "secrets/secrets.list").open("a") as f:
            f.write("beta-token - shell personal -\n")
        self.store("beta-token", "b1")
        # sd:11834: another machine's shell name, one this env.sh never
        # reads, leaves this machine healthy until the daily refill.
        self.assertEqual(self.run_verb("status").returncode, 0, self.run_verb("doctor").stdout)
        with self.shell.open("a") as f:
            f.write('export B="${__st_s_beta_token-$__st_miss}"\n')
        done = self.run_verb("doctor")
        self.assertEqual(done.returncode, 1)
        self.assertIn("CACHE   lacks beta-token", done.stdout)
        self.assertNotIn("UNUSED", done.stdout)
        # A name only a longer variable starts with is not read.
        self.shell.write_text('export A="${__st_s_alpha_token-}" B="${__st_s_beta_token_x-}"\n')
        self.assertEqual(cache.problems(self.env), [])
        # An env.sh that reads no cached name needs no cache.
        self.cache.unlink()
        self.shell.write_text("export PLAIN=1\n")
        self.assertEqual(self.run_verb("status").returncode, 0)

    def test_a_secret_with_lines_that_look_like_metadata_is_one_value(self):
        # Advisory of sd:11683 (sd:11697): the check read each line of a
        # multiline value as cache metadata, so a value could hide a
        # missing name or move the stamp.
        self.registry_shell({"alpha-token": "a1\n__st_s_beta_token=x\n__st_stamp=1\n__st_names='x'"})
        self.assertEqual(self.run_verb("cache").returncode, 0)
        cache = self.module("secrets_cache")
        self.assertEqual(cache.problems(self.env), [])
        with (self.config / "secrets/secrets.list").open("a") as f:
            f.write("beta-token - shell personal -\n")
        # Only a name this machine's env.sh reads counts (#815).
        with self.shell.open("a") as f:
            f.write('export B="${__st_s_beta_token-$__st_miss}"\n')
        self.assertEqual(cache.problems(self.env), ["CACHE   lacks beta-token; run secrets.sh cache"])

    # Row 5, switch: a rewrite that exports otherwise stops with the file
    # unchanged, naming variables only. A joined line is the case here.
    def test_a_rewrite_that_exports_otherwise_stops(self):
        # The rewrite keeps each line's shape, so force a wrong one: the
        # check, not the rewriter, is under test here.
        import contextlib
        import io
        from unittest import mock
        imp = self.module("secrets_import")
        text = f"export API_TOKEN={VALUE}\n" + ENV_SH
        self.shell.write_text(text)
        out = io.StringIO()
        with mock.patch.object(imp, "shell_text", return_value=ENV_SH.encode()), \
                contextlib.redirect_stdout(out):
            rc = imp.main(["--write", "shell"], dict(self.env))
        self.assertEqual(rc, 1, out.getvalue())
        self.assertIn("SWITCH", out.getvalue())
        self.assertIn("differ: API_TOKEN", out.getvalue())
        self.assertNotIn(VALUE, out.getvalue())
        self.assertEqual(self.shell.read_text(), text)
        self.assertEqual(sorted(p.name for p in self.shell.parent.iterdir()), ["env.sh"])

    # Row 5, switch: killed before the rename, or edited since the plan.
    def test_a_kill_before_the_rename_keeps_env_sh(self):
        import contextlib
        import io
        from unittest import mock
        imp = self.module("secrets_import")
        real = imp.os.replace
        renames = []

        # Only env.sh's rename is killed: secrets_cache shares the os
        # module, and a blanket patch stopped at the cache's rename, so
        # the env.sh rewrite never ran (sd:11697).
        def kill_at_env_sh(src, dst):
            renames.append(Path(dst).name)
            if Path(dst) == self.shell:
                raise SystemExit(9)
            real(src, dst)

        with mock.patch.object(imp.os, "replace", side_effect=kill_at_env_sh), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                imp.main(["--write", "shell"], dict(self.env))
        self.assertEqual(renames, ["shell-cache.enc", "env.sh"])
        self.assertTrue(self.cache.is_file())
        self.assertEqual(self.shell.read_text(), ENV_SH)
        self.assertEqual(sorted(p.name for p in self.shell.parent.iterdir()), ["env.sh"])
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertNotIn(VALUE, self.shell.read_text())

    def test_an_env_sh_edited_since_the_plan_is_refused(self):
        import contextlib
        import io
        from unittest import mock
        imp = self.module("secrets_import")
        real = imp.secrets_cache.fill

        def fill_and_edit(*args):
            with self.shell.open("a") as f:
                f.write("export EDITED=1\n")
            return real(*args)

        out = io.StringIO()
        with mock.patch.object(imp.secrets_cache, "fill", side_effect=fill_and_edit), \
                contextlib.redirect_stdout(out):
            rc = imp.main(["--write", "shell"], dict(self.env))
        self.assertEqual(rc, 1)
        self.assertIn("CHANGED", out.getvalue())
        self.assertEqual(self.shell.read_text(), ENV_SH + "export EDITED=1\n")

    # Review round 1 (sd:11683), class: a state the change documents or
    # relies on that no path reaches. Each instance has its test below.

    # Instance: the daily refill runs only once machine setup installs it.
    def test_every_machine_installs_the_daily_refill(self):
        roster = (FOLDER.parent / "local-machine-setup/examples/profiles/common.cron").read_text()
        names = [ln.strip() for ln in roster.splitlines() if ln.strip() and not ln.startswith("#")]
        self.assertIn("secrets-cache-daily", names)
        self.assertTrue((FOLDER.parent / "local-cron-jobs/examples/secrets-cache-daily.job").is_file())

    # Instance: a token appended to a switched env.sh moves on a rerun.
    def test_a_token_added_after_the_switch_moves_on_a_rerun(self):
        self.assertEqual(self.write().returncode, 0)
        with self.shell.open("a") as f:
            f.write(f"export NEW_TOKEN='{VALUE}-new'\n")
        done = self.write()
        self.assertEqual(done.returncode, 0, done.stdout)
        text = self.shell.read_text()
        self.assertNotIn(VALUE, text)
        self.assertEqual(text.count("# Secrets come from"), 1)
        self.assertEqual(text.count('eval "unset __st_v __st_t'), 1)
        self.assertEqual(text.count("for __st_v in "), 1)
        out = self.source("sh", show="GH_TOKEN NEW_TOKEN")
        self.assertEqual(out.stdout, f"GH_TOKEN={VALUE}\nNEW_TOKEN={VALUE}-new\n", out.stderr)

    # Instance: a linked env.sh; a rename would leave the plaintext in the
    # file the link or the other name points at.
    def test_a_linked_env_sh_is_refused_before_any_write(self):
        target = self.tmp / "dotfiles/env.sh"
        target.parent.mkdir()
        for link in (os.symlink, os.link):
            with self.subTest(link=link.__name__):
                target.write_text(ENV_SH)
                self.shell.unlink()
                link(target, self.shell)
                done = self.write()
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn("KEPT", done.stdout)
                self.assertEqual(target.read_text(), ENV_SH)
                self.assertEqual(self.shell.is_symlink(), link is os.symlink)
                self.assertNotIn("item create", self.argv_log())
                self.assertFalse(self.cache.exists())

    # Instance: the cache path. A shell start sees no XDG_STATE_HOME the
    # import's terminal had, and the cron refill may see another.
    def test_the_cache_path_takes_no_xdg_state_home(self):
        done = self.write(XDG_STATE_HOME=str(self.tmp / "xdg-a"))
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertTrue(self.cache.is_file())
        out = self.source("sh", show="GH_TOKEN")
        self.assertEqual(out.stdout, f"GH_TOKEN={VALUE}\n", out.stderr)
        old = self.cache.read_bytes()
        self.env["XDG_STATE_HOME"] = str(self.tmp / "xdg-b")
        self.assertEqual(self.run_verb("cache").returncode, 0)
        self.assertNotEqual(self.cache.read_bytes(), old)
        self.assertEqual(self.run_verb("status").returncode, 0)
        self.assertFalse((self.tmp / "xdg-a").exists() or (self.tmp / "xdg-b").exists())


if __name__ == "__main__":
    unittest.main()
