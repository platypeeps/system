"""Tests for kev.sh.

Each case runs a throwaway copy of the script beside a copy of lib/config.sh,
the way the tree is, with HOME and SYSTEM_TOOLS_CONFIG pointed at directories
of its own. `launchctl`, `uv` and `git` are stubs on PATH that log their
arguments, so no case asks the real launchd anything or downloads anything.
`status` runs against a loopback stub server on a free port.
"""

import http.server
import json
import os
import pathlib
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import unittest

FOLDER = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = FOLDER / "kev.sh"
TEMPLATE = FOLDER / "kev.plist.template"
LIB_CONFIG = FOLDER.parent / "lib" / "config.sh"
LIB_MOVE = FOLDER.parent / "lib" / "runtime_move.py"

# launchd holds no label: `launchctl print` fails, anything else succeeds.
LAUNCHCTL = """#!/bin/sh
echo "launchctl $*" >> "$KEV_TEST_CALLS"
[ "$1" != print ] || exit 113
exit 0
"""
# Logs its working directory and arguments; `git clone` makes the target.
STUB = """#!/bin/sh
echo "$(basename "$0") [$(pwd)] $*" >> "$KEV_TEST_CALLS"
[ -z "${KEV_TEST_ENV:-}" ] || echo "HF_HOME=${HF_HOME-<unset>}" >> "$KEV_TEST_ENV"
if [ "$(basename "$0")" = git ] && [ "$1" = clone ]; then
  mkdir -p "$3/.git"
  : > "$3/pyproject.toml"
fi
exit 0
"""


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def cards(run):
    """What Kev d65de5c answers at /v1/models when it serves RUN, less the
    second card, which has TypeSafe's model name and is the same otherwise."""
    card = {"description": f"Kev pointer head on example/base, serving {run} at temperature 1.00",
            "release_date": "2026-01-01", "run": run, "base": "example/base", "lora": True, "device": "mps",
            "backend": "torch", "dtype": "torch.bfloat16", "temperature": 1.0, "max_state_tokens": 32768,
            "truncate_states": False, "cuda_graphs": None,
            "prefix_cache": {"size": 4, "hits": 0, "misses": 0, "cached_states": 0},
            "batches": {"count": 0, "requests": 0, "queued": 0}}
    return json.dumps({"models": [{"name": "kev-latest", **card}]}).encode()


