"""Small convention gaps that each need one fact pinned (sd:3555).

Each case runs the real script in a scratch HOME and config folder, with stub
tools on PATH, so nothing real is read or started. Stdlib and git only, so it
runs in the `tests/ci-native.sh` preflight.
"""

import http.server
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def run(args, env, cwd):
    return subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60)


class SuiteFilesExist(unittest.TestCase):
    """A run_suite line names files that exist (sd:13552 review): a suite
    file deleted with its feature left the gate running a missing file."""

    def test_every_file_a_run_suite_line_names_exists(self):
        text = (REPO_ROOT / "tests" / "ci-native.sh").read_text()
        missing = [f"{line.strip()} -> {path}"
                   for line in text.splitlines() if line.strip().startswith("run_suite ")
                   for path in re.findall(r"(?<!\S)[\w.-]+/[\w./-]+\.(?:py|sh)\b", line)
                   if not (REPO_ROOT / path).exists()]
        self.assertEqual(missing, [])


class Scratch(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.config = self.root / "config"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": str(self.home),
                    "SYSTEM_TOOLS_CONFIG": str(self.config)}

    def stub(self, name, body="exit 0"):
        path = self.bin / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)


class GraphitiPassword(Scratch):
    def write_env(self, password):
        folder = self.config / "graphiti-mcp"
        folder.mkdir(parents=True)
        (folder / ".env").write_text(f"FALKORDB_PASSWORD={password}\n")

    def start(self):
        self.stub("docker")
        return run(["sh", str(REPO_ROOT / "local-graphiti-mcp/graphiti-mcp.sh"), "start"],
                   self.env, self.root)

    def test_the_example_carries_no_well_known_password(self):
        text = (REPO_ROOT / "local-graphiti-mcp/.env.example").read_text()
        self.assertNotIn("verysecure", text)
        self.assertIn("FALKORDB_PASSWORD=change-me", text)

    def test_start_refuses_the_placeholder_password(self):
        self.write_env("change-me")
        done = self.start()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("FALKORDB_PASSWORD", done.stderr)

    def test_start_accepts_a_real_password(self):
        self.write_env("not-the-placeholder")
        done = self.start()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def secret(self, value):
        """A registry line and a `security` stub: `graphiti-pw` reads `value`."""
        folder = self.config / "secrets"
        folder.mkdir(parents=True)
        (folder / "secrets.list").write_text(
            "graphiti-pw keychain:example-graphiti graphiti-mcp machine -\n")
        self.stub("security", f"printf '%s' '{value}'")

    def docker_saw(self):
        """`docker` records its arguments and the password it was given."""
        self.stub("docker", f'printf "%s\\n" "$*" >> "{self.root}/args"\n'
                            f'printenv FALKORDB_PASSWORD > "{self.root}/password"; exit 0')

    def test_a_secret_reference_reaches_compose_resolved(self):
        """sd:13530: compose read the .env raw, so `@secret:` reached the
        container as text and the import refused the tool."""
        self.write_env("@secret:graphiti-pw")
        self.secret("resolved-example")
        self.docker_saw()
        done = run(["sh", str(REPO_ROOT / "local-graphiti-mcp/graphiti-mcp.sh"), "start"],
                   self.env, self.root)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.root / "password").read_text().strip(), "resolved-example")
        self.assertNotIn(str(self.config), (self.root / "args").read_text())

    def test_compose_reads_no_env_file(self):
        compose = (REPO_ROOT / "local-graphiti-mcp/docker-compose.yml").read_text()
        self.assertNotIn("env_file", compose)

    def test_a_reference_that_does_not_resolve_starts_nothing(self):
        self.write_env("@secret:graphiti-pw")
        self.secret("")
        self.docker_saw()
        done = run(["sh", str(REPO_ROOT / "local-graphiti-mcp/graphiti-mcp.sh"), "start"],
                   self.env, self.root)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertFalse((self.root / "args").exists())

    def verb(self, *args, env=None):
        return run(["sh", *args], dict(self.env, **(env or {})), self.root)

    def test_stop_and_update_need_no_secret(self):
        """Review of sd:13530, class: credentials asked where none are used.
        A secret store that is down may not keep the operator from stopping
        or updating the stack; neither verb reads the .env."""
        script = str(REPO_ROOT / "local-graphiti-mcp/graphiti-mcp.sh")
        self.write_env("@secret:graphiti-pw")
        self.secret("")
        # sd:13787: the secret reader is never even asked.
        asked = self.root / "asked"
        self.stub("security", f': > "{asked}"; exit 1')
        for verb in ("stop", "update"):
            with self.subTest(verb=verb):
                asked.unlink(missing_ok=True)
                self.docker_saw()
                done = self.verb(script, verb)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("compose --env-file /dev/null down",
                              (self.root / "args").read_text())
                self.assertFalse(asked.exists(), f"{verb} called the secret reader")

    def test_compose_needs_no_password_to_stop(self):
        """`down` interpolates the file too: a `:?` there refuses it."""
        compose = (REPO_ROOT / "local-graphiti-mcp/docker-compose.yml").read_text()
        self.assertNotIn("${FALKORDB_PASSWORD:?", compose)

    def test_a_trace_prints_no_password(self):
        """Review of sd:13530, class: a value from the .env in a trace.
        `sh -x` traced the sourced assignment and the placeholder check."""
        script = str(REPO_ROOT / "local-graphiti-mcp/graphiti-mcp.sh")
        for value, source in (("plain-example-value", None),
                              ("resolved-example", "@secret:graphiti-pw")):
            with self.subTest(value=value):
                folder = self.config / "graphiti-mcp"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / ".env").write_text(
                    f"FALKORDB_PASSWORD={source or value}\nOPENAI_API_KEY={value}-key\n")
                if source:
                    (self.config / "secrets").mkdir(exist_ok=True)
                    (self.config / "secrets" / "secrets.list").write_text(
                        "graphiti-pw keychain:example-graphiti graphiti-mcp machine -\n")
                    self.stub("security", f"printf '%s' '{value}'")
                self.docker_saw()
                done = self.verb("-x", script, "start")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn(value, done.stdout + done.stderr)
                # sd:13891: after a load xtrace stays off and says so;
                # need_env's restore turned it back on for compose.
                self.assertIn("config.sh: xtrace off:", done.stderr)
                self.assertNotIn("+ compose", done.stderr)

    def test_a_trace_without_a_file_runs_to_compose(self):
        self.docker_saw()
        done = self.verb("-x", str(REPO_ROOT / "local-graphiti-mcp/graphiti-mcp.sh"), "start",
                         env={"FALKORDB_PASSWORD": "exported-example"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("+ compose", done.stderr)
        self.assertNotIn("exported-example", done.stderr)

    def test_an_exported_password_needs_no_file(self):
        self.docker_saw()
        done = run(["sh", str(REPO_ROOT / "local-graphiti-mcp/graphiti-mcp.sh"), "start"],
                   dict(self.env, FALKORDB_PASSWORD="exported-example"), self.root)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.root / "password").read_text().strip(), "exported-example")


