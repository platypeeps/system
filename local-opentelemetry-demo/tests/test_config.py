"""opentelemetry-demo.sh takes its export destination and paths from config.

The script runs from a copy in a temporary folder with stub kind, kubectl and
helm on PATH, so nothing reaches a cluster and no pid or log file lands in
this checkout.
"""

import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
ENTRYPOINT = FOLDER / "opentelemetry-demo.sh"
CONFIG_VARS = ("OTLP_EXPORT_URL", "OTLP_EXPORT_AUTH", "OTLP_EXPORT_AUTH_HEADER", "AURA_CHART_DIR",
               "AURA_VALUES_FILE", "OTEL_DEMO_REPO")

HEADER_SET = "--set-string opentelemetry-collector.config.exporters.otlphttp/export.headers."

STUB = """\
#!/bin/sh
echo "$(basename "$0") $*" >> "$STUB_LOG"
case "$(basename "$0") $1 $2" in
  "kind get clusters") [ -n "$STUB_NO_CLUSTER" ] || echo otel-demo ;;
esac
exit 0
"""


def group_runs(pgid):
    """True while the process table shows a member of the group that is not a zombie."""
    table = subprocess.run(["ps", "-A", "-o", "pgid=,stat="], capture_output=True, text=True,
                           check=True).stdout
    return any(fields[0] == str(pgid) and not fields[1].startswith("Z")
               for fields in (line.split() for line in table.splitlines()) if len(fields) == 2)


def signal_group(pgid, sig):
    """Send `sig` to the group; False when no member of it can still run.

    A group of only zombies has ended, but killpg answers it with EPERM on
    macOS and with success on Linux (sd:11421), so the process table
    decides either way. An EPERM while a member still runs is raised.
    """
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return False
    except PermissionError:
        if group_runs(pgid):
            raise
        return False
    return group_runs(pgid)


