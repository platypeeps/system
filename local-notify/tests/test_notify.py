"""Tests for notify.sh.

Nothing here reaches the network and nothing here sends a notification. Every
fixture copies `notify.sh` into a throwaway tree and puts stub `osascript`
and `curl` on PATH, so a "delivery" is a line in a log file.
"""

import http.server
import json
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest

FOLDER = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = pathlib.Path(os.environ.get("NOTIFY_TEST_SCRIPT") or FOLDER / "notify.sh")

OSASCRIPT_STUB = r"""#!/bin/sh
{
  printf 'ARGV'
  for a in "$@"; do printf '\t%s' "$a"; done
  printf '\n'
} >> "$OSASCRIPT_LOG"
exit 0
"""

CURL_STUB = r"""#!/bin/sh
{
  printf 'ARGV'
  for a in "$@"; do printf '\t%s' "$a"; done
  printf '\n'
} >> "$CURL_LOG"
exit 0
"""

# A temp file that cannot be created. BSD `mktemp` with no template ignores
# TMPDIR, so an unwritable directory does not simulate this -- shadowing the
# command does. Off unless MKTEMP_STUB_FAIL is set, so every other test runs
# against the real one.
MKTEMP_STUB = """#!/bin/sh
if [ "${MKTEMP_STUB_FAIL:-0}" = 1 ]; then
  echo "mktemp: stubbed failure" >&2
  exit 1
fi
exec %s "$@"
"""

TOPIC = "secret-topic-name"
TOKEN = "tk_secret_token"
IMESSAGE_TO = "+15551234567"
EMAIL_TO = "operator@example.test"

class Fixture:
    """A disposable copy of notify.sh with stub delivery commands."""

    def __init__(self):
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="notify-test-"))
        (self.root / "local-notify").mkdir()
        self.script = self.root / "local-notify" / "notify.sh"
        shutil.copy(SCRIPT, self.script)
        (self.root / "lib").mkdir()
        shutil.copy(FOLDER.parent / "lib" / "config.sh", self.root / "lib" / "config.sh")
        self.config = self.root / "config"
        (self.config / "notify").mkdir(parents=True)
        self.script.chmod(0o755)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        self._write(bin_dir / "osascript", OSASCRIPT_STUB)
        self._write(bin_dir / "curl", CURL_STUB)
        self._write(bin_dir / "mktemp", MKTEMP_STUB % shutil.which("mktemp"))
        self.bin_dir = bin_dir
        self.osascript_log = self.root / "osascript.log"
        self.curl_log = self.root / "curl.log"

    @staticmethod
    def _write(path, body):
        path.write_text(body)
        path.chmod(0o755)

    def environ(self, env=None):
        environ = {
            "PATH": f"{self.bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(self.root),
            "SYSTEM_TOOLS_CONFIG": str(self.config),
            "OSASCRIPT_LOG": str(self.osascript_log),
            "CURL_LOG": str(self.curl_log),
            "NTFY_TOPIC": TOPIC,
            "NTFY_TOKEN": TOKEN,
            "IMESSAGE_TO": IMESSAGE_TO,
            "NOTIFY_EMAIL_TO": EMAIL_TO,
        }
        environ.update(env or {})
        return environ

    def run(self, args, env=None):
        return subprocess.run(
            ["sh", str(self.script)] + args,
            env=self.environ(env), stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=60,
        )

    def read(self, path):
        return path.read_text() if path.exists() else ""

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


class NotifyTestCase(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)

    # --- helpers ---------------------------------------------------------
    def ntfy_sent(self):
        return TOPIC in self.fx.read(self.fx.curl_log)

    def banner_sent(self):
        log = self.fx.read(self.fx.osascript_log)
        return "display notification" in log

    def imessage_sent(self):
        return "Messages" in self.fx.read(self.fx.osascript_log)

    def priority_header(self):
        for line in self.fx.read(self.fx.curl_log).splitlines():
            for field in line.split("\t"):
                if field.startswith("Priority: "):
                    return field[len("Priority: "):]
        return None


