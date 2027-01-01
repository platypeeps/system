"""`status` answers convention 6: 0 healthy, 3 nothing to check, 1 up and broken.

The script runs from a copy in a temporary folder, so `state/started` and
`storage/` land there and never in this checkout. The config folder is an
empty temporary one, so the operator's own values never reach a test. `docker` is a stub: one
file per running container, which `compose up` creates and `compose down`
removes; the collector's holds the mode label compose gave it. Deleting one file is that container crashing. `curl` is the real
one, pointed at local HTTP servers that answer with the code a test asks for.
"""

import http.server
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

FOLDER = Path(__file__).resolve().parent.parent
ENTRYPOINT = FOLDER / "telemetry.sh"
LIBS = [FOLDER.parent / "lib" / name for name in ("config.sh", "bounded.sh", "runtime_move.py")]
COLLECTOR = "local-genai-collector"
PHOENIX = "local-genai-phoenix"

DOCKER = """\
#!/bin/sh
echo "$*" >> "$STUB_LOG"
case "$1" in
  compose)
    case "$*" in
      *" up "*|*" up") printf '%%s' "$GENAI_TRACES_MODE" > "$STUB_DIR/%(c)s"
                       case "$*" in *"--no-deps collector"*) ;; *) : > "$STUB_DIR/%(p)s" ;; esac ;;
      *" rm "*) rm -f "$STUB_DIR/%(p)s" ;;
      *" down"*) [ -f "$STUB_DIR/docker-down" ] && exit 1
                 rm -f "$STUB_DIR/%(c)s" "$STUB_DIR/%(p)s" ;;
      *" pull"*) [ -f "$STUB_DIR/pull-fails" ] && exit 1 ;;
    esac ;;
  ps)
    # docker ps -q -f name=^NAME$
    name=$(echo "$*" | sed -n 's/.*name=\\^\\([^$]*\\)\\$.*/\\1/p')
    [ -n "$name" ] && [ -f "$STUB_DIR/$name" ] && echo 0123456789ab ;;
  inspect)
    # The collector's mode label: what `up` created it under; a container
    # from before the label has none. Docker down answers nothing.
    [ -f "$STUB_DIR/docker-down" ] && exit 1
    [ -f "$STUB_DIR/%(c)s" ] || exit 1
    cat "$STUB_DIR/%(c)s"; echo ;;
  logs)
    [ -f "$STUB_DIR/logs-fail" ] && exit 1
    [ -f "$STUB_DIR/collector.log" ] && cat "$STUB_DIR/collector.log" ;;
esac
exit 0
""" % {"c": COLLECTOR, "p": PHOENIX}


def end_group(proc):
    """SIGKILL the group proc leads. macOS refuses killpg with EPERM
    while the leader is a zombie (sd:2261): reap it, then retry."""
    for _ in range(2):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            break
        except PermissionError:
            if proc.poll() is None:
                raise
            continue
        break
    proc.wait()