class DemoConfig(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "local-opentelemetry-demo"
        self.folder.mkdir()
        shutil.copy(ENTRYPOINT, self.folder / ENTRYPOINT.name)
        shutil.copy(FOLDER / "collector-values.yaml", self.folder / "collector-values.yaml")
        shutil.copy(FOLDER / "llm_varied_wrong.py", self.folder / "llm_varied_wrong.py")
        shutil.copytree(FOLDER.parent / "lib", self.root / "lib")
        stubs = self.root / "bin"
        stubs.mkdir()
        for tool in ("kind", "kubectl", "helm"):
            (stubs / tool).write_text(STUB, encoding="utf-8")
            (stubs / tool).chmod(0o755)
        self.log = self.root / "calls.log"
        self.env = {k: v for k, v in os.environ.items() if k not in CONFIG_VARS}
        self.env.update(
            PATH=f"{stubs}:{os.environ['PATH']}",
            STUB_LOG=str(self.log),
            SYSTEM_TOOLS_CONFIG=str(self.root / "config"),
            HOME=str(self.root),
        )
        self.state = self.root / ".local/state/system/opentelemetry-demo"
        self.state.mkdir(parents=True)
        # Runs before tmp.cleanup: a forward a verb left in the background
        # must not write into the folder while it is removed (sd:11000).
        self.groups = []
        self.addCleanup(self.end_verb_groups)

    def end_verb_groups(self):
        """Kill each verb's process group and wait until it is empty."""
        for pgid in self.groups:
            if not signal_group(pgid, signal.SIGKILL):
                continue
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if not signal_group(pgid, 0):
                    break
                time.sleep(0.05)
            else:
                self.fail(f"process group {pgid} outlived SIGKILL")

    def run_verb(self, *args, expect, timeout=60):
        proc = subprocess.Popen(
            ["/bin/sh", str(self.folder / ENTRYPOINT.name), *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, env=self.env,
            start_new_session=True,
        )
        self.groups.append(proc.pid)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # The whole group: a child left in the background holds the
            # pipes, and a wait for them never ends.
            signal_group(proc.pid, signal.SIGKILL)
            out, err = proc.communicate(timeout=30)
            self.fail(f"{args} timed out: {out}{err}")
        done = subprocess.CompletedProcess(proc.args, proc.returncode, out, err)
        self.assertEqual(done.returncode, expect, done.stdout + done.stderr)
        return done

    def test_a_group_of_only_zombies_counts_as_ended(self):
        """sd:11421: under load the cleanup found a verb's group with only
        an unreaped member, and macOS answers killpg on such a group with
        EPERM, not ESRCH. Nothing in it can run, so it has ended."""
        zombie = subprocess.Popen(["/bin/sh", "-c", "exit 0"], start_new_session=True)
        self.addCleanup(zombie.wait)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not os.waitid(
                os.P_PID, zombie.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
            time.sleep(0.01)
        self.groups.append(zombie.pid)
        self.end_verb_groups()

    def test_a_zombie_only_group_has_ended_where_killpg_succeeds(self):
        """Lead review of sd:11421: Linux answers killpg on a group of only
        zombies with success, not EPERM, so a probe that trusts it never
        sees the group end. The process table decides on both systems."""
        zombie = subprocess.Popen(["/bin/sh", "-c", "exit 0"], start_new_session=True)
        self.addCleanup(zombie.wait)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not os.waitid(
                os.P_PID, zombie.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
            time.sleep(0.01)
        with mock.patch("os.killpg", return_value=None):
            self.assertFalse(signal_group(zombie.pid, 0), "a zombie-only group read as alive")
            self.assertFalse(signal_group(zombie.pid, signal.SIGKILL), "a zombie-only group read as alive")

    def test_help_exits_zero(self):
        done = self.run_verb("help", expect=0)
        self.assertIn("OTLP_EXPORT_URL", done.stdout)

    def test_status_without_the_cluster_is_nothing_to_check(self):
        # sd:3552. Convention 6: 3 when the cluster is absent, not 0.
        self.env["STUB_NO_CLUSTER"] = "1"
        done = self.run_verb("status", expect=3)
        self.assertIn("not found", done.stdout)

    def test_no_args_prints_help_and_fails(self):
        done = self.run_verb(expect=1)
        self.assertIn("opentelemetry-demo.sh", done.stderr)

    def test_upgrade_builds_the_export_secret_from_the_config_env(self):
        env_dir = self.root / "config" / "opentelemetry-demo"
        env_dir.mkdir(parents=True)
        (env_dir / ".env").write_text(
            "OTLP_EXPORT_URL=https://otlp.example.invalid/otel\n"
            "OTLP_EXPORT_AUTH='Bearer token-one'\n", encoding="utf-8")
        self.run_verb("upgrade", expect=0)
        calls = self.log.read_text(encoding="utf-8")
        self.assertIn("create secret generic otlp-export", calls)
        self.assertIn("--from-literal=url=https://otlp.example.invalid/otel", calls)
        self.assertIn("--from-literal=auth=Bearer token-one", calls)
        self.assertIn(f"-f {self.folder / 'collector-values.yaml'}", calls)
        self.assertIn("--from-literal=auth-header=Authorization", calls)
        self.assertIn(HEADER_SET + "Authorization=${env:OTLP_EXPORT_AUTH}", calls)

    def test_header_name_reaches_the_secret_and_the_helm_values(self):
        self.env.update(OTLP_EXPORT_URL="https://otlp.example.invalid/otel",
                        OTLP_EXPORT_AUTH="key-one", OTLP_EXPORT_AUTH_HEADER="apikey")
        self.run_verb("upgrade", expect=0)
        calls = self.log.read_text(encoding="utf-8")
        self.assertIn("--from-literal=auth-header=apikey", calls)
        helm = [c for c in calls.splitlines() if c.startswith("helm ") and " upgrade " in c]
        self.assertEqual(len(helm), 1, calls)
        self.assertIn(HEADER_SET + "apikey=${env:OTLP_EXPORT_AUTH}", helm[0])
        self.assertNotIn("headers.Authorization", helm[0])

    def test_values_file_hardcodes_no_auth_header(self):
        values = (FOLDER / "collector-values.yaml").read_text(encoding="utf-8")
        self.assertIn("key: auth-header", values)
        self.assertNotIn('Authorization: "${env:', values)

    def test_a_header_name_that_is_not_a_token_is_refused(self):
        self.env.update(OTLP_EXPORT_URL="https://otlp.example.invalid/otel",
                        OTLP_EXPORT_AUTH="k", OTLP_EXPORT_AUTH_HEADER="api.key")
        done = self.run_verb("upgrade", expect=1)
        self.assertIn("OTLP_EXPORT_AUTH_HEADER", done.stderr)
        self.assertNotIn("create secret", self.log.read_text(encoding="utf-8"))

    def test_missing_export_url_names_variable_and_remedies(self):
        self.env["OTLP_EXPORT_AUTH"] = "k"
        done = self.run_verb("upgrade", expect=1)
        self.assertIn("OTLP_EXPORT_URL is not set", done.stderr)
        self.assertIn("local-opentelemetry-demo/.env.example", done.stderr)
        self.assertNotIn("create secret", self.log.read_text(encoding="utf-8"))

    def test_placeholder_export_values_are_rejected(self):
        self.env.update(OTLP_EXPORT_URL="https://otlp.example.test/change-me", OTLP_EXPORT_AUTH="k")
        done = self.run_verb("upgrade", expect=1)
        self.assertIn("placeholder", done.stderr)

    def test_mcp_install_needs_the_aura_paths(self):
        self.env["OPENAI_API_KEY"] = "k"
        done = self.run_verb("mcp-install", expect=1)
        self.assertIn("AURA_CHART_DIR is not set", done.stderr)

    def spawn(self, *argv):
        proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def test_stop_spares_a_process_that_reused_the_recorded_pid(self):
        # sd:10434. A pid file outlives its forward; the pid can belong to
        # another process by the time stop runs.
        other = self.spawn("sleep", "30")
        forward = ("--context kind-otel-demo -n otel-demo port-forward "
                   "svc/frontend-proxy 8080:8080")
        (self.state / ".port-forward.pid").write_text(f"{other.pid}\n{forward}\n")
        (self.state / ".mcp-port-forward.pid").write_text(f"{other.pid}\n")
        done = self.run_verb("stop", expect=0)
        self.assertIn("frontend-proxy port-forward not running", done.stdout)
        self.assertIsNone(other.poll(), "stop signaled an unrelated process")
        self.assertFalse((self.state / ".port-forward.pid").exists())

    def sleeping_kubectl(self):
        stub = self.root / "bin" / "kubectl"
        stub.write_text(STUB.replace("exit 0", """\
case "$5" in port-forward) trap 'kill $!; exit 0' TERM; sleep 30 & wait ;; esac
exit 0"""), encoding="utf-8")
        return stub

    def assert_ends(self, pid):
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        self.fail("the forward is still running")

    def test_stop_ends_a_forward_from_a_one_line_pid_file(self):
        # Review of sd:10434: pid files written before the change hold only
        # the pid; a live forward named by one must still end.
        stub = self.sleeping_kubectl()
        forward = self.spawn("/bin/sh", str(stub), "--context", "kind-otel-demo",
                             "-n", "otel-demo", "port-forward",
                             "svc/frontend-proxy", "8080:8080")
        time.sleep(0.3)
        (self.state / ".port-forward.pid").write_text(f"{forward.pid}\n")
        done = self.run_verb("stop", expect=0)
        self.assertIn("frontend-proxy port-forward stopped", done.stdout)
        forward.wait(timeout=5)  # the test is its parent: reap, then it is gone

    def test_start_replaces_a_forward_from_a_one_line_pid_file(self):
        # A missed old forward would keep the port, and its replacement
        # could not bind.
        stub = self.sleeping_kubectl()
        old = self.spawn("/bin/sh", str(stub), "--context", "kind-otel-demo",
                         "-n", "default", "port-forward",
                         "svc/prometheus-mcp-server", "18081:8080")
        time.sleep(0.3)
        (self.state / ".mcp-port-forward.pid").write_text(f"{old.pid}\n")
        self.env.update(OTLP_EXPORT_URL="https://otlp.example.invalid/otel",
                        OTLP_EXPORT_AUTH="k")
        self.run_verb("start", expect=0)
        old.wait(timeout=5)
        self.run_verb("stop", expect=0)

    def test_cleanup_ends_a_forward_start_left_running(self):
        # sd:11000: start returns with its forwards in the background; a
        # slow one wrote into the folder while cleanup removed it.
        # The mark lives outside the cleanup stack that doCleanups empties.
        outside = Path(tempfile.mkdtemp())
        try:
            self.start_then_clean_up(outside / "late-write")
        finally:
            shutil.rmtree(outside)

    def start_then_clean_up(self, mark):
        stub = self.root / "bin" / "kubectl"
        stub.write_text(STUB.replace("exit 0", """\
case "$5" in port-forward) sleep 1; touch "$STUB_MARK" ;; esac
exit 0"""), encoding="utf-8")
        self.env.update(STUB_MARK=str(mark),
                        OTLP_EXPORT_URL="https://otlp.example.invalid/otel",
                        OTLP_EXPORT_AUTH="k")
        self.run_verb("start", expect=0)
        self.doCleanups()
        time.sleep(2)
        self.assertFalse(mark.exists(), "a forward outlived the test")

    def test_a_verb_that_times_out_fails_and_does_not_hang(self):
        # Review of sd:11000: the timeout killed only the verb's shell;
        # a background child kept the pipes open, so the wait hung.
        stub = self.root / "bin" / "kind"
        stub.write_text("#!/bin/sh\nsleep 30 &\nsleep 30\n", encoding="utf-8")
        started = time.monotonic()
        with self.assertRaises(AssertionError) as caught:
            self.run_verb("status", expect=3, timeout=1)
        self.assertIn("timed out", str(caught.exception))
        self.assertLess(time.monotonic() - started, 15)

    def test_stop_ends_the_forward_it_started(self):
        self.sleeping_kubectl()
        self.env.update(OTLP_EXPORT_URL="https://otlp.example.invalid/otel",
                        OTLP_EXPORT_AUTH="k")
        self.run_verb("start", expect=0)
        pid = int((self.state / ".port-forward.pid").read_text().split()[0])
        os.kill(pid, 0)
        done = self.run_verb("stop", expect=0)
        self.assertIn("frontend-proxy port-forward stopped", done.stdout)
        self.assert_ends(pid)

    def context_stubs(self, current="operator-ctx"):
        """Stubs that keep a current context the way a kubeconfig does.

        kind create cluster makes its context current, as the real one does.
        STUB_FAIL names one tool that exits 1 on its cluster call.
        """
        self.ctx = self.root / "current-context"
        self.ctx.write_text(current, encoding="utf-8")
        body = """#!/bin/sh
echo "$(basename "$0") $*" >> "$STUB_LOG"
case "$(basename "$0") $*" in
  "kind get clusters") [ -n "$STUB_NO_CLUSTER" ] || echo otel-demo ;;
  "kind create cluster"*) printf kind-otel-demo > "$STUB_CTX" ;;
  "kubectl config current-context")
    [ -s "$STUB_CTX" ] || exit 1; cat "$STUB_CTX"; echo ;;
  "kubectl config use-context "*) printf %s "$3" > "$STUB_CTX" ;;
  "kubectl config unset current-context") : > "$STUB_CTX" ;;
  "kubectl config "*) ;;
  "helm repo "*) ;;
  *) [ "$STUB_FAIL" = "$(basename "$0")" ] && exit 1 ;;
esac
exit 0
"""
        for tool in ("kind", "kubectl", "helm"):
            (self.root / "bin" / tool).write_text(body, encoding="utf-8")
        self.env.update(STUB_CTX=str(self.ctx),
                        OTLP_EXPORT_URL="https://otlp.example.invalid/otel",
                        OTLP_EXPORT_AUTH="k", OPENAI_API_KEY="k",
                        AURA_CHART_DIR=str(self.root),
                        AURA_VALUES_FILE=str(self.root / "values.yaml"))

    def assert_demo_targeted(self):
        for line in self.log.read_text(encoding="utf-8").splitlines():
            tool, _, rest = line.partition(" ")
            if tool == "kind" or rest.startswith(("config ", "repo ")):
                continue
            flag = "--kube-context" if tool == "helm" else "--context"
            self.assertIn(f"{flag} kind-otel-demo", line)

    def test_verbs_keep_the_operators_context(self):
        # sd:10436: start, upgrade and mcp-install ran use-context first,
        # so a failed helm call left the operator on the demo cluster.
        cases = (("start", "", 0, True), ("start", "helm", 1, True),
                 ("start", "", 0, False), ("upgrade", "", 0, False),
                 ("upgrade", "helm", 1, False), ("mcp-install", "", 0, False),
                 ("mcp-install", "helm", 1, False))
        for verb, fail, rc, fresh in cases:
            with self.subTest(verb=verb, fail=fail, fresh=fresh):
                self.context_stubs()
                self.log.unlink(missing_ok=True)
                self.env["STUB_FAIL"] = fail
                self.env["STUB_NO_CLUSTER"] = "1" if fresh else ""
                self.run_verb(verb, expect=rc)
                self.run_verb("stop", expect=0)
                self.assertEqual(self.ctx.read_text(encoding="utf-8"),
                                 "operator-ctx")
                self.assert_demo_targeted()

    def test_start_on_a_kubeconfig_with_no_current_context(self):
        self.context_stubs(current="")
        self.env["STUB_NO_CLUSTER"] = "1"
        self.run_verb("start", expect=0)
        self.assertEqual(self.ctx.read_text(encoding="utf-8"), "")

    def test_failed_cluster_create_keeps_the_operators_context(self):
        self.context_stubs()
        self.env.update(STUB_NO_CLUSTER="1", STUB_FAIL="kind")
        (self.root / "bin" / "kind").write_text(
            '#!/bin/sh\ncase "$*" in "create cluster"*)\n'
            '  printf kind-otel-demo > "$STUB_CTX"; exit 1 ;; esac\n',
            encoding="utf-8")
        self.run_verb("start", expect=1)
        self.assertEqual(self.ctx.read_text(encoding="utf-8"), "operator-ctx")

    def test_repo_start_needs_the_demo_checkout(self):
        done = self.run_verb("repo-start", expect=1)
        self.assertIn("OTEL_DEMO_REPO is not set", done.stderr)

    def test_repo_start_keeps_a_failed_start_and_its_output(self):
        # sd:10435: the tee pipe returned 0 when make failed.
        repo = self.root / "demo"
        repo.mkdir()
        make = self.root / "bin" / "make"
        make.write_text('#!/bin/sh\necho "make-output $*"\n'
                        'exit "${STUB_RC:-0}"\n', encoding="utf-8")
        make.chmod(0o755)
        self.env["OTEL_DEMO_REPO"] = str(repo)
        for rc in (17, 0):
            with self.subTest(rc=rc):
                self.env["STUB_RC"] = str(rc)
                done = self.run_verb("repo-start", expect=rc)
                self.assertIn("make-output start", done.stdout)
                out = self.state / "opentelemetry-demo-output.txt"
                self.assertIn("make-output start",
                              out.read_text(encoding="utf-8"))

    def test_a_run_writes_nothing_beside_the_script(self):
        # sd:16433: the nightly health check reported each file left here.
        before = sorted(p.name for p in self.folder.iterdir())
        self.state.rmdir()
        self.env.update(OTLP_EXPORT_URL="https://otlp.example.invalid/otel",
                        OTLP_EXPORT_AUTH="k")
        self.run_verb("start", expect=0)
        self.assertTrue((self.state / "port-forward.log").exists())
        self.run_verb("stop", expect=0)
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()), before)


if __name__ == "__main__":
    unittest.main()