class DefaultBehaviourTest(NotifyTestCase):
    """Delivery on the defaults and the .env rules."""

    def test_an_unresolved_ntfy_secret_still_sends_the_local_banner(self):
        """The local channel needs no secret: a store outage must not stop it
        (sd:11312 review). Stub op and security fail; nothing real is read."""
        for name in ("op", "security"):
            self.fx._write(self.fx.bin_dir / name, "#!/bin/sh\nexit 1\n")
        (self.fx.config / "notify" / ".env").write_text("NTFY_TOKEN=@secret:notify-ntfy-token\n")
        env = self.fx.environ({})
        del env["NTFY_TOKEN"]
        r = subprocess.run(["sh", str(self.fx.script), "-c", "local,ntfy", "-b", "msg"],
                           env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=60)
        self.assertTrue(self.banner_sent(), r.stderr)
        self.assertIn("NTFY_TOKEN: secret notify-ntfy-token did not resolve", r.stderr)
        self.assertFalse(self.ntfy_sent(), "posted to ntfy without its token")

    def test_an_unresolved_ntfy_server_does_not_send_the_token_to_ntfy_sh(self):
        """A failed server ref is unset; the default host must not get the
        token and message (sd:11312 review). op and security are stubs."""
        for name in ("op", "security"):
            self.fx._write(self.fx.bin_dir / name, "#!/bin/sh\nexit 1\n")
        (self.fx.config / "notify" / ".env").write_text("NTFY_SERVER=@secret:private-ntfy-server\n")
        env = self.fx.environ({})
        r = subprocess.run(["sh", str(self.fx.script), "-c", "local,ntfy", "-b", "msg"],
                           env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=60)
        self.assertTrue(self.banner_sent(), r.stderr)
        self.assertFalse(self.ntfy_sent(), "posted to the default ntfy host")

    def test_an_unrelated_missing_secret_does_not_block_ntfy(self):
        """A failed IMESSAGE_TO reference is no reason to hold a phone alert
        (sd:11312 review); op and security are stubs."""
        for name in ("op", "security"):
            self.fx._write(self.fx.bin_dir / name, "#!/bin/sh\nexit 1\n")
        (self.fx.config / "notify" / ".env").write_text("IMESSAGE_TO=@secret:notify-imessage-to\n")
        env = self.fx.environ({})
        del env["IMESSAGE_TO"]  # an export would win, and the ref never be read
        r = subprocess.run(["sh", str(self.fx.script), "-c", "ntfy", "msg"],
                           env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        self.assertIn("IMESSAGE_TO: secret notify-imessage-to did not resolve", r.stderr)
        self.assertTrue(self.ntfy_sent(), r.stderr)

    def test_an_unresolved_imessage_secret_fails_its_channel_not_skips_it(self):
        """Class pass (sd:11312 review): each channel fails on its own
        unresolved reference, 1 not 2, so a strict run reports it."""
        for name in ("op", "security"):
            self.fx._write(self.fx.bin_dir / name, "#!/bin/sh\nexit 1\n")
        (self.fx.config / "notify" / ".env").write_text("IMESSAGE_TO=@secret:notify-imessage-to\n")
        env = self.fx.environ({})
        del env["IMESSAGE_TO"]
        r = subprocess.run(["sh", str(self.fx.script), "-c", "imessage", "msg"],
                           env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertIn("imessage not sent: IMESSAGE_TO", r.stderr)

    def test_a_server_ref_second_on_its_line_still_keeps_ntfy_off_ntfy_sh(self):
        """The loader names what failed; a line-start scan missed a second
        assignment on one line (sd:11312 review round 7)."""
        for name in ("op", "security"):
            self.fx._write(self.fx.bin_dir / name, "#!/bin/sh\nexit 1\n")
        (self.fx.config / "notify" / ".env").write_text(
            "NTFY_SERVER=@secret:private-ntfy-server\n")
        r = subprocess.run(["sh", str(self.fx.script), "-c", "ntfy", "msg"],
                           env=self.fx.environ({}), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        self.assertFalse(self.ntfy_sent(), r.stderr)
        self.assertNotEqual(r.returncode, 0, r.stderr)

    def test_a_traced_run_prints_no_value_a_secret_ref_loaded(self):
        """sh -x prints each command; a value from an @secret ref (here the
        token and a server URL with a password) appears in none of them
        (sd:11312 review). security is a stub; nothing real is read."""
        self.fx._write(self.fx.bin_dir / "security", """#!/bin/sh
case "$*" in
  *system-tools/notify-ntfy-token*) echo tk_secret_token ;;
  *system-tools/private-ntfy-server*) echo https://u:pw-in-url@ntfy.example.test ;;
  *) exit 1 ;;
esac
""")
        self.fx._write(self.fx.bin_dir / "op", "#!/bin/sh\nexit 1\n")
        (self.fx.config / "shared.env").write_text("SECRETS_BACKEND=keychain\n")
        (self.fx.config / "notify" / ".env").write_text(
            "NTFY_TOKEN=@secret:notify-ntfy-token\nNTFY_SERVER=@secret:private-ntfy-server\n")
        env = self.fx.environ({})
        del env["NTFY_TOKEN"]
        r = subprocess.run(["sh", "-x", str(self.fx.script), "-c", "ntfy", "msg"],
                           env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=60)
        self.assertTrue(self.ntfy_sent(), r.stderr)
        self.assertNotIn(TOKEN, r.stderr)
        self.assertNotIn("pw-in-url", r.stderr)
        self.assertIn("xtrace off", r.stderr)

    def test_a_failing_command_in_the_dotenv_still_stops_the_run(self):
        """A `$(...)` that fails in .env stopped notify.sh at the base; the
        load must not swallow it and post the token to ntfy.sh (sd:11312)."""
        (self.fx.config / "notify" / ".env").write_text("NTFY_SERVER=$(false)\n")
        r = self.fx.run(["-c", "ntfy", "msg"], env={})
        self.assertFalse(self.ntfy_sent(), r.stderr)
        self.assertNotEqual(r.returncode, 0, r.stderr)

    def test_a_strict_run_fails_when_an_ntfy_secret_did_not_resolve(self):
        """Without -b a channel that tried and failed fails the run; an
        unresolved secret is that, not an unconfigured channel (sd:11312)."""
        for name in ("op", "security"):
            self.fx._write(self.fx.bin_dir / name, "#!/bin/sh\nexit 1\n")
        (self.fx.config / "notify" / ".env").write_text("NTFY_TOKEN=@secret:notify-ntfy-token\n")
        env = self.fx.environ({})
        del env["NTFY_TOKEN"]
        r = subprocess.run(["sh", str(self.fx.script), "-c", "local,ntfy", "msg"],
                           env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.banner_sent(), r.stderr)
        self.assertFalse(self.ntfy_sent())

    def test_a_missing_topic_names_the_config_file_to_copy_to(self):
        """The settings live in <config>/notify/.env, and the error says so."""
        r = self.fx.run(["-c", "ntfy", "msg"], env={"NTFY_TOPIC": ""})
        want = self.fx.config / "notify" / ".env"
        self.assertIn(f"copy local-notify/.env.example to {want}", r.stderr)

    def test_an_exported_empty_topic_beats_the_dotenv(self):
        """One rule for every tool (sd:3553): an empty export wins too."""
        (self.fx.config / "notify" / ".env").write_text(f"NTFY_TOPIC={TOPIC}\n")
        r = self.fx.run(["-c", "ntfy", "msg"], env={"NTFY_TOPIC": ""})
        self.assertFalse(self.ntfy_sent(), r.stderr)
        self.assertIn("NTFY_TOPIC", r.stderr)

    def test_a_dotenv_server_is_used_when_nothing_is_exported(self):
        """The file still fills what the caller left unset."""
        (self.fx.config / "notify" / ".env").write_text("NTFY_SERVER=https://ntfy.example.test\n")
        r = self.fx.run(["-c", "ntfy", "msg"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("https://ntfy.example.test/", self.fx.read(self.fx.curl_log))

    def test_a_body_naming_a_file_is_sent_as_text_not_read(self):
        """curl's -d reads `@path` as a file to send, so a message that
        began with `@` posted that file's content to ntfy (sd:15947
        review). --data-raw sends the text; with and without a token."""
        body = "@/srv/example.test/notes"
        for token in (TOKEN, ""):
            self.fx.curl_log.unlink(missing_ok=True)
            r = self.fx.run(["-c", "ntfy", body], env={"NTFY_TOKEN": token})
            self.assertEqual(r.returncode, 0, r.stderr)
            argv = self.fx.read(self.fx.curl_log).rstrip("\n").split("\t")
            self.assertEqual(argv[argv.index(body) - 1], "--data-raw", argv)
            self.assertFalse({"-d", "--data", "--data-ascii", "--data-binary"} & set(argv), argv)

class StalledNtfyTest(NotifyTestCase):
    """sd:16699: neither ntfy request had a deadline, so a server that
    accepted one and never answered held the job and every later channel."""

    # The real curl, its deadline cut to 1 s; a call with none keeps none.
    SHORT_CURL = """#!/bin/sh
for a in "$@"; do
  shift
  [ "${last:-}" = --max-time ] && { echo "$a" >> "$CURL_LOG"; a=1; }
  set -- "$@" "$a"
  last=$a
done
exec %s "$@"
"""

    def setUp(self):
        super().setUp()
        self.fx._write(self.fx.bin_dir / "curl", self.SHORT_CURL % shutil.which("curl"))

    def send(self, port, token, *flags):
        done = subprocess.run(
            ["sh", str(self.fx.script), "-c", "ntfy,local", *flags, "hello"],
            env=self.fx.environ({"NTFY_SERVER": f"http://127.0.0.1:{port}", "NTFY_TOKEN": token}),
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
        return done

    def test_a_server_that_never_answers_fails_ntfy_alone(self):
        hung = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(hung.close)
        for token in (TOKEN, ""):
            with self.subTest(token=bool(token)):
                self.fx.osascript_log.unlink(missing_ok=True)
                done = self.send(hung.getsockname()[1], token)
                self.assertEqual(done.returncode, 1, done.stderr)
                self.assertIn("failed channels: ntfy\n", done.stderr)
                self.assertTrue(self.banner_sent(), "the channel after ntfy did not run")
                self.assertEqual(self.send(hung.getsockname()[1], token, "-b").returncode, 0)
        # workspace-mcp ends a notifier after 30 s: ntfy has to fail before.
        self.assertEqual(set(self.fx.read(self.fx.curl_log).split()), {"20"})

    def test_a_server_that_answers_gets_the_message(self):
        seen = []

        class Ntfy(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - the handler's API
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                seen.append((self.path, self.headers.get("Authorization"), body))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Ntfy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for token, sent in ((TOKEN, f"Bearer {TOKEN}"), ("", None)):
            with self.subTest(token=bool(token)):
                done = self.send(server.server_port, token)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(seen.pop(), (f"/{TOPIC}", sent, "hello"))


class PluginChannelTest(NotifyTestCase):
    """The `sys` plugin's ntfy channel runs this script (sd:15947).

    The pack puts a message's title and body where the manifest's
    `send` says and runs it. The caller did not choose that text.
    """

    def test_a_title_and_a_body_that_start_with_a_hyphen_are_delivered(self):
        """A Markdown bullet as the body was read as options: `illegal
        option`, exit 1 and no push. `--` before `{body}` ends them."""
        send = json.loads((FOLDER.parent / "sd-plugin.json").read_text())["channels"][0]["send"]
        self.assertEqual(send[0], "notify")
        filled = {"{title}": "- Alert", "{body}": "- Disk full"}
        r = self.fx.run([filled.get(part, part) for part in send[1:]])
        self.assertEqual(r.returncode, 0, r.stderr)
        argv = self.fx.read(self.fx.curl_log).rstrip("\n").split("\t")
        self.assertIn("Title: - Alert", argv)
        self.assertEqual(argv[argv.index("--data-raw") + 1], "- Disk full", argv)


class HtmlStyleBlockTest(NotifyTestCase):
    """Gmail strips a <style> block, so mailed HTML must be inline-styled.

    The HTML report convention (the pack's dashboard/docs/html-reports.md)
    says so; this is the one sender, so it is where a caller learns it.
    The mail still goes: the warning names the rule, it refuses nothing.
    """

    def test_a_style_block_in_an_html_body_warns_and_still_delivers(self):
        r = self.fx.run(["-c", "local", "-f", "html",
                         "<html><head><STYLE>p{color:red}</STYLE></head>"
                         "<body><p>x</p></body></html>"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("<style> block", r.stderr)
        self.assertTrue(self.banner_sent(), "the notification was not delivered")

    def test_an_inline_styled_html_body_does_not_warn(self):
        r = self.fx.run(["-c", "local", "-f", "html",
                         '<p style="color:red">x</p>'])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("<style> block", r.stderr)

    def test_a_plain_body_naming_style_does_not_warn(self):
        r = self.fx.run(["-c", "local", "use <style> in the page"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("<style> block", r.stderr)


class HelpTest(NotifyTestCase):
    """Help exits 0 and names no routing switch (sd:13552)."""

    def test_help_exits_zero_and_names_no_routing_switch(self):
        r = self.fx.run(["--help"])
        self.assertEqual(r.returncode, 0)
        self.assertIn("usage", r.stdout.lower())
        self.assertNotIn("JEV_NOTIFY", r.stdout)


if __name__ == "__main__":
    unittest.main()