class GraphitiHealth(Scratch):
    """sd:16734: the container's health asked only the database, which
    answers while a migration or the MCP server's start is still pending."""

    def setUp(self):
        super().setUp()
        self.stub("redis-cli", "echo PONG")
        # Bound but not listening: a connect is refused and the port stays ours.
        self.mcp = http.server.HTTPServer(("127.0.0.1", 0), None, bind_and_activate=False)
        self.mcp.server_bind()
        self.addCleanup(self.mcp.server_close)

    def serve(self, status):
        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status if self.path == "/health" else 404)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.mcp.RequestHandlerClass = Answer
        self.mcp.server_activate()
        threading.Thread(target=self.mcp.serve_forever, daemon=True).start()
        self.addCleanup(self.mcp.shutdown)

    def healthy(self):
        """The compose file's own check, the container's Python and port
        swapped for this test's."""
        text = (REPO_ROOT / "local-graphiti-mcp/docker-compose.yml").read_text()
        kind, check = json.loads(re.search(r"^ +test: (\[.*\])$", text, re.M)[1])
        self.assertEqual(kind, "CMD-SHELL")
        check = (check.replace("$$", "$").replace("/app/mcp/.venv/bin/python", sys.executable)
                 .replace("8000", str(self.mcp.server_port)))
        return run(["sh", "-c", check], dict(self.env, FALKORDB_PASSWORD="example"),
                   self.root).returncode == 0

    def test_a_pending_migration_is_not_ready_until_mcp_answers(self):
        self.assertFalse(self.healthy())
        self.serve(200)
        self.assertTrue(self.healthy())

    def test_an_mcp_error_is_not_ready(self):
        self.serve(503)
        self.assertFalse(self.healthy())

    def test_an_mcp_server_that_never_answers_is_not_ready(self):
        self.mcp.server_activate()
        self.assertFalse(self.healthy())

    def test_a_silent_database_is_not_ready(self):
        self.serve(200)
        self.stub("redis-cli", "echo NOAUTH")
        self.assertFalse(self.healthy())


class LlamaDir(Scratch):
    def test_the_checkout_is_overridable(self):
        checkout = self.root / "llama.cpp"
        checkout.mkdir()
        self.stub("cmake", f'pwd -P >> "{self.root}/cmake.cwd"')
        env = dict(self.env, LLAMA_DIR=str(checkout))
        done = run(["sh", str(REPO_ROOT / "local-llama-cpp/llama-cpp.sh"), "build"], env, self.root)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        cwds = (self.root / "cmake.cwd").read_text().split()
        self.assertEqual(set(cwds), {os.path.realpath(checkout)})