def run_grouped(argv, env, timeout):
    """subprocess.run in its own process group, ended on every exit path,
    timeout included: a stub the script started never outlives the test
    (sd:13936). Output goes to files, so a child left holding it cannot
    keep the call waiting on a pipe."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                env=env, start_new_session=True)
        try:
            proc.wait(timeout=timeout)
        finally:
            end_group(proc)
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(argv, proc.returncode, out.read().decode(),
                                           err.read().decode())


def running(pid):
    """Whether pid lives: a zombie, killed and not yet reaped, does not.
    Asks the kernel, not ps, which a sandbox denies; a refused question
    raises PermissionError and never reads as a survivor (sd:16728)."""
    try:
        os.getpgid(pid)  # macOS answers ESRCH for a zombie, Linux does not
        if sys.platform == "linux":
            return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z"
    except (ProcessLookupError, FileNotFoundError):
        return False
    return True


class Answer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(self.server.code)
        self.end_headers()
        self.wfile.write(b"ok\n")

    def log_message(self, *args):
        pass


class StatusCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "local-telemetry"
        self.folder.mkdir()
        shutil.copy(ENTRYPOINT, self.folder / ENTRYPOINT.name)
        shutil.copy(FOLDER / "collector.yaml", self.folder / "collector.yaml")
        (self.root / "lib").mkdir()
        for lib in LIBS:
            shutil.copy(lib, self.root / "lib" / lib.name)
        self.config = self.root / "config"
        self.config.mkdir()
        stubs = self.root / "bin"
        stubs.mkdir()
        (stubs / "docker").write_text(DOCKER, encoding="utf-8")
        (stubs / "docker").chmod(0o755)
        self.containers = self.root / "containers"
        self.containers.mkdir()
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("GENAI_TRACES_", "TRACES_FORWARD_"))
        }
        # Data and records go under HOME (sd:13544): a HOME of its own.
        self.home = self.root / "home"
        self.home.mkdir()
        self.data = self.home / ".local" / "share" / "system" / "telemetry"
        self.state = self.home / ".local" / "state" / "system" / "telemetry"
        self.env.update(
            HOME=str(self.home),
            SYSTEM_TOOLS_CONFIG=str(self.config),
            PATH=f"{stubs}:{os.environ['PATH']}",
            STUB_LOG=str(self.root / "docker.log"),
            STUB_DIR=str(self.containers),
        )

    def serve(self, variable, code):
        server = http.server.HTTPServer(("127.0.0.1", 0), Answer)
        server.code = code
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.env[variable] = str(server.server_address[1])

    def closed(self, variable):
        server = http.server.HTTPServer(("127.0.0.1", 0), Answer)
        self.env[variable] = str(server.server_address[1])
        server.server_close()

    def run_verb(self, *args, expect, timeout=60):
        argv = ["/bin/sh", str(self.folder / ENTRYPOINT.name), *args]
        done = run_grouped(argv, self.env, timeout)
        self.assertEqual(done.returncode, expect, done.stdout + done.stderr)
        return done

    def marker(self):
        return self.state / "started"


class TheUsage(StatusCase):
    def test_no_argument_prints_usage_and_fails(self):
        done = self.run_verb(expect=1)
        self.assertIn("usage:", done.stderr)

    def test_help_exits_zero_and_declares_the_codes(self):
        done = self.run_verb("help", expect=0)
        self.assertIn("local-health-check reads these codes", done.stdout)

    def test_endpoint_prints_the_default_ports(self):
        done = self.run_verb("endpoint", expect=0)
        self.assertIn("OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4337", done.stdout)
        self.assertIn("PHOENIX_UI=http://127.0.0.1:6016", done.stdout)

    def otel_lines(self, *args):
        done = self.run_verb("endpoint", *args, expect=0)
        return [line for line in done.stdout.splitlines() if line.startswith("OTEL_")]

    def test_endpoint_prints_only_standard_sdk_variables(self):
        # PR #61 review: OTEL_EXPORTER_OTLP_HTTP_ENDPOINT is no SDK variable;
        # an endpoint goes with the protocol it speaks.
        self.assertEqual(self.otel_lines(), [
            "OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4337",
            "OTEL_EXPORTER_OTLP_PROTOCOL=grpc",
        ])

    def test_endpoint_http_pairs_the_http_port_with_its_protocol(self):
        self.assertEqual(self.otel_lines("http"), [
            "OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4338",
            "OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf",
        ])

    def test_endpoint_docker_reaches_the_host(self):
        self.assertEqual(self.otel_lines("docker"), [
            "OTEL_EXPORTER_OTLP_ENDPOINT=http://host.docker.internal:4337",
            "OTEL_EXPORTER_OTLP_PROTOCOL=grpc",
        ])

    def test_an_unknown_endpoint_kind_fails(self):
        self.run_verb("endpoint", "smoke-signal", expect=1)

    def test_phoenix_gets_a_retention_limit(self):
        # PR #61 review: Phoenix keeps traces forever unless told otherwise.
        compose = (FOLDER / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn(
            "PHOENIX_DEFAULT_RETENTION_POLICY_DAYS: ${GENAI_TRACES_RETENTION_DAYS:-14}",
            compose)


class TheProbes(StatusCase):
    def setUp(self):
        super().setUp()
        self.run_verb("start", expect=0)

    def test_both_answering_is_healthy(self):
        self.serve("GENAI_TRACES_HEALTH_PORT", 200)
        self.serve("GENAI_TRACES_UI_PORT", 200)
        done = self.run_verb("status", expect=0)
        self.assertIn("OK", done.stdout)

    def test_a_collector_that_is_not_answering_is_broken(self):
        self.closed("GENAI_TRACES_HEALTH_PORT")
        self.serve("GENAI_TRACES_UI_PORT", 200)
        done = self.run_verb("status", expect=1)
        self.assertIn("collector", done.stdout)

    def test_a_phoenix_500_is_broken(self):
        self.serve("GENAI_TRACES_HEALTH_PORT", 200)
        self.serve("GENAI_TRACES_UI_PORT", 500)
        done = self.run_verb("status", expect=1)
        self.assertIn("HTTP 500", done.stdout)

    def test_a_redirect_is_broken(self):
        self.serve("GENAI_TRACES_HEALTH_PORT", 302)
        self.serve("GENAI_TRACES_UI_PORT", 200)
        self.run_verb("status", expect=1)


class AContainerThatIsGone(StatusCase):
    def test_never_started_is_nothing_to_check(self):
        done = self.run_verb("status", expect=3)
        self.assertIn("SKIP", done.stdout)

    def test_started_and_one_container_gone_is_broken(self):
        self.run_verb("start", expect=0)
        self.assertTrue(self.marker().is_file())
        (self.containers / PHOENIX).unlink()
        done = self.run_verb("status", expect=1)
        self.assertIn(PHOENIX, done.stdout)

    def test_started_and_both_gone_is_broken(self):
        self.run_verb("start", expect=0)
        for name in (COLLECTOR, PHOENIX):
            (self.containers / name).unlink()
        self.run_verb("status", expect=1)

    def test_stop_clears_the_record(self):
        self.run_verb("start", expect=0)
        self.run_verb("stop", expect=0)
        self.assertFalse(self.marker().exists())
        self.run_verb("status", expect=3)

    def test_a_failed_stop_keeps_the_record(self):
        # PR #61 review: with Docker down, `compose down` fails and the
        # containers come back with Docker; clearing the marker would make
        # status call them never started.
        self.run_verb("start", expect=0)
        (self.containers / "docker-down").write_text("", encoding="utf-8")
        self.run_verb("stop", expect=1)
        self.assertTrue(self.marker().is_file())

    def docker_calls(self):
        log = self.root / "docker.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def test_update_pulls_and_recreates_without_removing_images(self):
        # PR #61 review: `docker rmi` ran with no IDs, and the collector
        # image is shared with local-opentelemetry-collector.
        self.run_verb("start", expect=0)
        before = len(self.docker_calls())
        self.run_verb("update", expect=0)
        calls = self.docker_calls()[before:]
        self.assertTrue(any(c.endswith(" pull") for c in calls), calls)
        self.assertTrue(any(" up -d" in c for c in calls), calls)
        self.assertFalse(any(c.startswith(("rmi", "images")) or " down" in c
                             for c in calls), calls)
        self.assertTrue(self.marker().is_file())
        self.assertTrue((self.containers / COLLECTOR).exists())

    def test_start_and_update_recreate_the_collector(self):
        # Lane round 3: compose does not see a change inside the bind-mounted
        # collector.yaml, so plain `up -d` kept the old config running.
        for verb in ("start", "update"):
            with self.subTest(verb=verb):
                before = len(self.docker_calls())
                self.run_verb(verb, expect=0)
                calls = self.docker_calls()[before:]
                self.assertTrue(any("up -d --force-recreate --no-deps collector" in c
                                    for c in calls), calls)

    def test_update_of_a_service_never_started_only_pulls(self):
        self.run_verb("update", expect=0)
        calls = self.docker_calls()
        self.assertFalse(any(" up" in c for c in calls), calls)
        self.assertFalse(self.marker().exists())

    def test_a_failed_update_fails_and_keeps_the_record(self):
        # PR #61 review: update cleared the record after a failed down.
        self.run_verb("start", expect=0)
        (self.containers / "pull-fails").write_text("", encoding="utf-8")
        self.run_verb("update", expect=1)
        self.assertTrue(self.marker().is_file())

    def test_partly_running_without_a_record_is_broken(self):
        (self.containers / COLLECTOR).write_text("", encoding="utf-8")
        self.run_verb("status", expect=1)


if __name__ == "__main__":
    unittest.main()


class TheHarness(StatusCase):
    """sd:13936: a stub the script started outlived the test and spun at
    100% CPU for hours. run_verb ends the script's whole process group on
    every exit path."""

    def stub_python(self, body):
        stub = self.root / "bin" / "python3"
        stub.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        stub.chmod(0o755)
        self.env["PYTHON"] = str(stub)
        return self.root / "child-pid"

    def assert_gone(self, pid_file, bound=5.0):
        pid = int(pid_file.read_text())
        deadline = time.monotonic() + bound
        while running(pid):
            if time.monotonic() > deadline:
                os.kill(pid, signal.SIGKILL)
                self.fail(f"pid {pid} outlived run_verb")
            time.sleep(0.05)

    def test_a_child_left_behind_ends_with_the_verb(self):
        pid_file = self.stub_python(
            f'sleep 300 &\necho $! > "{self.root}/child-pid"\n')
        self.run_verb("push", expect=0)
        self.assert_gone(pid_file)

    def test_a_live_child_fails_and_a_denied_inspection_says_so(self):
        # sd:16728: a sandbox that refused the inspection read as a survivor.
        child = subprocess.Popen(["sleep", "300"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        pid_file = self.root / "child-pid"
        pid_file.write_text(str(child.pid))
        with mock.patch("os.getpgid", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(PermissionError, "denied"):
                self.assert_gone(pid_file, bound=0.1)
        self.assertIsNone(child.poll())
        with self.assertRaisesRegex(AssertionError, "outlived run_verb"):
            self.assert_gone(pid_file, bound=0.1)

    def test_a_verb_past_its_timeout_takes_its_children_with_it(self):
        pid_file = self.stub_python(
            f'sleep 300 &\necho $! > "{self.root}/child-pid"\nwait\n')
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_verb("push", expect=0, timeout=2)
        self.assert_gone(pid_file)

    def test_a_killed_child_not_yet_reaped_counts_as_gone(self):
        # Review of sd:13936: kill(pid, 0) answers for a SIGKILLed
        # process until its parent reaps it; launchd reaps an orphan
        # when it gets to it. A zombie is gone: no CPU, no work.
        child = subprocess.Popen(["sleep", "300"])
        self.addCleanup(child.wait)
        child.kill()
        pid_file = self.root / "child-pid"
        pid_file.write_text(str(child.pid))
        self.assert_gone(pid_file)