class Answer(http.server.BaseHTTPRequestHandler):
    status = 200
    body = cards("jaredpalmer/kev-4b@v1.0")
    seen = []

    def do_GET(self):  # noqa: N802 - the handler's API
        type(self).seen.append((self.path, self.headers.get("Authorization")))
        self.send_response(type(self).status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(type(self).body)

    def log_message(self, *args):
        pass


class KevCase(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix=getattr(self, "PREFIX", "kev-test.")))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        folder = self.tmp / "local-kev"
        folder.mkdir()
        shutil.copy(SCRIPT, folder / "kev.sh")
        shutil.copy(FOLDER / "served.py", folder)
        shutil.copy(TEMPLATE, folder / "kev.plist.template")
        (self.tmp / "lib").mkdir()
        shutil.copy(LIB_CONFIG, self.tmp / "lib" / "config.sh")
        if LIB_MOVE.exists():
            shutil.copy(LIB_MOVE, self.tmp / "lib" / "runtime_move.py")
        self.folder = folder
        self.script = folder / "kev.sh"
        self.config = self.tmp / "config"
        (self.config / "kev").mkdir(parents=True)
        # HOME holds the checkout, as on a real machine: kev.sh moves the
        # data beside it only to a HOME that owns it (sd:13544 review).
        self.home = self.tmp
        self.checkout = self.tmp / "kev-checkout"
        self.calls = self.tmp / "calls.txt"
        self.calls.write_text("")
        stubs = self.tmp / "stub-bin"
        stubs.mkdir()
        for name, text in (("launchctl", LAUNCHCTL), ("uv", STUB), ("git", STUB)):
            path = stubs / name
            path.write_text(text)
            path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.path = f"{stubs}:/usr/bin:/bin"
        self.port = free_port()

    def installed(self, checkout=None):
        checkout = checkout or self.checkout
        (checkout / ".git").mkdir(parents=True)
        (checkout / "pyproject.toml").write_text("")
        python = checkout / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(STUB)
        python.chmod(0o755)

    def serve(self, status=200, body=None):
        handler = type("Handler", (Answer,), {"status": status, "seen": []})
        if body is not None:
            handler.body = body
        server = http.server.HTTPServer(("127.0.0.1", self.port), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return handler

    def run_script(self, *args, env=None):
        base = {"PATH": self.path, "HOME": str(self.home),
                "SYSTEM_TOOLS_CONFIG": str(self.config),
                "KEV_TEST_CALLS": str(self.calls),
                "KEV_DIR": str(self.checkout),
                "KEV_PORT": str(self.port)}
        base.update(env or {})
        base = {key: value for key, value in base.items() if value is not None}
        return subprocess.run(["sh", str(self.script), *args], env=base,
                              capture_output=True, text=True, timeout=60)


class TheEntrypoint(KevCase):
    def test_help_exits_0_and_names_every_subcommand(self):
        result = self.run_script("help")
        self.assertEqual(result.returncode, 0, result.stderr)
        for word in ("install", "serve", "agent-install", "agent-uninstall",
                     "status", "test"):
            self.assertIn(word, result.stdout)
        self.assertIn("local-health-check reads these codes", result.stdout)

    def test_no_argument_prints_usage_and_exits_1(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn("usage:", result.stderr)

    def test_unknown_subcommand_exits_1(self):
        self.assertEqual(self.run_script("bogus").returncode, 1)


class TheDefaultCheckout(KevCase):
    def test_unset_kev_dir_runs_the_checkout_under_local_share(self):
        data = self.home / ".local" / "share" / "system" / "kev"
        self.installed(data)
        result = self.run_script("serve", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"python [{data}] -m kev.serve", self.calls.read_text())

    def test_a_checkout_beside_the_wrapper_moves_once_and_leaves_a_link(self):
        # sd:13544: the 2 GB checkout sat in the system checkout. The link
        # keeps the venv's editable install, which names the old path.
        beside = self.folder / "kev"
        self.installed(beside)
        (self.folder / "logs").mkdir()
        (self.folder / "logs" / ".gitkeep").write_text("")
        (self.folder / "logs" / "kev.err.log").write_text("old\n")
        result = self.run_script("serve", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 0, result.stderr)
        data = self.home / ".local" / "share" / "system" / "kev"
        state = self.home / ".local" / "state" / "system" / "kev"
        self.assertIn(f"python [{data}] -m kev.serve", self.calls.read_text())
        self.assertTrue(beside.is_symlink())
        self.assertTrue((data / "pyproject.toml").exists())
        self.assertEqual((state / "kev.err.log").read_text(), "old\n")
        # logs/ is tracked: it stays a folder with its .gitkeep, so an
        # older pin checks out over it (sd:13544 lane review).
        self.assertTrue((self.folder / "logs").is_dir())
        self.assertFalse((self.folder / "logs").is_symlink())
        self.assertEqual(sorted(p.name for p in (self.folder / "logs").iterdir()), [".gitkeep"])

    def test_a_move_cut_before_its_link_gets_the_link_on_the_next_run(self):
        # sd:14220: runtime_move --link makes a missing link again, but the
        # guard here asked for files beside the script and never called it.
        data = self.home / ".local" / "share" / "system" / "kev"
        beside = self.folder / "kev"
        self.installed(data)
        (data / ".venv" / "bin" / "uvicorn").write_text(f"#!{beside}/.venv/bin/python\n")
        result = self.run_script("serve", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(beside.is_symlink())
        self.assertEqual(os.readlink(beside), str(data))

    def test_a_venv_that_does_not_name_the_old_path_gets_no_link(self):
        # A fresh install under HOME, or a second checkout such as a worktree.
        data = self.home / ".local" / "share" / "system" / "kev"
        self.installed(data)
        (data / ".venv" / "bin" / "uvicorn").write_text(f"#!{data}/.venv/bin/python\n")
        result = self.run_script("serve", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(os.path.lexists(self.folder / "kev"))

    def test_a_home_that_does_not_hold_the_checkout_moves_nothing(self):
        # Lane review of sd:13544: `make test SUITE=kev` and every help
        # sweep run this checkout's kev.sh under a temporary HOME, which
        # the runner deletes after; the 2 GB checkout and its logs moved
        # into it. That HOME owns none of the data: kev runs it in place.
        other = self.tmp / "elsewhere" / "home"
        other.mkdir(parents=True)
        beside = self.folder / "kev"
        self.installed(beside)
        (self.folder / "logs").mkdir()
        (self.folder / "logs" / "kev.err.log").write_text("old\n")
        for args in (["help"], ["serve"]):
            result = self.run_script(*args, env={"KEV_DIR": None, "HOME": str(other)})
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(beside.is_symlink())
        self.assertTrue((beside / "pyproject.toml").exists())
        self.assertEqual((self.folder / "logs" / "kev.err.log").read_text(), "old\n")
        self.assertFalse((other / ".local").exists())
        self.assertIn(f"python [{beside}] -m kev.serve", self.calls.read_text())

    def test_a_kev_dir_from_the_config_moves_nothing(self):
        beside = self.folder / "kev"
        self.installed(beside)
        self.installed()
        result = self.run_script("serve")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(beside.is_symlink())

    def test_logs_in_both_places_are_set_aside(self):
        # After a checkout moved back, older code filled logs/ again.
        self.installed(self.home / ".local" / "share" / "system" / "kev")
        state = self.home / ".local" / "state" / "system" / "kev"
        state.mkdir(parents=True)
        (state / "kev.err.log").write_text("new\n")
        (self.folder / "logs").mkdir()
        (self.folder / "logs" / "kev.err.log").write_text("old\n")
        result = self.run_script("serve", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((state / "kev.err.log").read_text(), "new\n")
        [parked] = list(state.parent.glob("kev.from-checkout-*"))
        self.assertEqual((parked / "kev.err.log").read_text(), "old\n")

    def test_logs_an_installed_agent_still_writes_stay_until_it_is_reinstalled(self):
        # sd:14001: an agent whose plist names the checkout's logs/ kept
        # writing into the moved or parked file, then filled logs/ again.
        self.installed(self.home / ".local" / "share" / "system" / "kev")
        (self.config / "kev" / ".env").write_text(
            'SYSTEM_TOOLS_LABEL_PREFIX="example.test"\n')
        agents = self.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        plist = agents / "example.test.kev.plist"
        plist.write_text(f"<string>{self.folder}/logs/kev.err.log</string>\n")
        (self.folder / "logs").mkdir()
        (self.folder / "logs" / "kev.err.log").write_text("live\n")
        result = self.run_script("serve", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.folder / "logs" / "kev.err.log").read_text(), "live\n")
        self.assertIn("run kev.sh agent-install", result.stderr)
        result = self.run_script("agent-install", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.run_script("serve", env={"KEV_DIR": None})
        state = self.home / ".local" / "state" / "system" / "kev"
        self.assertEqual((state / "kev.err.log").read_text(), "live\n")

    def test_a_checkout_without_the_move_helper_runs_the_checkout_beside_it(self):
        (self.tmp / "lib" / "runtime_move.py").unlink()
        beside = self.folder / "kev"
        self.installed(beside)
        result = self.run_script("serve", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"python [{beside}] -m kev.serve", self.calls.read_text())
        self.assertFalse(beside.is_symlink())

    def test_a_move_that_is_refused_fails_naming_it(self):
        beside = self.folder / "kev"
        self.installed(beside)
        self.installed(self.home / ".local" / "share" / "system" / "kev")
        result = self.run_script("status", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("pyproject.toml is in both", result.stderr)


class ACheckoutPathWithASpace(KevCase):
    PREFIX = "kev test."

    def test_the_checkout_and_logs_move(self):
        # Review advisory of sd:13544: the move split "<old> <new>" pairs
        # on spaces, so a checkout under a path with one moved nothing.
        beside = self.folder / "kev"
        self.installed(beside)
        (self.folder / "logs").mkdir()
        (self.folder / "logs" / "kev.err.log").write_text("old\n")
        result = self.run_script("serve", env={"KEV_DIR": None})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(beside.is_symlink())
        self.assertEqual((self.home / ".local/state/system/kev/kev.err.log").read_text(), "old\n")


class TheStatus(KevCase):
    def test_no_checkout_is_nothing_to_check(self):
        result = self.run_script("status")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("not installed", result.stdout)

    def test_nothing_listening_is_nothing_to_check(self):
        self.installed()
        result = self.run_script("status")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("not running", result.stdout)

    def test_a_model_list_is_healthy(self):
        self.installed()
        handler = self.serve()
        result = self.run_script("status")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(handler.seen, [("/v1/models", None)])

    def test_the_model_the_config_asks_for_is_healthy(self):
        self.installed()
        self.serve(body=cards("example/kev-other"))
        result = self.run_script("status", env={"KEV_MODEL": "example/kev-other"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("model=example/kev-other", result.stdout)

    def test_another_model_is_broken_and_named(self):
        # sd:16700: any reply that said "models" was healthy, whatever ran.
        # Kev serves runs/smoke when the run it was given does not exist.
        self.installed()
        self.serve(body=cards("runs/smoke\n"))
        result = self.run_script("status")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, f"kev: http://127.0.0.1:{self.port} serves 'runs/smoke\\n', "
                                        "not 'jaredpalmer/kev-4b@v1.0'\n")

    def test_a_reply_that_names_no_run_is_broken(self):
        self.installed()
        handler = self.serve()
        for body in (b'{"models": []}', b'{"models": [', b'{"models": null}', b'{"models": {"run": "x"}}',
                     b'["models"]', b'"models"', b'{"models": ["jaredpalmer/kev-4b@v1.0"]}',
                     b'{"models": [{"name": "kev-latest"}]}', b'{"models": [{"run": ["x"]}]}',
                     b'{"models": "\xff"}', b'{"models": ' + b"[" * 200000, b""):
            with self.subTest(body=body[:50]):
                handler.body = body
                result = self.run_script("status")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("names no served model", result.stdout)
                self.assertNotIn("Traceback", result.stderr)

    def test_a_listener_that_never_answers_is_broken(self):
        # Accepted but never answered: curl times out (exit 28), and a hung
        # server is a broken one, not one that is not running.
        self.installed()
        hung = socket.socket()
        hung.bind(("127.0.0.1", self.port))
        hung.listen(1)
        self.addCleanup(hung.close)
        result = self.run_script("status")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("did not answer", result.stdout)

    def test_an_error_answer_is_broken(self):
        self.installed()
        self.serve(status=500, body=b'{"error": "loading"}')
        result = self.run_script("status")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("HTTP 500", result.stdout)

    def test_something_else_on_the_port_is_broken(self):
        self.installed()
        self.serve(body=b"<html>not kev</html>")
        self.assertEqual(self.run_script("status").returncode, 1)

    def test_the_key_goes_as_a_bearer_token(self):
        self.installed()
        handler = self.serve()
        self.run_script("status", env={"KEV_API_KEY": "test-key"})
        self.assertEqual(handler.seen, [("/v1/models", "Bearer test-key")])

    def test_the_key_never_reaches_curl_s_argument_list(self):
        # sd:13896: any process may read an argument list (ps); the key
        # goes to curl on stdin as a config line instead.
        self.installed()
        handler = self.serve()
        wrapper = self.tmp / "stub-bin" / "curl"
        wrapper.write_text('#!/bin/sh\necho "curl $*" >> "$KEV_TEST_CALLS"\nexec /usr/bin/curl "$@"\n')
        wrapper.chmod(0o755)
        key = 'test-"key\\x'
        result = self.run_script("status", env={"KEV_API_KEY": key})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(handler.seen, [("/v1/models", f"Bearer {key}")])
        calls = self.calls.read_text()
        self.assertIn("curl ", calls)
        self.assertNotIn("test-", calls)

    def test_a_key_with_a_newline_sends_nothing(self):
        self.installed()
        handler = self.serve()
        result = self.run_script("status", env={"KEV_API_KEY": "a\nurl = http://example.test/"})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("newline", result.stdout)
        self.assertEqual(handler.seen, [])

    def test_a_placeholder_key_is_no_key(self):
        self.installed()
        handler = self.serve()
        self.run_script("status", env={"KEV_API_KEY": "change-me"})
        self.assertEqual(handler.seen, [("/v1/models", None)])

    def test_an_exported_empty_key_beats_the_config_file(self):
        # "An exported value wins" holds for an empty one: it switches auth off.
        self.installed()
        handler = self.serve()
        (self.config / "kev" / ".env").write_text('KEV_API_KEY="config-key"\n')
        self.run_script("status", env={"KEV_API_KEY": ""})
        self.assertEqual(handler.seen, [("/v1/models", None)])

    def test_the_port_comes_from_the_config_file(self):
        self.installed()
        handler = self.serve()
        (self.config / "kev" / ".env").write_text(f'KEV_PORT="{self.port}"\n')
        env = {"PATH": self.path, "HOME": str(self.home),
               "SYSTEM_TOOLS_CONFIG": str(self.config),
               "KEV_TEST_CALLS": str(self.calls), "KEV_DIR": str(self.checkout)}
        result = subprocess.run(["sh", str(self.script), "status"], env=env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(handler.seen), 1)


class TheAgent(KevCase):
    def test_agent_install_renders_the_template_and_bootstraps(self):
        self.installed()
        (self.config / "kev" / ".env").write_text(
            'SYSTEM_TOOLS_LABEL_PREFIX="example.test"\n')
        result = self.run_script("agent-install")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        plist = self.home / "Library" / "LaunchAgents" / "example.test.kev.plist"
        text = plist.read_text()
        self.assertIn("<string>example.test.kev</string>", text)
        self.assertIn(f"<string>{self.folder}/kev.sh</string>", text)
        self.assertIn(f"<string>{self.home}</string>", text)
        self.assertNotIn("@", text.replace("<?xml", ""))
        calls = self.calls.read_text()
        self.assertIn(f"launchctl bootstrap gui/{os.getuid()} {plist}", calls)
        self.assertIn(f"launchctl kickstart gui/{os.getuid()}/example.test.kev", calls)
        logs = self.home / ".local" / "state" / "system" / "kev"
        self.assertTrue(logs.is_dir())
        self.assertIn(f"<string>{logs}/kev.err.log</string>", text)

    def test_the_agent_runs_at_standard_priority(self):
        # sd:3175. launchd's Background process type throttles the agent under
        # load. The plist names no ProcessType, so launchd uses Standard.
        import plistlib
        self.installed()
        result = self.run_script("agent-install")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        agent = (self.home / "Library" / "LaunchAgents"
                 / "local.system-tools.kev.plist")
        self.assertNotIn("ProcessType", plistlib.loads(agent.read_bytes()))

    def test_the_agent_reads_the_config_root_agent_install_read(self):
        # run_script points SYSTEM_TOOLS_CONFIG at a root of its own; launchd
        # passes the agent only what the plist names, so the plist names it.
        self.installed()
        result = self.run_script("agent-install")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = (self.home / "Library" / "LaunchAgents"
                / "local.system-tools.kev.plist").read_text()
        self.assertIn("<key>SYSTEM_TOOLS_CONFIG</key>\n"
                      f"        <string>{self.config}</string>", text)

    def test_the_agent_finds_a_user_local_uv(self):
        # install runs uv from the login shell's PATH; launchd gives the agent
        # only the plist's, so a uv in ~/.local/bin must be on it too.
        self.installed()
        self.assertEqual(self.run_script("agent-install").returncode, 0)
        text = (self.home / "Library" / "LaunchAgents"
                / "local.system-tools.kev.plist").read_text()
        self.assertIn(f"<string>{self.home}/.local/bin:/opt/homebrew/bin:", text)

    def test_agent_install_needs_a_checkout(self):
        result = self.run_script("agent-install")
        self.assertEqual(result.returncode, 3)
        self.assertIn("kev.sh install", result.stderr)
        self.assertNotIn("bootstrap", self.calls.read_text())

    def test_agent_uninstall_removes_the_plist(self):
        agents = self.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        plist = agents / "local.system-tools.kev.plist"
        plist.write_text("<plist/>\n")
        result = self.run_script("agent-uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(plist.exists())


class TheInstallAndServe(KevCase):
    def test_install_clones_then_syncs_the_serve_extra(self):
        result = self.run_script("install",
                                 env={"KEV_REPO_URL": "https://example.test/kev.git"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text().splitlines()
        self.assertTrue(calls[0].startswith("git "), calls)
        self.assertIn(f"clone https://example.test/kev.git {self.checkout}", calls[0])
        self.assertEqual(calls[1], f"uv [{self.checkout}] sync --extra serve")

    def test_install_fast_forwards_an_existing_checkout(self):
        self.installed()
        self.assertEqual(self.run_script("install").returncode, 0)
        calls = self.calls.read_text().splitlines()
        self.assertIn(f"-C {self.checkout} pull --ff-only", calls[0])

    def test_serve_binds_loopback_with_the_pinned_model(self):
        self.installed()
        result = self.run_script("serve")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            self.calls.read_text().strip(),
            f"python [{self.checkout}] -m kev.serve "
            f"--run jaredpalmer/kev-4b@v1.0 --host 127.0.0.1 --port {self.port}")

    def test_serve_runs_no_uv_process(self):
        """REGRESSION (sd:9556). `uv run` stayed alive as long as kev, so
        every uv-prune had to boot kev out and kev reloaded its model.
        serve execs the venv's python: no uv process outlives the start."""
        self.installed()
        self.run_script("serve")
        self.assertNotIn("uv ", self.calls.read_text())

    def test_serve_needs_the_installed_venv(self):
        (self.checkout / ".git").mkdir(parents=True)
        (self.checkout / "pyproject.toml").write_text("")
        result = self.run_script("serve")
        self.assertEqual(result.returncode, 3)
        self.assertIn("kev.sh install", result.stderr)

    def test_serve_takes_another_checkpoint(self):
        self.installed()
        self.run_script("serve", env={"KEV_MODEL": "example/kev-other"})
        self.assertIn("--run example/kev-other ", self.calls.read_text())

    def test_serve_needs_a_checkout(self):
        self.assertEqual(self.run_script("serve").returncode, 3)
        self.assertEqual(self.calls.read_text(), "")



class TheCachePath(KevCase):
    def serve_env(self, env):
        self.installed()
        seen = self.tmp / "env.txt"
        result = self.run_script("serve", env={"KEV_TEST_ENV": str(seen), **env})
        self.assertEqual(result.returncode, 0, result.stderr)
        return seen.read_text().strip()

    def test_the_cache_path_comes_from_the_config_file(self):
        (self.config / "kev" / ".env").write_text('HF_HOME="/example/hf"\n')
        self.assertEqual(self.serve_env({}), "HF_HOME=/example/hf")

    def test_an_exported_empty_cache_path_clears_the_config_file_one(self):
        (self.config / "kev" / ".env").write_text('HF_HOME="/example/hf"\n')
        self.assertEqual(self.serve_env({"HF_HOME": ""}), "HF_HOME=<unset>")

if __name__ == "__main__":
    unittest.main()