class LlamaSmokeTest(Scratch):
    """sd:16701: `test` exited 0 on any answer and waited for ever on none."""

    def setUp(self):
        super().setUp()
        self.stub("tailscale")  # the real one can wait seconds for its daemon

    def smoke(self, port):
        return subprocess.run(["sh", str(REPO_ROOT / "local-llama-cpp/llama-cpp.sh"), "test"],
                              env=dict(self.env, PORT=str(port)), cwd=self.root, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=15)

    def answer(self, status, body):
        class Llama(http.server.BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 - the handler's API
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Llama)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            return self.smoke(server.server_port)
        finally:
            server.shutdown()
            server.server_close()

    @staticmethod
    def completion(**message):
        return json.dumps({"object": "chat.completion", "choices": [
            {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", **message}}]}).encode()

    def test_a_completion_passes_and_is_shown(self):
        for message in ({"content": "Hello there"}, {"content": "", "reasoning_content": "Hello there"}):
            with self.subTest(message=message):
                done = self.answer(200, self.completion(**message))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(done.stdout, "Hello there\n")

    def test_anything_else_fails_and_shows_the_answer(self):
        for status, body, shown in (
                (500, self.completion(content="Hello there"), "500"),
                (503, b'{"error": {"message": "Loading model"}}', "Loading model"),
                (200, b'{"error": {"message": "out of memory"}}', "out of memory"),
                (200, b'{"choices": [', "choices"),
                (200, b'{"choices": []}', "choices"),
                (200, b'{"choices": [{"message": null}]}', "choices"),
                (200, self.completion(content=" "), "choices"),
                (200, self.completion(content=["Hello"]), "choices"),
                (200, b"[" * 200000, "[["),
                (200, b"\xff", "xff"),
                (200, b"", "no completion")):
            with self.subTest(status=status, body=body[:50]):
                done = self.answer(status, body)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertEqual(done.stdout, "")
                self.assertIn(shown, done.stderr)
                self.assertNotIn("Traceback", done.stderr)
                self.assertLess(len(done.stderr), 1500)

    def test_a_server_that_never_answers_fails(self):
        # The real curl, its deadline cut to 1 s; a call with none keeps none.
        self.stub("curl", 'for a in "$@"; do shift; [ "$last" != --max-time ] || a=1; set -- "$@" "$a"; last=$a; done\n'
                          f'exec {shutil.which("curl")} "$@"')
        with socket.create_server(("127.0.0.1", 0)) as hung:
            done = self.smoke(hung.getsockname()[1])
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("no completion", done.stderr)


class Entrypoints(Scratch):
    def test_every_tracked_file_with_a_shebang_is_executable(self):
        # A5 F12: three helpers carried a shebang at 100644, so `./<file>` exited 126.
        done = subprocess.run(["git", "ls-files", "-s", "-z"], cwd=REPO_ROOT,
                              capture_output=True, text=True, check=True)
        plain = []
        for record in filter(None, done.stdout.split("\0")):
            meta, path = record.split("\t", 1)
            if meta.startswith("100644 "):
                with open(REPO_ROOT / path, "rb") as file:
                    if file.read(2) == b"#!":
                        plain.append(path)
        self.assertEqual(plain, [], "git update-index --chmod=+x, or drop the shebang")


class ConventionText(unittest.TestCase):
    def test_convention_4_names_state(self):
        text = (REPO_ROOT / "AGENTS.md").read_text()
        # sd:13544: convention 4 puts active data and records under HOME.
        line = next(l for l in text.splitlines() if l.startswith("4. **Active data and logs"))
        self.assertIn("`~/.local/state/system/<tool>/`", line)
        self.assertIn("`~/.local/share/system/<tool>/`", line)

    def test_the_aura_handoff_names_the_collector_setting(self):
        # sd:11400 review: the Aura helper left this repository, so it finds
        # local-telemetry only through GENAI_TRACES_HOME in its .env. Each
        # line that hands Aura's traces to the collector names that setting.
        for path in ("local-agent-prompt/prompt/shared.md", "local-telemetry/README.md"):
            with self.subTest(path=path):
                self.assertIn("GENAI_TRACES_HOME", (REPO_ROOT / path).read_text())

    def test_no_tracked_file_runs_the_retired_genai_traces_alias(self):
        # sd:13830: the alias folder is gone; a path to it, or a hint to
        # run its script, sends the reader to a file that is not there.
        # docs/ keeps history; telemetry.sh still adopts the old data.
        # Tracked files only: a checkout that ran the alias keeps its
        # git-ignored data folder there until telemetry.sh adopts it.
        tracked = subprocess.run(
            ["git", "ls-files", "--", "local-genai-traces"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=60, check=True)
        self.assertEqual(tracked.stdout, "")
        found = subprocess.run(
            ["git", "grep", "-nE", r"local-genai-traces/|genai-traces\.sh",
             "--", ".", ":!docs", ":!tests/test_conventions_small.py"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(found.stdout, "")


if __name__ == "__main__":
    unittest.main()
