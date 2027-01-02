"""Regression tests for cron-jobs.sh.

Each case runs a throwaway copy of the script against a job file of its own,
with HOME pointed at an empty directory (so no `~/.config/shell/env.sh` is
sourced), CLAUDE_BIN pointed at a fake that records what it was handed, and
SD_REPORT_BIN pointed at `true` so no run report reaches the real database.
`cmd_exec` is what launchd invokes, so it is what these exercise -- through
`exec`, the way the plist does.

REGRESSION means the case fails against the code from before its fix, which
is checkable with CRON_JOBS_TEST_SCRIPT and is the only thing that makes such
a test evidence:

    CRON_JOBS_TEST_SCRIPT=$(git show aa5153e:local-cron-jobs/cron-jobs.sh ...)

PIN means it records a decision that was deliberate and could be undone by
accident; a PIN passing against old code is expected, not a defect.
"""

import fcntl
import json
import os
import pathlib
import plistlib
import pty
import re
import shutil
import threading
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

FOLDER = pathlib.Path(__file__).resolve().parent.parent

# The launchd label prefix the script uses when SYSTEM_TOOLS_LABEL_PREFIX is
# unset, which is every run in this suite unless a test sets it.
LABEL_PREFIX = "local.system-tools"
# A case arm for cron labels in health-check.sh, whatever spells the prefix: a
# literal (`local.system-tools.cron.*)`) or an expansion
# (`"$LABEL_PREFIX".cron.*)`). The _EOL form is the arm that ends its line.
CRON_LABEL_ARM = re.compile(r"[^\s(]*\.cron\.\*\)")
CRON_LABEL_ARM_EOL = re.compile(r"[^\s(]*\.cron\.\*\)\n")
SCRIPT = pathlib.Path(os.environ.get("CRON_JOBS_TEST_SCRIPT") or FOLDER / "cron-jobs.sh")
LIB_CONFIG = FOLDER.parent / "lib" / "config.sh"
LIB_BOUNDED = FOLDER.parent / "lib" / "bounded.sh"
LIB_QUARANTINE = FOLDER.parent / "lib" / "claude_quarantine.sh"
LIB_MOVE = FOLDER.parent / "lib" / "runtime_move.py"
LIB_PATHS = FOLDER.parent / "lib" / "program_paths.py"
MIRROR_SYNC_DIR = FOLDER.parent / "local-mirror-sync"

# The fake agent: one file for argv and one for the environment it was
# started with, NUL-separated so a value holding a newline cannot split. It
# writes the file `--debug-file` names, as the real binary does, and exits
# with FAKE_CLAUDE_EXIT (0 when unset), so a failing run can be staged.
# FAKE_CLAUDE_SAY, when set, is its reply on stdout; FAKE_CLAUDE_RUN, when
# set, is a command it runs after that.
FAKE_CLAUDE = """#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_CLAUDE_LOG.argv"
[ -z "$FAKE_CLAUDE_SAY" ] || printf '%s\\n' "$FAKE_CLAUDE_SAY"
[ -z "$FAKE_CLAUDE_RUN" ] || eval "$FAKE_CLAUDE_RUN"
env -0 > "$FAKE_CLAUDE_LOG.env"
while [ $# -gt 0 ]; do
  [ "$1" != "--debug-file" ] || echo "fake trace" > "$2"
  shift
done
exit "${FAKE_CLAUDE_EXIT:-0}"
"""


class Fixture:
    """A disposable copy of cron-jobs.sh with its own config dir, logs/ and HOME.

    The script resolves logs relative to wherever it sits and sources
    ../lib/config.sh, so the copy is laid out the way the tree is. Jobs live
    in <config>/cron-jobs/jobs, with SYSTEM_TOOLS_CONFIG pointed at a
    directory of this fixture's own, never the real ~/.config.
    """

    def __init__(self, script=SCRIPT):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="cron-jobs-test."))
        self.folder = self.tmp / "local-cron-jobs"
        self.folder.mkdir()
        (self.folder / "logs").mkdir()
        (self.folder / "logs" / ".gitkeep").write_text("")
        shutil.copy(script, self.folder / "cron-jobs.sh")
        # The steps two example jobs call (sd:13704).
        shutil.copy(FOLDER / "sd_steps.py", self.folder / "sd_steps.py")
        shutil.copy(FOLDER / "mcp_servers.py", self.folder / "mcp_servers.py")
        shutil.copy(FOLDER / "last_error.py", self.folder / "last_error.py")
        if (FOLDER / "folder_ready.py").exists():
            shutil.copy(FOLDER / "folder_ready.py", self.folder / "folder_ready.py")
        (self.tmp / "lib").mkdir()
        shutil.copy(LIB_CONFIG, self.tmp / "lib" / "config.sh")
        shutil.copy(LIB_BOUNDED, self.tmp / "lib" / "bounded.sh")
        shutil.copy(LIB_QUARANTINE, self.tmp / "lib" / "claude_quarantine.sh")
        if LIB_MOVE.exists():
            shutil.copy(LIB_MOVE, self.tmp / "lib" / "runtime_move.py")
        if LIB_PATHS.exists():
            shutil.copy(LIB_PATHS, self.tmp / "lib" / "program_paths.py")
        if (FOLDER / "logs_move.py").exists():
            shutil.copy(FOLDER / "logs_move.py", self.folder / "logs_move.py")
        # The backup jobs run these tracked scripts beside them (sd:13528).
        (self.tmp / "local-mirror-sync").mkdir()
        for name in ("sd-backup-publish.sh", "snapshot-copy.sh", "snapshot_manifest.py",
                     "system-config-backup.sh"):
            shutil.copy(MIRROR_SYNC_DIR / name, self.tmp / "local-mirror-sync" / name)
        self.config = self.tmp / "config"
        self.conf_dir = self.config / "cron-jobs"
        self.jobs = self.conf_dir / "jobs"
        self.jobs.mkdir(parents=True)
        # HOME holds the checkout, as on a real machine: cron-jobs.sh moves
        # a checkout's logs only to a HOME that owns it (sd:13544 review).
        self.home = self.tmp
        # The folder runs log in (LOG_DIR); the checkout's logs/ keeps only
        # its tracked .gitkeep once the move ran (sd:13544).
        self.logs = self.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        self.logs.mkdir(parents=True, exist_ok=True)
        # `install` builds the job launcher when it is missing (sd:6456);
        # a stub here keeps every other install test off the compiler.
        launcher = self.home / ".local" / "libexec" / "system-tools" / "job-launch"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/bin/sh\nexec \"$@\"\n")
        launcher.chmod(0o755)
        self.claude = self.tmp / "claude"
        self.claude.write_text(FAKE_CLAUDE)
        self.claude.chmod(self.claude.stat().st_mode | stat.S_IXUSR)
        self.claude_log = self.tmp / "claude-call"
        # `notify_failure` called bare `osascript` until sd:3454, so every
        # staged failure posted a real desktop notification: the suite fired 9
        # of them at the user per run, measured with a recording stub on PATH.
        # It stays, so a banner that comes back is caught, not shown. The stub
        # goes on the fixture rather than beside `launchctl` in `stub_bin`,
        # because the two PATHs the runs use are built in two places --
        # `exec_job` below and `stub_env` -- and only the second one consults
        # `stub_bin`. Four of the nine came through the first. It records
        # what it was handed, so a test can assert the call landed here and
        # the stub cannot go stale unnoticed.
        self.osascript_log = self.tmp / "osascript-calls.txt"
        self.quiet = self.tmp / "quiet-bin"
        self.quiet.mkdir()
        osascript = self.quiet / "osascript"
        osascript.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$@\" >> '{self.osascript_log}'\n"
            "exit 0\n")
        osascript.chmod(osascript.stat().st_mode | stat.S_IXUSR)
        # The machine's name is the fixture's, never the real one (sd:11317).
        hostname = self.quiet / "hostname"
        hostname.write_text('#!/bin/sh\n[ "$1" = -s ] && echo Fixture-Host || echo Fixture-Host.example.test\n')
        hostname.chmod(0o755)
        # machine-health-hourly runs `tailscale status`, and `up` when it
        # reads stopped: the machine's own tailscale is never reached
        # (sd:13060). This one records its arguments and says nothing.
        self.tailscale_log = self.tmp / "tailscale-calls.txt"
        tailscale = self.quiet / "tailscale"
        tailscale.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{self.tailscale_log}'\n")
        tailscale.chmod(0o755)

    def destroy(self):
        # sd:813. Removing the directory does not release a process blocked
        # opening one of its FIFOs, and nothing else ever will. A timeout in
        # exec_job kills only the shell it started, so every failing run of
        # HandRunMirrorTest's lost-EOF case left its fake tee's two processes
        # running for good. Whatever this fixture started is killed here, and
        # the test that left it fails, whether it passed or not.
        try:
            survivors = self.kill_survivors()
        finally:
            shutil.rmtree(self.tmp, ignore_errors=True)
        if survivors:
            raise AssertionError(
                "processes started from this fixture outlived the test and were killed:\n"
                + "\n".join(f"{pid} {command}" for pid, command in survivors))

    def processes(self):
        """(pid, command) of every process whose command line names this fixture's directory.

        That is how a leftover is told from anything else on the machine: the
        directory is mkdtemp's, so no process started elsewhere names it, and
        it is matched with its trailing slash, so a sibling whose name merely
        begins with it is not taken. A process whose command line does not
        name the directory is not found.
        """
        roots = {f"{self.tmp}/", f"{os.path.realpath(self.tmp)}/"}
        listing = subprocess.run(["ps", "-axww", "-o", "pid=,command="],
                                 capture_output=True, text=True, check=True).stdout
        found = []
        for line in listing.splitlines():
            pid, _, command = line.strip().partition(" ")
            if any(root in command for root in roots):
                found.append((int(pid), command))
        return found

    def kill_survivors(self, grace=5.0):
        """SIGKILL, by pid, each process `processes` finds, until it finds none.

        Listed again after every round, because a process can start another
        between a listing and its kill: the fake tee forks the reader that
        blocks, and a single listing missed that child in a run at sd:813.
        Returns every process it killed.
        """
        killed = {}
        deadline = time.monotonic() + grace
        while left := self.processes():
            if time.monotonic() > deadline:
                raise AssertionError(f"fixture processes still running {grace} s after SIGKILL: {left}")
            for pid, command in left:
                killed.setdefault(pid, command)
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            time.sleep(0.05)
        return list(killed.items())

    def path(self, *front):
        """A PATH with `front` first, this fixture's quiet stubs next, and the
        machine's own PATH last. Every run started from this fixture goes
        through here, so nothing reaches the real `osascript`."""
        return ":".join([*(str(item) for item in front), str(self.quiet),
                         os.environ.get("PATH", "/usr/bin:/bin")])

    def notifications(self):
        """The `display notification` calls this fixture's runs made."""
        if not self.osascript_log.exists():
            return []
        return [line for line in self.osascript_log.read_text().splitlines()
                if "display notification" in line]

    def write_job(self, name, text):
        (self.jobs / f"{name}.job").write_text(text)

    def exec_job(self, name, extra_env=None, timeout=60):
        env = {
            "PATH": self.path(),
            "HOME": str(self.home),
            "SYSTEM_TOOLS_CONFIG": str(self.config),
            "CLAUDE_BIN": str(self.claude),
            "FAKE_CLAUDE_LOG": str(self.claude_log),
            # `true reports ingest ...` exits 0 and records nothing; without
            # this a real `sd` on PATH would file the run in the shared db.
            "SD_REPORT_BIN": "/usr/bin/true",
        }
        env.update(extra_env or {})
        try:
            return subprocess.run(
                ["sh", str(self.folder / "cron-jobs.sh"), "exec", name],
                env=env, capture_output=True, text=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            # A bare TimeoutExpired is what CI showed for sd:773, and it said
            # nothing about where the run stood. Its partial output does.
            def text(raw):
                return raw.decode(errors="replace") if isinstance(raw, bytes) else raw
            raise AssertionError(
                f"cron-jobs.sh exec {name} did not finish in {timeout}s\n"
                f"stdout so far: {text(exc.stdout)!r}\nstderr so far: {text(exc.stderr)!r}"
            ) from None

    def claude_env(self):
        raw = (self.tmp / "claude-call.env").read_bytes().decode()
        return dict(item.split("=", 1) for item in raw.split("\0") if "=" in item)

    def claude_argv(self):
        return (self.tmp / "claude-call.argv").read_text().splitlines()

    def claude_was_called(self):
        return (self.tmp / "claude-call.argv").exists()


PROMPT_JOB = 'JOB_SCHEDULE="0 3 * * *"\nJOB_PROMPT="/sd-digest nightly"\n'

# A workload that SIGKILLs the runner, the shell `cron-jobs.sh exec` is. Not
# `$PPID`: the workload's parent is the perl that enforces JOB_TIMEOUT, and the
# runner is that perl's parent (sd:2018).
KILL_THE_RUNNER = "kill -9 $(ps -o ppid= -p $PPID)"
# The same, with the TERM launchd sends a job at shutdown (sd:7105).
TERM_THE_RUNNER = "kill -TERM $(ps -o ppid= -p $PPID)"


class PromptJobEnvironmentTest(unittest.TestCase):
    """The environment a prompt job's `claude -p` is started with."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)

    def test_prompt_job_disables_handoff_restore(self):
        # REGRESSION. The pack's SessionStart hook (bin/sd-handoff-restore)
        # restores a pending handoff packet into any session that starts in
        # the repository unless SD_HANDOFF_RESTORE=0 is in its environment,
        # and its SKILL.md has said all along that cron-jobs.sh exports that
        # for every unattended -p job. Nothing here did, so an overnight job
        # standing in a repository with a packet consumed it.
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.fx.claude_env().get("SD_HANDOFF_RESTORE"), "0")
        self.assertEqual(self.fx.claude_argv()[:2], ["-p", "/sd-digest nightly"])

    def test_prompt_job_overrides_an_inherited_value(self):
        # REGRESSION. launchd's environment is the plist's, but a hand `run`
        # inherits the operator's shell; a stray value there must not reach
        # the job either.
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly", {"SD_HANDOFF_RESTORE": "1"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.fx.claude_env().get("SD_HANDOFF_RESTORE"), "0")

    def test_prompt_job_waits_for_its_background_work(self):
        # REGRESSION sd:13176. claude -p stops background agents 10 m after
        # the last turn, and dependabot-daily lost its RESULT line while a
        # repository agent's prepare still ran. JOB_TIMEOUT bounds the run,
        # so the job lifts claude's own ceiling, an inherited value too.
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job(
            "nightly", {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "600000"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.fx.claude_env().get("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"), "0")

    def test_prompt_job_leaves_the_tool_shell_alone(self):
        # sd:6466. job-launch is charged for the whole job, whatever shell
        # claude's Bash tool runs, so the job sets none.
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("CLAUDE_CODE_SHELL", self.fx.claude_env())

    def test_env_sh_custom_token_reaches_claude_as_claude_code_oauth_token(self):
        # sd:5791. env.sh exports the setup token as
        # CUSTOM_CLAUDE_CODE_OAUTH_TOKEN, so a day-to-day claude keeps its
        # own login; lib/config.sh's st_shell_env maps it for the job.
        env_sh = self.fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text("export CUSTOM_CLAUDE_CODE_OAUTH_TOKEN=tok-custom\n")
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.fx.claude_env().get("CLAUDE_CODE_OAUTH_TOKEN"), "tok-custom")
        self.assertNotIn("tok-custom", result.stdout + result.stderr)

    def test_command_job_is_not_touched(self):
        # PIN. The variable is set on the agent call, not exported for the
        # run: a JOB_COMMAND job never starts claude here and inherits
        # nothing from this.
        marker = self.fx.tmp / "command-env"
        self.fx.write_job(
            "plain",
            f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="env > {marker}"\n',
        )
        result = self.fx.exec_job("plain")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SD_HANDOFF_RESTORE=", marker.read_text())
        self.assertNotIn("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=",
                         marker.read_text())
        self.assertFalse(self.fx.claude_was_called())


class JobClaudeArgsTest(unittest.TestCase):
    """JOB_CLAUDE_ARGS reads as shell words (sd:14587)."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)

    def said(self, result):
        log = self.fx.logs / "nightly.log"
        return result.stderr + (log.read_text() if log.exists() else "")

    def args_job(self, args):
        return PROMPT_JOB + f"JOB_CLAUDE_ARGS='{args}'\n"

    def test_a_quoted_path_with_spaces_reaches_claude_as_one_argument(self):
        # REGRESSION. The bare $JOB_CLAUDE_ARGS split a vault path on its
        # spaces, so no job could --add-dir it.
        folder = self.fx.tmp / "My Vault" / "Tasks"
        folder.mkdir(parents=True)
        self.fx.write_job("nightly", self.args_job(
            f'--add-dir "{folder}" --add-dir {self.fx.tmp}'))
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.fx.claude_argv()
        self.assertEqual(argv[-4:], ["--add-dir", str(folder),
                                     "--add-dir", str(self.fx.tmp)])

    def test_odd_folder_names_stay_one_argument(self):
        for name in ("Café  Notes", "tab\there", "x " * 100, "-dash"):
            with self.subTest(name=name):
                folder = self.fx.tmp / name
                folder.mkdir(exist_ok=True)
                self.fx.write_job("nightly", self.args_job(f'--add-dir "{folder}"'))
                result = self.fx.exec_job("nightly")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.fx.claude_argv()[-2:], ["--add-dir", str(folder)])

    def test_an_empty_value_adds_no_argument(self):
        self.fx.write_job("nightly", PROMPT_JOB + 'JOB_CLAUDE_ARGS=""\n')
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.fx.claude_argv()
        self.assertEqual(argv[-2], "--debug-file", argv)

    def test_a_glob_for_a_space_still_matches(self):
        # PIN. Jobs written before the fix stand in for a space with `?`.
        folder = self.fx.tmp / "My Vault"
        folder.mkdir()
        self.fx.write_job("nightly", self.args_job(
            f"--add-dir {self.fx.tmp}/My?Vault"))
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.fx.claude_argv()[-2:], ["--add-dir", str(folder)])

    def test_a_newline_separates_words_as_before(self):
        self.fx.write_job("nightly", PROMPT_JOB
                          + 'JOB_CLAUDE_ARGS="--model\nsonnet"\n')
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.fx.claude_argv()[-2:], ["--model", "sonnet"])

    def test_an_unclosed_quote_is_refused_before_claude_starts(self):
        self.fx.write_job("nightly", self.args_job('--add-dir "/a b'))
        result = self.fx.exec_job("nightly")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unclosed quote", self.said(result))
        self.assertFalse(self.fx.claude_was_called())

    def test_a_command_in_the_value_is_refused_not_run(self):
        marker = self.fx.tmp / "ran"
        for args in (f"--model x; touch {marker}", f"$(touch {marker})",
                     f"`touch {marker}`", f"--model x | touch {marker}"):
            with self.subTest(args=args):
                self.fx.write_job("nightly", self.args_job(args))
                result = self.fx.exec_job("nightly")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("JOB_CLAUDE_ARGS", self.said(result))
                self.assertFalse(marker.exists())
                self.assertFalse(self.fx.claude_was_called())


class JobTelemetryTagTest(unittest.TestCase):
    """Each run tags its OTel resource with sd.job (sd:6944).

    claude reads OTEL_RESOURCE_ATTRIBUTES from settings.json's env, which
    beats the process environment, so a prompt job passes the tagged value
    through --settings; a command job gets it in its environment.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)

    def settings_env(self, env):
        path = self.fx.home / ".claude" / "settings.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"env": env}))

    def test_a_prompt_job_hands_claude_the_tagged_attributes(self):
        self.settings_env({"OTEL_RESOURCE_ATTRIBUTES": "service.namespace=sd-workflow,host.name=hub"})
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.fx.claude_argv()
        self.assertIn("--settings", argv, argv)
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]),
                         {"env": {"OTEL_RESOURCE_ATTRIBUTES":
                                  "service.namespace=sd-workflow,host.name=hub,sd.job=nightly"}})

    def test_without_the_telemetry_block_claude_gets_no_settings_flag(self):
        self.settings_env({"DISABLE_AUTOUPDATER": "1"})
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--settings", self.fx.claude_argv())

    def test_a_command_job_gets_the_tag_in_its_environment(self):
        marker = self.fx.tmp / "command-env"
        self.fx.write_job("plain", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="env > {marker}"\n')
        result = self.fx.exec_job("plain", {"OTEL_RESOURCE_ATTRIBUTES": "host.name=hub"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OTEL_RESOURCE_ATTRIBUTES=host.name=hub,sd.job=plain\n", marker.read_text())


class PromptJobPermissionsTest(unittest.TestCase):
    """JOB_ALLOWED_TOOLS: a prompt job gets only the tools it names (sd:13576)."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)

    def flag(self, argv, name):
        self.assertIn(name, argv, argv)
        return argv[argv.index(name) + 1]

    def test_an_allowlisted_job_runs_under_dont_ask(self):
        rules = "Read Grep Bash(gh pr view:*) Bash(sd-ship:*),Agent"
        self.fx.write_job("nightly", PROMPT_JOB + f'JOB_ALLOWED_TOOLS="{rules}"\n'
                          'JOB_DISALLOWED_TOOLS="Write Edit"\n')
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.fx.claude_argv()
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertEqual(self.flag(argv, "--permission-mode"), "dontAsk")
        self.assertEqual(self.flag(argv, "--allowedTools"), rules)
        self.assertEqual(self.flag(argv, "--disallowedTools"), "Write Edit")
        self.assertEqual(self.flag(argv, "--tools"), "Agent,Bash,Grep,Read")
        self.assertIn("--restricted", argv)
        self.assertIn("--strict-mcp-config", argv)

    def test_an_allowlisted_result_job_runs_under_dont_ask(self):
        self.fx.write_job("nightly", PROMPT_JOB + 'JOB_ALLOWED_TOOLS="Read"\n'
                          'JOB_RESULT_OK="^RESULT: ok$"\n')
        result = self.fx.exec_job("nightly", {"FAKE_CLAUDE_SAY": "RESULT: ok"})
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.fx.claude_argv()
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertEqual(self.flag(argv, "--permission-mode"), "dontAsk")

    def test_a_legacy_job_keeps_its_skip_and_says_so(self):
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.fx.claude_argv()
        self.assertIn("--dangerously-skip-permissions", argv)
        self.assertNotIn("--permission-mode", argv)
        log = (self.fx.logs / "nightly.log").read_text()
        self.assertIn("permissions: unrestricted", log)

    def test_both_declarations_are_refused(self):
        self.fx.write_job("nightly", PROMPT_JOB + 'JOB_ALLOWED_TOOLS="Read"\nJOB_UNRESTRICTED=1\n')
        result = self.fx.exec_job("nightly")
        self.assertNotEqual(result.returncode, 0)
        log = (self.fx.logs / "nightly.log").read_text()
        self.assertIn("pick one", result.stderr + log)
        self.assertFalse(self.fx.claude_was_called())

    def test_a_skill_rule_is_refused(self):
        # sd:14085: --restricted loads no skills, so a Skill(...) rule can
        # never match; cfp-watch ran 2 minutes and failed on the missing
        # skill. Refuse it before claude starts, naming the rule.
        for rules in ("Read Skill(watch-list) Grep", "Skill", "Read,Skill(x)"):
            with self.subTest(rules=rules):
                self.fx.write_job("nightly", PROMPT_JOB + f'JOB_ALLOWED_TOOLS="{rules}"\n')
                result = self.fx.exec_job("nightly")
                self.assertNotEqual(result.returncode, 0)
                log = (self.fx.logs / "nightly.log").read_text()
                self.assertIn("loads no skills", result.stderr + log)
                self.assertFalse(self.fx.claude_was_called())

    def test_every_rule_shape_gives_its_tool_name(self):
        # sd:14085 review: the tool list reads Skill-free shapes alike: a
        # quoted Bash prefix, an MCP tool name, Write/Edit paths, and a
        # parenthesis inside a quoted prefix.
        rules = ('Read mcp__srv__tool Bash(python3 "x y.py":*) Write(/tmp/a b) '
                 'Edit(docs/*),Bash(grep -E "(a|b)":*)')
        self.fx.write_job("nightly", PROMPT_JOB + f"JOB_ALLOWED_TOOLS='{rules}'\n")
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.fx.claude_argv()
        # sd:14045: --tools names built-in tools only; an mcp__ rule stays
        # in --allowedTools alone.
        self.assertEqual(self.flag(argv, "--tools"), "Bash,Edit,Read,Write")
        self.assertEqual(self.flag(argv, "--allowedTools"), rules)

    def test_an_unreadable_rule_list_is_refused_by_name(self):
        for rules in ('Read Bash(gh pr view:*', 'Read Bash(echo "x:*)', 'Read )'):
            with self.subTest(rules=rules):
                self.fx.write_job("nightly", PROMPT_JOB + f"JOB_ALLOWED_TOOLS='{rules}'\n")
                result = self.fx.exec_job("nightly")
                self.assertNotEqual(result.returncode, 0)
                log = (self.fx.logs / "nightly.log").read_text()
                self.assertIn("JOB_ALLOWED_TOOLS cannot be read", result.stderr + log)
                self.assertFalse(self.fx.claude_was_called())

    def test_a_tool_named_like_skill_is_not_refused(self):
        self.fx.write_job("nightly", PROMPT_JOB + 'JOB_ALLOWED_TOOLS="Read Bash(sd skill list:*)"\n')
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)

    # sd:14045: an allowlisted job names the MCP servers it may load in
    # JOB_MCP_SERVERS; each needs an mcp__<server> rule in JOB_ALLOWED_TOOLS.
    SERVERS = {"alpha": {"command": "alpha-mcp", "args": ["--stdio"]},
               "beta": {"type": "http", "url": "https://beta.example.test/mcp"}}

    def mcp_job(self, servers, rules="Read mcp__alpha__search"):
        (self.fx.home / ".claude.json").write_text(json.dumps({"mcpServers": self.SERVERS}))
        allowed = f'JOB_ALLOWED_TOOLS="{rules}"\n' if rules else ""
        self.fx.write_job("nightly", PROMPT_JOB + allowed + f'JOB_MCP_SERVERS="{servers}"\n')
        return self.fx.exec_job("nightly")

    def assert_refused(self, result, server):
        self.assertNotEqual(result.returncode, 0)
        lines = [line for line in (result.stdout + result.stderr).splitlines()
                 if "nightly" in line and server in line and "JOB_MCP_SERVERS" in line]
        self.assertEqual(len(lines), 1, result.stdout + result.stderr)
        self.assertFalse(self.fx.claude_was_called())
        # Review of sd:14045: a refusal before claude starts touched no
        # data, so it grades its data safe and sends no at-risk push.
        log = (self.fx.logs / "nightly.log").read_text()
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: JOB_MCP_SERVERS", log)
        self.assertNotIn("at-risk push", result.stdout + result.stderr + log)

    def test_an_allowlisted_job_loads_exactly_its_named_server(self):
        result = self.mcp_job("alpha")
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.fx.claude_argv()
        self.assertIn("--strict-mcp-config", argv)
        config = json.loads(pathlib.Path(self.flag(argv, "--mcp-config")).read_text())
        self.assertEqual(config, {"mcpServers": {"alpha": self.SERVERS["alpha"]}})
        self.assertEqual(self.flag(argv, "--tools"), "Read")
        self.assertEqual(self.flag(argv, "--allowedTools"), "Read mcp__alpha__search")

    def test_a_server_outside_the_allowlist_is_refused(self):
        self.assert_refused(self.mcp_job("alpha beta"), "beta")

    def test_a_job_without_an_allowlist_naming_a_server_is_refused(self):
        self.assert_refused(self.mcp_job("alpha", rules=""), "alpha")

    def test_a_server_with_no_definition_is_refused(self):
        self.assert_refused(self.mcp_job("gamma", rules="Read mcp__gamma"), "gamma")

    def test_a_config_file_that_cannot_be_written_is_refused(self):
        # Class pass on sd:14045: every way the check step fails ends in
        # one line naming the job and the server, graded data safe.
        state = self.fx.home / ".local/state/cron-jobs"
        (state / "nightly.mcp.json").mkdir(parents=True)
        result = self.mcp_job("alpha")
        self.assert_refused(result, "alpha")
        self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_a_claude_json_that_does_not_parse_defines_no_server(self):
        result_ok = self.mcp_job("alpha")
        self.assertEqual(result_ok.returncode, 0, result_ok.stderr)
        (self.fx.tmp / "claude-call.argv").unlink()
        self.fx.write_job("nightly", PROMPT_JOB + 'JOB_ALLOWED_TOOLS="Read mcp__alpha"\n'
                          'JOB_MCP_SERVERS="alpha"\n')
        (self.fx.home / ".claude.json").write_text('{"mcpServers": ["alpha"]')
        self.assert_refused(self.fx.exec_job("nightly"), "alpha")

    def test_a_server_name_matches_its_rule_exactly(self):
        self.assert_refused(self.mcp_job("alp", rules="Read mcp__alpha__search"), "alp")

    def test_a_temp_file_an_interrupted_run_left_is_replaced(self):
        # Class pass on sd:14045: a run killed between the write and the
        # rename leaves nightly.mcp.json.tmp; the next run replaces it.
        state = self.fx.home / ".local/state/cron-jobs"
        state.mkdir(parents=True)
        (state / "nightly.mcp.json.tmp").write_text('{"mcpServers": {"stale": {}}' + " " * 4096)
        result = self.mcp_job("alpha")
        self.assertEqual(result.returncode, 0, result.stderr)
        written = json.loads((state / "nightly.mcp.json").read_text())
        self.assertEqual(list(written["mcpServers"]), ["alpha"])
        self.assertFalse((state / "nightly.mcp.json.tmp").exists())

    def test_a_name_that_is_no_server_name_is_refused(self):
        # Class pass on sd:14045: the refusal names the server as the job
        # file wrote it, non-ASCII too, not as a JSON escape.
        for server in ("al/pha", "<b>", "\u00e4lpha"):
            with self.subTest(server=server):
                self.assert_refused(self.mcp_job(server, rules="Read mcp__alpha"), server)

    def test_dependabot_daily_names_its_tools(self):
        text = (pathlib.Path(__file__).resolve().parents[1] / "examples" / "dependabot-daily.job").read_text()
        self.assertRegex(text, r'(?m)^JOB_ALLOWED_TOOLS=')
        self.assertNotRegex(text, r'(?m)^JOB_UNRESTRICTED=')
        # Lead review of sd:13576: the stored routine wraps sd-ship and git in
        # st_step, which the allowlist refuses; the prompt says what replaces it.
        self.assertIn("where the routine writes \\`st_step <seconds> <command>\\`", text)
        self.assertIn("run \\`<command>\\` bare in its place", text)


class RunnerStepFailureTest(unittest.TestCase):
    """A runner job runs each step through `cron-jobs.sh run <step>`, and
    the step files its own report. The runner's report must fold, and it
    did not while any step output could become its `last error line`:
    the step wrapper's `[<step>] <time> FAILED rc=N`, an `st_step` line
    with its clock time, a later step's findings (sd:15853). A runner's
    report holds the runner's own fixed lines alone."""

    ONE = ["SD_REPORT_ATTENTION: data safe, one step failed: child"]
    ENDED = "SD_REPORT_ATTENTION: one step ended before it filed a report: child; its lines are in the runner's log"

    def parent_of(self, child_job, steps="child"):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        fx.write_job("child", f'JOB_SCHEDULE="manual"\nJOB_COMMAND="{child_job}"\n')
        fx.write_job("parent", 'JOB_SCHEDULE="0 3 * * *"\n'
                               f'JOB_COMMAND="python3 \\"$ROOT/sd_steps.py\\" runner {steps}"\n')
        return fx

    def two_runs(self, fx):
        log, marks = fx.logs / "parent.log", []
        for _ in range(2):
            before = log.stat().st_size if log.exists() else 0
            result = fx.exec_job("parent")
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            marks.append(re.findall(r"(?m)^SD_REPORT_[A-Z_]+: .*$", log.read_bytes()[before:].decode()))
            time.sleep(1.1)  # the lines with a time hold it to the second
        return marks

    def test_two_failed_runs_of_a_step_end_in_the_same_report_lines(self):
        # The step grades its data safe, so no push line follows its FAILED
        # line. Its output differs each run, and holds an `st_step` line.
        fx = self.parent_of("echo 'SD_REPORT_ATTENTION: data safe, one step failed: probe'; "
                            "echo the child stopped at \\$(date +%s); "
                            "echo [step \\$(date +%H:%M:%S)] make exited 2; exit 7", steps="child later")
        # The step after the failed one runs, and prints a finding of its own.
        fx.write_job("later", 'JOB_SCHEDULE="manual"\n'
                              "JOB_COMMAND=\"echo '- local-cron-jobs: FAIL — 2 job(s) whose last run failed'\"\n")
        marks = self.two_runs(fx)
        self.assertEqual(marks, [self.ONE, self.ONE])
        log = (fx.logs / "parent.log").read_text()
        self.assertEqual(len(set(re.findall(r"(?m)^the child stopped at \d+$", log))), 2, log)
        self.assertRegex(log, r"(?m)^\[step \d\d:\d\d:\d\d\] make exited 2$")
        self.assertIn("- local-cron-jobs: FAIL", log)
        # The wrapper's lines are in the step's own log, which its report reads.
        self.assertRegex((fx.logs / "child.log").read_text(), r"(?m)^\[child\] \S+ FAILED rc=7$")
        self.assertNotIn("[child] ", log)

    def test_a_step_that_ends_before_its_log_leaves_its_cause_with_the_runner(self):
        """A step that cannot take its lock ends before it starts its
        log or files a report: the common case is a run that still holds
        it. Its `[<step>] ` lines are then the only cause anywhere, and
        the runner dropped them with the lines of a step that reported."""
        fx = self.parent_of("true")
        fx.logs.mkdir(parents=True, exist_ok=True)
        with open(fx.logs / ".child.flock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = fx.exec_job("parent")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        log = (fx.logs / "parent.log").read_text()
        self.assertRegex(log, r"(?m)^\[child\] \S+ skipped: previous run still active$")
        self.assertNotIn("SD_REPORT_", log)
        self.assertFalse((fx.logs / "child.log").exists(), "the step started no log")
        # A lock file it cannot open fails the step. No report of the step
        # says why, so a second fixed line sends the reader to this log.
        fx = self.parent_of("true")
        (fx.logs / ".child.flock").mkdir(parents=True)
        marks = self.two_runs(fx)
        # No `data safe` line: no report of the step carries a grade.
        self.assertEqual(marks[0], [self.ENDED])
        self.assertEqual(marks[1], marks[0])
        self.assertRegex((fx.logs / "parent.log").read_text(), r"(?m)^\[child\] cannot open the lock file ")

    def test_a_step_killed_after_its_outcome_line_left_its_record(self):
        """The runner reads a step's outcome line as "a record or a
        report holds this run" and drops the step's lines. The line was
        printed before the retry record was saved: a step that stopped
        between the two lost its finding, and the runner's `data safe`
        grade was all that was left of a failed backup."""
        fx = self.parent_of("echo 'verify failed: the copy differs'; exit 7")
        # The last-error helper runs between the outcome line and the
        # report: this one kills the step's wrapper there.
        (fx.folder / "last_error.py").write_text("import os, signal\nos.kill(os.getppid(), signal.SIGKILL)\n")
        result = fx.exec_job("parent")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertRegex((fx.logs / "child.log").read_text(), r"(?m)^\[child\] \S+ FAILED rc=7$")
        records = sorted(fx.logs.glob(".child.reporting.*"))
        self.assertEqual(len(records), 1, "the step's outcome line stands, and no record holds its run")
        offset, run, _, _, code = records[0].read_text().split()
        self.assertEqual((offset, code, records[0].name), ("0", "7", f".child.reporting.{run}"))

    def test_a_step_killed_before_its_outcome_line_is_not_graded_safe(self):
        """A step whose wrapper is killed mid-run filed no report and
        sent no push. The runner's `data safe` grade held back the
        runner's push too, so nothing reached the phone."""
        # The runner reads the step's output file the moment the wrapper
        # dies, and tee may not have copied the line yet: at load 11 it
        # had not (sd:15981). So the step kills only once its line is in
        # that file, the wrapper's saved stdout (fd 3 of start_tee), and
        # tee starts late here, as on a loaded machine.
        fx = self.parent_of("true")
        landed = fx.home / "landed.py"
        landed.write_text("import os, time\nwhile b'the copy differs' not in os.pread(3, 65536, 0):\n"
                          "    time.sleep(0.01)\n")
        fx.write_job("child", 'JOB_SCHEDULE="manual"\n' f'JOB_COMMAND="echo the copy differs; python3 {landed}; '
                              'kill -9 \\$(ps -o ppid= -p \\$PPID)"\n')
        slow_tee = fx.quiet / "tee"
        slow_tee.write_text(f'#!/bin/sh\nsleep 0.5\nexec {shutil.which("tee")} "$@"\n')
        slow_tee.chmod(0o755)
        result = fx.exec_job("parent")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        log = (fx.logs / "parent.log").read_text()
        self.assertRegex(log, r"(?m)^\[child\] \S+ starting ")
        self.assertIn("the copy differs\n", log)
        self.assertNotRegex(log, r"(?m)^\[child\] \S+ (done|FAILED)")
        self.assertEqual(re.findall(r"(?m)^SD_REPORT_[A-Z_]+: .*$", log), [self.ENDED])

    def test_a_safe_grade_waits_for_every_failed_step(self):
        """`cron-jobs.sh` reads any `data safe` line of a run as the run's
        grade and holds the push. Two steps failed: one filed its own
        report, one filed none. The runner printed the line for the
        first, so the second reached no phone."""
        for steps in ("child later", "later child"):
            with self.subTest(steps=steps):
                fx = self.parent_of("true", steps=steps)
                fx.write_job("later", 'JOB_SCHEDULE="manual"\nJOB_COMMAND="echo the copy differs; exit 7"\n')
                # `child` cannot open its lock file: it files no report.
                (fx.logs / ".child.flock").mkdir(parents=True)
                result = fx.exec_job("parent")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                log = (fx.logs / "parent.log").read_text()
                self.assertEqual(re.findall(r"(?m)^SD_REPORT_[A-Z_]+: .*$", log), [self.ENDED])
                # The step that reported did so from its own log.
                self.assertRegex((fx.logs / "later.log").read_text(), r"(?m)^\[later\] \S+ FAILED rc=7$")

    def test_output_with_no_last_newline_takes_no_wrapper_line_with_it(self):
        """The step's last output had no newline, so the wrapper's
        `[<step>] <time> FAILED rc=N` joined it and passed the filter."""
        fx = self.parent_of("printf 'the child stopped'; exit 7")
        self.assertEqual(self.two_runs(fx), [self.ONE, self.ONE])
        log = (fx.logs / "parent.log").read_text()
        self.assertIn("the child stopped\n", log)
        self.assertNotIn("[child] ", log)


class LogsVerbTest(unittest.TestCase):
    """`logs <job> [lines]` tails one job's log. The name went into a path
    unchecked, so `logs ../../x` read any `.log` file on the machine, and
    the night triage's model holds this verb (sd:15853)."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        (self.fx.logs / "demo.log").write_text("first\nsecond\nthird\n")
        (self.fx.logs / ".hidden.log").write_text("a hidden file\n")
        (self.fx.home / "outside.log").write_text("a file outside the logs folder\n")

    def verb(self, *args):
        env = {"PATH": self.fx.path(), "HOME": str(self.fx.home), "SYSTEM_TOOLS_CONFIG": str(self.fx.config)}
        return subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), *args],
                              env=env, capture_output=True, text=True, timeout=60)

    def logs(self, *args):
        return self.verb("logs", *args)

    def test_status_list_and_run_take_a_jobs_name_too(self):
        """One check for every verb the night triage's model holds.
        `status ../../x` printed the tail of any `.log` file, and
        `list ../../../x` loaded any `.job` file, which runs its text."""
        job = self.fx.home / "outside.job"
        job.write_text('touch "$HOME/loaded"\nJOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="touch $HOME/ran"\n')
        names = [os.path.relpath(self.fx.home / "outside", base)
                 for base in (self.fx.folder / "logs", self.fx.config / "cron-jobs" / "jobs")]
        for verb, usage in (("status", "status [job]"), ("list", "list [job]"), ("run", "run <job>"),
                            ("exec", "exec <job>")):
            for name in (*names, str(self.fx.home / "outside"), ".hidden", "..", "a/b"):
                with self.subTest(verb=verb, name=name):
                    result = self.verb(verb, name)
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertEqual(result.stdout, "")
                    self.assertEqual(result.stderr, f"usage: cron-jobs.sh {usage}: <job> is one job's name: "
                                                    "no path, space or wildcard\n")
                    self.assertEqual([p.name for p in self.fx.home.iterdir() if p.name in ("loaded", "ran")], [])

    def test_a_name_with_a_space_or_a_wildcard_is_refused(self):
        """`status` splits its argument on spaces: `status "x .hidden"`
        passed the check as one string and then read `.hidden.log`, and
        `status "*"` expanded in the folder the caller stood in."""
        for verb, usage in (("status", "status [job]"), ("list", "list [job]"), ("run", "run <job>"),
                            ("exec", "exec <job>"), ("logs", "logs <job> [lines]")):
            for name in ("x .hidden", "x\t.hidden", "x\n.hidden", "*", "x .*", "dem?", "[d]emo"):
                with self.subTest(verb=verb, name=name):
                    result = self.verb(verb, name)
                    self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
                    self.assertEqual(result.stderr, f"usage: cron-jobs.sh {usage}: <job> is one job's name: "
                                                    "no path, space or wildcard\n")

    def test_a_plain_name_still_tails_its_log(self):
        result = self.logs("demo")
        self.assertEqual((result.returncode, result.stdout), (0, "first\nsecond\nthird\n"), result.stderr)
        result = self.logs("demo", "1")
        self.assertEqual((result.returncode, result.stdout), (0, "third\n"), result.stderr)

    def test_a_name_that_is_a_path_is_refused(self):
        # A name that starts `..` is read under the checkout's logs/ folder.
        outside = os.path.relpath(self.fx.home / "outside", self.fx.folder / "logs")
        for name in (outside, str(self.fx.home / "outside"), ".hidden", "..", "a/b"):
            with self.subTest(name=name):
                result = self.logs(name)
                self.assertEqual(result.stdout, "", "the verb read a file its name is a path to")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn("usage: cron-jobs.sh logs <job> [lines]", result.stderr)

    def test_a_line_count_that_is_no_number_is_refused(self):
        for lines in ("x", "-f", "1 /etc/hosts", "+1", ""):
            with self.subTest(lines=lines):
                result = self.logs("demo", lines) if lines else self.logs("demo", "")
                if lines == "":
                    # An empty count is the default, 40.
                    self.assertEqual((result.returncode, result.stdout), (0, "first\nsecond\nthird\n"))
                    continue
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("usage: cron-jobs.sh logs <job> [lines]", result.stderr)


class PromptJobResultLineTest(unittest.TestCase):
    """JOB_RESULT_OK: a prompt job judged by its reply's last RESULT: line.

    `claude -p` exits 0 whatever the prompt concluded, so a prompt that
    reports failure in words passed as a green run.
    """

    JOB = PROMPT_JOB + 'JOB_RESULT_OK="^RESULT: (ok|skipped, window closed)$"\n'

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.fx.write_job("nightly", self.JOB)

    def run_saying(self, reply):
        return self.fx.exec_job("nightly", {"FAKE_CLAUDE_SAY": reply})

    def test_a_matching_result_line_passes(self):
        result = self.run_saying("did things\nRESULT: ok")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("did things", result.stdout)
        # sd:6466: this branch starts claude too.
        self.assertNotIn("CLAUDE_CODE_SHELL", self.fx.claude_env())

    def test_a_failed_result_line_fails_the_run(self):
        result = self.run_saying("RESULT: ok\nRESULT: failed, step 3: portal login")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("RESULT: failed, step 3: portal login does not match", result.stdout)

    def test_a_missing_result_line_fails_the_run(self):
        result = self.run_saying("I stopped early")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("no RESULT: line", result.stdout)

    def test_the_agent_is_told_to_end_on_the_result_line(self):
        # sd:15610: a run did its work, said "Writing the final report now."
        # and ended there, so the runner failed it.
        self.run_saying("RESULT: ok")
        argv = self.fx.claude_argv()
        self.assertIn("--append-system-prompt", argv)
        told = argv[argv.index("--append-system-prompt") + 1]
        self.assertIn("last message must end with the RESULT: line", told)
        # The job's own prompt, maybe a /skill, reaches claude unchanged.
        self.assertEqual(argv[:2], ["-p", "/sd-digest nightly"])

        self.fx.write_job("nightly", PROMPT_JOB)
        self.run_saying("done")
        self.assertNotIn("--append-system-prompt", self.fx.claude_argv())

    def test_an_agent_failure_keeps_its_own_exit_code(self):
        result = self.fx.exec_job("nightly", {"FAKE_CLAUDE_SAY": "RESULT: ok", "FAKE_CLAUDE_EXIT": "7"})
        self.assertEqual(result.returncode, 7, result.stdout)

    def test_a_runner_ended_mid_reply_grades_the_log_not_the_reply(self):
        # sd:7105. The reply file is stdout while the agent runs, and the
        # trap fires there: the grade has to reach the job's log.
        result = self.fx.exec_job("nightly", {"FAKE_CLAUDE_SAY": "RESULT: ok",
                                              "FAKE_CLAUDE_RUN": f"{TERM_THE_RUNNER}; sleep 1"})
        self.assertEqual(result.returncode, -signal.SIGTERM, result.stderr)
        log = (self.fx.logs / "nightly.log").read_text()
        self.assertIn("\nSD_REPORT_ATTENTION: interrupted by a signal to the runner", log)
        self.assertNotIn("data safe", log)
        self.assertRegex(log, r"FAILED rc=[0-9]+")

    def test_without_the_setting_the_reply_is_not_judged(self):
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.run_saying("RESULT: failed, step 1: x")
        self.assertEqual(result.returncode, 0, result.stdout)


class PromptJobDebugFileTest(unittest.TestCase):
    """The per-run debug file a prompt job's `claude -p` writes (sd:972).

    A `claude -p` that dies inside the runtime before it reaches a session
    prints one line the runner cannot read past ("error: An unknown error
    occurred (Unexpected)") and writes no debug log unless asked. The runner
    asks, per run, and keeps the trace only when the run failed.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        # The real folder, not the checkout's link to it (sd:13544): the
        # runner names debug files by this path.
        self.logs = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        self.logs.mkdir(parents=True, exist_ok=True)

    def stub_path(self, name, text="#!/bin/sh\nexit 0\n"):
        """A PATH with a stub `name` first on it, and return that PATH."""
        bin_dir = self.fx.tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        stub = bin_dir / name
        stub.write_text(text)
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        return self.fx.path(bin_dir)

    def quiet_path(self):
        """A PATH whose `osascript` does nothing, so a staged failure posts no notification."""
        return self.stub_path("osascript")

    def agent_line(self, result):
        """The one `agent:` line of the job log, which stdout mirrors."""
        log = (self.logs / "nightly.log").read_text()
        lines = [line for line in log.splitlines() if "] " in line and " agent: " in line]
        self.assertEqual(len(lines), 1, f"the job log does not carry one agent: line:\n{log}")
        self.assertIn(lines[0], result.stdout)
        return lines[0]

    def debug_file_argument(self):
        argv = self.fx.claude_argv()
        self.assertIn("--debug-file", argv, argv)
        return pathlib.Path(argv[argv.index("--debug-file") + 1])

    def debug_files(self):
        return sorted(self.logs.glob("nightly.debug.*.log"))

    def test_prompt_job_names_a_debug_file_under_the_log_dir(self):
        # REGRESSION (sd:972). Nothing asked the binary for its trace, so the
        # runner had one line from the callee and nothing else.
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.debug_file_argument()
        self.assertEqual(path.parent.resolve(), self.logs.resolve(), path)
        self.assertRegex(path.name, r"^nightly\.debug\.\d{8}T\d{6}Z-\d+\.log$")

    def test_the_log_names_the_binary_and_what_it_links_to(self):
        # REGRESSION (sd:972). ~/.local/bin/claude is a symlink the installer
        # moves between versions/, and the log said only the cwd, so which
        # binary a failed run used was not recoverable. The fake is reached
        # through a link here, so the target is a different path from the one
        # CLAUDE_BIN names and both halves are checked.
        link = self.fx.tmp / "claude-link"
        link.symlink_to(self.fx.claude)
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly", {"CLAUDE_BIN": str(link)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(
            self.agent_line(result),
            rf"^\[nightly\] \S+ agent: {re.escape(str(link))} -> {re.escape(os.path.realpath(self.fx.claude))}$")

    def test_the_cask_binary_wins_over_a_native_install_left_behind(self):
        # sd:4738: Claude Code is the claude-code@latest cask, so with no
        # CLAUDE_BIN and none on PATH the brew prefix's claude comes before
        # the native installer's ~/.local/bin/claude. HOMEBREW_PREFIX, brew's
        # own variable, points the prefix at this fixture.
        brew = self.fx.tmp / "brew"
        for path in (brew / "bin/claude", self.fx.home / ".local/bin/claude"):
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(self.fx.claude, path)
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly", {"CLAUDE_BIN": "", "PATH": f"{self.fx.quiet}:/usr/bin:/bin",
                                              "HOMEBREW_PREFIX": str(brew)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(self.agent_line(result), rf"^\[nightly\] \S+ agent: {re.escape(str(brew / 'bin/claude'))} ->")

    def test_the_log_falls_back_to_the_binary_path_when_readlink_fails(self):
        # PIN (sd:972). `readlink -f` is not on every platform's readlink; a
        # binary that cannot be resolved is still named, as itself.
        path = self.stub_path("readlink", "#!/bin/sh\nexit 1\n")
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly", {"PATH": path})
        self.assertEqual(result.returncode, 0, result.stderr)
        claude = re.escape(str(self.fx.claude))
        self.assertRegex(self.agent_line(result), rf"^\[nightly\] \S+ agent: {claude} -> {claude}$")

    def test_command_job_gets_no_debug_file(self):
        # PIN. The flag is the agent call's; a JOB_COMMAND job never starts
        # claude here and its log dir gains nothing.
        marker = self.fx.tmp / "command-env"
        self.fx.write_job(
            "plain",
            f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="env > {marker}"\n',
        )
        result = self.fx.exec_job("plain")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.fx.claude_was_called())
        self.assertNotIn("debug-file", marker.read_text())
        self.assertEqual(list(self.logs.glob("*.debug.*")), [])
        self.assertNotIn(" agent: ", (self.logs / "plain.log").read_text())

    def test_a_passed_run_keeps_its_debug_file_as_a_failed_run_does(self):
        # sd:5293 (ruling on note #24979): a passed run's trace stays too, so
        # the next locked-session stall can be compared with a passing run.
        # sd:972 removed it; the prune below still bounds the count.
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly", {"FAKE_CLAUDE_EXIT": "1", "PATH": self.quiet_path()})
        self.assertEqual(result.returncode, 1, result.stderr)
        failed = self.debug_file_argument()
        self.assertTrue(failed.exists(), f"a failed run's debug file is gone: {failed}")

        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        passed = self.debug_file_argument()
        self.assertTrue(passed.exists(), f"a passed run's debug file is gone: {passed}")
        self.assertEqual(self.debug_files(), sorted([failed, passed]))

    def test_a_run_keeps_the_newest_five_debug_files(self):
        # REGRESSION (sd:972). Bounded, or a job that runs every night grows
        # the log dir without end. Four older traces and a passing run are
        # five, all kept; a sixth run prunes the oldest.
        self.fx.write_job("nightly", PROMPT_JOB)
        now = int(time.time())
        older = []
        for n in range(4):
            path = self.logs / f"nightly.debug.2026091{n}T030000Z-{100 + n}.log"
            path.write_text("old trace\n")
            os.utime(path, (now - 3600 * (6 - n), now - 3600 * (6 - n)))
            older.append(path)
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        fifth = self.debug_file_argument()
        self.assertEqual(self.debug_files(), sorted(older + [fifth]))
        os.utime(fifth, (now - 60, now - 60))
        result = self.fx.exec_job("nightly")
        self.assertEqual(result.returncode, 0, result.stderr)
        sixth = self.debug_file_argument()
        self.assertNotEqual(sixth, fifth)
        self.assertEqual(self.debug_files(), sorted(older[1:] + [fifth, sixth]))

    def test_the_prune_lists_from_the_log_dir_not_the_job_dir(self):
        # REGRESSION (sd:6437). macOS `ls` opens its cwd, and a job's
        # JOB_DIR in the ~/Documents vault drew a Full Disk Access denial
        # for /bin/ls at the end of every such run.
        calls = self.fx.tmp / "ls-cwd"
        path = self.stub_path("ls", f'#!/bin/sh\npwd >> "{calls}"\nexec /bin/ls "$@"\n')
        job_dir = self.fx.tmp / "vault"
        job_dir.mkdir()
        self.fx.write_job("nightly", PROMPT_JOB + f'JOB_DIR="{job_dir}"\n')
        result = self.fx.exec_job("nightly", {"PATH": path})
        self.assertEqual(result.returncode, 0, result.stderr)
        cwds = {pathlib.Path(line).resolve() for line in calls.read_text().splitlines()}
        self.assertEqual(cwds, {self.logs.resolve()})
        self.assertEqual(len(self.debug_files()), 1)


# The quarantine stubs record each call in $CALLS. A file's quarantine is a
# file beside it, `<path>.quarantine`; XATTR_FAIL fails the read of the
# names; RACED makes the delete find the flag already gone, as when another
# job cleared it first. Every check passes only for the path in GOOD;
# BAD_SIGNATURE fails the verify.
QUARANTINE_STUBS = {
    "xattr": r"""#!/bin/sh
echo "xattr $*" >> "$CALLS"
case $1 in
  -d) [ "$2" = com.apple.quarantine ] && rm "$3.quarantine"
      [ -z "$RACED" ] || { echo "xattr: $3: No such xattr: $2" >&2; exit 1; } ;;
  -*) exit 2 ;;
  *) [ -z "$XATTR_FAIL" ] || exit 1
     [ ! -e "$1.quarantine" ] || echo com.apple.quarantine ;;
esac
""",
    "codesign": r"""#!/bin/sh
echo "codesign $*" >> "$CALLS"
for last; do :; done
[ "$last" = "$GOOD" ] || exit 1
case $1 in
  --verify) [ -z "$BAD_SIGNATURE" ] ;;
  -dv) echo "TeamIdentifier=Q6L2SF6YDW" >&2 ;;
  *) exit 2 ;;
esac
""",
    "spctl": r"""#!/bin/sh
echo "spctl $*" >> "$CALLS"
for last; do :; done
[ "$last" = "$GOOD" ] || exit 3
echo "source=Notarized Developer ID" >&2
""",
}

# The cask's claude: it records whether its quarantine was still there when
# it started, which is what Gatekeeper would have asked about. It starts
# through the link, so $0 is the link.
CASK_CLAUDE = r"""#!/bin/sh
if [ -e "$(readlink "$0").quarantine" ]; then echo "claude ran quarantined" >> "$CALLS"
else echo "claude ran" >> "$CALLS"; fi
"""


class AgentQuarantineTest(unittest.TestCase):
    """The runner starts no quarantined cask claude (sd:4815).

    A cask installed by hand kept com.apple.quarantine until machine-setup's
    nightly, and six agent jobs before it each waited 2 h on a Gatekeeper
    prompt. The runner now runs lib/claude_quarantine.sh first: it clears a
    flag whose checks pass, and a failed check fails the job at once.
    CLAUDE_BIN links into a Caskroom, as the cask's bin/claude does.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.stubs = self.fx.tmp / "stubs"
        self.stubs.mkdir()
        for name, body in QUARANTINE_STUBS.items():
            stub = self.stubs / name
            stub.write_text(body)
            stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
        caskroom = self.fx.tmp / "Caskroom/claude-code@latest"
        self.old = caskroom / "2.1.300/claude"
        self.cask = caskroom / "2.1.301/claude"
        for binary in (self.old, self.cask):
            binary.parent.mkdir(parents=True)
            binary.write_text(CASK_CLAUDE)
            binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        self.link = self.fx.tmp / "brew-bin/claude"
        self.link.parent.mkdir()
        self.link.symlink_to(self.cask)
        self.quarantine = pathlib.Path(f"{self.cask}.quarantine")
        self.quarantine.touch()
        self.calls = self.fx.tmp / "calls.log"
        self.fx.write_job("nightly", PROMPT_JOB)

    def run_job(self, **extra):
        env = {"PATH": self.fx.path(self.stubs), "CALLS": str(self.calls),
               "CLAUDE_BIN": str(self.link), "GOOD": str(self.cask), **extra}
        started = time.monotonic()
        result = self.fx.exec_job("nightly", env)
        self.elapsed = time.monotonic() - started
        self.log = (self.fx.logs / "nightly.log").read_text()
        return result

    def calls_of(self, tool):
        lines = self.calls.read_text().splitlines() if self.calls.exists() else []
        return [line for line in lines if line.split(" ", 1)[0] == tool]

    def assert_refused(self, result, why):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.calls_of("claude"), [], self.log)
        self.assertTrue(self.quarantine.exists(), self.log)
        self.assertNotIn(f"xattr -d com.apple.quarantine {self.cask}", self.calls_of("xattr"))
        self.assertRegex(self.log, rf"\[nightly\] \S+ claude quarantine {why}")
        self.assertRegex(self.log, r"\[nightly\] \S+ FAILED rc=1")
        # sd:14085 lane review: the agent never started, so the run grades
        # its data safe and tries no at-risk push.
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: ", self.log)
        self.assertNotIn("at-risk push", result.stdout + result.stderr + self.log)
        # Fails at once, not at the job's 2 h limit.
        self.assertLess(self.elapsed, 30)

    def test_a_verified_quarantine_is_cleared_before_the_agent_runs(self):
        # REGRESSION (sd:4815). The runner started the quarantined binary.
        result = self.run_job()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls_of("claude"), ["claude ran"], self.log)
        self.assertFalse(self.quarantine.exists(), self.log)
        self.assertRegex(self.log, r"\[nightly\] \S+ claude quarantined; signed, notarized, "
                                   r"team Q6L2SF6YDW: clearing")
        # Each check's step line reaches the job log.
        self.assertRegex(self.log, r"\[step [\d:]+\] spctl --assess .*\(bound 120s\)")

    def test_a_flag_another_job_cleared_first_runs_the_agent(self):
        # REGRESSION (sd:6482). Three jobs share the 12:00 slot; one cleared
        # the flag, and the others' delete found it gone and failed the job.
        result = self.run_job(RACED="1")

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls_of("claude"), ["claude ran"], self.log)
        self.assertNotIn("quarantine kept", self.log)

    def test_a_failed_check_fails_the_job_at_once(self):
        # REGRESSION (sd:4815). The runner started the quarantined binary.
        result = self.run_job(BAD_SIGNATURE="1")

        self.assert_refused(result, f"kept on {re.escape(str(self.cask))}: the signature does not verify")

    def test_checks_that_pass_for_another_version_fail_the_job(self):
        # REGRESSION (sd:4815). Evidence: the checks are of the linked binary.
        result = self.run_job(GOOD=str(self.old))

        self.assert_refused(result, f"kept on {re.escape(str(self.cask))}: the signature does not verify")

    def test_an_unreadable_flag_fails_the_job(self):
        # REGRESSION (sd:4815). An xattr that cannot read is unknown, not clear.
        result = self.run_job(XATTR_FAIL="1")

        self.assert_refused(result, f"unknown: xattr could not read {re.escape(str(self.cask))}")
        self.assertEqual(self.calls_of("codesign"), [])

    def test_no_quarantine_runs_no_check_and_logs_nothing(self):
        # PIN. Nothing to clear changes nothing and says nothing.
        self.quarantine.unlink()
        result = self.run_job()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.calls_of("claude"), ["claude ran"])
        self.assertEqual(self.calls_of("codesign") + self.calls_of("spctl"), [])
        self.assertNotIn("quarantin", self.log)

    def test_a_claude_outside_the_cask_is_left_alone(self):
        # PIN. Only the cask's binary is checked; the fixture's fake is not one.
        result = self.run_job(CLAUDE_BIN=str(self.fx.claude))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.fx.claude_was_called())
        self.assertEqual(self.calls_of("xattr") + self.calls_of("codesign") + self.calls_of("spctl"), [])
        self.assertNotIn("quarantin", self.log)


# A tee that misses the EOF of its first FIFO, as tee on macOS did in sd:773:
# once the writer has closed, it is blocked on the FIFO again and stays there
# until something opens it for writing. The real miss is a race, about one run
# in three hundred; this makes it every run.
LOSES_EOF_TEE = """#!/bin/sh
/usr/bin/tee "$@"
for fifo in "$2".fifo.*; do
  /usr/bin/tee "$@" < "$fifo" > /dev/null
done
"""

# How long the reopen below is given before it counts as blocked. The shipped
# form returns in microseconds; the write-only form never returns at all, so
# this is only how long the negative control costs the suite.
REOPEN_BUDGET = 2.0


class HandRunMirrorTest(unittest.TestCase):
    """The tee a hand-run mirrors its output through."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)

    def fake_tee(self, text):
        """Put a tee of our own first on PATH, and return the PATH to run with."""
        bin_dir = self.fx.tmp / "bin"
        bin_dir.mkdir()
        tee = bin_dir / "tee"
        tee.write_text(text)
        tee.chmod(tee.stat().st_mode | stat.S_IXUSR)
        return f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"

    def reopen_line(self):
        """stop_tee's reopen of the FIFO, lifted from the script under test.

        Read rather than restated, and read from the body of `stop_tee` only,
        from `stop_tee() {` to its closing `}`. A search of the whole file
        would take a leftover copy of the line anywhere else in it, and then
        pass while stop_tee itself opened the FIFO write-only. Every line of
        the body that names the FIFO is taken except its `rm -f` and the reset
        at the end, so a reopen rewritten into another shape is still the line
        that gets run.
        """
        text = SCRIPT.read_text().splitlines()
        starts = [n for n, line in enumerate(text) if line.startswith("stop_tee() {")]
        self.assertEqual(len(starts), 1, f"stop_tee is not defined once: {starts}")
        ends = [n for n in range(starts[0] + 1, len(text)) if text[n] == "}"]
        self.assertTrue(ends, "stop_tee has no closing brace in column one")
        body = text[starts[0] + 1:ends[0]]
        lines = [line.strip() for line in body
                 if "$TEE_FIFO" in line
                 and not line.strip().startswith(("rm ", "TEE_PID="))]
        self.assertEqual(len(lines), 1, f"stop_tee's reopen is no longer one line: {lines}")
        return lines[0]

    def returns_on_a_readerless_fifo(self, name, line):
        """Run `line` with TEE_FIFO on a FIFO nothing is reading. True if it returns."""
        fifo = self.fx.tmp / f"{name}.fifo"
        os.mkfifo(fifo)
        self.addCleanup(fifo.unlink)
        try:
            subprocess.run(["sh", "-c", f'TEE_FIFO="$1"; {line}', "sh", str(fifo)],
                           capture_output=True, text=True, timeout=REOPEN_BUDGET)
            return True
        except subprocess.TimeoutExpired:
            return False

    def test_the_fifo_is_reopened_read_write_and_not_write_only(self):
        # PIN (sd:808). `1<>` is O_RDWR and it is load-bearing: opening a FIFO
        # write-only blocks until a reader arrives, and tee can exit between
        # stop_tee's `kill -0` and its open, leaving none. `1>` there would
        # turn sd:773's rare lost wakeup into a certain hang.
        #
        # Not asserted through a whole run, and that is deliberate. A run
        # cannot tell the two apart: `wait "$TEE_PID"` makes every run last at
        # least as long as tee's process, and that process's exit sends the
        # shell a SIGCHLD which breaks a blocked open out with EINTR
        # ("Interrupted system call", measured). So a fixture tee that lingers
        # long enough for the window to be certain also rescues the write-only
        # open from it, and both forms return together. What is left is the
        # open itself, run here on a FIFO that never has a reader.
        line = self.reopen_line()
        self.assertTrue(
            self.returns_on_a_readerless_fifo("shipped", line),
            f"stop_tee's reopen blocks when nothing is reading the FIFO: {line}")
        # The negative control. Without it the case above passes for the wrong
        # reason the moment this fixture grows a reader.
        self.assertFalse(
            self.returns_on_a_readerless_fifo("write-only", line.replace("1<>", "1>")),
            "the negative control failed: the lifted line with `1<>` changed to "
            f"`1>` returned within {REOPEN_BUDGET} s while TEE_FIFO named a FIFO "
            "that nothing reads. Either the line does not open that FIFO or "
            "something is reading it; either way the case above no longer tells "
            f"read-write from write-only. Line run: {line.replace('1<>', '1>')}")

    def test_a_lost_eof_does_not_hang_the_run(self):
        # REGRESSION (sd:773). stop_tee closed the FIFO and waited on tee with
        # nothing else, so a tee that never saw EOF held the run open until
        # the test's timeout, then 60 seconds for a 0.2 second job; this case
        # bounds it at 20.
        path = self.fake_tee(LOSES_EOF_TEE)
        self.fx.write_job("nightly", PROMPT_JOB)
        result = self.fx.exec_job("nightly", {"PATH": path}, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[nightly]", result.stdout)
        log = (self.fx.logs / "nightly.log").read_text()
        self.assertRegex(log, r"\[nightly\] \S+ done")
        self.assertEqual(list((self.fx.logs).glob("*.fifo.*")), [])


# A tee that falls behind: 4 KB every 50 ms, so a full FIFO stays full while
# the runner writes its next lines. Not perl: stop_workload ends the
# runner's perl child, which is the job's.
SLOW_TEE = f"""#!{sys.executable}
import os, sys, time
log = os.open(sys.argv[2], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
while part := os.read(0, 4096):
    os.write(log, part)
    os.write(1, part)
    time.sleep(0.05)
"""

# What claude does to the log it is handed as stderr: O_NONBLOCK on the open
# file the runner shares. FILL then writes lines until the FIFO takes no more.
NONBLOCK = ("perl -MFcntl -e '"
            "fcntl(STDERR, F_SETFL, fcntl(STDERR, F_GETFL, 0) | O_NONBLOCK) or die;")
SET_NONBLOCK = NONBLOCK + "'"
FILL_NONBLOCK = NONBLOCK + " 1 while syswrite(STDERR, (q(x) x 63) . qq(\\n))'"

# The same, kept full until the job's limit ends it.
REFILL_NONBLOCK = NONBLOCK + (" while (1) { 1 while syswrite(STDERR, (q(x) x 63) . qq(\\n));"
                              " select(undef, undef, undef, 0.01) }'")


class NonblockingLogTest(unittest.TestCase):
    """REGRESSION (sd:14355): an agent left the log FIFO O_NONBLOCK. With
    tee behind, the runner's next write got EAGAIN: a long reply was cut
    and a good run recorded as failed."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        bin_dir = self.fx.tmp / "bin"
        bin_dir.mkdir()
        tee = bin_dir / "tee"
        tee.write_text(SLOW_TEE)
        tee.chmod(0o755)
        self.env = {"PATH": self.fx.path(bin_dir), "CRON_JOBS_TIMEOUT_GRACE": "1"}

    def run_job(self, text, **env):
        self.fx.write_job("nightly", text)
        result = self.fx.exec_job("nightly", {**self.env, **env})
        return result, (self.fx.logs / "nightly.log").read_text()

    def test_a_long_reply_reaches_the_log_whole(self):
        reply = "".join(f"line {n} é {'x' * 60}\n" for n in range(1500)) + "RESULT: ok"
        self.assertGreater(len(reply), 65536)
        result, log = self.run_job(PROMPT_JOB + 'JOB_RESULT_OK="^RESULT: ok$"\n',
                                   FAKE_CLAUDE_SAY=reply, FAKE_CLAUDE_RUN=SET_NONBLOCK)
        self.assertEqual(result.returncode, 0, result.stderr + log[-500:])
        self.assertIn(reply, log)
        self.assertRegex(log, r"\[nightly\] \S+ done\n")
        self.assertFalse((self.fx.logs / ".nightly.reply").exists())

    def test_the_outcome_line_survives_a_full_log_pipe(self):
        command = 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="$FILL"\n'
        for name, job in (("prompt", PROMPT_JOB), ("command", command)):
            with self.subTest(name):
                result, log = self.run_job(job, FAKE_CLAUDE_RUN=FILL_NONBLOCK, FILL=FILL_NONBLOCK)
                self.assertEqual(result.returncode, 0, result.stderr + log[-500:])
                self.assertRegex(log[-200:], r"\[nightly\] \S+ done\n")
                (self.fx.logs / "nightly.log").unlink()

    def test_the_timeout_lines_survive_a_full_log_pipe(self):
        result, log = self.run_job(PROMPT_JOB + 'JOB_TIMEOUT="2"\n',
                                   FAKE_CLAUDE_RUN=REFILL_NONBLOCK)
        self.assertEqual(result.returncode, 124, result.stderr + log[-500:])
        self.assertRegex(log, r"timed out after 2s \(JOB_TIMEOUT\)")
        self.assertRegex(log, r"PID PPID PGID ELAPSED COMMAND")
        self.assertRegex(log, r"FAILED rc=124")

    def test_the_signal_lines_survive_a_full_log_pipe(self):
        result, log = self.run_job(
            PROMPT_JOB, FAKE_CLAUDE_RUN=f"{FILL_NONBLOCK}; {TERM_THE_RUNNER}; sleep 1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("\nSD_REPORT_ATTENTION: interrupted by a signal to the runner", log)
        self.assertRegex(log, r"FAILED rc=[0-9]+")


# A tee that has stopped: it reads nothing until the test makes its file.
STUCK_TEE = f"""#!{sys.executable}
import os, pathlib, sys, time
while not (pathlib.Path(__file__).parent / "release").exists():
    time.sleep(0.05)
os.execv("/usr/bin/tee", ["tee", *sys.argv[1:]])
"""


class StuckLogTest(unittest.TestCase):
    """REGRESSION (sd:14355 review), class: a log write that can block
    stands before a step that ends the workload. Each case fills the log
    pipe, with nothing reading it, and the job still has to end; its lines
    reach the log once tee reads again."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.bin = self.fx.tmp / "bin"
        self.bin.mkdir()
        tee = self.bin / "tee"
        tee.write_text(STUCK_TEE)
        tee.chmod(0o755)

    def end_with_the_log_stuck(self, before="", timeout="", signal_runner=False):
        """Start the job, see it end while tee reads nothing, then let tee
        read. Returns the run's exit code and the log."""
        pid_file, full = self.fx.tmp / "job.pid", self.fx.tmp / "full"
        command = names_its_pid(pid_file, f'{before}{FILL_NONBLOCK}; : > "{full}"; sleep 61.8033')
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="$STUCK_JOB"\n' + timeout)
        run = subprocess.Popen(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env={"PATH": self.fx.path(self.bin), "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "SD_REPORT_BIN": "/usr/bin/true",
                 "CRON_JOBS_TIMEOUT_GRACE": "1", "STUCK_JOB": command},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(run.wait)
        self.addCleanup(kill_group, run.pid)
        pid = job_pid(pid_file)
        self.assertIsNotNone(pid, "the job never wrote its pid")
        self.addCleanup(kill_group, pid)
        deadline = time.monotonic() + 10
        while not full.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(full.exists(), "the job never filled the log pipe")
        if signal_runner:
            run.terminate()
        self.assertTrue(group_gone(pid, within=15), "the job outlived its end: the log write held it")
        (self.bin / "release").touch()
        code = run.wait(timeout=30)
        return code, (self.fx.logs / "demo.log").read_text()

    def test_a_timeout_ends_the_job(self):
        code, log = self.end_with_the_log_stuck(timeout='JOB_TIMEOUT="3"\n')
        self.assertEqual(code, 124, log[-500:])
        self.assertIn("timed out after 3s (JOB_TIMEOUT)", log)
        self.assertIn("sleep 61.8033", log)
        self.assertNotIn("sending KILL", log)
        self.assertIn("FAILED rc=124", log)

    def test_a_timeout_kills_a_job_that_ignores_term(self):
        code, log = self.end_with_the_log_stuck(before='trap "" TERM; ', timeout='JOB_TIMEOUT="3"\n')
        self.assertEqual(code, 124, log[-500:])
        self.assertIn("still running 1s after TERM; sending KILL", log)

    def test_a_timeout_with_no_process_tree_ends_the_job(self):
        ps = self.bin / "ps"
        ps.write_text("#!/bin/sh\nexit 1\n")
        ps.chmod(0o755)
        code, log = self.end_with_the_log_stuck(timeout='JOB_TIMEOUT="3"\n')
        self.assertEqual(code, 124, log[-500:])
        self.assertRegex(log, r"process tree of group \d+ unknown")

    def test_a_signal_to_the_runner_ends_the_job(self):
        code, log = self.end_with_the_log_stuck(signal_runner=True)
        self.assertEqual(code, -signal.SIGTERM, log[-500:])
        self.assertIn("\nSD_REPORT_ATTENTION: interrupted by a signal to the runner", log)
        self.assertRegex(log, r"FAILED rc=[0-9]+")


class FixtureCleanupTest(unittest.TestCase):
    """What Fixture.destroy does with a process a test left running."""

    def blocked_reader(self, directory):
        """Start a shell blocked opening a FIFO in `directory` that nothing writes."""
        fifo = directory / "never-written.fifo"
        os.mkfifo(fifo)
        proc = subprocess.Popen(["sh", "-c", 'exec cat < "$1"', "sh", str(fifo)])
        self.addCleanup(self.reap, proc)
        return proc

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    def test_destroy_kills_what_outlived_the_test_and_fails_it(self):
        # REGRESSION (sd:813). The shape a failing lost-EOF run leaves: a
        # shell blocked for good opening a FIFO under the fixture. destroy
        # used to remove the directory around it and report nothing. The
        # decoy's directory begins with the fixture's name and is not under
        # it, so it pins that only the fixture's own processes are killed.
        fx = Fixture()
        self.addCleanup(shutil.rmtree, fx.tmp, ignore_errors=True)
        decoy_dir = pathlib.Path(f"{fx.tmp}-decoy")
        decoy_dir.mkdir()
        self.addCleanup(shutil.rmtree, decoy_dir, ignore_errors=True)
        left = self.blocked_reader(fx.tmp)
        decoy = self.blocked_reader(decoy_dir)
        with self.assertRaisesRegex(AssertionError, rf"(?m)^{left.pid} sh -c ") as raised:
            fx.destroy()
        self.assertNotRegex(str(raised.exception), rf"(?m)^{decoy.pid} ")
        self.assertEqual(left.wait(timeout=5), -signal.SIGKILL)
        self.assertIsNone(decoy.poll(), "destroy killed a process outside its fixture")
        self.assertFalse(fx.tmp.exists())

    def test_destroy_kills_a_child_forked_after_the_first_listing(self):
        # A process can start another between a listing and its kill, as the
        # fake tee forks its blocked reader (sd:813). The second listing finds
        # the child; one listing would kill only the parent.
        fx = Fixture()
        self.addCleanup(shutil.rmtree, fx.tmp, ignore_errors=True)
        listings = iter([[(101, "parent")], [(202, "forked child")], []])
        killed = []
        with unittest.mock.patch.object(fx, "processes", lambda: next(listings)), \
                unittest.mock.patch("os.kill", lambda pid, sig: killed.append((pid, sig))):
            self.assertEqual(fx.kill_survivors(), [(101, "parent"), (202, "forked child")])
        self.assertEqual(killed, [(101, signal.SIGKILL), (202, signal.SIGKILL)])


class StatusExitCodeTest(unittest.TestCase):
    """`status` answers with CLAUDE.md convention 6 codes, read from the log.

    REGRESSION (sd:1201). local-health-check read launchd's `last exit code`
    for <prefix>.cron.* labels. That counter moves only when launchd itself
    spawns a run, so three weekly and nightly jobs
    all reported exit 1 while their own logs ended in "done": each had failed
    at its slot and been re-run by hand, and a hand-run cannot clear the
    counter. The job log records every run through either path, so the verdict
    is taken from it. `status` used to exit 0 whatever the logs said.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.calls = self.fx.tmp / "launchctl-calls"
        self.calls.touch()

    def install(self, job="demo"):
        """The one thing that marks a job installed here: its plist."""
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / f"local.system-tools.cron.{job}.plist").write_text("<plist/>\n")

    def log(self, lines, job="demo"):
        (self.fx.logs / f"{job}.log").write_text("".join(
            f"[{job}] {ts} {what}\n" for ts, what in lines))

    def status(self, *args):
        # launchd does not hold the label, stated through the stub rather than
        # assumed of the machine (sd:1266): only the log can decide here.
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "status", *args],
            env={"PATH": self.fx.path(stub_bin(self.fx.tmp)),
                 "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                 "CRON_TEST_HELD": "0",
                 "CRON_TEST_CALLS": str(self.calls)},
            capture_output=True, text=True, timeout=60)

    def test_status_asks_the_stub_launchctl(self):
        # sd:1266. The helper must not reach the machine's own launchctl.
        self.install()
        self.log([("2026-09-19T08:07:32-0600", "done")])
        self.status("demo")
        self.assertIn("launchctl print", self.calls.read_text())

    def test_last_run_failed_exits_1(self):
        self.install()
        self.log([("2026-09-19T05:30:05-0600", "starting (cwd: /tmp)"),
                  ("2026-09-19T08:07:32-0600", "FAILED rc=1")])
        self.assertEqual(self.status("demo").returncode, 1)

    def test_hand_run_after_the_failure_exits_0(self):
        # The phantom finding itself: launchd still says exit 1 here, and the
        # log says the job has since run to completion.
        self.install()
        self.log([("2026-09-19T05:30:05-0600", "starting (cwd: /tmp)"),
                  ("2026-09-19T08:07:32-0600", "FAILED rc=1"),
                  ("2026-09-19T11:32:05-0600", "starting (cwd: /tmp)"),
                  ("2026-09-19T11:50:36-0600", "done")])
        self.assertEqual(self.status("demo").returncode, 0)

    def test_a_success_in_the_rotated_log_exits_0(self):
        # sd:7235: maintenance moved the tail to demo.log.1 and emptied
        # demo.log; the last run's "done" must still end the ladder.
        self.install()
        self.log([])
        (self.fx.logs / "demo.log.1").write_text(
            "[demo] 2026-09-19T08:07:32-0600 done\n")
        self.assertEqual(self.status("demo").returncode, 0)

    def test_a_failure_resolved_in_the_rotated_log_is_not_listed(self):
        self.install()
        self.log([])
        (self.fx.logs / "demo.log.1").write_text(
            "[demo] 2026-09-19T08:07:32-0600 done\n")
        (self.fx.logs / "failures.log").write_text(
            "2026-09-19T05:30:05-0600 demo FAILED rc=1 (log: logs/demo.log)\n")
        self.assertNotIn("demo FAILED", self.status().stdout)

    def test_an_installed_job_with_no_recorded_run_exits_1(self):
        # REGRESSION (the #486 Codex review, third round). 0 here retires
        # launchd's counter in local-health-check, so an installed job with
        # nothing behind it must not answer 0. A missing log and a launchd
        # exit of 1 used to leave both checks silent.
        self.install()
        self.assertEqual(self.status("demo").returncode, 1)

    def test_not_installed_here_exits_3(self):
        # Convention 6: nothing to check is not a failure.
        self.log([("2026-09-19T08:07:32-0600", "FAILED rc=1")])
        self.assertEqual(self.status("demo").returncode, 3)

    def test_a_live_run_of_a_job_with_no_plist_is_named(self):
        """sd:16007: a runner runs its steps with no plist of their own, and
        `status` named no live run, so night triage could read one as none."""
        self.log([("2026-09-19T08:07:32-0600", "starting (cwd: /tmp)")])
        with (self.fx.logs / ".demo.flock").open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            done = self.status("demo")
        self.assertIn("  a run is in progress; it has not recorded an outcome yet", done.stdout.splitlines())
        self.assertEqual(done.returncode, 3, done.stdout)
        done = self.status("demo")
        self.assertNotIn("in progress", done.stdout)
        self.assertEqual(done.returncode, 3, done.stdout)

    def test_a_retired_jobs_last_failure_is_not_outstanding(self):
        # sd:3212. A job retired after a failed run never logs `done` again,
        # so its failure stayed under "recent failures" for good. No plist
        # here means nothing to resolve; an installed job's failure still shows.
        self.install()
        (self.fx.logs / "failures.log").write_text(
            "2026-10-09T04:30:02-0600 retired-job FAILED rc=1 (log: logs/retired-job.log)\n"
            "2026-10-09T05:00:00-0600 demo FAILED rc=1 (log: logs/demo.log)\n")
        out = self.status().stdout
        self.assertNotIn("retired-job FAILED", out)
        self.assertIn("demo FAILED", out)

    def test_help_declares_the_codes(self):
        # HOME of the fixture's own: the run moves logs/ under HOME (sd:13544).
        out = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "help"],
                             env={**os.environ, "HOME": str(self.fx.home)},
                             capture_output=True, text=True, timeout=60).stdout
        self.assertIn("local-health-check reads these codes", out)


    def test_health_check_defers_to_this_status_for_cron_labels(self):
        # The other half of sd:1201, and the half that produced the noise:
        # local-health-check's launchd sweep must not read `last exit code`
        # for a <prefix>.cron.* label whose log supersedes it. Read from the
        # file rather than from memory, so moving the guard does not quietly
        # un-fix this. The prefix is matched loosely: a literal prefix and a
        # "$LABEL_PREFIX" expansion are the same guard.
        sweep = (FOLDER.parent / "local-health-check" / "health-check.sh").read_text()
        found = CRON_LABEL_ARM.search(sweep)
        skip = found.start() if found else -1
        reads_counter = sweep.find("""sed -n 's/.*last exit code""")
        self.assertNotEqual(skip, -1, "the cron-label skip is gone from health-check.sh")
        self.assertLess(skip, reads_counter,
                        "health-check.sh reads launchd's counter before skipping cron labels")

    def test_health_check_skips_a_cron_label_only_on_a_clean_status(self):
        # REGRESSION (the #486 Codex review, second round). The skip was
        # unconditional, so a job that went quiet -- a run that died before
        # writing an outcome, or a definition deleted while its plist stayed
        # loaded -- lost launchd's evidence and gained nothing in its place.
        # The skip now runs `cron-jobs.sh status <job>` and takes a 0 as the
        # demonstration that the log supersedes the counter.
        sweep = (FOLDER.parent / "local-health-check" / "health-check.sh").read_text()
        # The case arm that ends its line: the redaction helper earlier in
        # the file also matches cron labels, on one line with its answer.
        arm = CRON_LABEL_ARM_EOL.search(sweep)
        self.assertIsNotNone(arm, "the cron-label case arm is gone from health-check.sh")
        guard = sweep[arm.start():][:400]
        self.assertIn("cron-jobs.sh", guard,
                      "the cron-label skip no longer consults the job's own status")
        self.assertRegex(guard, r"\$\{label#[^}]*\.cron\.\}",
                         "the skip does not pass the job name to that status")
        self.assertNotRegex(sweep, r"\.cron\.\*\) continue",
                            "the cron-label skip is unconditional again")


# The launchd lifetime the stubs report unless a test asks for another one,
# and the id of the jetsam coalition printed below it. Any two fixed values
# do; what the tests turn on is that the script reads the first and never the
# second, and that a change of the first is noticed.
LIFETIME = "85948"
JETSAM = "99999"
# The boot the lifetime above was counted in, and a second one to reboot into.
# The coalition id is deliberately the same across the two: a boot-local
# counter hands out low ids again after a reboot, so the pair is what tells
# the lifetimes apart and the tests have to be able to hold the id fixed.
BOOT = "1789568182"
LATER_BOOT = "1789999999"


class JobDirectoriesAndLabelsTest(unittest.TestCase):
    """CRON_JOBS_EXTRA_DIRS and SYSTEM_TOOLS_LABEL_PREFIX.

    PIN. Jobs live in <config>/cron-jobs/jobs and in colon-separated extra
    directories read from the environment or from <config>/cron-jobs/.env, and
    a job in an extra directory overrides a same-named one in the config dir. Labels are
    <prefix>.cron.<job>, with the prefix defaulting to local.system-tools.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.extra = self.fx.tmp / "private-jobs"
        self.extra.mkdir()
        self.extra2 = self.fx.tmp / "more jobs"
        self.extra2.mkdir()

    def extra_env(self):
        return {"CRON_JOBS_EXTRA_DIRS": f"{self.extra}:{self.extra2}"}

    def run_script(self, *args, env=None):
        base = {"PATH": self.fx.path(stub_bin(self.fx.tmp)),
                "HOME": str(self.fx.home),
                "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "CRON_TEST_HELD": "0"}
        base.update(env or {})
        return subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), *args],
                              env=base, capture_output=True, text=True, timeout=60)

    def assert_only_the_keep_file_stays(self):
        old = self.fx.folder / "logs"
        self.assertTrue(old.is_dir() and not old.is_symlink())
        self.assertEqual(sorted(p.name for p in old.iterdir()), [".gitkeep"])

    def test_a_home_that_does_not_hold_the_checkout_moves_nothing(self):
        # Lane review of sd:13544: `make test SUITE=cron-jobs` runs this
        # checkout's script under the runner's temporary HOME, which the
        # runner deletes after. Any run there moved the checkout's logs
        # and pending reports into it. A HOME that does not hold the
        # checkout owns none of its data: the run logs in logs/.
        other = self.fx.tmp / "elsewhere" / "home"
        other.mkdir(parents=True)
        old = self.fx.folder / "logs"
        (old / "failures.log").write_text("old failure\n")
        (old / ".private.unreported").write_text("0 20260101T000000Z-1 1 2 1\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        for args in (["help"], ["list"]):
            done = self.run_script(*args, env={**self.extra_env(), "HOME": str(other)})
            self.assertEqual(done.returncode, 0, done.stderr)
        result = self.fx.exec_job("private", extra_env={**self.extra_env(), "HOME": str(other)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((old / "failures.log").read_text(), "old failure\n")
        self.assertIn("[private]", (old / "private.log").read_text())
        self.assertEqual(list((other / ".local" / "state").rglob("*.log")), [])

    def test_a_job_named_like_a_report_does_not_hold_the_move(self):
        # sd:14001: the glob `.*.reporting.*` read the lock of a job named
        # `x.reporting.y` as a waiting report, and a file in both places
        # then deferred the move for ever. A real record still waits.
        old = self.fx.tmp / "home" / "old"
        new = self.fx.tmp / "home" / "new"
        # The move waits per job since sd:14065: job x's files wait when x has a
        # real record and a file in both places; a lock named like one does not.
        for record, waits in ((".x.reporting.y.flock", False),
                              (".x.reporting.20260101T000000Z-7", True),
                              (".x.unreported", True)):
            with self.subTest(record):
                shutil.rmtree(self.fx.tmp / "home", ignore_errors=True)
                old.mkdir(parents=True)
                new.mkdir()
                (old / record).write_text("")
                (old / "x.log").write_text("old\n")
                (new / "x.log").write_text("new\n")
                done = subprocess.run(
                    [sys.executable, "-I", str(FOLDER / "logs_move.py"), str(old), str(new)],
                    capture_output=True, text=True, timeout=60)
                self.assertEqual("move waits" in done.stderr, waits, done.stderr)

    def test_the_test_verb_moves_nothing(self):
        # sd:14001: `cron-jobs.sh test` moved the live checkout logs
        # under HOME before its harness started; it reads no log.
        old = self.fx.folder / "logs"
        (old / "failures.log").write_text("old failure\n")
        for args in (["test"], ["help"]):
            done = self.run_script(*args, env={
                **self.extra_env(), "SD_ACCEPTANCE_PACK": str(self.fx.tmp),
                "PYTHON": "true"})
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((old / "failures.log").read_text(), "old failure\n")

    def test_the_checkout_logs_move_to_the_state_folder_once(self):
        # sd:13544: 82 MB of logs and run records sat in the checkout. The
        # first run moves them under ~/.local/state. logs/ stays a real
        # folder with its tracked .gitkeep: a link there stopped an older
        # pin from checking out (lane review).
        (self.fx.folder / "logs" / "failures.log").write_text("old failure\n")
        (self.fx.folder / "logs" / ".gitkeep").write_text("")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        self.assert_only_the_keep_file_stays()
        self.assertEqual((state / "failures.log").read_text(), "old failure\n")
        self.assertIn("[private]", (state / "private.log").read_text())

    def test_a_log_in_both_places_is_set_aside_and_the_run_goes_on(self):
        # Review of sd:13544: a checkout that moved back (a hub pin a
        # satellite follows, a revert) lets older code fill logs/ again. A
        # refusal at the next forward move stopped every job, the follow
        # job that would repair it too. The checkout's copy is parked.
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        state.mkdir(parents=True, exist_ok=True)
        (state / "failures.log").write_text("new\n")
        (self.fx.folder / "logs" / "failures.log").write_text("old\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((state / "failures.log").read_text(), "new\n")
        [parked] = list(state.parent.glob("logs.from-checkout-*"))
        self.assertEqual((parked / "failures.log").read_text(), "old\n")
        self.assert_only_the_keep_file_stays()
        self.assertIn("[private]", (state / "private.log").read_text())

    def test_a_pending_report_defers_the_move_and_the_run_goes_on(self):
        # Review round 4: `.<job>.unreported` holds a byte offset into the
        # checkout's <job>.log, so neither may part from the other. Round
        # 5: a refusal told the operator to remove HOME's log, which drops
        # its own pending reports. Now the run writes in the checkout's
        # logs/, where replay reads the record, and the move waits.
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        state.mkdir(parents=True, exist_ok=True)
        (state / "private.log").write_text("other bytes\n")
        old = self.fx.folder / "logs"
        (old / "private.log").write_text("the run the record names\n")
        (old / ".private.unreported").write_text("0 20260101T000000Z-1 1 2 1\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("a report waits", result.stderr)
        for word in ("remove", "rename", "delete"):
            self.assertNotIn(word, result.stderr)
        self.assertFalse(old.is_symlink())
        self.assertTrue((old / "private.log").read_text().startswith("the run the record names\n"))
        self.assertIn("[private]", (old / "private.log").read_text())
        # Replay read the record where it was, beside its own log.
        self.assertFalse((old / ".private.unreported").exists())
        self.assertNotIn("dropped", result.stderr)
        self.assertEqual((state / "private.log").read_text(), "other bytes\n")
        self.assertFalse((state / ".private.unreported").exists())
        self.assertEqual(list(state.parent.glob("logs.from-checkout-*")), [])

    def test_a_run_that_holds_its_lock_keeps_only_its_own_files(self):
        # Round 6: a run of older code holds .<job>.flock in the checkout's
        # logs/ and writes its log and report record there. Parking its
        # log split the run from its record; parking its lock let a second
        # run take HOME's. sd:14065: waiting for every lock to be free at
        # once starved the move, as lane-run-pack holds its lock most of
        # the time. The held job's files stay; every other job's move.
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        state.mkdir(parents=True, exist_ok=True)
        (state / "other.log").write_text("other bytes\n")
        (state / ".other.flock").write_text("")
        old = self.fx.folder / "logs"
        (old / "other.log").write_text("the running run\n")
        (old / ".other.runs").write_text("the running run's record\n")
        (old / "private.log").write_text("an earlier private run\n")
        (old / ".private.runs").write_text("private's record\n")
        (old / "failures.log").write_text("an old failure\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        with (old / ".other.flock").open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.fx.exec_job("private", extra_env=self.extra_env())
            logs = self.run_script("logs", "other", env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("a run holds its lock (.other.flock)", result.stderr)
        self.assertFalse(old.is_symlink())
        self.assertEqual(sorted(p.name for p in old.iterdir()),
                         [".gitkeep", ".other.flock", ".other.runs", "other.log"])
        self.assertEqual((old / "other.log").read_text(), "the running run\n")
        self.assertTrue((state / "private.log").read_text().startswith("an earlier private run\n"))
        self.assertIn("[private]", (state / "private.log").read_text())
        self.assertEqual((state / "failures.log").read_text(), "an old failure\n")
        self.assertEqual((state / "other.log").read_text(), "other bytes\n")
        self.assertEqual(list(state.parent.glob("logs.from-checkout-*")), [])
        # A reader finds the held job's live log where it still is.
        self.assertEqual(logs.stdout, "the running run\n", logs.stderr)

    def test_a_job_named_as_another_jobs_prefix_keeps_only_its_own(self):
        # A held job's files are matched by its exact name: holding `ab`
        # keeps neither `ab-c`'s files nor `a`'s.
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        old = self.fx.folder / "logs"
        for name in ("ab.log", "ab-c.log", ".ab-c.runs", "a.log", ".a.runs", "ab.debug.20260101T000000Z-1.log"):
            (old / name).write_text(name + "\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        with (old / ".ab.flock").open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(p.name for p in old.iterdir()),
                         [".ab.flock", ".gitkeep", "ab.debug.20260101T000000Z-1.log", "ab.log"])
        for name in ("ab-c.log", ".ab-c.runs", "a.log", ".a.runs"):
            self.assertEqual((state / name).read_text(), name + "\n")

    STATE = (".local", "state", "system", "cron-jobs", "logs")

    def held_move(self, lock, names, job="private"):
        """Run `job` while `lock` in the checkout's logs/ is held, with
        `names` there; what stayed and what reached HOME."""
        old = self.fx.folder / "logs"
        for name in names:
            (old / name).write_text(name + "\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        with (old / lock).open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.fx.exec_job(job, extra_env=self.extra_env())
            logs = [self.run_script("logs", n[:-4], env=self.extra_env()).stdout
                    for n in names if n.endswith(".log") and ".debug." not in n]
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.fx.home.joinpath(*self.STATE)
        # The mover makes a lock for each log; those are not the point.
        stayed = sorted(p.name for p in old.iterdir()
                        if p.name != ".gitkeep" and not p.name.endswith(".flock"))
        return stayed, sorted(n for n in names if (state / n).exists()), logs

    def test_jobs_that_share_a_first_name_part_stay_or_move_as_one(self):
        # Review of sd:14065, rounds 1 to 3, class "a file's job read
        # from its name": a job name may hold dots, so `.a.b.unreported`
        # is `a.b`'s queue or a kind of `a`'s, and no parse can tell. A
        # held `a` kept `a.b`'s record and moved its log; an exact parse
        # then read `.a.reporting.b.unreported` as `a`'s. Every name
        # with one first part is now one unit, kept or moved whole.
        for lock, names in (
                (".a.flock", ["a.log", "a.b.log", ".a.b.unreported", ".a.b.runs", "a.b.debug.r1.log"]),
                (".a.b.flock", ["a.b.log", ".a.b.unreported", "a.log", ".a.runs"]),
                (".a.reporting.b.flock", ["a.reporting.b.log", ".a.reporting.b.unreported",
                                          "a.log", ".a.reporting.20260101T000000Z-1"]),
                (".a.debug.x.flock", ["a.debug.x.log", "a.debug.20260101T000000Z-1.log", "a.log"])):
            with self.subTest(lock=lock):
                self.setUp()
                stayed, moved, logs = self.held_move(lock, names)
                self.assertEqual(stayed, sorted(names))
                self.assertEqual(moved, [])
                # A reader finds each kept job's log where it stayed.
                self.assertEqual(logs, [n + "\n" for n in names
                                        if n.endswith(".log") and ".debug." not in n])
                self.doCleanups()

    def test_a_held_jobs_files_of_any_suffix_stay(self):
        # The same class: the parse knew a list of kinds, so a write in
        # progress (`.<job>.stamp.tmp`, moved before its `mv`), a queue's
        # temp file and a kind the list lacked all moved from a held run.
        names = ["other.log", ".other.stamp.tmp", ".other.runs.tmp", ".other.unreported.tmp",
                 ".other.reporting.20260101T000000Z-1.tmp", ".other.newkind", "other.log.fifo.12",
                 "ab-c.log", ".ab-c.stamp.tmp"]
        stayed, moved, _ = self.held_move(".other.flock", names)
        self.assertEqual(stayed, sorted(n for n in names if "other" in n))
        self.assertEqual(moved, sorted(["ab-c.log", ".ab-c.stamp.tmp"]))

    def test_the_mover_makes_a_lock_for_a_job_named_like_a_debug_file(self):
        # The same class: `a.debug.x.log` read as a debug file of `a`, so
        # the job `a.debug.x` got no lock made and held. Only a whole run
        # id in the middle makes a debug file, cron-jobs.sh's own rule.
        sys.path.insert(0, str(FOLDER))
        self.addCleanup(sys.path.remove, str(FOLDER))
        import logs_move
        self.assertEqual(logs_move.lock_names(
            ["a.debug.x.log", "a.debug.20260101T000000Z-1.log", "a.log", "failures.log", ".b.flock"]),
            [".a.debug.x.flock", ".a.flock", ".b.flock"])

    def test_a_run_of_a_job_in_a_kept_unit_writes_beside_its_files(self):
        # Exit 3 follows the unit: a run of `a.b` or of `a` writes in the
        # checkout while `a.b` holds its lock there; a run of `ab` does not.
        old = self.fx.folder / "logs"
        for name in ("a.b.log", ".a.b.unreported", "a.log", ".a.runs", "ab.log"):
            (old / name).write_text(name + "\n")
        mover = [sys.executable, "-I", str(self.fx.folder / "logs_move.py"), str(old),
                 str(self.fx.home.joinpath(*self.STATE))]
        with (old / ".a.b.flock").open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for job, code in (("a.b", 3), ("a", 3), ("ab", 0)):
                done = subprocess.run([*mover, job], capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, code, job + done.stderr)
        self.assertEqual(sorted(p.name for p in old.iterdir()),
                         [".a.b.flock", ".a.b.unreported", ".a.flock", ".a.runs", ".gitkeep",
                          "a.b.log", "a.log"])

    def test_a_report_a_held_run_files_during_the_move_stays_with_it(self):
        # Review of sd:14065, class "entries listed twice": the skip list
        # came from one listing and runtime_move listed again, so a report
        # the held run filed in between moved away from its log. The move
        # now takes only the names it decided on. The stand-in files the
        # record at the moment of the move.
        lib = self.fx.tmp / "lib"
        (lib / "runtime_move.py").rename(lib / "runtime_move_real.py")
        (lib / "runtime_move.py").write_text(
            "import os, sys\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "import runtime_move_real as real\n"
            "in_both = real.in_both\n"
            "def move_pair(old, new, link, aside=False, **kw):\n"
            "    open(os.path.join(old, '.other.unreported'), 'w').write('0 r 1 2 1\\n')\n"
            "    return real.move_pair(old, new, link, aside, **kw)\n")
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        old = self.fx.folder / "logs"
        (old / "other.log").write_text("the running run\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        with (old / ".other.flock").open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((old / ".other.unreported").exists())
        self.assertFalse((state / ".other.unreported").exists())

    def test_a_deferred_run_also_takes_the_home_lock(self):
        # sd:13917 (1): a run of `private` holds HOME's lock; `private`'s
        # files stay in logs/, so a hand rerun of it writes there. It took
        # logs/' lock alone, and two runs of one job ran at once. Since
        # sd:14065 another job's held lock no longer keeps `private` in
        # logs/; its waiting report beside a log in both places does.
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        state.mkdir(parents=True, exist_ok=True)
        (state / "private.log").write_text("other bytes\n")
        old = self.fx.folder / "logs"
        (old / "private.log").write_text("the run the record names\n")
        (old / ".private.unreported").write_text("0 20260101T000000Z-1 1 2 1\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        with (state / ".private.flock").open("ab") as running:
            fcntl.flock(running, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("a report waits", result.stderr)
        self.assertIn("skipped: previous run still active", result.stderr)
        self.assertNotIn("[private]", (old / "private.log").read_text())
        # With HOME's lock free the deferred run goes on, in logs/.
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[private]", (old / "private.log").read_text())
        self.assertEqual((state / "private.log").read_text(), "other bytes\n")

    def test_a_home_lock_it_cannot_test_runs_nothing(self):
        # sd:14085 lead review, class "a probe failure read as an answer":
        # HOME's lock probe failing (perl exit 2) is no "free"; the run
        # that writes in logs/ refuses rather than run beside one in HOME.
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        state.mkdir(parents=True, exist_ok=True)
        (state / "private.log").write_text("other bytes\n")
        old = self.fx.folder / "logs"
        (old / "private.log").write_text("the run the record names\n")
        (old / ".private.unreported").write_text("0 20260101T000000Z-1 1 2 1\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        stubs = self.fx.tmp / "home-lock-perl"
        stubs.mkdir()
        (stubs / "perl").write_text('#!/bin/sh\n[ "${CRON_JOBS_LOCK_FD:-}" != 9 ] || exit 2\n'
                                    f"exec '{shutil.which('perl')}' \"$@\"\n")
        (stubs / "perl").chmod(0o755)
        result = self.fx.exec_job("private", extra_env={**self.extra_env(),
                                                        "PATH": self.fx.path(stubs)})
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("could not take the lock", result.stderr)
        self.assertNotIn("[private]", (old / "private.log").read_text())

    def test_the_move_holds_every_job_lock_while_it_moves(self):
        # Round 7, class check-then-act: the move probed each lock, let it
        # go, then moved; a run could take its lock in between and have it
        # parked under it. The mover now holds every lock in logs/ through
        # the move. The stand-in for lib/runtime_move.py asks, at the
        # moment of the move, whether .other.flock could still be taken.
        lib = self.fx.tmp / "lib"
        (lib / "runtime_move.py").rename(lib / "runtime_move_real.py")
        probe = self.fx.tmp / "probe"
        (lib / "runtime_move.py").write_text(
            "import fcntl, os, sys\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "import runtime_move_real as real\n"
            "in_both = real.in_both\n"
            "def ask(old):\n"
            "    with open(os.path.join(old, '.other.flock'), 'ab') as fh:\n"
            "        try:\n"
            "            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "            state = 'free'\n"
            "        except OSError:\n"
            "            state = 'held'\n"
            f"    open({str(probe)!r}, 'w').write(state)\n"
            "def move_pair(old, new, link, aside=False, **kw):\n"
            "    ask(old)\n"
            "    return real.move_pair(old, new, link, aside, **kw)\n"
            "if __name__ == '__main__':\n"
            "    if '--check' not in sys.argv:\n"
            "        ask([a for a in sys.argv[1:] if not a.startswith('--')][0])\n"
            "    sys.exit(real.main(sys.argv[1:]))\n")
        old = self.fx.folder / "logs"
        (old / ".other.flock").write_text("")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_only_the_keep_file_stays()
        self.assertEqual(probe.read_text(), "held")

    def test_the_move_holds_the_lock_of_a_job_that_has_only_a_log(self):
        # Round 8: launchd opens a job's log before its runner makes the
        # lock. A mover that listed the locks first let that runner take
        # its new lock and write, then parked its log and lock. The mover
        # now makes and holds the lock of every job with a log there, so
        # such a runner skips. The stand-in asks at the moment of the move.
        lib = self.fx.tmp / "lib"
        (lib / "runtime_move.py").rename(lib / "runtime_move_real.py")
        probe = self.fx.tmp / "probe"
        (lib / "runtime_move.py").write_text(
            "import fcntl, os, sys\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "import runtime_move_real as real\n"
            "in_both = real.in_both\n"
            "def move_pair(old, new, link, aside=False, **kw):\n"
            "    with open(os.path.join(old, '.other.flock'), 'ab') as fh:\n"
            "        try:\n"
            "            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "            state = 'free'\n"
            "        except OSError:\n"
            "            state = 'held'\n"
            f"    open({str(probe)!r}, 'w').write(state)\n"
            "    return real.move_pair(old, new, link, aside, **kw)\n")
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        state.mkdir(parents=True, exist_ok=True)
        (state / "other.log").write_text("an earlier run\n")
        (state / ".other.flock").write_text("")
        old = self.fx.folder / "logs"
        (old / "other.log").write_text("launchd opened this\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(probe.read_text(), "held")

    def test_a_deferred_run_takes_its_lock_under_the_movers_gate(self):
        # Round 8: a run the move made wait writes in the checkout's
        # logs/. It made and took its lock there with no mover excluded,
        # so one that had listed the locks just before parked it. The
        # take now holds the mover's own lock. The perl stand-in asks, at
        # the take, whether that lock could still be taken.
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        gate, answer = state.parent / ".logs.move.lock", self.fx.tmp / "answer"
        stubs = self.fx.tmp / "perl-stub"
        stubs.mkdir()
        real = shutil.which("perl")
        (stubs / "perl").write_text(
            "#!/bin/sh\n"
            f"case \"$2 $3\" in *'LOCK_EX|LOCK_NB'*/.private.flock)\n"
            f"  '{real}' -e 'use Fcntl \":flock\"; open(my $f, \">>\", $ARGV[0]) or exit 2; "
            f"print flock($f, LOCK_EX|LOCK_NB) ? \"free\" : \"held\"' '{gate}' > '{answer}' ;;\n"
            "esac\n"
            f"exec '{real}' \"$@\"\n")
        (stubs / "perl").chmod(0o755)
        old = self.fx.folder / "logs"
        # private's report waits beside a log in both places, so its
        # files stay and the run writes in the checkout (sd:14065).
        state.mkdir(parents=True, exist_ok=True)
        (state / "private.log").write_text("other bytes\n")
        (old / "private.log").write_text("the run the record names\n")
        (old / ".private.unreported").write_text("0 20260101T000000Z-1 1 2 1\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        env = {**self.extra_env(), "PATH": self.fx.path(stubs)}
        result = self.fx.exec_job("private", extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(old.is_symlink())
        self.assertEqual(answer.read_text(), "held")

    def test_a_record_filed_as_its_run_ends_is_seen_under_the_locks(self):
        # Round 7: the waiting-report check ran before the lock probe, so
        # a run that ended between the two filed a record the move never
        # saw. Both checks now run with every lock held. Here the record
        # is there and a held lock is not: the move still waits.
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        state.mkdir(parents=True, exist_ok=True)
        (state / "other.log").write_text("other bytes\n")
        old = self.fx.folder / "logs"
        (old / "other.log").write_text("the run the record names\n")
        (old / ".other.flock").write_text("")
        (old / ".other.reporting.20260101T000000Z-1").write_text("0 20260101T000000Z-1 1 2 1\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("a report waits", result.stderr)
        self.assertFalse(old.is_symlink())
        self.assertEqual((old / "other.log").read_text(), "the run the record names\n")
        self.assertEqual(list(state.parent.glob("logs.from-checkout-*")), [])

    def test_a_lock_parked_before_the_run_locks_it_is_taken_again(self):
        # Round 7, class check-then-act: a run opened its lock path, then
        # locked the file, and never asked whether the path still named
        # it. A move in between parked that file, and the run held a lock
        # no later run looks at. The perl stand-in parks the lock at the
        # first take, as the mover would; the job then asks whether the
        # lock at the path is held.
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        lock, answer = state / ".private.flock", self.fx.tmp / "answer"
        stubs = self.fx.tmp / "perl-stub"
        stubs.mkdir()
        (stubs / "perl").write_text(
            "#!/bin/sh\n"
            f"if [ -f '{lock}' ] && [ ! -e '{lock}.parked' ]; then\n"
            f"  case \"$2\" in *'LOCK_EX|LOCK_NB'*) mv '{lock}' '{lock}.parked'; : > '{lock}' ;; esac\n"
            "fi\n"
            f"exec '{shutil.which('perl')}' \"$@\"\n")
        (stubs / "perl").chmod(0o755)
        ask = self.fx.tmp / "ask.py"
        ask.write_text(
            "import fcntl, sys\n"
            "with open(sys.argv[1], 'ab') as fh:\n"
            "    try:\n"
            "        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "        state = 'free'\n"
            "    except OSError:\n"
            "        state = 'held'\n"
            "open(sys.argv[2], 'w').write(state)\n")
        (self.extra2 / "private.job").write_text(
            f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="{sys.executable} {ask} {lock} {answer}"\n')
        env = {**self.extra_env(), "PATH": self.fx.path(stubs)}
        result = self.fx.exec_job("private", extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((state / ".private.flock.parked").exists(), "the stand-in parked the lock")
        self.assertEqual(answer.read_text(), "held")

    def test_the_deferred_move_runs_once_no_report_waits(self):
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        state.mkdir(parents=True, exist_ok=True)
        (state / "private.log").write_text("other bytes\n")
        old = self.fx.folder / "logs"
        (old / "private.log").write_text("read and reported\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_only_the_keep_file_stays()
        [parked] = list(state.parent.glob("logs.from-checkout-*"))
        self.assertEqual((parked / "private.log").read_text(), "read and reported\n")

    def test_a_pending_report_moves_with_its_log_when_nothing_is_in_both(self):
        state = self.fx.home / ".local" / "state" / "system" / "cron-jobs" / "logs"
        state.mkdir(parents=True, exist_ok=True)
        old = self.fx.folder / "logs"
        (old / "other.log").write_text("the run the record names\n")
        (old / ".other.unreported").write_text("0 20260101T000000Z-1 1 2 1\n")
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((state / "other.log").read_text(), "the run the record names\n")
        self.assertEqual((state / ".other.unreported").read_text(), "0 20260101T000000Z-1 1 2 1\n")

    def test_a_checkout_without_the_move_helper_logs_where_its_own_code_does(self):
        # The checkout moved back under a run that had started: the helper
        # is gone, and the checkout's logs/ is where its code writes.
        (self.fx.tmp / "lib" / "runtime_move.py").unlink()
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.fx.folder / "logs").is_symlink())
        self.assertIn("[private]", (self.fx.folder / "logs" / "private.log").read_text())
        self.assertFalse((self.fx.logs / "private.log").exists())

    def test_a_job_in_an_extra_dir_runs(self):
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("[private]", (self.fx.logs / "private.log").read_text())

    def test_without_the_extra_dirs_the_job_is_unknown(self):
        (self.extra / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        result = self.fx.exec_job("private")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no such job 'private'", result.stdout + result.stderr)

    def test_an_extra_dir_overrides_a_shipped_job(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 7"\n')
        (self.extra / "demo.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.fx.exec_job("demo").returncode, 7)
        result = self.fx.exec_job("demo", extra_env=self.extra_env())
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_list_names_every_directory_once(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        (self.extra / "demo.job").write_text('JOB_SCHEDULE="0 4 * * *"\nJOB_COMMAND="true"\n')
        (self.extra2 / "private.job").write_text('JOB_SCHEDULE="0 5 * * *"\nJOB_COMMAND="true"\n')
        out = self.run_script("list", env=self.extra_env()).stdout
        rows = [line.split()[0] for line in out.splitlines()[1:]]
        self.assertEqual(rows, ["demo", "private"])
        self.assertIn("0 4 * * *", out, "the overriding definition is not the one listed")

    def test_list_reports_a_job_install_cannot_install(self):
        """sd:10772: list sourced each job in its own shell, so a job file
        that ran `exit 0` ended the listing with exit 0, and a JOB_SCHEDULE
        install refuses listed fine. Promote readiness asks list."""
        self.fx.write_job("early", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\nexit 0\n')
        self.fx.write_job("late", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.fx.write_job("odd", 'JOB_SCHEDULE="0 25 * * *"\nJOB_COMMAND="true"\n')
        result = self.run_script("list")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        rows = [line.split()[0] for line in result.stdout.splitlines()[1:]]
        self.assertEqual(rows, ["late"])
        self.assertIn("early.job ended before its end", result.stderr)
        self.assertIn("JOB_SCHEDULE '0 25 * * *'", result.stderr)
        for job, rc in (("early", 1), ("odd", 1), ("late", 0)):
            one = self.run_script("list", job)
            self.assertEqual(one.returncode, rc, one.stdout + one.stderr)
            self.assertIn(f"file: {self.fx.jobs / (job + '.job')}\n", one.stdout)
        installed = self.fx.home / "Library" / "LaunchAgents"
        self.assertEqual(list(installed.glob("*.plist")), [], "list wrote a plist")

    def test_list_names_a_program_the_command_runs_that_is_gone(self):
        """sd:14872: a pack delete left a job exiting 127; doctor reads
        these lines. The job still loads: install is not refused."""
        gone = self.fx.tmp / "pack" / "bin" / "gone"
        here = self.fx.tmp / "pack" / "bin" / "sd"
        here.parent.mkdir(parents=True)
        here.write_text("#!/bin/sh\n")
        self.fx.write_job("gone", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="\\"{gone}\\" backup"\n')
        self.fx.write_job("here", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="sh \\"{here}\\" db"\n')
        self.fx.write_job("prompt", 'JOB_SCHEDULE="0 3 * * *"\nJOB_PROMPT="hello"\n')
        result = self.run_script("list", "gone")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"missing program: {gone}\n", result.stdout)
        for job in ("here", "prompt"):
            result = self.run_script("list", job)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("missing program", result.stdout)
            self.assertNotIn("unchecked", result.stdout)

    def test_dirs_names_the_folders_the_shell_reads(self):
        """sd:10797: machine-setup modelled this lookup in Python, which
        reads .env as text; the shell expands another variable."""
        (self.fx.conf_dir / ".env").write_text(
            f'BASE="{self.fx.tmp}"\nCRON_JOBS_EXTRA_DIRS="$BASE/private-jobs" # mine\n')
        result = self.run_script("dirs", env={"CRON_JOBS_HOST": "Mini"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [str(self.extra), str(self.fx.jobs / "mini"), str(self.fx.jobs)])
        bad = self.run_script("dirs", env={"CRON_JOBS_EXTRA_DIRS": "/a\nb"})
        self.assertEqual(bad.returncode, 1, bad.stdout)
        self.assertEqual(bad.stdout, "")
        self.assertIn("newline", bad.stderr)

    def test_env_file_supplies_the_extra_dirs(self):
        # launchd starts `exec` with only PATH and HOME, so the scheduled run
        # learns the extra directories from .env.
        (self.extra / "private.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        (self.fx.conf_dir / ".env").write_text(f'CRON_JOBS_EXTRA_DIRS="{self.extra}"\n')
        result = self.fx.exec_job("private")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_exported_value_wins_over_env_file(self):
        (self.extra / "demo.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 7"\n')
        (self.extra2 / "demo.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        (self.fx.conf_dir / ".env").write_text(f'CRON_JOBS_EXTRA_DIRS="{self.extra}"\n')
        result = self.fx.exec_job("demo", extra_env={"CRON_JOBS_EXTRA_DIRS": str(self.extra2)})
        self.assertEqual(result.returncode, 0, result.stderr)

    def job_env(self, extra_env=None):
        """Run a JOB_COMMAND job that writes its environment; return it as a dict.

        launchctl is the stub on PATH, so nothing reaches the real launchd.
        """
        marker = self.fx.tmp / "job-env"
        self.fx.write_job("envdump", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="env -0 > \'{marker}\'"\n')
        env = {"PATH": self.fx.path(stub_bin(self.fx.tmp))}
        env.update(extra_env or {})
        result = self.fx.exec_job("envdump", extra_env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = marker.read_bytes().decode()
        return dict(item.split("=", 1) for item in raw.split("\0") if "=" in item)

    def test_env_file_values_reach_the_job(self):
        # REGRESSION (sd:1943). .env was sourced without being exported, so a
        # job never saw SYSTEM_TOOLS_LABEL_PREFIX: the health check or runner
        # status it called looked up local.system-tools labels instead.
        (self.fx.conf_dir / ".env").write_text(
            'SYSTEM_TOOLS_LABEL_PREFIX="example.test"\nCRON_TEST_FROM_ENV_FILE="yes"\n')
        env = self.job_env()
        self.assertEqual(env.get("SYSTEM_TOOLS_LABEL_PREFIX"), "example.test")
        self.assertEqual(env.get("CRON_TEST_FROM_ENV_FILE"), "yes")

    def test_the_shared_prefix_reaches_the_job(self):
        # sd:3990. The prefix lives once in <config>/shared.env, not in this
        # tool's .env; the job still sees it, as the pack's tools read it from
        # the environment.
        (self.fx.config / "shared.env").write_text('SYSTEM_TOOLS_LABEL_PREFIX="example.test"\n')
        self.assertEqual(self.job_env().get("SYSTEM_TOOLS_LABEL_PREFIX"), "example.test")

    def test_an_exported_prefix_wins_over_env_file_in_the_job(self):
        # PIN. The exported value wins for the script, and the job sees the
        # same value the script used.
        (self.fx.conf_dir / ".env").write_text('SYSTEM_TOOLS_LABEL_PREFIX="example.test"\n')
        env = self.job_env({"SYSTEM_TOOLS_LABEL_PREFIX": "other.example.test"})
        self.assertEqual(env.get("SYSTEM_TOOLS_LABEL_PREFIX"), "other.example.test")

    def test_an_exported_prefix_wins_over_env_file_for_the_script(self):
        # PIN. The script's own labels use the exported prefix, not .env's.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        (self.fx.conf_dir / ".env").write_text('SYSTEM_TOOLS_LABEL_PREFIX="example.test"\n')
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        (agents / "other.example.test.cron.demo.plist").write_text("<plist/>\n")
        self.assertEqual(self.run_script("verify", "demo").stdout.split()[0], "missing")
        out = self.run_script("verify", "demo",
                              env={"SYSTEM_TOOLS_LABEL_PREFIX": "other.example.test"}).stdout
        self.assertEqual(out.split()[0], "STALE")

    def test_default_label_prefix(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        (agents / f"{LABEL_PREFIX}.cron.demo.plist").write_text("<plist/>\n")
        self.assertEqual(self.run_script("verify", "demo").stdout.split()[0], "STALE")

    def test_label_prefix_from_the_environment(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True)
        (agents / "example.test.cron.demo.plist").write_text("<plist/>\n")
        self.assertEqual(self.run_script("verify", "demo").stdout.split()[0], "missing")
        out = self.run_script("verify", "demo",
                              env={"SYSTEM_TOOLS_LABEL_PREFIX": "example.test"}).stdout
        self.assertEqual(out.split()[0], "STALE")

    def test_install_writes_the_prefixed_label(self):
        # launchctl is the stub here: bootstrap and enable succeed silently.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        env = {"SYSTEM_TOOLS_LABEL_PREFIX": "example.test"}
        result = self.run_script("install", "demo", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        plist = self.fx.home / "Library" / "LaunchAgents" / "example.test.cron.demo.plist"
        self.assertIn("<string>example.test.cron.demo</string>", plist.read_text())
        self.assertEqual(self.run_script("verify", "demo", env=env).stdout.split()[0], "ok")

    def test_jobs_come_from_the_config_dir_only(self):
        # PIN. The repository ships no jobs: a .job beside the script is not
        # read, and the config directory's jobs folder is.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        (self.fx.folder / "jobs").mkdir()
        (self.fx.folder / "jobs" / "shipped.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        (self.fx.folder / "examples").mkdir()
        (self.fx.folder / "examples" / "sample.job").write_text('JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        out = self.run_script("list").stdout
        rows = [line.split()[0] for line in out.splitlines()[1:]]
        self.assertEqual(rows, ["demo"])

    def test_list_with_no_jobs_names_the_config_dir(self):
        result = self.run_script("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(self.fx.jobs), result.stderr)
        self.assertIn("examples/", result.stderr)

    def test_install_all_installs_every_job(self):
        # PIN. There is no profile filter: --all is every job in the job
        # directories, including the extra ones. Where machine-setup records
        # a profile, --all refuses instead (sd:3186, HostJobsTest).
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        (self.extra / "private.job").write_text('JOB_SCHEDULE="0 4 * * *"\nJOB_COMMAND="true"\n')
        env = {**self.extra_env(), "CRON_JOBS_PROFILE": "other"}
        result = self.run_script("install", "--all", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        agents = self.fx.home / "Library" / "LaunchAgents"
        self.assertEqual(sorted(p.name for p in agents.glob("*.plist")),
                         [f"{LABEL_PREFIX}.cron.demo.plist", f"{LABEL_PREFIX}.cron.private.plist"])
        verify = self.run_script("verify", "--all", env=env)
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)

    def test_the_examples_parse(self):
        # The shipped examples are documentation, not installed jobs; each
        # must still load as a job when copied into the config directory.
        examples = sorted((FOLDER / "examples").glob("*.job"))
        self.assertTrue(examples, "local-cron-jobs/examples holds no .job files")
        for example in examples:
            shutil.copy(example, self.fx.jobs / example.name)
        result = self.run_script("list")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [line.split()[0] for line in result.stdout.splitlines()[1:]]
        self.assertEqual(sorted(rows), sorted(e.stem for e in examples))

    def test_the_system_and_workflow_jobs_are_tracked_examples(self):
        # sd:9089: these lived only in the config folder, with no history.
        # Each is tracked here, and none reaches into a checkout by a fixed
        # path: $ROOT/.. is the checkout that installs it.
        for name in ("kiss-audit-weekly", "machine-setup-update-nightly",
                     "machine-setup-upgrade-weekly", "offsite-verify",
                     "plugin-cache-prune", "codex-snapshot-prune",
                     "claude-mem-log-prune", "repos-mirror",
                     "system-config-backup", "night-build", "nas-full-copy",
                     "secrets-cache-daily"):
            with self.subTest(job=name):
                path = FOLDER / "examples" / f"{name}.job"
                self.assertTrue(path.is_file(), path)
                self.assertNotIn("repos/system", path.read_text())

    def test_config_backup_names_what_git_does_not_hold(self):
        # sd:13062: the config root is a git clone now; the tarball is
        # the one backup of its untracked half, the .env secrets.
        text = (FOLDER / "examples" / "system-config-backup.job").read_text()
        self.assertNotIn("no git history", text)
        self.assertIn("untracked", text)

    def test_kiss_audit_runs_the_packs_reference(self):
        # system sd:12083: the job's inline prompt copied the pack's
        # skills/sd-next/references/kiss-audit.md and drifted from it.
        # The job now feeds that file as the prompt, fails when it is
        # missing, and grants each sd verb the file runs.
        text = (FOLDER / "examples" / "kiss-audit-weekly.job").read_text()
        command = text[text.index("JOB_COMMAND="):]
        self.assertIn("skills/sd-next/references/kiss-audit.md", command)
        self.assertIn("SD_PACK_ROOT:-", command)
        self.assertNotIn("Window: the last 7 days", command)
        self.assertIn("exit 1", command)
        # Every command the reference runs, enumerated from its text at
        # pack 8dc66829a; the gate's pack pin predates the file, so the
        # list is pinned here. `sd task show` reads the grill item's body
        # for step 5 (sd:12083 review).
        tools = command[command.index("--allowedTools"):]
        # No rule holds -C since sd:15853: it reached every git verb.
        self.assertNotIn("git -C", tools)
        # No `git grep` rule either: -O<command> runs a program in every
        # spelling, so the Grep tool searches in its place.
        self.assertNotIn("git grep", tools)
        self.assertIn("--tools Bash,Grep ", command)
        for verb in ("git log", "git ls-tree", "sd note list", "sd skill list",
                     "sd store items", "sd task add", "sd task note",
                     "sd task show", "sd task status", "sd today",
                     "sd db repo list"):
            with self.subTest(verb=verb):
                self.assertIn(f"Bash({verb}:*)", tools)

    def test_a_model_job_grants_no_command_the_pack_dropped(self):
        # sd:16207: each grant was written under both names while a pack
        # before pack sd:11278 could run the prompt (sd:13762). No pack
        # ships `sd-db` now, so the old name grants a stranger's program.
        granting = []
        for job in sorted((FOLDER / "examples").glob("*.job")):
            text = job.read_text()
            with self.subTest(job=job.name):
                self.assertNotIn("Bash(sd-db ", text)
            if "Bash(sd db " in text:
                granting.append(job.name)
        self.assertEqual(granting, ["dependabot-daily.job", "kiss-audit-weekly.job", "morning-run.job"])

    def test_the_lane_run_example_outwaits_the_lane_unwind(self):
        # pack sd:9392 row 6: a lane run's TERM unwind (GROUP_CLEANUP_SECONDS,
        # 5 s, per group) must end before the wrapper's KILL, or sd-ship
        # sessions are left with no record. 30 s leaves room for a deaf gate.
        # A lane host keeps its own installed copy of the job (machine-setup
        # seeds a missing one only), so the wrapper's default carries the
        # grace, not a line in the example that never reaches those copies.
        example = FOLDER / "examples" / "lane-run.job"
        defaults = re.findall(r'"\$\{CRON_JOBS_TIMEOUT_GRACE:-(\d+)\}"',
                              (FOLDER / "cron-jobs.sh").read_text())
        self.assertEqual(set(defaults), {"30"})
        self.assertNotIn("CRON_JOBS_TIMEOUT_GRACE=", example.read_text())
        self.assertNotIn("sd:9332 lands", example.read_text())

    def test_a_job_file_sets_its_own_grace(self):
        # The job file is sourced before the run, so a job may set its
        # own CRON_JOBS_TIMEOUT_GRACE.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nCRON_JOBS_TIMEOUT_GRACE=1\n'
                                  'JOB_TIMEOUT=1\nJOB_COMMAND=\'trap "" TERM; sleep 4\'\n')
        started = time.monotonic()
        run = self.fx.exec_job("demo")
        self.assertLess(time.monotonic() - started, 4, run.stdout + run.stderr)

    def test_help_names_the_configuration(self):
        text = self.run_script("help").stdout
        for name in ("CRON_JOBS_EXTRA_DIRS", "SYSTEM_TOOLS_LABEL_PREFIX", "<config>/cron-jobs/jobs"):
            self.assertIn(name, text)


class InstallBootstrapTest(unittest.TestCase):
    """sd:2574. `install` reports a bootstrap launchd refused.

    REGRESSION. On a job that runs often, `bootout` returned before launchd
    finished tearing the label down; `bootstrap` then printed `Bootstrap
    failed: 5: Input/output error`, and `install --all` printed `installed:`
    for the job anyway, with nothing loaded. `install` now waits for the label
    to leave launchd after `bootout`, retries a refused bootstrap once, and
    otherwise prints `failed:` and exits 1. launchctl is the stub on PATH.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.calls = self.fx.tmp / "launchctl-calls"
        self.fx.write_job("demo", 'JOB_SCHEDULE="*/10 * * * *"\nJOB_COMMAND="true"\n')

    def run_script(self, *args, env=None):
        base = {"PATH": self.fx.path(stub_bin(self.fx.tmp)),
                "HOME": str(self.fx.home),
                "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "CRON_TEST_HELD": "0",
                "CRON_TEST_CALLS": str(self.calls),
                "CRON_TEST_BOOTSTRAP_COUNT": str(self.fx.tmp / "bootstrap-count")}
        base.update(env or {})
        return subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), *args],
                              env=base, capture_output=True, text=True, timeout=60)

    def bootstraps(self):
        return [line for line in self.calls.read_text().splitlines() if line.startswith("launchctl bootstrap")]

    def test_a_refused_bootstrap_is_retried_once(self):
        result = self.run_script("install", "demo", env={"CRON_TEST_BOOTSTRAP_FAILS": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("installed: demo", result.stdout)
        self.assertNotIn("failed:", result.stdout + result.stderr)
        self.assertEqual(len(self.bootstraps()), 2)

    def test_a_bootstrap_refused_twice_is_reported_failed(self):
        result = self.run_script("install", "demo", env={"CRON_TEST_BOOTSTRAP_FAILS": "99"})
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, out)
        self.assertIn("failed: demo (Bootstrap failed: 5: Input/output error)", out)
        self.assertNotIn("installed:", out)
        self.assertEqual(len(self.bootstraps()), 2)
        self.assertNotIn("launchctl enable", self.calls.read_text())

    def test_install_all_goes_on_and_names_the_failed_jobs(self):
        self.fx.write_job("other", 'JOB_SCHEDULE="0 * * * *"\nJOB_COMMAND="true"\n')
        result = self.run_script("install", "--all", env={"CRON_TEST_BOOTSTRAP_FAILS": "99"})
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, out)
        self.assertIn("failed: demo (", out)
        self.assertIn("failed: other (", out)
        self.assertNotIn("installed:", out)
        self.assertIn("install failed for: demo other", result.stderr)
        self.assertEqual(len(self.bootstraps()), 4)

    def test_bootstrap_waits_for_the_label_to_leave_launchd(self):
        # launchd still holds the label for a moment after `bootout` returns:
        # the stub keeps answering `print` for two polls after `bootout`,
        # then removes the file that holds it. The old fixed half-second
        # sleep did not wait. The polls' `sleep` returns at once.
        held = self.fx.tmp / "held"
        held.write_text("")
        polls = self.fx.tmp / "polls"
        # A folder of its own: run_script rewrites stub_bin's launchctl.
        stub = self.fx.tmp / "teardown-bin"
        stub.mkdir()
        instant_sleep(stub)
        launchctl = stub / "launchctl"
        text = (stub_bin(self.fx.tmp) / "launchctl").read_text().replace(
            'case "$1" in\n',
            'case "$1" in\n'
            f'  bootout) : > \'{polls}\'; exit 0 ;;\n'
            f'  print) if [ -e \'{polls}\' ]; then\n'
            f'      [ $(wc -c < \'{polls}\') -lt 2 ] || rm -f \'{held}\'\n'
            f'      printf x >> \'{polls}\'\n'
            f'    fi\n'
            f'    [ -e \'{held}\' ] || exit 1\n'
            f'    printf \'\\tstdout path = %s\\n\' \'{self.fx.folder}/logs/demo.log\' ;;\n', 1)
        launchctl.write_text(text)
        launchctl.chmod(launchctl.stat().st_mode | stat.S_IXUSR)
        result = self.run_script("install", "demo", env={"CRON_TEST_HELD": "1", "PATH": self.fx.path(stub)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls.read_text().splitlines()
        after = calls[calls.index(next(c for c in calls if c.startswith("launchctl bootout"))) + 1:]
        before_bootstrap = after[:after.index(self.bootstraps()[0])]
        self.assertGreaterEqual(sum(c.startswith("launchctl print") for c in before_bootstrap), 2, calls)
        self.assertFalse(held.exists())


# What a `launchctl` stub asks of a lock file: `held` when another open file
# holds its flock, `free` when this one could take it. A fresh open is a file
# description of its own, so the stub's inherited fd 8 does not answer for it.
PROBE_LOCK = ("import fcntl, sys\n"
              "f = open(sys.argv[1], 'a')\n"
              "try:\n"
              "    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
              "    print('free')\n"
              "except BlockingIOError:\n"
              "    print('held')\n")


class InstallRespectsTheJobLockTest(unittest.TestCase):
    """sd:3317. `install` and `uninstall` leave a running job alone.

    REGRESSION. Both booted the label out whenever launchd held it, and
    `bootout` sends TERM to the run: a reinstall on a satellite killed a lane
    run mid-ship, and the lane recorded the runner dead with its entry running.
    They now hold the job's own lock (the `flock` a run takes, sd:1251) from
    before the plist is written until the label is back, and refuse while a run
    holds it. launchctl is stub_bin's, with launchd's label state kept in a
    file per label: loaded until `bootout`, loaded again on `bootstrap`.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.calls = self.fx.tmp / "launchctl-calls"
        self.calls.write_text("")
        self.fx.write_job("demo", 'JOB_SCHEDULE="*/10 * * * *"\nJOB_COMMAND="true"\n')
        self.agents = self.fx.home / "Library" / "LaunchAgents"
        self.agents.mkdir(parents=True)

    def plist(self, job="demo"):
        return self.agents / f"{LABEL_PREFIX}.cron.{job}.plist"

    def lock(self, job="demo"):
        return self.fx.logs / f".{job}.flock"

    def hold(self, job="demo"):
        """Take the job's lock the way a run in progress holds it."""
        held = open(self.lock(job), "a")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def lock_is_free(self, job="demo"):
        probe = subprocess.run([sys.executable, "-c", PROBE_LOCK, str(self.lock(job))],
                               capture_output=True, text=True, check=True)
        return probe.stdout.strip() == "free"

    def launchd(self, name="launchd-bin", on_bootout="", on_bootstrap="", stdout=True):
        """stub_bin's launchctl in a folder of its own, holding every label
        until `bootout` and again after `bootstrap`. `on_*` run first. Its
        `print` names the label's log unless `stdout` is false."""
        folder = self.fx.tmp / name
        if folder.exists():
            return folder
        folder.mkdir()
        launchctl = folder / "launchctl"
        gone =f"{self.fx.tmp}/gone."
        launchctl.write_text((stub_bin(self.fx.tmp) / "launchctl").read_text().replace(
            'case "$1" in\n',
            f'gone="{gone}$(basename "${{3:-$2}}" .plist)"\n'
            'case "$1" in\n'
            '  print) [ ! -e "$gone" ] || exit 1\n'
            + (f'    printf \'\\tstdout path = %s/%s.log\\n\' "${{CRON_TEST_STDOUT_DIR:-{self.fx.folder}/logs}}" "${{2##*.cron.}}"\n'
               if stdout else '') +
            # launchd names the plist's WorkingDirectory, the checkout it
            # runs; unset, the stub names none, as older tests expect.
            '    [ -z "${CRON_TEST_WORKDIR:-}" ] || printf \'\\tworking directory = %s\\n\' "$CRON_TEST_WORKDIR"\n'
            '    exit 0 ;;\n'
            f'  bootout) {on_bootout}touch "$gone"; exit 0 ;;\n'
            f'  bootstrap) {on_bootstrap}rm -f "$gone"; exit 0 ;;\n', 1))
        launchctl.chmod(launchctl.stat().st_mode | stat.S_IXUSR)
        return folder

    def run_script(self, *args, path=None, env=None, shell="sh", cwd=None):
        env = {"PATH": path or self.fx.path(self.launchd()),
               "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
               "CRON_TEST_CALLS": str(self.calls),
               # As Fixture.exec_job: a run here files nothing with the
               # real `sd` on PATH (review of sd:14080).
               "SD_REPORT_BIN": "/usr/bin/true",
               "PROBE_LOCK": PROBE_LOCK, **(env or {})}
        return subprocess.run([shell, str(self.fx.folder / "cron-jobs.sh"), *args],
                              env=env, cwd=cwd, capture_output=True, text=True, timeout=60)

    def bootouts(self):
        return [line for line in self.calls.read_text().splitlines() if line.startswith("launchctl bootout")]

    def test_install_refuses_while_a_run_holds_the_lock(self):
        self.plist().write_text("the plist launchd holds\n")
        self.hold()
        result = self.run_script("install", "demo")
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
        self.assertNotIn("installed:", out)
        self.assertEqual(self.bootouts(), [])
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())
        # Unwritten, so `verify` still reads it STALE and the next install retries.
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_a_legacy_plist_and_a_deferred_move_keep_a_home_run(self):
        # sd:13917 (2): launchd still holds a plist naming the checkout's
        # logs/, which holds files while the move waits, so install took
        # logs/' lock and booted out a run that holds HOME's.
        old = self.fx.folder / "logs"
        (old / "demo.log").write_text("older code\n")
        # Another job's run in logs/ makes the move wait.
        other = open(old / ".other.flock", "a")
        self.addCleanup(other.close)
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.hold()
        for verb in ("install", "uninstall"):
            with self.subTest(verb=verb):
                self.plist().write_text("the plist launchd holds\n")
                result = self.run_script(verb, "demo")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
                self.assertEqual(self.bootouts(), [])

    def test_a_free_lock_in_logs_still_needs_homes_lock(self):
        # sd:14220: the test above moves demo's files, so it reads HOME's
        # lock alone. Here a report waits beside a log in both places: the
        # unit stays in logs/, whose lock is free, while a run holds HOME's.
        old = self.fx.folder / "logs"
        (old / "demo.log").write_text("older code\n")
        (old / ".demo.unreported").write_text("waiting\n")
        (self.fx.logs / "demo.log").write_text("the running run\n")
        self.hold()
        for verb in ("install", "uninstall"):
            with self.subTest(verb=verb):
                self.plist().write_text("the plist launchd holds\n")
                result = self.run_script(verb, "demo")
                self.assertTrue((old / ".demo.flock").exists(), "logs/' own lock was not taken")
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
                self.assertEqual(self.bootouts(), [])

    def test_uninstall_refuses_while_a_run_holds_the_lock(self):
        self.plist().write_text("the plist launchd holds\n")
        self.hold()
        result = self.run_script("uninstall", "demo")
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
        self.assertNotIn("uninstalled:", out)
        self.assertEqual(self.bootouts(), [])
        self.assertTrue(self.plist().exists())

    def test_uninstall_fails_while_launchd_still_holds_the_label(self):
        # REGRESSION sd:14591. A bootout launchd refused was swallowed:
        # the plist went and uninstall said `uninstalled:`, so the cron
        # stage installed a renamed job's new name beside the old one.
        self.plist().write_text("the plist launchd holds\n")
        # The bounded wait runs out in polls, not seconds (sd:14665).
        stub = instant_sleep(self.launchd("refuses", on_bootout="exit 5; "))
        result = self.run_script("uninstall", "demo", path=self.fx.path(stub))
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertEqual(slept(stub), ["0.5"] * 20, "the wait polls to its bound")
        self.assertIn("demo: launchd still holds the label after bootout", result.stderr)
        self.assertNotIn("uninstalled:", out)
        self.assertTrue(self.plist().exists(), "kept, so the next uninstall retries")
        self.assertTrue(self.lock_is_free())

    def test_uninstall_all_skips_only_the_busy_job(self):
        self.fx.write_job("other", 'JOB_SCHEDULE="0 * * * *"\nJOB_COMMAND="true"\n')
        self.plist().write_text("demo\n")
        self.plist("other").write_text("other\n")
        self.hold()
        result = self.run_script("uninstall", "--all")
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, out)
        self.assertIn("uninstalled: other", result.stdout)
        self.assertIn("uninstall failed for: demo", result.stderr)
        self.assertEqual(self.bootouts(), [f"launchctl bootout gui/{os.getuid()}/{LABEL_PREFIX}.cron.other"])
        self.assertTrue(self.plist().exists())
        self.assertFalse(self.plist("other").exists())

    def test_install_all_skips_only_the_busy_job(self):
        self.fx.write_job("other", 'JOB_SCHEDULE="0 * * * *"\nJOB_COMMAND="true"\n')
        self.hold()
        result = self.run_script("install", "--all")
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, out)
        self.assertIn("installed: other", result.stdout)
        self.assertIn("install failed for: demo", result.stderr)
        self.assertEqual(self.bootouts(), [f"launchctl bootout gui/{os.getuid()}/{LABEL_PREFIX}.cron.other"])
        self.assertFalse(self.plist().exists())

    def test_without_a_run_both_proceed_as_before(self):
        """PIN: a free lock changes nothing, and neither leaves it held."""
        installed = self.run_script("install", "demo")
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        self.assertIn("installed: demo", installed.stdout)
        self.assertTrue(self.lock_is_free())
        uninstalled = self.run_script("uninstall", "demo")
        self.assertEqual(uninstalled.returncode, 0, uninstalled.stdout + uninstalled.stderr)
        self.assertIn("uninstalled: demo", uninstalled.stdout)
        self.assertEqual(len(self.bootouts()), 2, self.calls.read_text())
        self.assertFalse(self.plist().exists())
        self.assertTrue(self.lock_is_free())

    def test_the_lock_is_held_across_bootout_and_bootstrap_and_released_per_job(self):
        """A slot that fires mid-install skips rather than starting a run the
        bootout would kill, and `--all` lets each job's lock go once that job
        is back in launchd."""
        self.fx.write_job("other", 'JOB_SCHEDULE="0 * * * *"\nJOB_COMMAND="true"\n')
        probe = (f'echo "$1 $(basename "${{3:-$2}}") $(\'{sys.executable}\' -c "$PROBE_LOCK" '
                 f'\'{self.lock()}\')" >> \'{self.fx.tmp}/probes\'; ')
        result = self.run_script("install", "--all", path=self.fx.path(
            self.launchd("probe-bin", on_bootout=probe, on_bootstrap=probe)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        probes = (self.fx.tmp / "probes").read_text().splitlines()
        self.assertEqual(probes, [
            f"bootout {LABEL_PREFIX}.cron.demo held",
            f"bootstrap {LABEL_PREFIX}.cron.demo.plist held",
            f"bootout {LABEL_PREFIX}.cron.other free",
            f"bootstrap {LABEL_PREFIX}.cron.other.plist free",
        ])

    def test_an_install_killed_after_bootout_leaves_no_lock_and_a_rerun_finishes(self):
        """The step between unload and load: the kernel drops the lock with
        the killed shell, and the next install bootstraps the unloaded label."""
        killed = self.run_script("install", "demo", path=self.fx.path(
            self.launchd("kill-bin", on_bootout="touch \"$gone\"; kill -9 $PPID; ")))
        self.assertEqual(killed.returncode, -signal.SIGKILL, killed.stdout + killed.stderr)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())
        self.assertTrue(self.lock_is_free())
        rerun = self.run_script("install", "demo")
        self.assertEqual(rerun.returncode, 0, rerun.stdout + rerun.stderr)
        self.assertIn("installed: demo", rerun.stdout)
        self.assertIn("launchctl bootstrap", self.calls.read_text())

    def test_a_label_another_checkout_installed_is_judged_by_that_checkouts_lock(self):
        """REGRESSION (codex pre-review). The loaded plist runs the checkout
        that installed it, and that checkout's run locks its own logs/: a
        worktree, or a clone that moved. This checkout's lock is free."""
        other = self.fx.tmp / "other-checkout" / "local-cron-jobs" / "logs"
        other.mkdir(parents=True)
        held = open(other / ".demo.flock", "a")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.plist().write_text("the plist launchd holds\n")
        for verb in ("install", "uninstall"):
            result = self.run_script(verb, "demo", env={"CRON_TEST_STDOUT_DIR": str(other)})
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
        self.assertEqual(self.bootouts(), [])
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")
        self.assertTrue(self.lock_is_free())

    def hold_in_checkout(self, checkout=None, job="demo"):
        """A run whose files stayed in a checkout's logs/ at the move
        (sd:14065): it writes and locks there, not in HOME's folder."""
        logs = (checkout or self.fx.folder) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / f"{job}.log").write_text("the running run\n")
        held = open(logs / f".{job}.flock", "a")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return logs

    def test_install_of_an_unloaded_job_refuses_while_its_checkout_run_holds_the_lock(self):
        """REGRESSION (lane review of sd:14065). A hand run kept its files
        in the checkout's logs/ and locks there. With no label loaded the
        lock install tested was HOME's, free, so it bootstrapped the
        label under the run. It now tests the folder the job's files
        are in, the lock the move waits on."""
        self.hold_in_checkout()
        gone = self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"
        gone.touch()
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())
        self.assertFalse(self.plist().exists())

    def test_a_label_logging_to_home_is_judged_by_its_checkouts_held_lock(self):
        """Class pass of the same review: a label this checkout installed
        logs to HOME's folder, but its checkout's run whose files stayed
        locks the checkout's logs/. install and uninstall both refused
        nothing; each now refuses, and boots nothing out."""
        self.hold_in_checkout()
        self.plist().write_text("the plist launchd holds\n")
        for verb in ("install", "uninstall"):
            result = self.run_script(verb, "demo", env={"CRON_TEST_STDOUT_DIR": str(self.fx.logs)})
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
        self.assertEqual(self.bootouts(), [])
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_a_label_logging_to_home_from_another_checkout_uses_that_checkouts_lock(self):
        """Class pass: the label's checkout is the one launchd names as
        its working directory, a worktree or a moved clone, not this one."""
        other = self.fx.tmp / "other-checkout" / "local-cron-jobs"
        self.hold_in_checkout(other)
        self.plist().write_text("the plist launchd holds\n")
        env = {"CRON_TEST_STDOUT_DIR": str(self.fx.logs), "CRON_TEST_WORKDIR": str(other)}
        for verb in ("install", "uninstall"):
            result = self.run_script(verb, "demo", env=env)
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
        self.assertEqual(self.bootouts(), [])

    def test_uninstall_keeps_a_pending_helper_while_a_checkout_run_holds_the_lock(self):
        """Class pass: uninstall with no label loaded but a queued helper
        takes the run lock to cancel it. HOME's free lock let it cancel
        under a run whose files stayed in the checkout's logs/."""
        self.hold_in_checkout()
        self.helper_plist().write_text("helper\n")
        gone = self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"
        gone.touch()
        result = self.run_script("uninstall", "demo")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
        self.assertTrue(self.helper_plist().exists())
        self.assertEqual(self.bootouts(), [])

    def test_the_helper_waits_on_a_checkout_runs_lock_for_a_label_logging_home(self):
        """PIN, class pass: the helper the run queued waits for the lock
        the run holds in the checkout's logs/, then installs."""
        self.hold_in_checkout()
        self.helper_plist().write_text("helper\n")
        result = self.run_script("reinstall-after-run", "demo",
                                 env={"CRON_TEST_STDOUT_DIR": str(self.fx.logs),
                                      "CRON_JOBS_REINSTALL_WAIT": "1"})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("demo: a run still holds the lock", result.stderr)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())

    def test_a_checkout_unit_with_no_run_installs_and_lets_the_lock_go(self):
        """PIN: files that wait with no run holding them refuse nothing."""
        logs = self.fx.folder / "logs"
        (logs / "demo.log").write_text("an earlier run\n")
        gone = self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"
        gone.touch()
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("installed: demo", result.stdout)
        self.assertTrue(self.lock_is_free())

    def test_a_loaded_label_that_names_no_log_is_refused(self):
        """Every plist this script wrote names its log; without one the run's
        lock is unknown, and unknown is not free."""
        self.plist().write_text("the plist launchd holds\n")
        for verb in ("install", "uninstall"):
            result = self.run_script(verb, "demo", path=self.fx.path(self.launchd("bare-bin", stdout=False)))
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("launchd names no log", result.stderr)
        self.assertEqual(self.bootouts(), [])

    def helper_plist(self, job="demo"):
        state = self.fx.home / ".local" / "state" / "cron-jobs"
        state.mkdir(parents=True, exist_ok=True)
        return state / f"{LABEL_PREFIX}.cron-reinstall.{job}.plist"

    def test_the_logs_move_queues_a_reinstall_of_a_plist_naming_the_checkout(self):
        """sd:14080: a plist installed before the move still names the
        checkout's logs/, so launchd opened <job>.log there before each
        run and the next move parked it (40 park folders in an hour).
        The move now hands each such job to the reinstall helper, whose
        plist logs to HOME; a plist logging to HOME is left alone, and a
        queued helper is not queued again."""
        self.fx.write_job("other", 'JOB_SCHEDULE="0 * * * *"\nJOB_COMMAND="true"\n')
        self.plist().write_text(f"<string>{self.fx.folder}/logs/demo.log</string>\n")
        self.plist("other").write_text(f"<string>{self.fx.logs}/other.log</string>\n")
        stale = self.run_script("verify", "demo")
        self.assertIn("STALE   demo", stale.stdout)
        (self.fx.folder / "logs" / "demo.log").write_text("launchd opened this\n")
        result = self.run_script("exec", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("deferred: demo", result.stderr + (self.fx.logs / "demo.log").read_text())
        self.assertEqual(sorted(p.name for p in (self.fx.folder / "logs").iterdir()), [".gitkeep"])
        helper = self.helper_plist().read_text()
        self.assertIn(f"<string>{self.fx.logs}/demo.log</string>", helper)
        self.assertFalse(self.helper_plist("other").exists())
        (self.fx.folder / "logs" / "demo.log").write_text("launchd opened this again\n")
        again = self.run_script("exec", "demo")
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertNotIn("deferred: demo", again.stderr)
        self.assertEqual(self.calls.read_text().count("launchctl bootstrap"), 1)

    def test_a_run_through_run_script_files_no_report_with_the_sd_on_path(self):
        """Review of sd:14080: the tests above run `exec` through
        run_script, which named no report sink, so each run filed a
        synthetic job report with whatever `sd` PATH held: on the
        operator's machine, the workflow database. run_script now names
        a sink that records nothing, as Fixture.exec_job does."""
        front = self.fx.tmp / "sd-bin"
        front.mkdir()
        seen = self.fx.tmp / "sd-calls"
        (front / "sd").write_text(f'#!/bin/sh\necho "$*" >> "{seen}"\n')
        (front / "sd").chmod(0o755)
        self.stale_checkout_plist()
        for name in ("launchd-bin", "probe-bin"):
            path = self.fx.path(front, self.launchd(name))
            result = self.run_script("exec", "demo", path=path)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(seen.exists(), seen.read_text() if seen.exists() else "")

    def stale_checkout_plist(self):
        self.plist().write_text(f"<string>{self.fx.folder}/logs/demo.log</string>\n")
        (self.fx.folder / "logs" / "demo.log").write_text("launchd opened this\n")

    def test_only_a_run_queues_the_reinstall_after_a_move(self):
        """Review of sd:14080: the queue ran at the top of every command,
        so a read-only one (list, verify, status, dirs, logs) or one
        refused (a usage error, `install --all` under a profile)
        reinstalled jobs. Only a run of a job queues it. `help` moves no
        log at all (sd:14001): the log stays where it is."""
        for args, env in ((["list"], {}), (["verify", "demo"], {}), (["status"], {}), (["dirs"], {}),
                          (["logs", "demo"], {}), (["help"], {}), (["install"], {}), (["watchdog"], {}),
                          (["uninstall"], {}),
                          (["install", "--all"], {"MACHINE_SETUP_PROFILE": "satellite"})):
            with self.subTest(args=args):
                self.stale_checkout_plist()
                self.run_script(*args, env=env)
                left = [".gitkeep", "demo.log"] if args == ["help"] else [".gitkeep"]
                self.assertEqual(sorted(p.name for p in (self.fx.folder / "logs").iterdir()), left)
                self.assertFalse(self.helper_plist().exists())
                self.assertNotIn("launchctl bootstrap", self.calls.read_text())

    def test_the_run_that_moves_its_logs_holds_its_lock_before_the_helper_loads(self):
        """Review of sd:14080: the queue ran before the triggering run
        took its lock, so the helper found the lock free, installed, and
        its bootout stopped that run. The run now queues under its lock,
        and the helper waits for it."""
        self.stale_checkout_plist()
        seen = self.fx.tmp / "lock-at-bootstrap"
        probe = f'python3 -c "$PROBE_LOCK" "{self.lock()}" >> "{seen}"; '
        result = self.run_script("exec", "demo", path=self.fx.path(self.launchd("probe-bin", on_bootstrap=probe)))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(seen.read_text(), "held\n")

    def test_a_run_that_reinstalls_its_own_job_hands_it_to_a_helper(self):
        """sd:9826. machine-setup-update-nightly runs the cron stage, which
        found its own plist stale and asked to reinstall it: refused under its
        own run's lock every night, so status --fail-on-drift failed the job.
        Asked from inside that run, install now bootstraps a one-shot helper
        label that reinstalls the job once the run ends; the run goes on."""
        self.plist().write_text("the plist launchd holds\n")
        self.hold()
        result = self.run_script("install", "demo", env={"CRON_JOBS_RUN": "demo"})
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("deferred: demo", result.stdout)
        self.assertNotIn(f"{LABEL_PREFIX}.cron.demo", "\n".join(self.bootouts()))
        self.assertIn(f"launchctl bootstrap gui/{os.getuid()} {self.helper_plist()}",
                      self.calls.read_text())
        helper = self.helper_plist().read_text()
        self.assertIn(f"<string>{LABEL_PREFIX}.cron-reinstall.demo</string>", helper)
        self.assertIn("<string>reinstall-after-run</string>", helper)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_a_helper_launchd_refuses_fails_the_install_and_leaves_no_plist(self):
        self.hold()
        result = self.run_script("install", "demo", env={"CRON_JOBS_RUN": "demo"},
                                 path=self.fx.path(self.launchd("refuse-bin", on_bootstrap="echo refused >&2; exit 5; ")))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"failed: demo (helper {LABEL_PREFIX}.cron-reinstall.demo: refused)", result.stderr)
        self.assertNotIn("deferred:", result.stdout)
        self.assertFalse(self.helper_plist().exists())

    def test_the_helper_starts_under_the_job_launcher(self):
        """Lane review: the helper started bare /bin/bash, so in a checkout
        under ~/Documents TCC could refuse it the reinstall script; the
        bootstrap still passed, install said deferred, and nothing
        reinstalled the job or left a failure record. It starts under
        job-launch, as every job does (sd:6456)."""
        self.plist().write_text("the plist launchd holds\n")
        self.hold()
        result = self.run_script("install", "demo", env={"CRON_JOBS_RUN": "demo"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = plistlib.loads(self.helper_plist().read_bytes())["ProgramArguments"]
        launcher = self.fx.home / ".local/libexec/system-tools/job-launch"
        self.assertEqual(args[:2], [str(launcher), "/bin/bash"])

    def test_a_helper_replaced_while_launchd_tears_the_old_one_down(self):
        """Lane review: a failed run left its helper loaded. `bootout`
        returns before launchd lets the label go, and a bootstrap of the
        occupied label is refused; the request plist was then removed and
        no helper was left to reinstall the job. The replacement now waits
        for the old helper to leave launchd first."""
        self.plist().write_text("the plist launchd holds\n")
        self.hold()
        slow = self.launchd("slow-helper-bin",
            on_bootout='(sleep 1; touch "$gone") >/dev/null 2>&1 & exit 0; ',
            on_bootstrap='[ -e "$gone" ] || { echo "Bootstrap failed: 5: '
                         'Input/output error" >&2; exit 5; }; ')
        result = self.run_script("install", "demo", env={"CRON_JOBS_RUN": "demo"},
                                 path=self.fx.path(slow))
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("deferred: demo", result.stdout)
        self.assertTrue(self.helper_plist().exists())

    def test_another_jobs_run_is_still_refused(self):
        """PIN: only the run's own job is deferred; any other waits as before."""
        self.plist().write_text("the plist launchd holds\n")
        self.hold()
        result = self.run_script("install", "demo", env={"CRON_JOBS_RUN": "other"})
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("demo: a run is in progress; retry after it ends", result.stderr)
        self.assertFalse(self.helper_plist().exists())

    def test_a_step_of_a_runner_defers_the_runners_reinstall(self):
        """sd:13527: a runner job runs its steps with `run`, so a step's
        CRON_JOBS_RUN names the runner first. machine-setup-update, a
        step of the maintenance runner, reinstalls a stale runner plist
        under the runner's own lock: it defers, as the job's own run does."""
        self.plist().write_text("the plist launchd holds\n")
        self.hold()
        result = self.run_script("install", "demo",
                                 env={"CRON_JOBS_RUN": "demo machine-step"})
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("deferred: demo", result.stdout)

    def test_the_helper_installs_once_the_run_ends_and_removes_itself(self):
        self.helper_plist().write_text("helper\n")
        result = self.run_script("reinstall-after-run", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("installed: demo", result.stdout)
        self.assertFalse(self.helper_plist().exists())
        self.assertEqual(self.bootouts()[-1],
                         f"launchctl bootout gui/{os.getuid()}/{LABEL_PREFIX}.cron-reinstall.demo")
        self.assertTrue(self.lock_is_free())

    def test_the_helper_gives_up_on_a_run_that_outlasts_its_wait(self):
        self.plist().write_text("the plist launchd holds\n")
        self.helper_plist().write_text("helper\n")
        self.hold()
        result = self.run_script("reinstall-after-run", "demo",
                                 env={"CRON_JOBS_REINSTALL_WAIT": "1"})
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("demo: a run still holds the lock after 1 s", result.stderr)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")
        self.assertFalse(self.helper_plist().exists())
        self.assertEqual(self.bootouts(),
                         [f"launchctl bootout gui/{os.getuid()}/{LABEL_PREFIX}.cron-reinstall.demo"])

    def test_the_helper_removes_itself_when_the_job_file_is_gone(self):
        """Review blocker: load_job exits on a missing job file, and that
        exit skipped the helper's cleanup, so launchd kept its label and
        the cron stage read the job PENDING for ever."""
        self.helper_plist().write_text("helper\n")
        (self.fx.jobs / "demo.job").unlink()
        result = self.run_script("reinstall-after-run", "demo")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.helper_plist().exists())
        self.assertEqual(self.bootouts(),
                         [f"launchctl bootout gui/{os.getuid()}/{LABEL_PREFIX}.cron-reinstall.demo"])

    def test_a_plist_that_cannot_be_written_unloads_nothing(self):
        """Review blocker: the helper calls install in an `||` list, where
        errexit is off, so a failed plist write went on to bootout and
        bootstrap and reported `installed:`."""
        self.plist().write_text("the plist launchd holds\n")
        self.helper_plist().write_text("helper\n")
        self.agents.chmod(0o500)
        self.addCleanup(self.agents.chmod, 0o700)
        result = self.run_script("reinstall-after-run", "demo")
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertNotIn("installed:", out)
        self.assertIn("demo: could not write", result.stderr)
        self.assertNotIn(f"{LABEL_PREFIX}.cron.demo", "\n".join(self.bootouts()))
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def failed_marker(self, job="demo"):
        return self.helper_plist(job).with_name(f"{LABEL_PREFIX}.cron.{job}.reinstall.failed")

    def test_uninstall_cancels_a_pending_reinstall(self):
        """Review blocker: an uninstall between the run's end and the
        helper's install was undone by the helper. uninstall removes the
        helper's plist under the job's lock; the helper, holding that lock,
        installs only while its plist is still there."""
        self.helper_plist().write_text("helper\n")
        self.failed_marker().write_text("old\n")
        result = self.run_script("uninstall", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.helper_plist().exists())
        self.assertFalse(self.failed_marker().exists())
        self.assertIn(f"launchctl bootout gui/{os.getuid()}/{LABEL_PREFIX}.cron-reinstall.demo",
                      self.bootouts())

    def test_a_direct_install_supersedes_a_queued_helper(self):
        """Lane review: a run from checkout A queued a helper while launchd
        ran checkout B's plist; an install from B then succeeded. When A's
        run ended its helper put A's plist back over B's newer install. A
        successful direct install now drops the queued request, so the
        helper cancels."""
        self.helper_plist().write_text("helper\n")
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.helper_plist().exists())
        before = len(self.calls.read_text().splitlines())
        result = self.run_script("reinstall-after-run", "demo")
        self.assertIn("demo: reinstall cancelled", result.stdout, result.stdout + result.stderr)
        after = self.calls.read_text().splitlines()[before:]
        self.assertFalse([c for c in after if c.startswith("launchctl bootstrap")], after)

    def test_a_cancelled_helper_installs_nothing(self):
        result = self.run_script("reinstall-after-run", "demo")
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("demo: reinstall cancelled", result.stdout)
        self.assertNotIn("installed:", out)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())
        self.assertFalse(self.plist().exists())
        self.assertFalse(self.failed_marker().exists())

    def test_a_helper_waits_on_the_requesting_runs_lock_too(self):
        """Review: the helper waited only on the lock the loaded label
        names. Checkout A installed the job; a manual run from this
        checkout asked for its own reinstall, and the helper, finding
        A's lock free, loaded this checkout's plist while the run still
        held this checkout's lock, so the next slot skipped."""
        self.plist().write_text("the plist launchd holds\n")
        self.helper_plist().write_text("helper\n")
        other = self.fx.tmp / "checkout-a" / "logs"
        other.mkdir(parents=True)
        self.hold()
        result = self.run_script("reinstall-after-run", "demo",
                                 env={"CRON_JOBS_REINSTALL_WAIT": "1",
                                      "CRON_TEST_STDOUT_DIR": str(other)})
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("a run still holds the lock after 1 s", result.stderr)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())
        self.assertEqual(self.bootouts(), [f"launchctl bootout gui/{os.getuid()}/{LABEL_PREFIX}.cron-reinstall.demo"])

    def test_a_failed_helper_leaves_a_record_and_a_success_clears_it(self):
        """Review blocker: a helper failure reached only the job log, after
        the night's report. It now leaves logs/.<job>.reinstall.failed,
        which the cron stage reports as FAILED, a drift word."""
        self.helper_plist().write_text("helper\n")
        self.hold()
        result = self.run_script("reinstall-after-run", "demo",
                                 env={"CRON_JOBS_REINSTALL_WAIT": "1"})
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("a run still holds the lock after 1 s", self.failed_marker().read_text())

    def test_a_helper_success_clears_the_failure_record(self):
        self.helper_plist().write_text("helper\n")
        self.failed_marker().write_text("an earlier failure\n")
        result = self.run_script("reinstall-after-run", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("installed: demo", result.stdout)
        self.assertFalse(self.failed_marker().exists())

    def test_a_direct_install_clears_the_failure_record(self):
        """Review blocker: only the helper's success or uninstall cleared
        the record, so a job fixed by hand (`install <job>`, or a hand-run
        update) read FAILED in every status after its plist verified."""
        self.failed_marker().write_text("an earlier failure\n")
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("installed: demo", result.stdout)
        self.assertFalse(self.failed_marker().exists())

    def test_a_refused_install_keeps_the_failure_record(self):
        """PIN: a failed install is no repair; the record stays."""
        self.failed_marker().write_text("an earlier failure\n")
        self.hold()
        result = self.run_script("install", "demo")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.failed_marker().exists())

    def launchd_with(self, name, case):
        """self.launchd()'s stub with one more `case` arm, matched first."""
        folder = self.launchd(name)
        stub = folder / "launchctl"
        text = stub.read_text().replace('case "$1" in\n', 'case "$1" in\n' + case, 1)
        stub.write_text(text)
        return folder

    def test_a_replacement_that_fails_to_load_restores_the_previous_agent(self):
        """Review round 4: a refused bootstrap left the job unloaded, so it
        could not run its next slot or retry. The previous plist goes back
        and is loaded again; verify still reads it STALE."""
        self.plist().write_text("the plist launchd holds\n")
        path = self.fx.path(self.launchd_with("restore-bin",
            '  bootstrap) grep -q "the plist launchd holds" "$3" || { echo refused >&2; exit 5; } ;;\n'))
        result = self.run_script("install", "demo", path=path)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed: demo (refused); restored the previous plist", result.stderr)
        self.assertNotIn("installed:", result.stdout)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")
        self.assertFalse((self.agents / f"{LABEL_PREFIX}.cron.demo.plist.prev").exists())
        bootstraps = [c for c in self.calls.read_text().splitlines() if c.startswith("launchctl bootstrap")]
        self.assertEqual(len(bootstraps), 3, bootstraps)

    def test_a_first_rollback_copy_launchd_refuses_is_kept(self):
        """A seed launchd refuses on restore is never reported restored,
        and stays: a refusal and a transient fault look the same, and it
        is the only rollback copy (review, supersedes 84a6a856)."""
        self.plist().write_text("untested by launchd\n")
        path = self.fx.path(self.launchd_with("unproven-bin",
            '  bootstrap) echo refused >&2; exit 5 ;;\n'))
        result = self.run_script("install", "demo", path=path)
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, out)
        self.assertNotIn("restored the previous plist", out)
        self.assertIn("the previous plist did not load either", out)
        state = self.fx.home / ".local/state/cron-jobs"
        self.assertEqual((state / f"{LABEL_PREFIX}.cron.demo.accepted").read_text(),
                         "untested by launchd\n", out)

    def test_a_transient_refusal_keeps_the_first_rollback_copy(self):
        """Review: a transient launchd error on the seed's first restore
        deleted the only rollback copy, as if launchd had refused it for
        good. bootstrap's error cannot tell the two apart, so the seed
        stays, and the next install restores it."""
        self.plist().write_text("the plist launchd holds\n")
        once = self.fx.tmp / "seed-refused-once"
        path = self.fx.path(self.launchd_with("transient-bin",
            '  bootstrap) grep -q "the plist launchd holds" "$3" || '
            '{ echo refused >&2; exit 5; }\n'
            f'    [ -f "{once}" ] || {{ : > "{once}"; echo busy >&2; exit 5; }} ;;\n'))
        first = self.run_script("install", "demo", path=path)
        self.assertNotIn("restored the previous plist", first.stderr, first.stderr)
        state = self.fx.home / ".local/state/cron-jobs"
        self.assertEqual((state / f"{LABEL_PREFIX}.cron.demo.accepted").read_text(),
                         "the plist launchd holds\n", first.stderr)
        second = self.run_script("install", "demo", path=path)
        self.assertIn("restored the previous plist", second.stderr,
                      second.stdout + second.stderr)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_a_first_rollback_copy_launchd_loads_is_restored(self):
        """PIN: a loaded plist launchd takes again is
        kept, and a refused replacement goes back to it."""
        self.plist().write_text("the plist launchd holds\n")
        path = self.fx.path(self.launchd_with("prove-bin",
            '  bootstrap) grep -q "the plist launchd holds" "$3" || { echo refused >&2; exit 5; } ;;\n'))
        result = self.run_script("install", "demo", path=path)
        self.assertIn("restored the previous plist", result.stderr, result.stdout + result.stderr)
        state = self.fx.home / ".local/state/cron-jobs"
        self.assertEqual((state / f"{LABEL_PREFIX}.cron.demo.accepted").read_text(),
                         "the plist launchd holds\n")

    def test_a_failed_copy_back_keeps_the_first_rollback_copy(self):
        """Lane review cc29d7a3: a refused replacement, then a transient
        failure copying the unproven seed back, dropped the seed as if
        launchd had refused it. Only a refused load proves it bad; a
        failed copy keeps the only rollback copy for the next install."""
        self.plist().write_text("the plist launchd holds\n")
        folder = self.launchd_with("copy-fail-bin",
            '  bootstrap) echo refused >&2; exit 5 ;;\n')
        shim = folder / "cp"
        shim.write_text('#!/bin/sh\n'
                        'for a; do last=$a; done\n'
                        'case $last in *.cron.demo.plist.tmp) exit 1 ;; esac\n'
                        'exec /bin/cp "$@"\n')
        shim.chmod(0o755)
        result = self.run_script("install", "demo", path=self.fx.path(folder))
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, out)
        self.assertNotIn("no rollback copy is kept", out)
        state = self.fx.home / ".local/state/cron-jobs"
        self.assertEqual((state / f"{LABEL_PREFIX}.cron.demo.accepted").read_text(),
                         "the plist launchd holds\n", out)

    def test_an_install_killed_before_bootstrap_keeps_the_accepted_plist(self):
        """Lane review: an install killed between replacing the plist and
        bootstrap left an unproven plist; the next install copied it over
        .prev, so a refused bootstrap rolled back to the broken plist and
        left the job unloaded. The rollback point is the plist launchd
        last accepted, promoted only after a bootstrap succeeds."""
        self.plist().write_text("the plist launchd holds\n")
        killed = self.fx.path(self.launchd("kill-bin", on_bootstrap="kill -9 0; "))
        subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                       env={"PATH": killed, "HOME": str(self.fx.home),
                            "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                            "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK},
                       capture_output=True, text=True, timeout=60, start_new_session=True)
        self.assertNotEqual(self.plist().read_text(), "the plist launchd holds\n")
        path = self.fx.path(self.launchd_with("refuse-new-bin",
            '  bootstrap) grep -q "the plist launchd holds" "$3" || { echo refused >&2; exit 5; } ;;\n'))
        result = self.run_script("install", "demo", path=path)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed: demo (refused); restored the previous plist", result.stderr)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_an_interrupted_install_then_a_lint_failing_candidate_reloads_the_job(self):
        """Round 10: an install killed after bootout and before bootstrap
        left the job unloaded. The next install, its candidate refused by
        plutil, dropped the pending record and returned with the job still
        down every night. It now reloads the accepted plist first."""
        self.plist().write_text("the plist launchd holds\n")
        killed = self.fx.path(self.launchd("kill-bin", on_bootstrap="kill -9 0; "))
        subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                       env={"PATH": killed, "HOME": str(self.fx.home),
                            "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                            "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK},
                       capture_output=True, text=True, timeout=60, start_new_session=True)
        gone = self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"
        self.assertTrue(gone.exists(), "the killed install left the job loaded")
        stubs = self.fx.tmp / "refusing-plutil-bin"
        stubs.mkdir()
        (stubs / "plutil").write_text("#!/bin/sh\nexit 1\n")
        (stubs / "plutil").chmod(0o755)
        result = self.run_script("install", "demo",
                                 path=f"{stubs}{os.pathsep}{self.fx.path(self.launchd())}")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("demo: could not write", result.stderr)
        self.assertFalse(gone.exists(), "the accepted job is not loaded")
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def killed_install(self, name, case, extra=""):
        """An install whose launchctl runs `case` first, in its own session
        so `kill -9 0` ends only it; `extra` goes before PATH."""
        path = self.fx.path(self.launchd_with(name, case))
        subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                       env={"PATH": f"{extra}{path}", "HOME": str(self.fx.home),
                            "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                            "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK},
                       capture_output=True, text=True, timeout=60, start_new_session=True)

    def assert_a_lint_failing_install_reloads_the_accepted_job(self):
        gone = self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"
        self.assertTrue(gone.exists(), "the killed install left the job loaded")
        stubs = self.fx.tmp / "refusing-plutil-bin"
        stubs.mkdir()
        (stubs / "plutil").write_text("#!/bin/sh\nexit 1\n")
        (stubs / "plutil").chmod(0o755)
        result = self.run_script("install", "demo",
                                 path=f"{stubs}{os.pathsep}{self.fx.path(self.launchd())}")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(gone.exists(), "the accepted job is not loaded")
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    # The bootstrap of the accepted plist is the one killed: the old code
    # had removed the pending record before it, so nothing recovered.
    KILL_ON_RESTORE = ('  bootstrap) grep -q "the plist launchd holds" "$3" && kill -9 0\n'
                       '    echo refused >&2; exit 5 ;;\n')

    def test_a_rollback_killed_after_a_refused_bootstrap_still_recovers(self):
        """Review: the refused-bootstrap rollback removed the pending
        record before it reloaded the accepted plist. Killed in between,
        the job stayed unloaded and the next install had no trigger."""
        self.plist().write_text("the plist launchd holds\n")
        self.killed_install("kill-on-restore-bin", self.KILL_ON_RESTORE)
        self.assert_a_lint_failing_install_reloads_the_accepted_job()

    def test_a_rollback_killed_after_a_failed_replace_still_recovers(self):
        """Review: the failed-replace rollback removed the pending record
        before it reloaded the accepted plist, as the bootstrap one did."""
        self.plist().write_text("the plist launchd holds\n")
        stubs = self.fx.tmp / "failing-replace-bin"
        stubs.mkdir()
        mv = stubs / "mv"
        mv.write_text('#!/bin/sh\ncase "$1" in *.plist.new) exit 1 ;; esac\nexec /bin/mv "$@"\n')
        mv.chmod(0o755)
        self.killed_install("kill-on-restore-bin", self.KILL_ON_RESTORE, extra=f"{stubs}{os.pathsep}")
        self.assert_a_lint_failing_install_reloads_the_accepted_job()

    def test_a_recovery_killed_before_its_bootstrap_still_recovers(self):
        """Review: the interrupted-install recovery removed the pending
        record before it reloaded the accepted plist."""
        self.plist().write_text("the plist launchd holds\n")
        killed = self.fx.path(self.launchd("kill-bin", on_bootstrap="kill -9 0; "))
        subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                       env={"PATH": killed, "HOME": str(self.fx.home),
                            "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                            "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK},
                       capture_output=True, text=True, timeout=60, start_new_session=True)
        # The second install recovers first; its restore is killed.
        self.killed_install("kill-on-restore-bin", self.KILL_ON_RESTORE)
        self.assert_a_lint_failing_install_reloads_the_accepted_job()

    def test_a_helper_waits_for_an_uninstall_from_another_checkout(self):
        """Review: with no label loaded each checkout locked its own logs/,
        so a helper could read its marker, then bootstrap the job after
        another checkout's uninstall returned. Install and uninstall now
        share one per-user lock; the helper sees the cancellation."""
        self.helper_plist().write_text("helper\n")
        gone = self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"
        gone.touch()
        state = self.fx.home / ".local" / "state" / "cron-jobs"
        state.mkdir(parents=True, exist_ok=True)
        held = open(state / f"{LABEL_PREFIX}.cron.demo.install.flock", "a")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        env = {"PATH": self.fx.path(self.launchd()), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
               "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK,
               "REINSTALL_HELPER": "1"}
        helper = subprocess.Popen(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: helper.poll() is None and helper.kill())
        self.assertTrue(waits_on_the_install_lock(helper), "the helper never waited on the lock")
        # The other checkout's uninstall, done under the shared lock.
        self.helper_plist().unlink()
        held.close()
        out, err = helper.communicate(timeout=60)
        self.assertIn("demo: reinstall cancelled", out, out + err)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())

    def test_recovery_refuses_while_the_restored_labels_run_holds_its_lock(self):
        """Review: recovery locked this checkout's logs/ (no label loaded),
        then loaded an accepted plist whose logs are another checkout's.
        A run that started there was booted out unchecked. Recovery now
        takes the lock the restored label names before going on."""
        self.plist().write_text("an untested plist\n")
        self.accepted().write_text("the plist launchd holds\n")
        self.accepted().with_name(self.accepted().name + ".pending").write_text("an untested plist\n")
        gone = self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"
        gone.touch()
        other = self.fx.tmp / "other" / "logs"
        other.mkdir(parents=True)
        held = open(other / ".demo.flock", "a")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = self.run_script("install", "demo", env={"CRON_TEST_STDOUT_DIR": str(other)})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("demo: a run is in progress", result.stderr)
        self.assertEqual(self.bootouts(), [])
        self.assertFalse(gone.exists(), "the accepted job is not loaded")

    def test_recovery_refuses_while_a_checkout_run_holds_the_lock(self):
        """Class pass of the lane review of sd:14065: an interrupted
        install's recovery takes the run lock with no label loaded, the
        path the review named. A run whose files stayed in the
        checkout's logs/ holds that lock, and recovery loads nothing."""
        self.plist().write_text("an untested plist\n")
        self.accepted().write_text("the plist launchd holds\n")
        self.accepted().with_name(self.accepted().name + ".pending").write_text("an untested plist\n")
        gone = self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"
        gone.touch()
        self.hold_in_checkout()
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("demo: a run is in progress", result.stderr)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())
        self.assertTrue(gone.exists(), "nothing was loaded")

    def test_a_failed_promote_of_a_loaded_pending_plist_changes_nothing(self):
        """Review: recovery promoted a pending plist launchd holds with an
        unchecked mv. Failed, the install went on: its candidate overwrote
        the pending record and the rollback copy stayed an obsolete plist.
        It now refuses before anything is unloaded, record kept."""
        self.plist().write_text("the plist launchd holds\n")
        self.accepted().write_text("an obsolete plist\n")
        pending = self.accepted().with_name(self.accepted().name + ".pending")
        pending.write_text("the plist launchd holds\n")
        stubs = self.fx.tmp / "failing-promote-bin"
        stubs.mkdir()
        # Recovery copies the record (copy_whole: cp then mv); either fails.
        for tool in ("cp", "mv"):
            stub = stubs / tool
            stub.write_text(f'#!/bin/sh\ncase "$*" in *.pending*) exit 1 ;; esac\nexec /bin/{tool} "$@"\n')
            stub.chmod(0o755)
        result = self.run_script("install", "demo",
                                 path=f"{stubs}{os.pathsep}{self.fx.path(self.launchd())}")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("demo: could not save the loaded plist", result.stderr)
        self.assertEqual(self.bootouts(), [])
        self.assertEqual(pending.read_text(), "the plist launchd holds\n")
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_an_interrupted_install_recovers_though_the_job_file_is_invalid(self):
        """Lane prepare (note #71413): recovery after an install killed past
        bootout ran only after load_job, so a job file the operator broke in
        between (JOB_TIMEOUT=invalid) exited first and left the job unloaded.
        The accepted plist now loads before the job file is read."""
        self.plist().write_text("the plist launchd holds\n")
        killed = self.fx.path(self.launchd("kill-bin", on_bootstrap="kill -9 0; "))
        subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                       env={"PATH": killed, "HOME": str(self.fx.home),
                            "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                            "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK},
                       capture_output=True, text=True, timeout=60, start_new_session=True)
        gone = self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"
        self.assertTrue(gone.exists(), "the killed install left the job loaded")
        job = self.fx.jobs / "demo.job"
        job.write_text(job.read_text() + 'JOB_TIMEOUT="invalid"\n')
        result = self.run_script("install", "demo", path=self.fx.path(self.launchd()))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("JOB_TIMEOUT", result.stderr)
        self.assertIn("recovered: demo (an interrupted install)", result.stdout)
        self.assertFalse(gone.exists(), "the accepted job is not loaded")
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    # Lane prepare round 2 (note #72617), one test per step an install can
    # be killed at. `gone.` marks a label launchd no longer holds.
    def gone(self):
        return self.fx.tmp / f"gone.{LABEL_PREFIX}.cron.demo"

    def break_job_file(self):
        job = self.fx.jobs / "demo.job"
        job.write_text(job.read_text() + 'JOB_TIMEOUT="invalid"\n')

    def lint_failing_path(self, launchd):
        stubs = self.fx.tmp / "refusing-plutil-bin"
        stubs.mkdir(exist_ok=True)
        (stubs / "plutil").write_text("#!/bin/sh\nexit 1\n")
        (stubs / "plutil").chmod(0o755)
        return f"{stubs}{os.pathsep}{self.fx.path(launchd)}"

    def test_an_install_killed_before_its_bootout_keeps_the_job_loaded(self):
        """Row: killed with the pending copy written, before bootout."""
        self.plist().write_text("the plist launchd holds\n")
        self.killed_install("kill-at-bootout-bin", "  bootout) kill -9 0 ;;\n")
        self.assertFalse(self.gone().exists())
        self.break_job_file()
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("JOB_TIMEOUT", result.stderr)
        self.assertFalse(self.gone().exists(), "the accepted job is not loaded")
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_an_install_killed_while_launchd_tears_the_label_down_recovers(self):
        """Row: killed after bootout returned, before launchd ended the
        teardown, so `print` still finds the label. Recovery trusted that
        print, skipped, and the job file (JOB_TIMEOUT=invalid) then
        exited; the teardown ended and left the job unloaded."""
        self.plist().write_text("the plist launchd holds\n")
        tearing = self.fx.tmp / "tearing"
        self.killed_install("kill-in-teardown-bin",
                            f'  bootout) touch "{tearing}"; kill -9 0 ;;\n')
        self.assertTrue(tearing.exists())
        self.assertFalse(self.gone().exists())
        self.break_job_file()
        path = self.fx.path(self.launchd_with("teardown-bin",
            f'  bootout) rm -f "{tearing}"; touch "$gone"; exit 0 ;;\n'))
        result = self.run_script("install", "demo", path=path)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("JOB_TIMEOUT", result.stderr)
        # The dead installer's teardown ends now, if nothing replaced it.
        if tearing.exists():
            self.gone().touch()
        self.assertFalse(self.gone().exists(), "the accepted job is not loaded")
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_an_install_refused_on_a_label_still_loaded_keeps_its_trigger(self):
        """Row: bootout returned, the bounded wait ran out with the label
        still found, and the install refused and dropped its pending
        record. The teardown ended later; the next install, its
        candidate refused by plutil, had no trigger and left the job
        unloaded."""
        self.plist().write_text("the plist launchd holds\n")
        slow = self.fx.path(instant_sleep(self.launchd_with("slow-teardown-bin", "  bootout) exit 0 ;;\n")))
        result = self.run_script("install", "demo", path=slow)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("still holds the old label", result.stderr)
        self.gone().touch()  # the teardown ends
        result = self.run_script("install", "demo", path=self.lint_failing_path(self.launchd()))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.gone().exists(), "the accepted job is not loaded")
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_an_install_killed_after_its_bootstrap_promotes_the_loaded_plist(self):
        """Row: killed after bootstrap, before the promote."""
        self.plist().write_text("the plist launchd holds\n")
        self.killed_install("kill-after-bootstrap-bin",
                            '  bootstrap) rm -f "$gone"; kill -9 0 ;;\n')
        self.assertFalse(self.gone().exists())
        loaded = self.plist().read_text()
        self.assertNotEqual(loaded, "the plist launchd holds\n")
        result = self.run_script("install", "demo", path=self.lint_failing_path(self.launchd()))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.gone().exists(), "the loaded job is not loaded")
        self.assertEqual(self.accepted().read_text(), loaded)
        self.assertFalse(self.accepted().with_name(self.accepted().name + ".pending").exists())

    def test_a_recovery_killed_after_its_bootout_still_recovers(self):
        """Review: recovery moved a loaded matching pending record into the
        accepted copy, then booted the label out. Killed there, no record
        was left, so the next install skipped recovery; its job file
        (JOB_TIMEOUT=invalid) exited and left the job unloaded."""
        self.plist().write_text("the plist launchd holds\n")
        self.killed_install("kill-after-bootstrap-bin",
                            '  bootstrap) rm -f "$gone"; kill -9 0 ;;\n')
        self.assertFalse(self.gone().exists())
        self.killed_install("kill-after-bootout-bin", '  bootout) touch "$gone"; kill -9 0 ;;\n')
        self.assertTrue(self.gone().exists(), "the killed recovery left the job loaded")
        self.break_job_file()
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("JOB_TIMEOUT", result.stderr)
        self.assertFalse(self.gone().exists(), "the accepted job is not loaded")

    def test_an_install_waiting_on_the_lock_recovers_one_killed_meanwhile(self):
        """Lane prepare round 2: an update probed for an interrupted install
        before taking the install lock, found the label loaded, then
        waited on a manual install that died after its bootout. With the
        lock it saw the pending record and the job unloaded, and its
        lint-failing candidate left it so. Recovery now runs under the
        lock the activation holds."""
        self.plist().write_text("the plist launchd holds\n")
        self.accepted().parent.mkdir(parents=True, exist_ok=True)
        self.accepted().write_text("the plist launchd holds\n")
        held = open(self.accepted().with_name(f"{LABEL_PREFIX}.cron.demo.install.flock"), "a")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        env = {"PATH": self.lint_failing_path(self.launchd()), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
               "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK}
        update = subprocess.Popen(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: update.poll() is None and update.kill())
        self.assertTrue(waits_on_the_install_lock(update), "the update never waited on the lock")
        # The manual install, killed after its bootout.
        self.accepted().with_name(self.accepted().name + ".pending").write_text("a candidate\n")
        self.gone().touch()
        held.close()
        out, err = update.communicate(timeout=60)
        self.assertEqual(update.returncode, 1, out + err)
        self.assertFalse(self.gone().exists(), "the accepted job is not loaded")
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_a_failed_replace_after_an_interrupted_install_restores_the_accepted_plist(self):
        """Round 9: after an install died between replace and bootstrap,
        the plist on disk was never loaded. A later install whose replace
        failed bootstrapped that untested file; it now restores the plist
        launchd last accepted, as a refused bootstrap does."""
        self.plist().write_text("an untested plist\n")
        self.accepted().write_text("the plist launchd holds\n")
        stubs = self.fx.tmp / "failing-replace-bin"
        stubs.mkdir()
        mv = stubs / "mv"
        mv.write_text('#!/bin/sh\ncase "$1" in *.plist.new) exit 1 ;; esac\nexec /bin/mv "$@"\n')
        mv.chmod(0o755)
        path = self.fx.path(self.launchd_with("refuse-untested-bin",
            '  bootstrap) grep -q "the plist launchd holds" "$3" || { echo refused >&2; exit 5; } ;;\n'))
        result = self.run_script("install", "demo", path=f"{stubs}{os.pathsep}{path}")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("could not replace", result.stderr)
        self.assertIn("restored the previous plist", result.stderr)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_an_uninstall_cancels_a_helper_whatever_either_state_home(self):
        """Lane review: the state folder followed each caller's
        XDG_STATE_HOME. A run under a custom one queued its helper there;
        an uninstall from a shell on the default missed it, and the
        helper reinstalled the removed job. Every caller now uses one
        folder under HOME, the one value launchd hands the helper."""
        self.plist().write_text("the plist launchd holds\n")
        custom = {"XDG_STATE_HOME": str(self.fx.tmp / "xdg-state")}
        result = self.run_script("install", "demo", env={"CRON_JOBS_RUN": "demo", **custom})
        self.assertIn("deferred: demo", result.stdout, result.stdout + result.stderr)
        result = self.run_script("uninstall", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.calls.write_text("")
        result = self.run_script("reinstall-after-run", "demo", env=custom)
        self.assertIn("demo: reinstall cancelled", result.stdout, result.stdout + result.stderr)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())
        self.assertFalse(self.plist().exists())

    def test_a_copy_killed_midway_leaves_no_partial_rollback_plist(self):
        """Lane review: a copy into the accepted plist, interrupted, left a
        partial file that a later refused bootstrap restored."""
        self.plist().write_text("the plist launchd holds\n")
        stubs = self.fx.tmp / "partial-cp-bin"
        stubs.mkdir()
        cp = stubs / "cp"
        cp.write_text('#!/bin/sh\nfor a; do last="$a"; done\n'
                      'case "$last" in *.accepted*) printf partial > "$last"; kill -9 0 ;; esac\n'
                      'exec /bin/cp "$@"\n')
        cp.chmod(0o755)
        killed = f"{stubs}{os.pathsep}{self.fx.path(self.launchd())}"
        subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                       env={"PATH": killed, "HOME": str(self.fx.home),
                            "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                            "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK},
                       capture_output=True, text=True, timeout=60, start_new_session=True)
        path = self.fx.path(self.launchd_with("refuse-partial-bin",
            '  bootstrap) grep -q "the plist launchd holds" "$3" || { echo refused >&2; exit 5; } ;;\n'))
        result = self.run_script("install", "demo", path=path)
        self.assertIn("failed: demo (refused); restored the previous plist", result.stderr)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_verify_reads_stale_a_plist_launchd_did_not_load(self):
        """Lane review: an install killed after replacing the plist left
        launchd on the old one; the disk matched the generator and the
        label was loaded, so setup read ok for good. verify now also
        compares the plist with the one launchd last accepted."""
        self.plist().write_text("the plist launchd holds\n")
        killed = self.fx.path(self.launchd("kill-bootout-bin", on_bootout="kill -9 0; "))
        subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                       env={"PATH": killed, "HOME": str(self.fx.home),
                            "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                            "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK},
                       capture_output=True, text=True, timeout=60, start_new_session=True)
        result = self.run_script("verify", "demo")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("STALE", result.stdout)
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        self.assertEqual(self.run_script("verify", "demo").returncode, 0)

    def accepted(self):
        return self.helper_plist().parent / f"{LABEL_PREFIX}.cron.demo.accepted"

    def test_an_install_that_cannot_save_the_rollback_plist_changes_nothing(self):
        """Lane review: a failed first copy of the loaded plist was ignored;
        install replaced and unloaded the working job with no rollback."""
        self.plist().write_text("the plist launchd holds\n")
        state = self.helper_plist().parent
        # The install lock any earlier install left: only the copy fails.
        (state / f"{LABEL_PREFIX}.cron.demo.install.flock").touch()
        state.chmod(0o500)
        self.addCleanup(state.chmod, 0o700)
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("could not save the loaded plist", result.stderr)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")
        self.assertEqual(self.bootouts(), [])

    def test_a_failed_promote_fails_the_install_and_drops_the_old_copy(self):
        """Lane review: after B loaded, a failed copy kept A as the rollback
        plist and reported `installed:`, so a later refused C restored A,
        an obsolete schedule. The install now fails, the stale copy goes,
        and the next install saves the plist launchd holds, B, first."""
        self.plist().write_text("plist A\n")
        self.accepted().write_text("plist A\n")
        stubs = self.fx.tmp / "failing-mv-bin"
        stubs.mkdir()
        mv = stubs / "mv"
        mv.write_text('#!/bin/sh\nfor a; do last="$a"; done\n'
                      'case "$last" in *.accepted) exit 1 ;; esac\nexec /bin/mv "$@"\n')
        mv.chmod(0o755)
        result = self.run_script("install", "demo", path=f"{stubs}{os.pathsep}{self.fx.path(self.launchd())}")
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, out)
        self.assertIn("failed: demo (could not record the loaded plist", result.stderr)
        self.assertNotIn("installed:", out)
        from_b = self.plist().read_text()
        other = self.second_checkout()
        path = self.fx.path(self.launchd_with("refuse-c-bin",
            f'  bootstrap) ! grep -q "{other.parent}" "$3" || {{ echo refused >&2; exit 5; }} ;;\n'))
        result = self.run_from(other, "install", "demo", path=path)
        self.assertIn("failed: demo (refused); restored the previous plist", result.stderr,
                      result.stdout + result.stderr)
        self.assertEqual(self.plist().read_text(), from_b)

    def test_a_kill_after_bootstrap_keeps_no_obsolete_rollback_plist(self):
        """Lane review: an install killed after its bootstrap succeeded,
        before the copy, kept A as the rollback plist while launchd held
        B; a later refused install restored A. The pending copy written
        before the swap is promoted once launchd is seen holding it."""
        self.plist().write_text("plist A\n")
        self.accepted().write_text("plist A\n")
        killed = self.fx.path(self.launchd_with("kill-after-bootstrap-bin",
            '  bootstrap) rm -f "$gone"; kill -9 0 ;;\n'))
        subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                       env={"PATH": killed, "HOME": str(self.fx.home),
                            "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                            "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK},
                       capture_output=True, text=True, timeout=60, start_new_session=True)
        from_b = self.plist().read_text()
        self.assertNotEqual(from_b, "plist A\n")
        other = self.second_checkout()
        path = self.fx.path(self.launchd_with("refuse-c-after-kill-bin",
            f'  bootstrap) ! grep -q "{other.parent}" "$3" || {{ echo refused >&2; exit 5; }} ;;\n'))
        result = self.run_from(other, "install", "demo", path=path)
        self.assertIn("failed: demo (refused); restored the previous plist", result.stderr,
                      result.stdout + result.stderr)
        self.assertEqual(self.plist().read_text(), from_b)

    def test_an_install_from_another_checkout_clears_a_failed_reinstall(self):
        """Lane review: the failed-reinstall record sat in the helper's
        checkout, and only an install from that checkout cleared it, so
        the cron stage read FAILED after another checkout's install had
        loaded the job."""
        self.failed_marker().write_text("an earlier failure\n")
        result = self.run_from(self.second_checkout(), "install", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.failed_marker().exists())

    def test_a_successful_install_promotes_its_plist(self):
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        accepted = self.fx.home / ".local" / "state" / "cron-jobs" / f"{LABEL_PREFIX}.cron.demo.accepted"
        self.assertEqual(accepted.read_text(), self.plist().read_text())
        self.assertEqual(self.run_script("uninstall", "demo").returncode, 0)
        self.assertFalse(accepted.exists())

    def second_checkout(self):
        """Another checkout of the tool for the same user, HOME and config."""
        other = self.fx.tmp / "b"
        (other / "local-cron-jobs" / "logs").mkdir(parents=True)
        shutil.copytree(self.fx.tmp / "lib", other / "lib")
        shutil.copy(self.fx.folder / "cron-jobs.sh", other / "local-cron-jobs" / "cron-jobs.sh")
        return other / "local-cron-jobs" / "cron-jobs.sh"

    def run_from(self, script, *args, path=None, env=None):
        env = {"PATH": path or self.fx.path(self.launchd()), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
               "CRON_TEST_CALLS": str(self.calls), "PROBE_LOCK": PROBE_LOCK, **(env or {})}
        return subprocess.run(["sh", str(script), *args], env=env,
                              capture_output=True, text=True, timeout=60)

    def test_an_uninstall_from_another_checkout_cancels_the_helper(self):
        """Lane review: uninstall looked for a pending helper only in its
        own checkout, so a helper another checkout queued reinstalled the
        job the user had just removed."""
        self.plist().write_text("the plist launchd holds\n")
        result = self.run_script("install", "demo", env={"CRON_JOBS_RUN": "demo"})
        self.assertIn("deferred: demo", result.stdout, result.stdout + result.stderr)
        other = self.second_checkout()
        result = self.run_from(other, "uninstall", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.calls.write_text("")
        result = self.run_script("reinstall-after-run", "demo")
        self.assertIn("demo: reinstall cancelled", result.stdout, result.stdout + result.stderr)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())
        self.assertFalse(self.plist().exists())

    def test_a_refused_bootstrap_restores_what_another_checkout_installed(self):
        """Lane review: the rollback copy sat in each checkout, so after
        checkout B updated the job, a refused install from A restored A's
        older plist, not the one launchd last accepted."""
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        other = self.second_checkout()
        self.assertEqual(self.run_from(other, "install", "demo").returncode, 0)
        from_b = self.plist().read_text()
        self.assertIn(str(other.parent), from_b)
        path = self.fx.path(self.launchd_with("only-b-bin",
            f'  bootstrap) grep -q "{other.parent}" "$3" || {{ echo refused >&2; exit 5; }} ;;\n'))
        result = self.run_script("install", "demo", path=path)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("failed: demo (refused); restored the previous plist", result.stderr)
        self.assertEqual(self.plist().read_text(), from_b)

    def helper_env(self):
        return plistlib.loads(self.helper_plist().read_bytes())["EnvironmentVariables"]

    def test_the_helper_installs_the_plist_the_run_would_verify(self):
        """Lane review, class pass: the helper ran under only its plist's
        environment and dropped the run's CRON_JOBS_TIMEOUT_GRACE, so it
        installed another ExitTimeOut, verify under the run read STALE,
        and the next update queued the same reinstall again."""
        run_env = {"CRON_JOBS_TIMEOUT_GRACE": "90"}
        result = self.run_script("install", "demo", env={"CRON_JOBS_RUN": "demo", **run_env})
        self.assertIn("deferred: demo", result.stdout, result.stdout + result.stderr)
        given = self.helper_env()
        launchd_env = {k: given[k] for k in given if k not in ("PATH", "HOME", "SYSTEM_TOOLS_CONFIG")}
        result = self.run_script("reinstall-after-run", "demo", env=launchd_env)
        self.assertIn("installed: demo", result.stdout, result.stdout + result.stderr)
        result = self.run_script("verify", "demo", env=run_env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_helper_carries_every_install_input_the_run_resolved(self):
        """Class pass: every environment value install or the helper reads,
        as the run resolved it. CRON_JOBS_RUN stays out: with it the
        helper would defer to itself."""
        extra = self.fx.tmp / "extra-jobs"
        extra.mkdir()
        result = self.run_script("install", "demo", env={
            "CRON_JOBS_RUN": "demo", "CRON_JOBS_TIMEOUT_GRACE": "90",
            "CRON_JOBS_REINSTALL_WAIT": "60", "CRON_JOBS_EXTRA_DIRS": str(extra),
            "CRON_JOBS_HOST": "host1", "SYSTEM_TOOLS_LABEL_PREFIX": LABEL_PREFIX})
        self.assertIn("deferred: demo", result.stdout, result.stdout + result.stderr)
        given = self.helper_env()
        self.assertEqual({k: given.get(k) for k in (
            "CRON_JOBS_TIMEOUT_GRACE", "CRON_JOBS_REINSTALL_WAIT", "CRON_JOBS_EXTRA_DIRS",
            "CRON_JOBS_HOST", "SYSTEM_TOOLS_LABEL_PREFIX", "HOME", "SYSTEM_TOOLS_CONFIG")}, {
            "CRON_JOBS_TIMEOUT_GRACE": "90", "CRON_JOBS_REINSTALL_WAIT": "60",
            "CRON_JOBS_EXTRA_DIRS": str(extra), "CRON_JOBS_HOST": "host1",
            "SYSTEM_TOOLS_LABEL_PREFIX": LABEL_PREFIX, "HOME": str(self.fx.home),
            "SYSTEM_TOOLS_CONFIG": str(self.fx.config)})
        self.assertNotIn("CRON_JOBS_RUN", given)

    def test_the_helper_gets_relative_extra_dirs_resolved(self):
        """Lane review: launchd starts the helper in another folder, so a
        relative CRON_JOBS_EXTRA_DIRS entry named another directory there
        and the helper could install the shared job, not the override.
        Each relative entry is resolved against the caller's folder."""
        extra = self.fx.tmp / "extra-jobs"
        extra.mkdir()
        result = self.run_script("install", "demo", cwd=str(self.fx.tmp), env={
            "CRON_JOBS_RUN": "demo", "CRON_JOBS_EXTRA_DIRS": "./extra-jobs:/abs/jobs"})
        self.assertIn("deferred: demo", result.stdout, result.stdout + result.stderr)
        first, second = self.helper_env()["CRON_JOBS_EXTRA_DIRS"].split(":")
        self.assertEqual(pathlib.Path(first).resolve(), extra.resolve())
        self.assertTrue(first.startswith("/"), first)
        self.assertEqual(second, "/abs/jobs")

    def test_the_helper_keeps_the_effective_lookup_and_label(self):
        """Review round 4: launchd hands the helper only the plist's
        environment, so an exported CRON_JOBS_EXTRA_DIRS, CRON_JOBS_HOST or
        label prefix was lost, and the helper could install another
        definition of the job or look for the wrong label."""
        self.hold()
        extra = self.fx.tmp / "extra-jobs"
        extra.mkdir()
        result = self.run_script("install", "demo", env={
            "CRON_JOBS_RUN": "demo", "CRON_JOBS_EXTRA_DIRS": str(extra),
            "CRON_JOBS_HOST": "Host1", "SYSTEM_TOOLS_LABEL_PREFIX": "example.test.override"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        helper = self.helper_plist().with_name(
            "example.test.override.cron-reinstall.demo.plist").read_text()
        for key, value in (("CRON_JOBS_EXTRA_DIRS", str(extra)), ("CRON_JOBS_HOST", "host1"),
                           ("SYSTEM_TOOLS_LABEL_PREFIX", "example.test.override")):
            self.assertIn(f"<key>{key}</key>\n        <string>{value}</string>", helper)
        self.assertIn("<string>example.test.override.cron-reinstall.demo</string>", helper)

    def test_the_helper_refuses_a_job_file_that_fails_while_read(self):
        """Review round 4: the helper ran install with errexit off, so a job
        file whose sourcing failed after setting its fields installed."""
        # macOS sh (bash 3.2) ends the subshell at the failing line anyway;
        # bash 5, the Linux gate's and Homebrew's, ran on and installed.
        self.fx.write_job("demo", 'JOB_SCHEDULE="*/10 * * * *"\nJOB_COMMAND="true"\nfalse\nJOB_COMMAND="partial"\n')
        for shell in ("sh", shutil.which("bash", path=os.environ.get("PATH")) or "/bin/bash"):
            with self.subTest(shell=shell):
                self.helper_plist().write_text("helper\n")
                result = self.run_script("reinstall-after-run", "demo", shell=shell)
                out = result.stdout + result.stderr
                self.assertNotEqual(result.returncode, 0, out)
                self.assertNotIn("installed:", out)
                self.assertNotIn("launchctl bootstrap", self.calls.read_text())
                self.assertTrue(self.failed_marker().exists())

    def test_a_refused_enable_is_a_failed_install(self):
        """Review round 4: a failed `launchctl enable` fell through, cleared
        the failure record and reported `installed:`."""
        self.helper_plist().write_text("helper\n")
        self.failed_marker().write_text("an earlier failure\n")
        path = self.fx.path(self.launchd_with("enable-bin", '  enable) echo refused >&2; exit 5 ;;\n'))
        result = self.run_script("reinstall-after-run", "demo", path=path)
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertNotIn("installed:", out)
        self.assertIn("failed: demo (launchctl enable refused)", result.stderr)
        self.assertIn("launchctl enable refused", self.failed_marker().read_text())

    def test_a_refused_enable_on_a_direct_install_leaves_the_record(self):
        """Round 9 class pass: a direct install whose `launchctl enable`
        failed left verify and launchd reading fine and wrote no record,
        so no update ran the install again. The record makes it retry."""
        self.plist().write_text("the plist launchd holds\n")
        path = self.fx.path(self.launchd_with("enable-direct-bin", '  enable) echo refused >&2; exit 5 ;;\n'))
        result = self.run_script("install", "demo", path=path)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("launchctl enable refused", self.failed_marker().read_text())

    def test_a_bootout_that_leaves_the_label_loaded_replaces_nothing(self):
        """Review: install replaced the plist though bootout failed and
        launchd still held the old label. Killed then, the next install
        saw a loaded label matching the pending copy and promoted the
        untested plist over the rollback copy. It now refuses first."""
        self.plist().write_text("the plist launchd holds\n")
        path = self.fx.path(instant_sleep(
            self.launchd_with("stuck-bootout-bin", '  bootout) echo busy >&2; exit 5 ;;\n')))
        result = self.run_script("install", "demo", path=path)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("demo: launchd still holds the old label", result.stderr)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")
        # Kept as the trigger (note #72617); it never matches the plist
        # on disk, so no install promotes it.
        pending = self.accepted().with_name(self.accepted().name + ".pending")
        self.assertNotEqual(pending.read_text(), self.plist().read_text())
        self.assertEqual(self.accepted().read_text(), "the plist launchd holds\n")
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())

    def test_a_plist_the_linter_refuses_unloads_nothing(self):
        """Round 9 class pass, validate step: a rendered plist plutil
        refuses never replaces the loaded one."""
        self.plist().write_text("the plist launchd holds\n")
        stubs = self.fx.tmp / "refusing-plutil-bin"
        stubs.mkdir()
        (stubs / "plutil").write_text("#!/bin/sh\nexit 1\n")
        (stubs / "plutil").chmod(0o755)
        result = self.run_script("install", "demo", path=f"{stubs}{os.pathsep}{self.fx.path(self.launchd())}")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("demo: could not write", result.stderr)
        self.assertEqual(self.bootouts(), [])
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_a_rollback_launchd_refuses_too_names_the_repair(self):
        """Round 9 class pass, restore step: when the accepted plist does
        not load either, the failed: line names the install to run."""
        self.plist().write_text("the plist launchd holds\n")
        path = self.fx.path(self.launchd_with("refuse-all-bin", '  bootstrap) echo refused >&2; exit 5 ;;\n'))
        result = self.run_script("install", "demo", path=path)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("the previous plist did not load either: run cron-jobs.sh install demo",
                      result.stderr)
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")

    def test_a_helper_plist_that_cannot_be_written_loads_nothing(self):
        """Class pass, round 4: defer_install wrote its plist unchecked, so
        under `install --all` (errexit off) a failed write went on to
        bootstrap whatever the file held."""
        self.hold()
        state = self.helper_plist().parent
        state.chmod(0o500)
        self.addCleanup(state.chmod, 0o700)
        result = self.run_script("install", "--all", env={"CRON_JOBS_RUN": "demo"})
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("demo: could not write the reinstall helper", result.stderr)
        self.assertNotIn("launchctl bootstrap", self.calls.read_text())

    def test_the_helper_waits_on_the_lock_of_the_checkout_launchd_runs(self):
        """Review round 5: a job loaded from another checkout locks that
        checkout's logs/. The helper waited on its own checkout's free lock,
        then install found the real one held and refused, every night.
        It now waits on the lock install will test, and installs once the
        run lets go."""
        other = self.fx.tmp / "other-checkout" / "local-cron-jobs" / "logs"
        other.mkdir(parents=True)
        held = open(other / ".demo.flock", "a")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        threading.Timer(2, held.close).start()
        self.helper_plist().write_text("helper\n")
        result = self.run_script("reinstall-after-run", "demo",
                                 env={"CRON_TEST_STDOUT_DIR": str(other),
                                      "CRON_JOBS_REINSTALL_WAIT": "20"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("installed: demo", result.stdout)

    def test_a_run_tells_its_workload_which_job_it_is(self):
        out = self.fx.tmp / "run-job"
        self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="printf %s \\"\\$CRON_JOBS_RUN\\" > {out}"\n')
        result = self.fx.exec_job("demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(out.read_text(), "demo")

    def test_a_label_whose_log_folder_is_gone_is_replaced(self):
        """PIN: a removed worktree's label stays replaceable. launchd cannot
        start a run whose log folder is gone, so this checkout's lock serves."""
        result = self.run_script("install", "demo",
                                 env={"CRON_TEST_STDOUT_DIR": str(self.fx.tmp / "removed" / "logs")})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("installed: demo", result.stdout)
        self.assertEqual(len(self.bootouts()), 1)

    def test_a_lock_it_cannot_test_is_not_read_as_free(self):
        """A probe that fails says nothing: perl not running is not "no run"."""
        folder = self.fx.tmp / "no-perl-bin"
        folder.mkdir()
        perl = folder / "perl"
        perl.write_text("#!/bin/sh\nexit 2\n")
        perl.chmod(perl.stat().st_mode | stat.S_IXUSR)
        self.plist().write_text("the plist launchd holds\n")
        for verb in ("install", "uninstall"):
            result = self.run_script(verb, "demo", path=self.fx.path(folder, self.launchd(f"{verb}-bin")))
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("could not test the lock", result.stderr)
        self.assertEqual(self.bootouts(), [])
        self.assertEqual(self.plist().read_text(), "the plist launchd holds\n")


class HostJobsTest(unittest.TestCase):
    """Per-machine job lists: <config>/cron-jobs/jobs/<host>/.

    PIN. The shared jobs folder holds every machine's jobs; jobs/<host>/ holds
    this machine's, where <host> is CRON_JOBS_HOST or `hostname -s`,
    lower-cased. A host job overrides a same-named shared one, and another
    host's folder is never read.
    """

    JOB = 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="{}"\n'

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.mine = self.fx.jobs / "mini"
        self.other = self.fx.jobs / "studio"

    def env(self, host="Mini"):
        env = {"PATH": self.fx.path(stub_bin(self.fx.tmp)),
               "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "CRON_TEST_HELD": "0"}
        if host is not None:
            env["CRON_JOBS_HOST"] = host
        return env

    def run_script(self, *args, host="Mini", extra=None):
        return subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), *args],
                              env={**self.env(host), **(extra or {})},
                              capture_output=True, text=True, timeout=60)

    def rows(self, host="Mini"):
        result = self.run_script("list", host=host)
        self.assertEqual(result.returncode, 0, result.stderr)
        return {line.split()[0]: line for line in result.stdout.splitlines()[1:]}

    def installed(self):
        agents = self.fx.home / "Library" / "LaunchAgents"
        return sorted(p.name for p in agents.glob("*.plist"))

    def test_a_host_job_overrides_the_shared_one(self):
        self.fx.write_job("demo", self.JOB.format("exit 7"))
        self.mine.mkdir()
        (self.mine / "demo.job").write_text(self.JOB.format("true"))
        result = self.fx.exec_job("demo", extra_env={"CRON_JOBS_HOST": "MINI"})
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = self.rows()
        self.assertEqual(list(rows), ["demo"])
        self.assertEqual(rows["demo"].split()[7], "jobs/mini")

    def test_another_hosts_folder_is_ignored(self):
        self.fx.write_job("shared", self.JOB.format("true"))
        self.mine.mkdir()
        (self.mine / "local.job").write_text(self.JOB.format("true"))
        self.other.mkdir()
        (self.other / "elsewhere.job").write_text(self.JOB.format("true"))
        (self.other / "shared.job").write_text(self.JOB.format("exit 7"))
        rows = self.rows()
        self.assertEqual(sorted(rows), ["local", "shared"])
        self.assertEqual(rows["shared"].split()[7], "jobs")
        self.assertEqual(rows["local"].split()[7], "jobs/mini")
        result = self.fx.exec_job("elsewhere", extra_env={"CRON_JOBS_HOST": "mini"})
        self.assertIn("no such job 'elsewhere'", result.stdout + result.stderr)
        self.assertEqual(self.fx.exec_job("shared", extra_env={"CRON_JOBS_HOST": "mini"}).returncode, 0)
        # The other machine sees its own folder and not this one's.
        self.assertEqual(sorted(self.rows(host="studio")), ["elsewhere", "shared"])

    def test_the_plist_names_the_config_root_so_exec_finds_the_job(self):
        """launchd gives a job only the environment its plist names (sd:2519).

        The fixture's root is not the default one under HOME, so a plist that
        names only PATH and HOME sends `exec` to an empty jobs folder.
        """
        self.fx.write_job("demo", self.JOB.format("true"))
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        plist = self.fx.home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.cron.demo.plist"
        environment = plistlib.loads(plist.read_bytes())["EnvironmentVariables"]
        self.assertEqual(environment.get("SYSTEM_TOOLS_CONFIG"), str(self.fx.config))
        # The run launchd would start: the plist's environment and nothing
        # else, bar this fixture's quiet stubs in front of its PATH and a
        # report command that files nothing in the shared database.
        run = {**environment, "PATH": self.fx.path(), "SD_REPORT_BIN": "/usr/bin/true"}
        done = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                              env=run, capture_output=True, text=True, timeout=60)
        self.assertNotIn("no such job", done.stdout + done.stderr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_the_plist_runs_the_job_at_interactive_priority(self):
        """launchd throttles a job with no ProcessType (Standard): repo-sync's
        gate suite ran 155 tests in 237 s from a terminal but reached 142 in
        32 min as a launchd job, so lane gates hit their hour limit (sd:6504;
        Background was worse still, sd:3173). A job's plist says Interactive."""
        self.fx.write_job("demo", self.JOB.format("true"))
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        plist = self.fx.home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.cron.demo.plist"
        self.assertEqual("Interactive", plistlib.loads(plist.read_bytes()).get("ProcessType"))

    def test_launchd_waits_out_the_grace_before_its_kill(self):
        """Review of build 1232: on bootout or shutdown launchd TERMs the
        runner and KILLs it after ExitTimeOut (20 s unset). The runner
        waits the job's grace and then writes its outcome, so the plist's
        ExitTimeOut is the grace plus room for that report, whatever sets
        the grace: the wrapper default, the job file or the environment."""
        cases = (({}, "", 60), ({}, "CRON_JOBS_TIMEOUT_GRACE=5\n", 35),
                 ({"CRON_JOBS_TIMEOUT_GRACE": "12"}, "", 42))
        plist = self.fx.home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.cron.demo.plist"
        for env, line, want in cases:
            with self.subTest(env=env, line=line):
                self.fx.write_job("demo", line + self.JOB.format("true"))
                result = self.run_script("install", "demo", extra=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(want, plistlib.loads(plist.read_bytes()).get("ExitTimeOut"))

    def test_one_job_s_grace_does_not_reach_the_next(self):
        # install --all loads every job in one shell; a grace a job file
        # sets stays with that job.
        self.fx.write_job("first", "CRON_JOBS_TIMEOUT_GRACE=5\n" + self.JOB.format("true"))
        self.fx.write_job("second", self.JOB.format("true"))
        result = self.run_script("install", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        agents = self.fx.home / "Library" / "LaunchAgents"
        for job, want in (("first", 35), ("second", 60)):
            plist = agents / f"{LABEL_PREFIX}.cron.{job}.plist"
            self.assertEqual(want, plistlib.loads(plist.read_bytes()).get("ExitTimeOut"), job)

    def exit_timeout_after_install(self, line):
        self.fx.write_job("demo", line + self.JOB.format("true"))
        result = self.run_script("install", "demo")
        plist = self.fx.home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.cron.demo.plist"
        data = plist.read_bytes() if plist.exists() else b""
        return result, (plistlib.loads(data).get("ExitTimeOut") if data else None)

    def test_a_grace_with_leading_zeros_is_read_as_decimal(self):
        """Build 1232 round 4 (class: a number checked for shape only,
        then read three ways). `08` failed sh arithmetic after the plist
        was opened; `010` gave Perl 10 s and sh 8 s. One decimal value
        now feeds Perl, stop_workload and ExitTimeOut alike."""
        for grace, want in (("08", 38), ("010", 40), ("0", 30)):
            with self.subTest(grace=grace):
                result, exit_timeout = self.exit_timeout_after_install(
                    f"CRON_JOBS_TIMEOUT_GRACE={grace}\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(want, exit_timeout)

    def test_a_grace_out_of_range_is_refused_and_keeps_the_plist(self):
        _, kept = self.exit_timeout_after_install("")
        self.assertEqual(60, kept)
        for grace in ("3601", "99999999999999999999"):
            with self.subTest(grace=grace):
                result, exit_timeout = self.exit_timeout_after_install(
                    f"CRON_JOBS_TIMEOUT_GRACE={grace}\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("CRON_JOBS_TIMEOUT_GRACE", result.stderr)
                self.assertEqual(60, exit_timeout)

    def test_a_job_timeout_too_large_for_sh_arithmetic_is_refused(self):
        # 99999999999999999999h wrapped to a negative limit in $(( )).
        for limit in ("99999999999999999999h", "9999999999"):
            with self.subTest(limit=limit):
                self.fx.write_job("demo", f'JOB_TIMEOUT="{limit}"\n' + self.JOB.format("true"))
                result = self.run_script("install", "demo")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("JOB_TIMEOUT", result.stderr)

    def test_a_job_timeout_with_leading_zeros_is_decimal(self):
        self.fx.write_job("demo", 'JOB_TIMEOUT="010m"\n' + self.JOB.format("true"))
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        script = self.fx.folder / "cron-jobs.sh"
        out = subprocess.run(
            ["bash", "-c", f'eval "$(sed -n -e "/^decimal()/,/^}}/p" -e "/^timeout_seconds()/,/^}}/p" {script})"; '
                           'timeout_seconds 010m'],
            capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, "600")

    def test_a_grace_raised_after_install_keeps_to_the_plist(self):
        """Build 1232 round 5 (class: a runtime wait the install-time
        ExitTimeOut does not bound). The plist fixed ExitTimeOut at 31 s;
        the job file then raised the grace to 20 s, and launchd would KILL
        the runner before it wrote the outcome. The run keeps the grace the
        installed plist allows and says so."""
        self.fx.write_job("demo", "CRON_JOBS_TIMEOUT_GRACE=1\n" + self.JOB.format("true"))
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        plist = self.fx.home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.cron.demo.plist"
        environment = plistlib.loads(plist.read_bytes())["EnvironmentVariables"]
        self.assertEqual(environment.get("CRON_JOBS_EXIT_TIMEOUT"), "31")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nCRON_JOBS_TIMEOUT_GRACE=20\n'
                                  "JOB_COMMAND='trap \"\" TERM; kill -TERM "
                                  "$(ps -o ppid= -p $PPID); sleep 8'\n")
        run = {**environment, "PATH": self.fx.path(), "SD_REPORT_BIN": "/usr/bin/true"}
        started = time.monotonic()
        # launchd's way: stdout already on the log, so no hand-run tee
        # waits for the job's sleep.
        log_path = self.fx.logs / "demo.log"
        log_path.parent.mkdir(exist_ok=True)
        with open(log_path, "a") as out:
            subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                           env=run, stdout=out, stderr=out, timeout=60)
        self.assertLess(time.monotonic() - started, 6)
        log = log_path.read_text()
        self.assertIn("grace 20s cut to 1s", log)
        self.assertIn("the job still runs 1s after TERM", log)

    def test_a_job_timeout_keeps_the_configured_grace(self):
        """Lane review, round 11 (class: a launchd shutdown bound applied
        to a wait launchd does not govern). The plist's ExitTimeOut cap
        also cut the grace after JOB_TIMEOUT, where no launchd KILL
        comes: a job given 3 s to unwind got its KILL after 1 s. Only
        the runner's own shutdown wait keeps to the cap."""
        self.fx.write_job("demo", "CRON_JOBS_TIMEOUT_GRACE=1\n" + self.JOB.format("true"))
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        plist = self.fx.home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.cron.demo.plist"
        environment = plistlib.loads(plist.read_bytes())["EnvironmentVariables"]
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nCRON_JOBS_TIMEOUT_GRACE=3\n'
                                  'JOB_TIMEOUT="1"\n'
                                  "JOB_COMMAND='trap \"sleep 2; exit 0\" TERM; "
                                  "sleep 30 & wait'\n")
        run = {**environment, "PATH": self.fx.path(), "SD_REPORT_BIN": "/usr/bin/true"}
        log_path = self.fx.logs / "demo.log"
        log_path.parent.mkdir(exist_ok=True)
        with open(log_path, "a") as out:
            subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                           env=run, stdout=out, stderr=out, timeout=60)
        log = log_path.read_text()
        self.assertIn("timed out after 1s", log)
        self.assertNotIn("sending KILL", log)

    def test_a_plist_from_before_the_cap_keeps_the_old_grace(self):
        """Build 1232 round 6. A plist installed before this change has
        no CRON_JOBS_EXIT_TIMEOUT and launchd's 20 s ExitTimeOut; the
        30 s default grace outran it. Under such a plist the grace
        stays at the old 10 s until a reinstall."""
        self.fx.write_job("demo", self.JOB.format("true"))
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        plist = self.fx.home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.cron.demo.plist"
        environment = plistlib.loads(plist.read_bytes())["EnvironmentVariables"]
        environment.pop("CRON_JOBS_EXIT_TIMEOUT")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  "JOB_COMMAND='trap \"\" TERM; kill -TERM "
                                  "$(ps -o ppid= -p $PPID); sleep 30'\n")
        run = {**environment, "PATH": self.fx.path(), "SD_REPORT_BIN": "/usr/bin/true",
               "XPC_SERVICE_NAME": f"{LABEL_PREFIX}.cron.demo"}
        log_path = self.fx.logs / "demo.log"
        log_path.parent.mkdir(exist_ok=True)
        with open(log_path, "a") as out:
            subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                           env=run, stdout=out, stderr=out, timeout=60)
        # The log names the grace the runner chose; elapsed time measured
        # load, not that choice (sd:10299).
        log = log_path.read_text()
        self.assertIn("grace 30s cut to 10s", log)
        self.assertIn("the job still runs 10s after TERM", log)

    def test_the_shutdown_wait_keeps_to_the_clock_under_load(self):
        """sd:10299. The wait counted polls of 0.1 s; under load each poll
        ran long, and a 10 s grace took 15 s. A slow `ps` stands in for
        the load: the wait still ends near its grace."""
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  "CRON_JOBS_TIMEOUT_GRACE=3\n"
                                  "JOB_COMMAND='trap \"\" TERM; kill -TERM "
                                  "$(ps -o ppid= -p $PPID); sleep 30'\n")
        slow = self.fx.tmp / "slow"
        slow.mkdir()
        (slow / "ps").write_text('#!/bin/sh\nsleep 0.5\nexec /bin/ps "$@"\n')
        (slow / "ps").chmod(0o755)
        run = {**self.env(), "PATH": self.fx.path(slow),
               "SD_REPORT_BIN": "/usr/bin/true"}
        run.pop("XPC_SERVICE_NAME", None)
        log_path = self.fx.logs / "demo.log"
        log_path.parent.mkdir(exist_ok=True)
        started = time.monotonic()
        with open(log_path, "a") as out:
            subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                           env=run, stdout=out, stderr=out, timeout=60)
        # Counting 30 polls of 0.6 s takes 18 s; the clock ends near 4 s.
        self.assertLess(time.monotonic() - started, 12)
        self.assertIn("the job still runs 3s after TERM", log_path.read_text())

    def test_a_grace_that_is_not_a_number_is_refused(self):
        self.fx.write_job("demo", "CRON_JOBS_TIMEOUT_GRACE=soon\n" + self.JOB.format("true"))
        result = self.run_script("install", "demo")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CRON_JOBS_TIMEOUT_GRACE", result.stderr)

    def test_plist_values_are_xml_escaped(self):
        """A config root named with `&`, `<` and `>` still renders a plist
        launchd can parse, holding the root as written (sd:2562)."""
        self.fx.write_job("demo", self.JOB.format("true"))
        odd = self.fx.tmp / "cfg & <odd>"
        odd.symlink_to(self.fx.config)
        env = {**self.env(), "SYSTEM_TOOLS_CONFIG": str(odd)}
        result = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        plist = self.fx.home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.cron.demo.plist"
        environment = plistlib.loads(plist.read_bytes())["EnvironmentVariables"]
        self.assertEqual(environment["SYSTEM_TOOLS_CONFIG"], str(odd))

    def test_no_host_folder_reads_the_shared_jobs(self):
        self.fx.write_job("demo", self.JOB.format("true"))
        self.assertEqual(list(self.rows()), ["demo"])
        self.assertEqual(self.rows()["demo"].split()[7], "jobs")
        # Without CRON_JOBS_HOST the machine's own name is used; the temp
        # config has no folder for it, so only the shared job is listed.
        self.assertEqual(list(self.rows(host=None)), ["demo"])

    def test_install_all_is_shared_plus_this_host(self):
        self.fx.write_job("shared", self.JOB.format("true"))
        self.mine.mkdir()
        (self.mine / "local.job").write_text(self.JOB.format("true"))
        self.other.mkdir()
        (self.other / "elsewhere.job").write_text(self.JOB.format("true"))
        result = self.run_script("install", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed(), [f"{LABEL_PREFIX}.cron.local.plist",
                                            f"{LABEL_PREFIX}.cron.shared.plist"])
        verify = self.run_script("verify", "--all")
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        # uninstall --all reaches this host's jobs too, as it did the shared.
        result = self.run_script("uninstall", "--all")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.installed(), [])

    def test_the_every_spelling_is_no_word_for_all(self):
        # --every was --all's older spelling, dropped once no caller was
        # left (sd:15853). It is read as a job's name and names none:
        # install and verify refuse it, and uninstall removes nothing.
        self.fx.write_job("shared", self.JOB.format("true"))
        result = self.run_script("install", "--every")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("no such job '--every'", result.stdout + result.stderr)
        self.assertEqual(self.installed(), [])
        self.assertEqual(self.run_script("install", "shared").returncode, 0)
        verify = self.run_script("verify", "--every")
        self.assertEqual(verify.returncode, 1, verify.stdout)
        self.assertIn("missing --every", verify.stdout + verify.stderr)
        self.run_script("uninstall", "--every")
        self.assertEqual(self.installed(), [f"{LABEL_PREFIX}.cron.shared.plist"])

    def test_a_recorded_profile_refuses_install_all_and_verify_all(self):
        # REGRESSION (sd:3186). --all read every shared job, not the set the
        # machine-setup profile names, so a satellite loaded every hub job.
        # Where a profile is recorded, the cron stage owns that set: --all
        # refuses, installs nothing and reports nothing missing.
        for name in ("one", "two", "three", "four", "five"):
            self.fx.write_job(name, self.JOB.format("true"))
        state = self.fx.home / ".config" / "machine-setup"
        state.mkdir(parents=True, exist_ok=True)
        (state / "profile").write_text("satellite\n")
        for args in (("install", "--all"), ("verify", "--all"), ("verify",)):
            result = self.run_script(*args)
            self.assertEqual(result.returncode, 1, args)
            self.assertIn("machine-setup.sh update cron", result.stderr, args)
            self.assertNotIn("missing", result.stdout, args)
        self.assertEqual(self.installed(), [])
        # One named job still installs; uninstall --all still clears.
        self.assertEqual(self.run_script("install", "one").returncode, 0)
        self.assertEqual(self.installed(), [f"{LABEL_PREFIX}.cron.one.plist"])
        self.assertEqual(self.run_script("uninstall", "--all").returncode, 0)
        self.assertEqual(self.installed(), [])

    def test_a_profile_override_or_a_state_folder_it_cannot_read_refuses_too(self):
        # MACHINE_SETUP_PROFILE names the profile for one run, as it does for
        # machine-setup. A state folder this run cannot search may hold a
        # profile: that is unknown, not "no profile", so --all refuses.
        self.fx.write_job("one", self.JOB.format("true"))
        env = {**self.env(), "MACHINE_SETUP_PROFILE": "satellite"}
        result = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "--all"],
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        state = self.fx.tmp / "state"
        state.mkdir()
        state.chmod(0o600)
        self.addCleanup(state.chmod, 0o700)
        env = {**self.env(), "MACHINE_SETUP_STATE": str(state)}
        result = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "--all"],
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.installed(), [])

    def test_env_file_supplies_the_host(self):
        # launchd starts `exec` with only PATH and HOME; .env can pin the
        # host so a renamed machine keeps its folder.
        self.mine.mkdir()
        (self.mine / "local.job").write_text(self.JOB.format("true"))
        (self.fx.conf_dir / ".env").write_text('CRON_JOBS_HOST="mini"\n')
        self.assertEqual(self.fx.exec_job("local").returncode, 0)
        self.assertEqual(sorted(self.rows(host="studio")), [], "an exported host must win over .env")

    def test_help_names_the_host_folder(self):
        text = self.run_script("help").stdout
        for name in ("CRON_JOBS_HOST", "<config>/cron-jobs/jobs/<host>/*.job"):
            self.assertIn(name, text)


def instant_sleep(folder):
    """A `sleep` in `folder` that returns at once: the clock of the
    install's polls (`wait_unloaded`) for a run whose PATH starts there,
    so a bounded wait runs out in its count of polls, not in seconds.
    Each call appends its argument to `folder/sleeps` (see `slept`)."""
    sleep = folder / "sleep"
    sleep.write_text('#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$(dirname "$0")/sleeps"\n')
    sleep.chmod(0o755)
    return folder


def slept(folder):
    """The arguments of each `sleep` instant_sleep's stub in `folder` took."""
    log = folder / "sleeps"
    return log.read_text().splitlines() if log.exists() else []


def waits_on_the_install_lock(process, within=20):
    """Wait until a process under `process` blocks in INSTALL_LOCK_TAKE,
    the perl that takes the per-user install lock; True once one does."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,command="],
                             capture_output=True, text=True, check=True).stdout
        parent, perl = {}, []
        for line in out.splitlines():
            fields = line.split(None, 2)
            if len(fields) == 3:
                parent[int(fields[0])] = int(fields[1])
                if "alarm 120; flock(" in fields[2]:
                    perl.append(int(fields[0]))
        for pid in perl:
            while pid > 1 and pid != process.pid:
                pid = parent.get(pid, 0)
            if pid == process.pid:
                return True
        if process.poll() is not None:
            return False
        time.sleep(0.05)
    return False


def stub_bin(tmp):
    """A directory to put in front of PATH, holding the two commands `status`
    asks the machine about. The stubs answer what the test sets: launchd's run
    counter, whether the label is running, the resource coalition id and the
    boot time, which together say which launchd lifetime the counter belongs
    to. The jetsam coalition is printed after the resource one with an id of
    its own, because that is the block a careless parse picks up instead.

    A label launchd has bootstrapped and not yet spawned prints `runs = 0`,
    `last exit code = (never exited)` and no coalition block at all, because
    no process has been placed in one. That was measured on this machine
    rather than assumed -- a probe agent bootstrapped and never kickstarted
    printed exactly that, and printed it again after `bootout` plus
    `bootstrap` reset the counter of a label that had already exited 7 -- and
    the stub reproduces it: a zero that still printed an id, or a stale exit
    code, would let a test pass against a script that reads either first.
    Everything else `launchctl` is asked succeeds silently, which is all
    `status` needs.
    """
    folder = tmp / "stub-bin"
    folder.mkdir(exist_ok=True)
    launchctl = folder / "launchctl"
    launchctl.write_text(
        "#!/bin/sh\n"
        # Each call is logged when the test names a file, so a test can
        # assert that this stub, and not the machine's launchctl, answered.
        "[ -z \"${CRON_TEST_CALLS:-}\" ] || echo \"launchctl $*\" >> \"$CRON_TEST_CALLS\"\n"
        "case \"$1\" in\n"
        "  print)\n"
        # A label launchd does not hold: `launchctl print` fails and prints
        # nothing, so every field the script reads comes back empty. That is
        # a different state from a label it holds and has not spawned, and
        # the two must not be confused.
        "    [ \"${CRON_TEST_HELD:-1}\" = 1 ] || exit 1\n"
        "    printf '\\tstate = %s\\n' \"${CRON_TEST_STATE:-not running}\"\n"
        "    printf '\\truns = %s\\n' \"${CRON_TEST_RUNS:-1}\"\n"
        "    if [ \"${CRON_TEST_RUNS:-1}\" = 0 ]; then\n"
        "      printf '\\tlast exit code = (never exited)\\n'\n"
        "    else\n"
        "      printf '\\tlast exit code = %s\\n' \"${CRON_TEST_EXIT:-1}\"\n"
        "    fi\n"
        "    printf '\\tjob state = exited\\n'\n"
        # The log the plist names, in the fixture's own logs/ unless a test
        # moves it: install and uninstall lock the folder it sits in (sd:3317).
        "    printf '\\tstdout path = %s/%s.log\\n' \"${CRON_TEST_STDOUT_DIR:-" + str(tmp / "local-cron-jobs" / "logs") + "}\" \"${2##*.cron.}\"\n"
        "    if [ \"${CRON_TEST_RUNS:-1}\" != 0 ]; then\n"
        "      printf '\\tresource coalition = {\\n\\t\\tID = %s\\n\\t}\\n' "
        "\"${CRON_TEST_LIFETIME:-" + LIFETIME + "}\"\n"
        "      printf '\\tjetsam coalition = {\\n\\t\\tID = " + JETSAM + "\\n\\t}\\n'\n"
        "    fi\n"
        "    exit 0 ;;\n"
        # sd:2574. A bootstrap that launchd refuses: the first
        # CRON_TEST_BOOTSTRAP_FAILS calls exit 5 with launchd's own message.
        # Unset, bootstrap succeeds silently as before.
        "  bootstrap)\n"
        "    [ -n \"${CRON_TEST_BOOTSTRAP_FAILS:-}\" ] || exit 0\n"
        "    n=$(( $(cat \"$CRON_TEST_BOOTSTRAP_COUNT\" 2>/dev/null || echo 0) + 1 ))\n"
        "    echo \"$n\" > \"$CRON_TEST_BOOTSTRAP_COUNT\"\n"
        "    [ \"$n\" -gt \"$CRON_TEST_BOOTSTRAP_FAILS\" ] && exit 0\n"
        "    echo 'Bootstrap failed: 5: Input/output error' >&2\n"
        "    exit 5 ;;\n"
        "esac\n"
        "exit 0\n")
    launchctl.chmod(launchctl.stat().st_mode | stat.S_IXUSR)
    sysctl = folder / "sysctl"
    # `sysctl -n kern.boottime` prints the struct and the date beside it; the
    # script reads the `sec =` field out of exactly this shape, and `usec` on
    # the same line is what its pattern has to walk past.
    sysctl.write_text(
        "#!/bin/sh\n"
        "printf '{ sec = %s, usec = 661834 } Wed Sep 16 08:16:22 2026\\n' "
        "\"${CRON_TEST_BOOT:-" + BOOT + "}\"\n")
    sysctl.chmod(sysctl.stat().st_mode | stat.S_IXUSR)
    return folder


def stub_env(fx, folder, runs, lifetime=LIFETIME, state="not running",
             boot=BOOT, last_exit=1, held=True):
    """`last_exit` is launchd's own verdict on the last run it spawned, and it
    defaults to a failure because that is what every case below is about: what
    may, and may not, retire it."""
    return {"PATH": fx.path(folder),
            "HOME": str(fx.home),
            "SYSTEM_TOOLS_CONFIG": str(fx.config),
            # `true reports ingest ...` exits 0 and records nothing, so an
            # `exec` from here cannot file a run in the shared database.
            "SD_REPORT_BIN": "/usr/bin/true",
            "CRON_TEST_EXIT": str(last_exit),
            "CRON_TEST_HELD": "1" if held else "0",
            "CRON_TEST_RUNS": str(runs),
            "CRON_TEST_LIFETIME": str(lifetime),
            "CRON_TEST_BOOT": str(boot),
            "CRON_TEST_STATE": state}


def record_fields(fx, job="demo"):
    """The record beside the log, as the pairs the script writes.

    Four now: the run's own exit code, and the three fields that say which run
    it was.
    """
    text = (fx.logs / f".{job}.runs").read_text()
    return dict(line.split("=", 1) for line in text.split() if "=" in line)


class StaleLogTest(unittest.TestCase):
    """A `done` supersedes launchd's counter only when it is the newest run.

    REGRESSION (the #486 Codex review, fourth round). The first three rounds
    closed every failure the script could see, and left one it could not: a
    scheduled run that dies before the script writes anything leaves the
    previous `done` reading as current, so `status` exits 0 and
    local-health-check drops the counter that did know.

    `launchctl print` gives no time for the exit it reports, so "demonstrably
    later" is not a clock comparison. It is a count. launchd increments `runs`
    when it spawns, measured rather than assumed -- a probe agent kickstarted
    three times read `runs = 1`, `2`, `3` from inside its own three runs -- so
    a counter ahead of the number the last outcome recorded is a run the log
    never saw.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "local.system-tools.cron.demo.plist").write_text("<plist/>\n")
        self.bin = stub_bin(self.fx.tmp)
        self.log([("2026-09-19T11:32:05-0600", "starting (cwd: /tmp)"),
                  ("2026-09-19T11:50:36-0600", "done")])

    def log(self, lines, job="demo"):
        (self.fx.logs / f"{job}.log").write_text("".join(
            f"[{job}] {ts} {what}\n" for ts, what in lines))

    def recorded(self, value, job="demo", lifetime=LIFETIME, boot=BOOT,
                 exit_code=0):
        (self.fx.logs / f".{job}.runs").write_text(
            f"exit={exit_code}\nruns={value}\nlifetime={lifetime}\nboot={boot}\n")

    def status(self, runs, *args, last_exit=1):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "status", "demo", *args],
            env=stub_env(self.fx, self.bin, runs, last_exit=last_exit),
            capture_output=True, text=True, timeout=60)

    def test_a_launchd_run_the_log_never_recorded_exits_1(self):
        """The finding itself: an older `done` must not retire a newer failure."""
        self.recorded(4)
        done = self.status(5)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("wrote nothing", done.stdout)

    def test_a_hand_rerun_after_a_scheduled_failure_still_exits_0(self):
        """sd:1201's own case, and it must keep working. A hand run never
        reaches launchd, so it records the counter the failed scheduled run
        already had: the numbers agree and the log supersedes."""
        self.recorded(4)
        done = self.status(4)
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_a_job_with_no_recorded_counter_keeps_launchd_s_evidence(self):
        """REGRESSION (the #486 Codex review, fifth round). Absence cannot
        prove recovery.

        An installation that predates this carries an old `done` and no
        record, and a later startup failure cannot write one, so treating the
        gap as a grace would suppress that failure for good. The job is
        reported until its next completed run writes a number. `install`
        writes one too, so this is bounded to jobs that predate the change.
        """
        done = self.status(9)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("no run has recorded an outcome yet", done.stdout)

    def test_a_counter_that_restarted_does_not_read_as_accounted_for(self):
        """REGRESSION (the #486 Codex review, fifth round). `install` bootouts
        and bootstraps the label, and so does a reboot; launchd's count starts
        again while the record on disk does not. A recorded 4 would otherwise
        read a fresh run numbered 1 as covered, hiding every failure until the
        count climbed past 4. The test is equality, which answers both
        directions at once.
        """
        self.recorded(4)
        done = self.status(1)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("reloaded", done.stdout)

    def test_an_exec_writes_the_counter_it_saw(self):
        """The file is written by the run, from launchd's own count, or the
        comparison above has nothing to compare against."""
        subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, 7),
            capture_output=True, text=True, timeout=60)
        self.assertEqual(record_fields(self.fx),
                         {"exit": "0", "runs": "7", "lifetime": LIFETIME,
                          "boot": BOOT})

    def test_the_lifetime_is_the_resource_coalition_and_not_the_jetsam_one(self):
        """`launchctl print` names two coalitions and only the first tracks the
        label's lifetime. A parse that fell through to the jetsam block would
        still compare two ids and still look like it worked, so the stub gives
        the two blocks different ids and this reads which one came back."""
        subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, 7),
            capture_output=True, text=True, timeout=60)
        self.assertEqual(record_fields(self.fx)["lifetime"], LIFETIME)
        self.assertNotEqual(record_fields(self.fx)["lifetime"], JETSAM)


class EveryRunLeavesAnOutcomeTest(unittest.TestCase):
    """A run that dies before the end still records one, so `last_outcome`
    describes THIS run and not the one before it.

    REGRESSION (the #486 Codex review). `status` and local-health-check both
    read the log, and sd:1201 removed launchd's counter as the second opinion
    for <prefix>.cron.* labels. `cmd_exec` wrote "done" or "FAILED rc=N" only
    on the paths that reach the end of the function, and `set -e` has earlier
    exits: an unusable JOB_DIR terminated the shell at the `cd`, after the
    "starting" line and before any outcome. `last_outcome` then answered with
    the previous run's "done", `status` exited 0, and neither check saw the
    failure. The EXIT trap now writes the outcome for any run that started
    without one.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.calls = self.fx.tmp / "launchctl-calls"
        self.calls.touch()

    def log_text(self, job="demo"):
        return (self.fx.logs / f"{job}.log").read_text()

    def install(self, job="demo"):
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / f"local.system-tools.cron.{job}.plist").write_text("<plist/>\n")

    def status(self, *args):
        # launchd does not hold the label, stated through the stub rather than
        # assumed of the machine (sd:1266): only the log can decide here.
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "status", *args],
            env={"PATH": self.fx.path(stub_bin(self.fx.tmp)),
                 "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                 "CRON_TEST_HELD": "0",
                 "CRON_TEST_CALLS": str(self.calls)},
            capture_output=True, text=True, timeout=60)

    def test_status_asks_the_stub_launchctl(self):
        # sd:1266. The helper must not reach the machine's own launchctl.
        self.install()
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.status("demo")
        self.assertIn("launchctl print", self.calls.read_text())

    def test_an_unusable_job_dir_records_a_failure(self):
        missing = self.fx.tmp / "no-such-directory"
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  'JOB_COMMAND="true"\n'
                                  f'JOB_DIR="{missing}"\n')
        result = self.fx.exec_job("demo")
        self.assertNotEqual(result.returncode, 0)
        text = self.log_text()
        # The `cd` precedes the "starting (cwd: ...)" line, so this run
        # reaches neither that nor the end of the function. The trap is the
        # only writer left; since sd:14085 it prints the start line the
        # pack's grade needs, naming the refusal.
        self.assertNotIn("starting (cwd:", text)
        self.assertRegex(text, r"(?m)^\[demo\] \S+ starting \(refused: job setup\)$")
        self.assertRegex(text, r"FAILED rc=[0-9]+")

    def test_the_failure_is_what_status_reads(self):
        # The whole point: the outcome has to reach the reader, not just the
        # log. A previous run that finished is on the log first, so a stale
        # answer would read "done" and exit 0.
        missing = self.fx.tmp / "no-such-directory"
        self.install()
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.fx.exec_job("demo").returncode, 0)
        self.assertEqual(self.status("demo").returncode, 0)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  'JOB_COMMAND="true"\n'
                                  f'JOB_DIR="{missing}"\n')
        self.fx.exec_job("demo")
        self.assertEqual(self.status("demo").returncode, 1)

    def test_a_run_that_ends_normally_records_one_outcome_only(self):
        # PIN. The trap must not add a second line to a run that already wrote
        # its own: a duplicate "FAILED" after "done" would invert the verdict.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.fx.exec_job("demo").returncode, 0)
        text = self.log_text()
        self.assertEqual(len(re.findall(r"\] [0-9T:+-]+ (?:done|FAILED rc=)", text)), 1)
        self.assertNotIn("FAILED", text)

    def test_a_deleted_definition_records_a_failure(self):
        # REGRESSION (the #486 Codex review, second round). A plist outlives
        # its `.job` file easily: delete the definition and launchd keeps
        # firing the label. `load_job` exited before the log was claimed, so
        # the run wrote nothing, `last_outcome` answered with the previous
        # run's "done", and `status` exited 0 for a job failing every slot.
        self.install()
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.fx.exec_job("demo").returncode, 0)
        self.assertIn("done", self.log_text())
        (self.fx.jobs / "demo.job").unlink()
        self.assertNotEqual(self.fx.exec_job("demo").returncode, 0)
        self.assertRegex(self.log_text(), r"FAILED rc=[0-9]+")
        self.assertEqual(self.status("demo").returncode, 1)

    def test_a_failing_command_still_records_one_outcome_only(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 7"\n')
        self.assertEqual(self.fx.exec_job("demo").returncode, 7)
        text = self.log_text()
        self.assertEqual(len(re.findall(r"\] [0-9T:+-]+ (?:done|FAILED rc=)", text)), 1)
        self.assertIn("FAILED rc=7", text)


# The fake `sd`: one line per call, its arguments, then it exits with
# FAKE_SD_EXIT (0 when unset); FAKE_SD_FAIL_RUN fails that run id alone. FAKE_SD_SLEEP, when set, makes it hang first.
# FAKE_SD_REFUSE_RUN answers that run id as the hub does a run it filed with other text; FAKE_SD_SLOW_RUN hangs on it.
# FAKE_SD_PIDS, when set, gets its pid, so a case can end a call it orphaned.
FAKE_SD = """#!/bin/sh
[ -z "$FAKE_SD_PIDS" ] || echo $$ >> "$FAKE_SD_PIDS"
printf '%s\\n' "$*" >> "$FAKE_SD_LOG"
[ -z "$FAKE_SD_SLEEP" ] || sleep "$FAKE_SD_SLEEP"
case " $* " in *" --run-id $FAKE_SD_FAIL_RUN "*) [ -z "$FAKE_SD_FAIL_RUN" ] || exit 3 ;; esac
case " $* " in *" --run-id $FAKE_SD_SLOW_RUN "*) [ -z "$FAKE_SD_SLOW_RUN" ] || sleep 30 ;; esac
case " $* " in *" --run-id $FAKE_SD_REFUSE_RUN "*) [ -z "$FAKE_SD_REFUSE_RUN" ] ||
  { echo "sd: this report identity already has different evidence" >&2; exit 1; } ;; esac
exit "${FAKE_SD_EXIT:-0}"
"""


# Every python of a run loads this. A read of the working folder's name fails
# with EINTR while the folder is STALL_DIR and tries are left in STALL_LEFT;
# STALL_HANG makes it wait instead. importlib reads posix.getcwd. The runner's
# own `python3 -c` hides its failure (otel_settings), so it uses up no try.
STALLED_FOLDER = """
import errno, os, posix, sys, time
real = posix.getcwd
def getcwd():
    here = real()
    if here == os.environ["STALL_DIR"] and sys.orig_argv[1] != "-c":
        if os.environ.get("STALL_HANG"):
            time.sleep(60)
        with open(os.environ["STALL_LEFT"], "r+") as tries:
            left = int(tries.read())
            if left:
                tries.seek(0)
                tries.truncate()
                tries.write(str(left - 1))
                raise InterruptedError(errno.EINTR, os.strerror(errno.EINTR))
    return here
os.getcwd = posix.getcwd = getcwd
"""


class StalledFolderTest(unittest.TestCase):
    """sd:16059: macOS ends the first reads of a job's folder with EINTR."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        site = self.fx.tmp / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(STALLED_FOLDER)
        self.vault = self.fx.tmp / "a vault"
        (self.vault / "steps").mkdir(parents=True)
        # The recorded runs died on getcwd, which python's import makes for a
        # script named by a relative path; called outright, as versions differ.
        (self.vault / "steps" / "step.py").write_text(
            "import os\nos.getcwd()\nopen('runs', 'a').write('ran\\n')\n")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="python3 steps/step.py"\n'
                                  f'JOB_DIR="{self.vault}"\n')
        self.left = self.fx.tmp / "left"
        self.env = {"PYTHONPATH": str(site), "PYTHONDONTWRITEBYTECODE": "1",
                    "STALL_DIR": os.path.realpath(self.vault), "STALL_LEFT": str(self.left)}

    def run_job(self, left, **env):
        self.left.write_text(str(left))
        result = self.fx.exec_job("demo", {**self.env, **env})
        runs = self.vault / "runs"
        return result, runs.read_text() if runs.exists() else "", (self.fx.logs / "demo.log").read_text()

    def short_bound(self):
        script = self.fx.folder / "cron-jobs.sh"
        text = script.read_text()
        self.assertEqual(text.count("\nFOLDER_BOUND=300\n"), 1, "cron-jobs.sh sets no FOLDER_BOUND")
        script.write_text(text.replace("\nFOLDER_BOUND=300\n", "\nFOLDER_BOUND=3\n")
                              .replace("\nDIALOG_BOUND=10\n", "\nDIALOG_BOUND=2\n"))

    def test_a_folder_that_answers_the_third_read_runs_the_job_once(self):
        result, runs, log = self.run_job(2)
        self.assertEqual((result.returncode, runs), (0, "ran\n"), log)
        self.assertEqual(log.count("Interrupted system call; trying again"), 1, log)

    def test_a_folder_that_never_answers_fails_inside_the_bound_and_names_it(self):
        self.short_bound()
        for name, left, env in (("EINTR", 10**9, {}), ("hang", 0, {"STALL_HANG": "1"})):
            with self.subTest(name):
                (self.fx.logs / "demo.log").unlink(missing_ok=True)
                result, runs, log = self.run_job(left, **env)
                self.assertEqual((result.returncode, runs), (1, ""), log)
                cause = f"cannot read JOB_DIR {self.vault}: no answer in 3s"
                self.assertIn(f"\n{cause}", log)
                self.assertIn(f"SD_REPORT_ATTENTION: last error line: {cause}", log)
                self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: job setup", log)

    def test_an_open_access_dialog_leads_the_failure_line_with_its_cure(self):
        """sd:16926: 17 jobs hung behind three dialogs and none named them."""
        self.short_bound()
        cause = f"cannot read JOB_DIR {self.vault}: no answer in 3s"
        cure = "answer the access dialogs on Fixture-Host's screen"
        for name, windows, line in (
                ("one", "echo Dock; echo UserNotificationCenter; echo UserNotificationCenter",
                 f"{cure} (UserNotificationCenter open): {cause}"),
                ("both", "echo CoreServicesUIAgent; echo; echo UserNotificationCenter",
                 f"{cure} (UserNotificationCenter, CoreServicesUIAgent open): {cause}"),
                ("no dialog", "echo Dock; echo 'Not UserNotificationCenter'; printf '\\377\\n'", cause),
                ("the list fails", "echo UserNotificationCenter; echo 'execution error' >&2; exit 1", cause),
                ("the list hangs", "echo UserNotificationCenter; sleep 60", cause)):
            with self.subTest(name):
                (self.fx.logs / "demo.log").unlink(missing_ok=True)
                (self.fx.quiet / "osascript").write_text(
                    f'#!/bin/sh\n[ "$1" = -l ] || exit 0\n{windows}\n')
                result, runs, log = self.run_job(0, STALL_HANG="1")
                self.assertEqual((result.returncode, runs), (1, ""), log)
                self.assertIn(f"\n{line} (macOS holds", log)
                # Up to the folder: the alert cuts a long line, and a macOS temporary path is long.
                shown = line.partition(str(self.vault))[0]
                self.assertIn(f"SD_REPORT_ATTENTION: last error line: {shown}", log)

    def signalled(self, send):
        """The log of a run whose wait hangs until send(runner, bound's pid)."""
        self.left.write_text("0")
        runner = subprocess.Popen(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**self.env, "STALL_HANG": "1", "PATH": self.fx.path(), "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "SD_REPORT_BIN": "/usr/bin/true"})
        try:
            deadline = time.monotonic() + 20
            while True:
                waits = [(pid, command.startswith("perl")) for pid, command in self.fx.processes()
                         if "/folder_ready.py" in command]
                if {bound for _, bound in waits} == {True, False}:
                    break
                self.assertLess(time.monotonic(), deadline, "the wait never started")
                time.sleep(0.05)
            send(runner, next(pid for pid, bound in waits if bound))
            self.assertNotEqual(runner.wait(timeout=20), 0)
        finally:
            runner.kill()
            runner.wait()
        self.assertFalse((self.vault / "runs").exists(), "the job ran")
        self.assertEqual([c for _, c in self.fx.processes() if "/folder_ready.py" in c], [])
        return (self.fx.logs / "demo.log").read_text()

    def test_a_signal_to_the_runner_ends_the_wait(self):
        log = self.signalled(lambda runner, bound: runner.terminate())
        self.assertIn("SD_REPORT_ATTENTION: interrupted by a signal to the runner", log)

    def test_an_interrupt_of_the_wait_starts_no_job(self):
        """^C on a hand run reaches the bound, which exits 130; the shell goes on."""
        log = self.signalled(lambda runner, bound: os.kill(bound, signal.SIGINT))
        self.assertIn("FAILED rc=130", log)


class RunReportTest(unittest.TestCase):
    """Every run that owes an outcome files one run report, and the report
    cannot hold the run up or change its exit code (sd:3292)."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.sd = self.fx.tmp / "sd"
        self.sd.write_text(FAKE_SD)
        self.sd.chmod(self.sd.stat().st_mode | stat.S_IXUSR)
        self.sd_log = self.fx.tmp / "sd-calls"
        self.sd_pids = self.fx.tmp / "sd-pids"

    def exec_job(self, job="demo", timeout=60, **extra):
        return self.fx.exec_job(job, {"SD_REPORT_BIN": str(self.sd),
                                      "FAKE_SD_LOG": str(self.sd_log), **extra},
                                timeout=timeout)

    def reports(self):
        if not self.sd_log.exists():
            return []
        return self.sd_log.read_text().splitlines()

    def test_failures_log_holds_the_first_failure_and_the_recovery(self):
        # sd:13133: every failing tick appended a line, 1509 in all.
        log = self.fx.logs / "failures.log"
        for command, code in (("exit 7", 7), ("exit 7", 7), ("exit 3", 3),
                              ("true", 0), ("true", 0), ("exit 7", 7)):
            self.fx.write_job("demo", f'JOB_SCHEDULE="* * * * *"\nJOB_COMMAND="{command}"\n')
            self.assertEqual(self.exec_job().returncode, code)
        words = [line.split()[1:4] for line in log.read_text().splitlines()]
        self.assertEqual(words, [["demo", "FAILED", "rc=7"], ["demo", "recovered", "rc=0"],
                                 ["demo", "FAILED", "rc=7"]])

    def test_a_failed_run_names_its_last_error_line_in_its_report(self):
        # sd:14613: a job exited 1 and its alert said `data at risk` and no
        # more; the reader had to open the log to learn why.
        log = self.fx.logs / "demo.log"
        log.write_text("error: an earlier run\n")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  "JOB_COMMAND=\"echo 'error: feed returned 503'; echo done.; exit 1\"\n")
        self.assertEqual(self.exec_job().returncode, 1)
        offset = int(re.search(r"--offset (\d+)", self.reports()[0])[1])
        run = log.read_bytes()[offset:].decode()
        self.assertEqual(re.findall(r"(?m)^SD_REPORT_ATTENTION: .*$", run),
                         ["SD_REPORT_ATTENTION: last error line: error: feed returned 503"], run)

    def test_a_run_the_trap_ends_names_its_last_error_line(self):
        missing = self.fx.tmp / "no-such-directory"
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n'
                                  f'JOB_DIR="{missing}"\n')
        self.assertEqual(self.exec_job().returncode, 1)
        self.assertIn("\nSD_REPORT_ATTENTION: last error line: ",
                      (self.fx.logs / "demo.log").read_text())

    def test_a_timeout_names_its_limit_and_no_process_argument(self):
        # Review of sd:14613: the timeout's process tree, with pids and full
        # command lines, became the finding.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_TIMEOUT=1\n'
                                  'CRON_JOBS_TIMEOUT_GRACE=1\n'
                                  "JOB_COMMAND='sleep 9 && echo token=s3cr3t'\n")
        self.assertEqual(self.exec_job().returncode, 124)
        log = (self.fx.logs / "demo.log").read_text()
        self.assertIn("PID PPID PGID ELAPSED COMMAND", log)
        self.assertEqual(re.findall(r"(?m)^SD_REPORT_ATTENTION: .*$", log),
                         ["SD_REPORT_ATTENTION: last error line: timed out after 1s (JOB_TIMEOUT)"],
                         log)

    def test_a_timeout_glued_to_output_names_its_limit_alone(self):
        # Review round 3: output with no newline put bytes before the
        # timeout line, and a process tree row became the finding.
        for before in ("error: partial", r"\033[31m"):
            with self.subTest(before=before):
                (self.fx.logs / "demo.log").unlink(missing_ok=True)
                self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_TIMEOUT=1\n'
                                          'CRON_JOBS_TIMEOUT_GRACE=1\n'
                                          f"JOB_COMMAND='printf \"{before}\"; sleep 9 && echo failed=s3cr3t'\n")
                self.assertEqual(self.exec_job().returncode, 124)
                log = (self.fx.logs / "demo.log").read_text()
                self.assertIn("PID PPID PGID ELAPSED COMMAND", log)
                self.assertNotIn("\n[demo]", log.split("timed out after")[0].splitlines()[-1])
                self.assertEqual(
                    re.findall(r"(?m)^SD_REPORT_ATTENTION: .*$", log),
                    ["SD_REPORT_ATTENTION: last error line: timed out after 1s (JOB_TIMEOUT)"], log)

    def test_a_clean_run_names_no_error_line(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  "JOB_COMMAND=\"echo 'error: retried'; exit 0\"\n")
        self.assertEqual(self.exec_job().returncode, 0)
        self.assertNotIn("SD_REPORT_ATTENTION", (self.fx.logs / "demo.log").read_text())

    def test_a_run_the_trap_ends_files_its_report(self):
        # REGRESSION. An unusable JOB_DIR ends the run through the EXIT trap,
        # which wrote the outcome and filed no report, so the failure never
        # reached Tasks.
        missing = self.fx.tmp / "no-such-directory"
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  'JOB_COMMAND="true"\n'
                                  f'JOB_DIR="{missing}"\n')
        result = self.exec_job()
        self.assertEqual(result.returncode, 1, result.stderr)
        reports = self.reports()
        self.assertEqual(len(reports), 1, reports)
        self.assertRegex(reports[0], r"^reports ingest demo --run-id [0-9TZ]+-[0-9]+ "
                                     r"--started \S+ --ended \S+ --exit-code 1 --offset 0 ")

    def test_a_deleted_definition_files_its_report(self):
        # REGRESSION. `load_job` exits through the trap too.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        (self.fx.jobs / "demo.job").unlink()
        self.assertNotEqual(self.exec_job().returncode, 0)
        reports = self.reports()
        self.assertEqual(len(reports), 2, reports)
        self.assertIn("--exit-code 0 ", reports[0])
        self.assertNotIn("--exit-code 0 ", reports[1])

    def test_a_run_that_reaches_the_end_files_one_report_only(self):
        # PIN. The trap must not file a second report for a run whose own end
        # already filed one.
        for command, code in (("true", 0), ("exit 7", 7)):
            with self.subTest(command=command):
                self.sd_log.unlink(missing_ok=True)
                self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="{command}"\n')
                self.assertEqual(self.exec_job().returncode, code)
                reports = self.reports()
                self.assertEqual(len(reports), 1, reports)
                self.assertIn(f"--exit-code {code} ", reports[0])

    def test_a_hung_report_is_bounded_and_keeps_the_exit_code(self):
        # REGRESSION. `sd reports ingest` ran unbounded, so a hung database
        # call held the run, and its lock, for as long as it hung.
        for command, code in (("true", 0), ("exit 7", 7)):
            with self.subTest(command=command):
                self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="{command}"\n')
                started = time.monotonic()
                result = self.exec_job(timeout=20, FAKE_SD_SLEEP="60",
                                       CRON_JOBS_REPORT_TIMEOUT="1")
                self.assertLess(time.monotonic() - started, 15)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn("report was not recorded", result.stderr)

    def test_a_runner_killed_while_it_reports_keeps_the_retry_record(self):
        """Build 1232 round 5. launchd KILLs the runner ExitTimeOut after
        its TERM, which can fall inside the report's own 60 s bound. The
        retry record was written only after the report failed, so a KILL
        mid-report lost the run. It is now on disk before the report
        starts, and the next run files it."""
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 7"\n')
        env = {"PATH": self.fx.path(), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "SD_REPORT_BIN": str(self.sd),
               "FAKE_SD_LOG": str(self.sd_log), "FAKE_SD_SLEEP": "30",
               "FAKE_SD_PIDS": str(self.sd_pids)}
        # A group of its own, as launchd starts a job: never this suite's.
        run = subprocess.Popen(["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
        deadline = time.monotonic() + 30
        while not self.reports() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(self.reports()), 1, "the report starts")
        run.kill()
        run.wait(timeout=10)
        lost = self.ingests()[0][0]
        self.end_orphaned_reports()
        self.sd_log.unlink()
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        runs = [(r, rc) for r, rc, _ in self.ingests()]
        self.assertEqual(runs[0], (lost, "7"), runs)
        self.assertEqual(len(runs), 2, runs)
        logs = self.fx.logs
        self.assertEqual(sorted(p.name for p in logs.glob(".demo.report*")), [])
        self.assertFalse((logs / ".demo.unreported").exists())

    def kill_mid_report(self, command):
        """A run launchd KILLs while its report is filed; its run id."""
        self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="{command}"\n')
        env = {"PATH": self.fx.path(), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "SD_REPORT_BIN": str(self.sd),
               "FAKE_SD_LOG": str(self.sd_log), "FAKE_SD_SLEEP": "30",
               "FAKE_SD_PIDS": str(self.sd_pids)}
        # A group of its own, as launchd starts a job: never this suite's.
        run = subprocess.Popen(["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                               env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
        deadline = time.monotonic() + 30
        while not self.reports() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.reports(), "the report starts")
        run.kill()
        run.wait(timeout=10)
        killed = self.ingests()[-1][0]
        self.end_orphaned_reports()
        return killed

    def end_orphaned_reports(self):
        """End the report calls the KILLed runner left, with what they
        started, as launchd's KILL of the job would; wait until they are
        gone, so none holds a lock or writes the log after this."""
        for pid in map(int, self.sd_pids.read_text().split()):
            try:
                pgid = os.getpgid(pid)
            except ProcessLookupError:
                continue
            self.assertNotEqual(pgid, os.getpgrp(), "the report runs in this suite's group")
            kill_group(pgid)
            self.assertTrue(group_gone(pgid), f"report call {pid} outlived its KILL")
        self.sd_pids.unlink()

    def test_a_retry_record_the_replay_cannot_move_is_kept(self):
        """Build 1232 rounds 6 and 7. The replay could not move an older
        run's retry record; this run then overwrote it (round 6), or,
        kept from the one slot, went without and a KILL mid-report lost
        it (round 7). Each run now has its own record."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        older = logs / ".demo.reporting.20260101T000000Z-1"
        older.write_text("0 20260101T000000Z-1 a b 7\n")
        (logs / ".demo.unreported").mkdir()
        newer = self.kill_mid_report("exit 5")
        self.assertEqual(older.read_text(), "0 20260101T000000Z-1 a b 7\n")
        (logs / ".demo.unreported").rmdir()
        self.sd_log.unlink()
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        runs = [(r, rc) for r, rc, _ in self.ingests()]
        self.assertEqual(runs[:2], [("20260101T000000Z-1", "7"), (newer, "5")], runs)
        self.assertEqual(sorted(p.name for p in logs.glob(".demo.report*")), [])

    def test_a_torn_queue_record_is_refused_not_completed(self):
        """Round 10 (class: a place that repairs or accepts a partial
        record). An append ended an unterminated last line with a
        newline, so a write cut at `12` of `124` became a whole record
        with exit 12. The torn tail is now dropped, never completed."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        pending = logs / ".demo.unreported"
        pending.write_text("0 20260101T000000Z-1 a b 12")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 3"\n')
        result = self.exec_job(FAKE_SD_EXIT="3")
        lines = pending.read_text().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], r"^\d+ [0-9TZ]+-\d+ \S+ \S+ 3$")
        self.assertIn("torn retry record", result.stderr)

    def test_a_torn_queue_tail_goes_and_is_never_filed(self):
        """Round 10, same class. The replay left a torn tail in place,
        so it waited for the next append to complete it."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        pending = logs / ".demo.unreported"
        pending.write_text("0 20260101T000000Z-1 a b 12")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        self.assertNotIn("20260101T000000Z-1", [r for r, _, _ in self.ingests()])
        self.assertFalse(pending.exists())

    def test_a_torn_in_flight_record_is_refused(self):
        """Round 10, same class. The replay read an in-flight record
        with `$(cat)`, which drops the missing newline unseen, and
        filed a record cut short as whole."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        record = logs / ".demo.reporting.20260101T000000Z-1"
        record.write_text("0 20260101T000000Z-1 a b 12")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        self.assertNotIn("20260101T000000Z-1", [r for r, _, _ in self.ingests()])
        self.assertFalse(record.exists())

    def test_drop_carry_refuses_a_torn_tail(self):
        """Round 10, same class. drop_carry's grep printed an
        unterminated last line with a newline and wrote it back whole."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        pending = logs / ".demo.unreported"
        pending.write_text("0\n0 20260101T000000Z-1 a b 7\n0 20260101T000000Z-2 a b 12")
        script = self.fx.folder / "cron-jobs.sh"
        subprocess.run(
            ["sh", "-c", f'eval "$(sed -n -e "/^whole_records()/,/^}}/p" '
                         f'-e "/^drop_carry()/,/^}}/p" {script})"; '
                         f'LOG_DIR="{logs}"; REPLAY_CARRY=0; drop_carry demo'],
            capture_output=True, text=True, check=True)
        self.assertEqual(pending.read_text(), "0 20260101T000000Z-1 a b 7\n")

    def test_replay_leaves_a_dotted_job_s_files_alone(self):
        """Build 1232 round 8 (class: a state-file operation that does not
        touch exactly one whole record of its own job). Job names may hold
        dots; `demo`'s glob `.demo.reporting.*` took the lock and the queue
        of a job named `demo.reporting.worker`, filed them and deleted them."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        other = {".demo.reporting.worker.unreported": "0 20260101T000000Z-9 a b 4\n",
                 ".demo.reporting.worker.flock": ""}
        for name, text in other.items():
            (logs / name).write_text(text)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        for name, text in other.items():
            self.assertEqual((logs / name).read_text(), text, name)
        self.assertNotIn("20260101T000000Z-9", [r for r, _, _ in self.ingests()])

    def test_a_queue_append_publishes_a_whole_new_queue(self):
        """Round 8. The append wrote into the live queue, so a short write
        left a fragment the next append completed. The queue is now
        rewritten aside and renamed into place: the old file, held here
        through a second link, is never changed."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        pending = logs / ".demo.unreported"
        pending.write_text("0 20260101T000000Z-1 a b 7\n")
        held = self.fx.tmp / "held-queue"
        os.link(pending, held)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 3"\n')
        self.exec_job(FAKE_SD_EXIT="3")
        self.assertEqual(held.read_text(), "0 20260101T000000Z-1 a b 7\n")
        self.assertEqual(len(pending.read_text().splitlines()), 2, pending.read_text())

    def shim(self, tool, fails_when):
        """A PATH whose `tool` exits 2 when its arguments match the case
        pattern `fails_when`, and runs the real one otherwise."""
        bin_dir = self.fx.tmp / f"shim-{tool}"
        bin_dir.mkdir()
        real = shutil.which(tool)
        script = bin_dir / tool
        script.write_text(f'#!/bin/sh\ncase " $* " in {fails_when}) exit 2 ;; esac\n'
                          f'exec {real} "$@"\n')
        script.chmod(0o755)
        return self.fx.path(bin_dir)

    def test_an_unreadable_retry_record_is_not_moved(self):
        """Round 9 (class: a failed read of a retry record ignored before
        the record is rewritten or removed). The replay appended the
        output of a failed `cat`, an empty line, and deleted the record."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        record = logs / ".demo.reporting.20260101T000000Z-1"
        record.write_text("0 20260101T000000Z-1 a b 7\n")
        record.chmod(0)
        self.addCleanup(lambda: record.exists() and record.chmod(0o600))
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.exec_job()
        self.assertTrue(record.exists(), "the unread record was removed")
        record.chmod(0o600)
        self.assertEqual(record.read_text(), "0 20260101T000000Z-1 a b 7\n")
        pending = logs / ".demo.unreported"
        lines = pending.read_text().splitlines() if pending.exists() else []
        self.assertNotIn("", lines)

    def test_a_failed_tail_does_not_join_two_records(self):
        """Round 9, same class. queue_append's `tail -c 1` decides the
        missing newline; a failed tail read as "ends in a newline", and
        the append joined two runs into one line."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        pending = logs / ".demo.unreported"
        pending.write_text("0 20260101T000000Z-1 a b 7\n")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 3"\n')
        self.exec_job(FAKE_SD_EXIT="3", PATH=self.shim("tail", "*' -c 1 '*"))
        lines = pending.read_text().splitlines()
        self.assertEqual(lines[0], "0 20260101T000000Z-1 a b 7", lines)
        for line in lines:
            self.assertEqual(len(line.split()), 5, line)

    def test_a_failed_grep_keeps_the_queue(self):
        """Round 9, same class. drop_carry took grep's error (exit 2) for
        "no full line left" and deleted the queue with its records."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        pending = logs / ".demo.unreported"
        pending.write_text("12\n0 20260101T000000Z-1 a b 7\n")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 3"\n')
        self.exec_job(FAKE_SD_EXIT="3", PATH=self.shim("grep", "'   '"))
        self.assertTrue(pending.exists(), "grep failed and the queue went")
        self.assertIn("0 20260101T000000Z-1 a b 7", pending.read_text().splitlines())

    def test_a_partial_record_does_not_block_the_queue(self):
        """Round 8. A record with a run id and missing fields was filed,
        ingest refused it, and the replay stopped before every later run.
        It is dropped as malformed and the replay goes on."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        (logs / ".demo.unreported").write_text(
            "12 20260101T000000Z-1\n0 20260101T000000Z-1 a b 7\n")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        runs = [(r, rc, off) for r, rc, off in self.ingests()]
        self.assertEqual(runs[0], ("20260101T000000Z-1", "7", "0"), runs)
        self.assertEqual(len(runs), 2, runs)
        self.assertFalse((logs / ".demo.unreported").exists())

    def test_debug_pruning_leaves_a_dotted_job_s_log_alone(self):
        """Round 8. `demo`'s prune glob `demo.debug.*.log` also listed the
        log of a job named `demo.debug.worker`, and deleted it among the
        oldest."""
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        other = logs / "demo.debug.worker.log"
        other.write_text("worker\n")
        os.utime(other, (1_000_000, 1_000_000))
        for n in range(6):
            (logs / f"demo.debug.20260101T00000{n}Z-1.log").write_text("x")
        script = self.fx.folder / "cron-jobs.sh"
        subprocess.run(
            ["bash", "-c", f'eval "$(sed -n -e "/^is_run_id()/,/^}}/p" '
                           f'-e "/^prune_debug_files()/,/^}}/p" {script})"; '
                           f'LOG_DIR="{logs}"; prune_debug_files demo'],
            capture_output=True, text=True, check=True)
        self.assertTrue(other.exists())
        self.assertEqual(len(list(logs.glob("demo.debug.2026*.log"))), 5)

    def test_a_failed_report_keeps_the_exit_code(self):
        # PIN. A report that fails is logged; the job's own code stands.
        for command, code in (("true", 0), ("exit 7", 7)):
            with self.subTest(command=command):
                self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="{command}"\n')
                result = self.exec_job(FAKE_SD_EXIT="3")
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertIn("report was not recorded", result.stderr)

    def test_a_refused_report_runs_the_job_once_and_leaves_no_lock(self):
        # PIN (sd:6355). Pack sd:6044 moved this case here from the
        # dashboard suite: a database that refuses the report must not
        # run the job twice, change its exit, leave its lock or file a
        # failure line for a run that succeeded.
        launchctl = self.fx.quiet / "launchctl"
        launchctl_calls = self.fx.tmp / "launchctl-calls"
        launchctl.write_text(f"#!/bin/sh\necho \"$*\" >> '{launchctl_calls}'\nexit 1\n")
        launchctl.chmod(launchctl.stat().st_mode | stat.S_IXUSR)
        logs = self.fx.logs
        (logs / "demo.log").write_text("PREVIOUS RUN\n")
        self.fx.write_job("demo", 'JOB_SCHEDULE="* * * * *"\n'
                                  "JOB_COMMAND=\"printf 'REPORT BODY\\n'\"\n")
        result = self.exec_job(FAKE_SD_EXIT="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((logs / "demo.log").read_text().count("REPORT BODY"), 1)
        argv = self.reports()[0].split()
        self.assertEqual(argv[:3], ["reports", "ingest", "demo"])
        self.assertEqual(argv[argv.index("--offset") + 1], str(len("PREVIOUS RUN\n")))
        self.assertIn("report was not recorded", result.stderr)
        self.assertIn("print gui/", launchctl_calls.read_text())
        self.assertFalse((logs / ".demo.lock").exists())
        self.assertFalse((logs / "failures.log").exists())
        self.assertEqual(len(self.fx.notifications()), 1, self.fx.notifications())
        self.assertIn("Job 'demo': report not recorded", self.fx.notifications()[0])
        self.fx.write_job("demo", 'JOB_SCHEDULE="* * * * *"\nJOB_COMMAND="exit 7"\n')
        result = self.exec_job(FAKE_SD_EXIT="1")
        self.assertEqual(result.returncode, 7, result.stderr)
        # The first run's replay, then this run's own (sd:8808).
        self.assertEqual(len(self.reports()), 3)
        self.assertEqual((logs / "failures.log").read_text().count("FAILED rc=7"), 1)
        self.assertFalse((logs / ".demo.lock").exists())

    def test_a_prompt_jobs_reply_carries_its_attention_lines_to_the_report(self):
        # PIN (sd:5000). A prompt job raises attention on Today by writing
        # `SD_REPORT_ATTENTION:` lines in its reply (the vault's intel-weekly
        # routine does). The reply must reach the log the report reads, from
        # the report's offset, each line whole and at its start, as
        # `reports ingest` matches it, with or without JOB_RESULT_OK.
        reply = ("# Weekly synthesis filed\n\n- 4 trends\n"
                 "SD_REPORT_ATTENTION: intel-weekly: LIKELY: T2 links two unrelated launches\n"
                 "SD_REPORT_ATTENTION: intel-weekly: adversarial gate not run: codex timed out\n"
                 "RESULT: ok")
        log = self.fx.logs / "demo.log"
        for extra in ("", 'JOB_RESULT_OK="^RESULT: ok"\n'):
            with self.subTest(result_ok=bool(extra)):
                self.sd_log.unlink(missing_ok=True)
                self.fx.write_job("demo", PROMPT_JOB + extra)
                self.assertEqual(self.exec_job(FAKE_CLAUDE_SAY=reply).returncode, 0)
                offset = int(re.search(r"--offset (\d+) ", self.reports()[0]).group(1))
                marks = [line for line in log.read_bytes()[offset:].splitlines()
                         if line.startswith(b"SD_REPORT_ATTENTION: ")]
                self.assertEqual(marks, [b"SD_REPORT_ATTENTION: intel-weekly: LIKELY: T2 links two unrelated launches",
                                         b"SD_REPORT_ATTENTION: intel-weekly: adversarial gate not run: codex timed out"])

    def lost_report_case(self, first_job):
        """One run whose report is not recorded, then two that are: the
        ingest offsets of the three, the log, and the pushes."""
        curl_log = self.fx.tmp / "curl-calls.txt"
        curl = self.fx.quiet / "curl"
        curl.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" >> '{curl_log}'\n")
        curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
        (self.fx.conf_dir / "notify.conf").write_text("NTFY_TOPIC=example-topic\n")
        log = self.fx.logs / "demo.log"
        log.parent.mkdir(exist_ok=True)
        log.write_text("[demo] an older run\n")
        self.fx.write_job("demo", first_job)
        self.exec_job(FAKE_SD_EXIT="3")
        pushes = (self.fx.notifications(), curl_log.read_text() if curl_log.exists() else "")
        # A producer that reports a finding once and moves its baseline.
        flag = self.fx.tmp / "baseline-moved"
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  f'JOB_COMMAND="[ -f {flag} ] || {{ touch {flag}; echo SD_REPORT_ATTENTION: new agent; }}"\n')
        self.exec_job()
        self.exec_job()
        offsets = [int(re.search(r"--offset (\d+) ", line).group(1)) for line in self.reports()]
        return offsets, log.read_text().encode(), pushes

    def test_a_lost_report_pushes_and_the_next_report_starts_at_the_lost_run(self):
        # REGRESSION (sd:3537). A failed ingest returned 0 and nothing kept
        # the run's findings: the producer had moved its baseline, so the
        # next run found nothing and the finding was lost.
        offsets, log, (banners, posts) = self.lost_report_case(
            'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="echo SD_REPORT_ATTENTION: new agent; touch ' +
            str(self.fx.tmp / "baseline-moved") + '"\n')
        self.assertEqual(len(banners), 1, banners)
        self.assertIn("ntfy.sh/example-topic", posts)
        self.assertEqual(offsets[1], offsets[0], offsets)
        self.assertIn(b"SD_REPORT_ATTENTION: new agent", log[offsets[1]:])
        self.assertGreater(offsets[2], offsets[1], "a recorded report clears the carry")

    def test_a_lost_report_from_the_trap_pushes_and_carries_too(self):
        # REGRESSION (sd:3537). The EXIT trap's report is the second caller.
        offsets, _, (banners, posts) = self.lost_report_case(
            'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n'
            f'JOB_DIR="{self.fx.tmp / "no-such-directory"}"\n')
        self.assertEqual(len(banners), 1, banners)
        self.assertIn("ntfy.sh/example-topic", posts)
        self.assertEqual(offsets[1], offsets[0], offsets)
        self.assertGreater(offsets[2], offsets[1], offsets)

    def ingests(self):
        """(run id, exit code, offset) of each ingest call, in order."""
        return [re.search(r"--run-id (\S+) .*--exit-code (\d+) --offset (\d+) ", line).groups()
                for line in self.reports()]

    def test_a_lost_failure_is_replayed_before_a_clean_run_reports(self):
        # REGRESSION (sd:8808). The pending record kept only the offset, so
        # the next run filed the lost run's slice under its own exit 0 and
        # the failure read as healthy.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 7"\n')
        self.assertEqual(self.exec_job(FAKE_SD_EXIT="3").returncode, 7)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        (lost_run, lost_rc, lost_offset), *rest = self.ingests()
        self.assertEqual(lost_rc, "7")
        self.assertEqual([(lost_run, "7", lost_offset)], rest[:1], rest)
        self.assertEqual(len(rest), 2, rest)
        self.assertNotEqual(rest[1][0], lost_run)
        self.assertEqual(rest[1][1], "0")
        self.assertGreater(int(rest[1][2]), int(lost_offset))
        self.assertFalse((self.fx.logs / ".demo.unreported").exists())

    def lose(self, command):
        """One run of `command` whose report the hub does not take."""
        self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="{command}"\n')
        self.exec_job(FAKE_SD_EXIT="3")
        return self.ingests()[-1]

    def test_lost_reports_file_one_by_one_oldest_first(self):
        """Each lost run files under its own run id, from its own offset.
        The hub grades a failed run by the marks after its own start line
        and answers a run id it already holds with the old result, so one
        report for the whole queue hid an older run's finding (sd:15853)."""
        clean, failed, later = self.lose("true"), self.lose("exit 7"), self.lose("true")
        self.assertEqual((clean[1], failed[1], later[1]), ("0", "7", "0"))
        self.sd_log.unlink()
        self.assertEqual(self.exec_job().returncode, 0)
        *replayed, own = self.ingests()
        self.assertEqual(replayed, [clean, failed, later])
        self.assertEqual(own[1], "0")
        self.assertGreater(int(own[2]), int(later[2]))
        self.assertFalse((self.fx.logs / ".demo.unreported").exists())

    def slices(self):
        """(run id, the log bytes its report reads, whether it named an end)."""
        log, out = (self.fx.logs / "demo.log").read_bytes(), []
        for line in self.reports():
            run, start, end = re.search(r"--run-id (\S+) .*--offset (\d+) (?:--end (\d+) )?--log ", line).groups()
            out.append((run, log[int(start):int(end) if end else None].decode(), bool(end)))
        return out

    def test_a_replayed_run_files_only_its_own_lines(self):
        """sd:16040. A replayed report read its log from the run's offset to
        the log's end, so a clean run that waited beside a failed one filed
        the failed run's lines too. It now stops where the next pending run,
        or this run, starts. This run's own report names no end."""
        lost = [self.lose(f"echo SD_REPORT_ATTENTION: mark-{name}")[0] for name in "abc"]
        self.sd_log.unlink()
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="echo mark-own"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        slices = self.slices()
        self.assertEqual([run for run, _, _ in slices[:3]], lost)
        self.assertEqual([re.findall(r"mark-\w+", text) for _, text, _ in slices],
                         [["mark-a"], ["mark-b"], ["mark-c"], ["mark-own"]])
        for _, text, _ in slices:
            self.assertRegex(text, r"(?m)^\[demo\] \S+ done$", "the run's outcome line is in its slice")
        self.assertEqual([ended for _, _, ended in slices], [True, True, True, False])

    def replay_ends(self, records, log="x" * 100):
        """The (run number, offset, end) the replay of RECORDS passes."""
        logs = self.fx.logs
        (logs / "demo.log").write_text(log)
        (logs / ".demo.unreported").write_text(records)
        self.sd_log.unlink(missing_ok=True)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        self.assertFalse((logs / ".demo.unreported").exists())
        return [re.search(r"--run-id \S+Z-(\d+) .*--offset (\d+) (?:--end (\d+) )?--log", line).groups()
                for line in self.reports()[:-1]]

    def test_an_end_that_could_cut_a_run_is_not_passed(self):
        """sd:16040. A slice too long files a line too many; one too short
        loses a finding, and an end past the log is refused on every
        replay, which would hold the queue for good."""
        def record(offset, run):
            return f"{offset} 20260101T00000{run}Z-{run} a b 7\n"
        for name, records, want in (
                ("next run", record(0, 1) + record(40, 2), [("1", "0", "40"), ("2", "40", "100")]),
                # a run that carried a bare offset starts before the one ahead of it
                ("goes back", record(60, 1) + record(20, 2), [("1", "60", None), ("2", "20", "100")]),
                ("same start", record(20, 1) + record(20, 2), [("1", "20", None), ("2", "20", "100")]),
                # a kill between the queue and the in-flight record leaves both
                ("same run twice", record(0, 1) * 2 + record(40, 2),
                 [("1", "0", "40"), ("1", "0", "40"), ("2", "40", "100")]),
                ("malformed between", record(0, 1) + "9 20260101T000009Z-9\n" + record(40, 2),
                 [("1", "0", "40"), ("2", "40", "100")]),
                # a log someone emptied
                ("log cut short", record(0, 1) + record(400, 2), [("1", "0", None), ("2", "400", None)])):
            with self.subTest(name):
                self.assertEqual(self.replay_ends(records), want)

    def test_a_run_the_hub_already_holds_leaves_the_queue(self):
        """The hub filed a run's report but the runner did not hear so,
        and its replay reads other text: the hub refuses that identity on
        every run. The record then held the log's rotation, and every
        later lost report's place, for good (sd:15853). The hub's own
        refusal drops that record, named in the log, and no other."""
        lost = self.lose("exit 7")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.sd_log.unlink()
        result = self.exec_job(FAKE_SD_REFUSE_RUN=lost[0])
        self.assertEqual(result.returncode, 0)
        self.assertEqual([run == lost[0] for run, _, _ in self.ingests()], [True, False])
        self.assertFalse((self.fx.logs / ".demo.unreported").exists())
        # In the job's log itself: a hand run attaches the log after the
        # replay, and a runner drops a step's `[<step>] ` lines.
        self.assertRegex((self.fx.logs / "demo.log").read_text(),
                         rf"(?m)^\[demo\] dropped the retry record of run {lost[0]}: the hub already holds its report")
        self.assertNotIn("dropped the retry record", result.stdout + result.stderr)

    def test_a_run_the_hub_already_holds_does_not_take_the_others_with_it(self):
        # Only the refused line goes: the runs after it file on, each from
        # its own offset, and a clean one before it filed already.
        clean, held, outage = self.lose("true"), self.lose("exit 7"), self.lose("exit 5")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.sd_log.unlink()
        result = self.exec_job(FAKE_SD_REFUSE_RUN=held[0])
        self.assertEqual(self.ingests()[:3], [clean, held, outage])
        self.assertEqual(len(self.ingests()), 4)
        self.assertFalse((self.fx.logs / ".demo.unreported").exists())
        self.assertEqual(result.returncode, 0)
        text = (self.fx.logs / "demo.log").read_text()
        self.assertEqual(text.count("dropped the retry record of run"), 1, text)
        self.assertIn(f"dropped the retry record of run {held[0]}: the hub already holds its report", text)

    def test_a_replays_own_error_is_not_this_runs_last_error_line(self):
        """Under launchd stderr is the job's log, so the replay's own
        `sd` error lands there. The run's offset was taken before the
        replay: a run that then failed with no line of its own quoted
        the earlier run's replay error as its last error line."""
        lost = self.lose("exit 7")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 5"\n')
        log = self.fx.logs / "demo.log"
        before = log.stat().st_size
        env = {"PATH": self.fx.path(), "HOME": str(self.fx.home), "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
               "SD_REPORT_BIN": str(self.sd), "FAKE_SD_LOG": str(self.sd_log), "FAKE_SD_REFUSE_RUN": lost[0]}
        with log.open("ab") as out:  # the plist's StandardOutPath and StandardErrorPath
            run = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                                 env=env, stdout=out, stderr=out, timeout=60)
        self.assertEqual(run.returncode, 5)
        said = log.read_bytes()[before:].decode()
        self.assertIn("sd: this report identity already has different evidence\n", said)
        self.assertNotIn("last error line", said)
        # This run's report starts after the replay's lines too.
        offset = int(self.ingests()[-1][2])
        self.assertNotIn("different evidence", log.read_bytes()[offset:].decode())

    def test_a_queue_the_hub_does_not_answer_in_time_stays(self):
        """A lost queue is a lost report. Only the hub's own refusal drops
        a record: a call past its bound, with this run's own report
        taken, keeps the queue for the next run (sd:15853 review)."""
        lost = self.lose("exit 7")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.sd_log.unlink()
        result = self.exec_job(FAKE_SD_SLOW_RUN=lost[0], CRON_JOBS_REPORT_TIMEOUT="2")
        self.assertEqual(result.returncode, 0)
        self.assertIn(False, [run == lost[0] for run, _, _ in self.ingests()], "this run's report was filed")
        pending = self.fx.logs / ".demo.unreported"
        self.assertTrue(pending.exists(), (self.fx.logs / "demo.log").read_text() + result.stderr)
        self.assertEqual(pending.read_text().split()[1], lost[0])

    def test_a_queue_stays_while_the_hub_takes_no_report_at_all(self):
        # An outage is no refusal: with nothing filed, nothing is dropped.
        lost = self.lose("exit 7")
        again = self.lose("exit 7")
        runs = [line.split()[1] for line in (self.fx.logs / ".demo.unreported").read_text().splitlines()]
        self.assertEqual(runs, [lost[0], again[0]])

    def test_a_replay_that_fails_keeps_every_pending_run(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 7"\n')
        self.exec_job(FAKE_SD_EXIT="3")
        self.exec_job(FAKE_SD_EXIT="3")
        pending = (self.fx.logs / ".demo.unreported").read_text().splitlines()
        self.assertEqual(len(pending), 2, pending)
        first, second = (self.ingests()[i] for i in (0, 2))
        self.assertEqual([line.split()[1] for line in pending], [first[0], second[0]])
        self.sd_log.unlink()
        self.exec_job()
        self.assertEqual(self.ingests()[:2], [first, second])
        self.assertEqual(len(self.ingests()), 3)
        self.assertFalse((self.fx.logs / ".demo.unreported").exists())

    def test_a_replay_that_files_nothing_leaves_the_record_untouched(self):
        # REGRESSION (sd:8807 lane review). The replay truncated and rewrote
        # the only record even when no report was filed, so a failed write
        # (ENOSPC, a short write, a kill) could erase every pending run.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 7"\n')
        self.exec_job(FAKE_SD_EXIT="3")
        pending = self.fx.logs / ".demo.unreported"
        lost = self.ingests()[0][0]
        before = pending.read_bytes()
        os.utime(pending, (1_000_000, 1_000_000))
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        # A failure with no refusal in it (an outage, an error): asked once.
        self.exec_job(FAKE_SD_FAIL_RUN=lost)
        self.assertEqual([run == lost for run, _, _ in self.ingests()], [True, True, False])
        self.assertEqual(pending.read_bytes(), before)
        self.assertEqual(pending.stat().st_mtime, 1_000_000)

    def test_a_rewrite_that_cannot_write_keeps_the_old_record(self):
        # PIN (sd:8807 lane review). The rewrite goes through a temp file;
        # one that cannot be written leaves the record whole.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 7"\n')
        self.exec_job(FAKE_SD_EXIT="3")
        self.exec_job(FAKE_SD_EXIT="3")
        pending = self.fx.logs / ".demo.unreported"
        before = pending.read_bytes()
        second = self.ingests()[2][0]
        (self.fx.logs / ".demo.unreported.tmp").mkdir()
        self.exec_job(FAKE_SD_FAIL_RUN=second)
        self.assertTrue(pending.read_bytes().startswith(before), pending.read_text())

    def test_a_legacy_offset_s_log_range_is_reported(self):
        # Lane review of the clean break: a bare offset a machine still
        # held was dropped as malformed, and the log after it went
        # unreported. The run's report starts at the carried offset.
        logs = self.fx.logs
        logs.mkdir(exist_ok=True)
        (logs / "demo.log").write_text("unreported run output\n")
        (logs / ".demo.unreported").write_text("0\n")
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.exec_job().returncode, 0)
        offsets = [int(re.search(r"--offset (\d+) ", line).group(1)) for line in self.reports()]
        self.assertEqual(offsets, [0], offsets)
        self.assertFalse((logs / ".demo.unreported").exists())

    def test_a_legacy_offset_stays_on_disk_until_the_run_reports(self):
        # REGRESSION (sd:8807 lane review, round 3). The bare offset went
        # before the workload ran, so a kill mid-run lost the carried report.
        pending = self.fx.logs / ".demo.unreported"
        self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="test -s {pending}"\n')
        pending.write_text("0\n")
        self.assertEqual(self.exec_job().returncode, 0)
        self.assertFalse(pending.exists())

    def test_a_legacy_offset_a_refused_report_saves_moves_to_its_line(self):
        # PIN (round 3). The run's saved line holds the carried offset, so
        # the bare one goes; nothing is lost and nothing doubles.
        pending = self.fx.logs / ".demo.unreported"
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        pending.write_text("0\n")
        self.exec_job(FAKE_SD_EXIT="3")
        lines = pending.read_text().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertEqual(lines[0].split()[0], "0", lines)
        self.assertEqual(len(lines[0].split()), 5, lines)

    def test_a_legacy_or_malformed_record_goes_once_a_run_reports(self):
        # REGRESSION (sd:8807 lane review, round 2). A record holding only a
        # bare offset or a malformed line was never removed, so each later
        # run refiled the log from that offset and rotation deferred for good.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        pending = self.fx.logs / ".demo.unreported"
        for body in ("0\n", "x1 run s e 0\n", ""):
            with self.subTest(body=body):
                pending.write_text(body)
                self.assertEqual(self.exec_job().returncode, 0)
                self.assertFalse(pending.exists())

    def test_a_recorded_report_pushes_nothing_and_carries_nothing(self):
        # PIN. Only a lost report pushes.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="echo hi"\n')
        self.exec_job()
        self.exec_job()
        offsets = [int(re.search(r"--offset (\d+) ", line).group(1)) for line in self.reports()]
        self.assertGreater(offsets[1], offsets[0], offsets)
        self.assertEqual(self.fx.notifications(), [])


# The routine read: `sd store get sys.routine <job> --field status` prints
# FAKE_SD_STATUS and exits FAKE_SD_STATUS_EXIT; any other call exits
# FAKE_SD_INGEST_EXIT; every call is logged.
ROUTINE_SD = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_SD_LOG"
case "$1 $2 $3" in
  "store get sys.routine") printf '%s\\n' "$FAKE_SD_STATUS"; exit "${FAKE_SD_STATUS_EXIT:-0}" ;;
esac
exit "${FAKE_SD_INGEST_EXIT:-0}"
"""


class PausedRoutineTest(unittest.TestCase):
    """sd:12279: Pause on Health > Jobs writes only the routine row's
    status; `exec` skips a run whose routine row says `paused`, logs it and
    exits 0. The routine is the one the job file reads or names, as the
    panel resolves it (pack sd:11887). Any other answer, or none, runs the
    job as before."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.sd = self.fx.tmp / "sd"
        self.sd.write_text(ROUTINE_SD)
        self.sd.chmod(0o755)
        self.sd_log = self.fx.tmp / "sd-calls"
        self.ran = self.fx.tmp / "ran"
        self.write("# Reads `sd store get sys.routine daily-sweep --field body`.\n")

    def write(self, lines):
        self.fx.write_job("demo", lines + 'JOB_SCHEDULE="0 3 * * *"\n'
                                          f'JOB_COMMAND="touch {self.ran}"\n')

    def exec_job(self, status, code="0"):
        return self.fx.exec_job("demo", {"SD_REPORT_BIN": str(self.sd), "FAKE_SD_LOG": str(self.sd_log),
                                         "FAKE_SD_STATUS": status, "FAKE_SD_STATUS_EXIT": code})

    def calls(self):
        return self.sd_log.read_text() if self.sd_log.exists() else ""

    def log(self):
        path = self.fx.logs / "demo.log"
        return path.read_text() if path.exists() else ""

    def test_a_paused_routine_runs_nothing_and_logs_paused(self):
        # REGRESSION: the run went ahead whatever the routine row said.
        result = self.exec_job("paused")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.ran.exists(), "a paused routine's job ran")
        self.assertRegex(result.stderr,
                         r"(?m)^\[demo\] \S+ skipped: paused \(routine sys\.routine daily-sweep\)$")
        self.assertIn("store get sys.routine daily-sweep --field status", self.calls())
        # A skip writes no outcome and files no run report, as a lock skip.
        self.assertNotIn("starting", self.log())
        self.assertNotIn("reports ingest", self.calls())

    def test_a_paused_skip_still_files_earlier_runs_reports(self):
        # REGRESSION (review): the skip exited before the replay, so a
        # report an earlier run could not file waited for as long as the
        # routine stayed paused.
        logs = self.fx.logs
        (logs / ".demo.unreported").write_text(
            "0 20260101T000000Z-1 2026-01-01T00:00:00Z 2026-01-01T00:01:00Z 3\n")
        (logs / ".demo.reporting.20260102T000000Z-2").write_text(
            "10 20260102T000000Z-2 2026-01-02T00:00:00Z 2026-01-02T00:01:00Z 0\n")
        result = self.exec_job("paused")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.ran.exists())
        calls = self.calls()
        self.assertIn("reports ingest demo --run-id 20260101T000000Z-1 ", calls)
        self.assertIn("reports ingest demo --run-id 20260102T000000Z-2 ", calls)
        self.assertFalse((logs / ".demo.unreported").exists())
        self.assertFalse((logs / ".demo.reporting.20260102T000000Z-2").exists())

    def test_a_paused_skip_keeps_a_report_that_still_fails(self):
        logs = self.fx.logs
        record = "0 20260101T000000Z-1 2026-01-01T00:00:00Z 2026-01-01T00:01:00Z 3\n"
        (logs / ".demo.unreported").write_text(record)
        self.fx.exec_job("demo", {"SD_REPORT_BIN": str(self.sd), "FAKE_SD_LOG": str(self.sd_log),
                                  "FAKE_SD_STATUS": "paused", "FAKE_SD_INGEST_EXIT": "1"})
        self.assertFalse(self.ran.exists())
        self.assertEqual((logs / ".demo.unreported").read_text(), record)

    def test_the_intro_names_the_routine_too(self):
        self.write("# You are a run of the 'daily-sweep' routine.\n")
        self.exec_job("paused")
        self.assertFalse(self.ran.exists())
        self.assertIn("store get sys.routine daily-sweep --field status", self.calls())

    def test_an_active_routine_runs(self):
        result = self.exec_job("active")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.ran.exists())

    def test_a_missing_row_runs(self):
        result = self.exec_job("", code="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.ran.exists())
        self.assertNotIn("paused", result.stderr)

    def test_paused_is_matched_exactly(self):
        for status in ("paused-later", "Paused", " paused", "not paused"):
            with self.subTest(status=status):
                self.ran.unlink(missing_ok=True)
                self.assertEqual(self.exec_job(status).returncode, 0)
                self.assertTrue(self.ran.exists(), status)

    def test_a_failed_read_that_printed_paused_still_runs(self):
        # Only a read that succeeded can pause a run.
        self.exec_job("paused", code="2")
        self.assertTrue(self.ran.exists())

    def test_a_job_with_no_routine_reads_nothing(self):
        self.write("")
        self.exec_job("paused")
        self.assertTrue(self.ran.exists())
        self.assertNotIn("store get", self.calls())

    def test_two_routines_that_disagree_read_nothing(self):
        # The panel gives no answer for them, so it cannot have paused one.
        self.write("# sd store get sys.routine one-sweep; the 'other-sweep' routine\n")
        self.exec_job("paused")
        self.assertTrue(self.ran.exists())
        self.assertNotIn("store get", self.calls())


class SkipReplaysTest(unittest.TestCase):
    """sd:12320: every skip taken under the lock files the reports earlier
    runs could not, as the paused skip does (sd:12279). The breaker and the
    build-dispatch pack guard skipped first, so a lost report waited for as
    long as the skip lasted."""

    RECORD = "0 20260101T000000Z-1 2026-01-01T00:00:00Z 2026-01-01T00:01:00Z 3\n"

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.logs = self.fx.logs
        self.sd = self.fx.tmp / "sd"
        self.sd.write_text(ROUTINE_SD)
        self.sd.chmod(0o755)
        self.sd_log = self.fx.tmp / "sd-calls"
        self.ran = self.fx.tmp / "ran"

    def exec_job(self, name, ingest="0", **env):
        (self.logs / f".{name}.unreported").write_text(self.RECORD)
        self.fx.write_job(name, f'JOB_SCHEDULE="*/2 * * * *"\nJOB_COMMAND="touch {self.ran}"\n')
        return self.fx.exec_job(name, {"SD_REPORT_BIN": str(self.sd), "FAKE_SD_LOG": str(self.sd_log),
                                       "FAKE_SD_STATUS": "", "FAKE_SD_INGEST_EXIT": ingest, **env})

    def assert_replayed(self, name, result, reason):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"skipped: {reason}", result.stderr)
        self.assertFalse(self.ran.exists())
        calls = self.sd_log.read_text() if self.sd_log.exists() else ""
        self.assertIn(f"reports ingest {name} --run-id 20260101T000000Z-1 ", calls,
                      "the skip left an earlier run's report unfiled")
        self.assertFalse((self.logs / f".{name}.unreported").exists())

    def open_breaker(self, name):
        (self.logs / f".{name}.timeouts").write_text(f"3 {int(time.time())}\n")

    def test_a_breaker_skip_files_earlier_runs_reports(self):
        # REGRESSION: the breaker skip exited before the replay.
        self.open_breaker("demo")
        self.assert_replayed("demo", self.exec_job("demo"), "breaker open")

    def test_a_breaker_skip_keeps_a_report_that_still_fails(self):
        self.open_breaker("demo")
        result = self.exec_job("demo", ingest="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.logs / ".demo.unreported").read_text(), self.RECORD)

    def test_a_dispatch_pack_skip_files_earlier_runs_reports(self):
        # REGRESSION: the pack guard's skip exited before the replay.
        shutil.copy(FOLDER.parent / "lib" / "dispatch_pack.sh", self.fx.tmp / "lib")
        hub = self.fx.home / ".config" / "sd" / "hub.json"
        hub.parent.mkdir(parents=True)
        hub.write_text("{}\n")
        result = self.exec_job("build-dispatch", SD_PACK_ROOT=str(self.fx.tmp / "no-pack"))
        self.assert_replayed("build-dispatch", result, "the pack at")

    def test_a_lock_skip_files_nothing(self):
        # Another run holds the lock and owns the queue: the skip leaves it.
        lock = self.logs / ".demo.flock"
        holder = subprocess.Popen(
            ["perl", "-MFcntl=:flock", "-e",
             'open(my $f, ">>", $ARGV[0]) or die; flock($f, LOCK_EX) or die; print "held\\n"; '
             '$| = 1; sleep 30', str(lock)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline(), "held\n")
        result = self.exec_job("demo")
        self.assertIn("skipped: previous run still active", result.stderr)
        self.assertFalse(self.sd_log.exists())
        self.assertEqual((self.logs / ".demo.unreported").read_text(), self.RECORD)


class LaunchdLifetimeTest(unittest.TestCase):
    """The recorded count answers only for the launchd lifetime it came from.

    REGRESSION (the #486 review, sixth and seventh rounds). `runs` restarts at
    1 whenever the label is bootstrapped again, while the record beside the log
    persists, so a success recorded as run 1 and a later startup failure that
    logged nothing are both "run 1" and equality alone accepts the stale
    success. The sixth round paired the count with the machine's boot time,
    which separates a reboot and nothing else: `launchctl bootout` followed by
    `bootstrap` restarts the count inside one boot and the token does not move.
    The record carries the label's resource coalition id instead, which changes
    exactly where the count restarts.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "local.system-tools.cron.demo.plist").write_text("<plist/>\n")
        self.bin = stub_bin(self.fx.tmp)

    def exec_job(self, runs, lifetime=LIFETIME, boot=BOOT):
        """A run that writes its own record, rather than a record written by
        hand: the format is the script's business, and a test that writes one
        itself proves nothing about the format the script reads back."""
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, runs, lifetime, boot=boot),
            capture_output=True, text=True, timeout=60)

    def status(self, runs, lifetime=LIFETIME, boot=BOOT, last_exit=1):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "status", "demo"],
            env=stub_env(self.fx, self.bin, runs, lifetime, boot=boot,
                         last_exit=last_exit),
            capture_output=True, text=True, timeout=60)

    def test_a_reload_inside_one_boot_is_not_accounted_for(self):
        """The finding: one success survives the reload that reset the count.

        The run recorded is run 1 of the lifetime before `launchctl bootout`
        and `bootstrap`. The run launchd is reporting is run 1 of the lifetime
        after them -- a job that died at startup and wrote nothing. The numbers
        agree, the machine never rebooted, and the coalition the label's
        processes sit in is a different one.
        """
        self.assertEqual(self.exec_job(1).returncode, 0)
        done = self.status(1, lifetime="85944")
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("reloaded", done.stdout)

    def test_the_verdict_is_the_first_line_of_stdout(self):
        """sd:1387 item 4. local-health-check quotes line 1 as the finding.

        It read "local-cron-jobs: === <job> ===" on a real night,
        a heading that names no fault. The verdict now leads, naming the job.
        """
        self.assertEqual(self.exec_job(1).returncode, 0)
        broken = self.status(1, lifetime="85944")
        self.assertEqual(broken.returncode, 1, broken.stdout)
        first = broken.stdout.splitlines()[0]
        self.assertTrue(first.startswith("local-cron-jobs: FAIL"), first)
        self.assertIn("demo", first)
        healthy = self.status(1)
        self.assertEqual(healthy.returncode, 0, healthy.stdout)
        first = healthy.stdout.splitlines()[0]
        self.assertTrue(first.startswith("local-cron-jobs: OK"), first)

    def test_a_run_in_the_same_lifetime_still_supersedes(self):
        # PIN. The token separates lifetimes; it must not report every job in
        # the one it is in.
        self.assertEqual(self.exec_job(1).returncode, 0)
        self.assertEqual(self.status(1).returncode, 0, self.status(1).stdout)

    def test_a_coalition_id_handed_out_again_after_a_reboot_is_not_a_match(self):
        """REGRESSION (the #486 review, seventh round). The coalition id is a
        boot-local counter, not a persistent identity.

        It starts near zero at every boot and climbs, so a label bootstrapped
        early after a reboot can be handed an id a record written before that
        reboot already names. Measured on the machine this was written on:
        daemons bootstrapped at boot carry ids 329 and 339 while a label
        loaded four days into the same uptime carries 16294. The recorded run
        is run 1 of a lifetime before the reboot; launchd is reporting run 1
        of a lifetime after it -- a job that died at startup and wrote
        nothing -- and the id is the same number both times. The boot token is
        what separates them, and without it `status` answered 0 while
        launchd's own exit said 1.
        """
        self.assertEqual(self.exec_job(1).returncode, 0)
        done = self.status(1, boot=LATER_BOOT)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("rebooted", done.stdout)
        # The mechanism behind that verdict: the run wrote the boot it ran in.
        self.assertEqual(record_fields(self.fx)["boot"], BOOT)

    def test_a_record_in_an_earlier_format_reads_as_no_record(self):
        """No earlier format carries an outcome, and none can name this
        lifetime. The bare number this began as has no keys at all. The
        `runs=`/`boot=` pair names a boot, which a reload does not change. The
        `runs=`/`lifetime=` pair names a coalition id, which repeats across
        boots. The three-field record names the run but not what it exited
        with. All four read as no record.

        MIGRATION. Installations on disk right now hold each of these, and
        reading one as no record is only half the answer: no record must mean
        no opinion. With launchd reporting a clean exit the job is not
        reported, and with launchd reporting a failure it is -- on launchd's
        evidence, not on the record's absence.

        A record carrying `exit=` and no identity is NOT one of these. It is
        the current format with fields absent, it carries an outcome, and the
        last case here says so by contrast.
        """
        (self.fx.logs / "demo.log").write_text(
            "[demo] 2026-09-19T11:50:36-0600 done\n")
        for earlier in ("4\n",
                        "runs=4\nboot=1758000000\n",
                        f"runs=4\nlifetime={LIFETIME}\n",
                        f"runs=4\nlifetime={LIFETIME}\nboot={BOOT}\n"):
            with self.subTest(record=earlier):
                (self.fx.logs / ".demo.runs").write_text(earlier)
                green = self.status(4, last_exit=0)
                self.assertEqual(green.returncode, 0, green.stdout)
                failed = self.status(4)
                self.assertEqual(failed.returncode, 1, failed.stdout)
                self.assertIn("no run has recorded an outcome yet", failed.stdout)
        # The contrast: `exit=` with no identity is this format, not an
        # earlier one, and it answers where the four above say nothing.
        (self.fx.logs / ".demo.runs").write_text("exit=7\n")
        carried = self.status(4, last_exit=0)
        self.assertEqual(carried.returncode, 1, carried.stdout)
        self.assertIn("recorded exit 7", carried.stdout)


class ZeroRunLifetimeTest(unittest.TestCase):
    """A lifetime launchd has not spawned the job in yet reports nothing.

    REGRESSION (the #486 review, seventh round). A normal reboot bootstraps
    every label, and each one reads `runs = 0` with no coalition block until
    its next slot fires. The record beside the log still describes the
    lifetime before the reboot, so requiring a match called every previously
    green job broken -- nightly, for days for a weekly job and for weeks for a
    monthly one, with no failed invocation anywhere. Zero runs is no evidence,
    not evidence of an unlogged failure: launchd knows of no run the log could
    have missed, so the previous outcome stands until a new invocation
    supplies one.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * 0"\nJOB_COMMAND="true"\n')
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "local.system-tools.cron.demo.plist").write_text("<plist/>\n")
        self.bin = stub_bin(self.fx.tmp)

    def exec_job(self, runs, lifetime=LIFETIME, boot=BOOT):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, runs, lifetime, boot=boot),
            capture_output=True, text=True, timeout=60)

    def status(self, runs, lifetime=LIFETIME, boot=BOOT, last_exit=1):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "status", "demo"],
            env=stub_env(self.fx, self.bin, runs, lifetime, boot=boot,
                         last_exit=last_exit),
            capture_output=True, text=True, timeout=60)

    def test_a_reboot_does_not_report_a_job_that_was_green(self):
        """The finding: a weekly job finishes run 4, the machine reboots, and
        the next slot is six days away. launchd reports zero runs under a
        lifetime the record cannot describe, and that is not a failure."""
        self.assertEqual(self.exec_job(4).returncode, 0)
        self.assertEqual(self.status(4).returncode, 0)
        rebooted = self.status(0, lifetime="329", boot=LATER_BOOT)
        self.assertEqual(rebooted.returncode, 0, rebooted.stdout)
        self.assertNotIn("does not account", rebooted.stdout)

    def test_a_job_with_no_record_at_all_is_not_reported_either(self):
        """The same rule where there is nothing on disk. A `done` from a hand
        run and a launchd lifetime that has spawned nothing contradict each
        other in no way, so the counter retires no evidence here."""
        (self.fx.logs / "demo.log").write_text(
            "[demo] 2026-09-19T11:50:36-0600 done\n")
        fresh = self.status(0, lifetime="329", boot=LATER_BOOT)
        self.assertEqual(fresh.returncode, 0, fresh.stdout)

    def test_the_first_run_of_the_new_lifetime_is_compared_again(self):
        """PIN. The grace lasts exactly as long as launchd has counted
        nothing. Once the new lifetime spawns run 1 and that run writes no
        outcome, the record still names the lifetime before the reboot and the
        job is reported."""
        self.assertEqual(self.exec_job(4).returncode, 0)
        broken = self.status(1, lifetime="329", boot=LATER_BOOT)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("rebooted", broken.stdout)


class RunInProgressTest(unittest.TestCase):
    """A run that is happening is not compared; a run that died is not covered.

    REGRESSION (the #486 review, sixth and seventh rounds). launchd increments
    `runs` when it spawns, so every status read from inside a scheduled run --
    which is what local-health-check is, run as a cron job of its own -- saw
    the counter one ahead of the last record and called the job broken for as
    long as the job took. The sixth round answered that by recording the count
    at spawn, which made a start indistinguishable from a completion: a run
    SIGKILLed after it started left the counter level beside the previous
    `done` and read as healthy. The record is written on completion only, and
    launchd's own `state` is what excuses a run in progress.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "local.system-tools.cron.demo.plist").write_text("<plist/>\n")
        self.bin = stub_bin(self.fx.tmp)

    def exec_job(self, runs, state="running"):
        """`exec` is what the plist invokes, so launchd holds the label as
        running for exactly as long as this call takes."""
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, runs, state=state),
            capture_output=True, text=True, timeout=60)

    def status(self, runs, state="not running"):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "status", "demo"],
            env=stub_env(self.fx, self.bin, runs, state=state),
            capture_output=True, text=True, timeout=60)

    def plain_job(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')

    def test_a_running_job_is_not_called_broken(self):
        """The counter is ahead of the record because launchd counted the run
        in progress, and that run owes no outcome yet. Run 4 logged its `done`
        and launchd has spawned run 5."""
        self.plain_job()
        self.assertEqual(self.exec_job(4).returncode, 0)
        done = self.status(5, state="running")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn("a run is in progress", done.stdout)

    def test_a_status_read_from_inside_a_scheduled_run_is_not_broken(self):
        """The same thing from where it hurt: the job asks `status` about
        itself while launchd runs it, which is local-health-check's own sweep.
        The probe writes to a file, so it does not append to the log it reads.
        """
        probe_out = self.fx.tmp / "probe.out"
        probe_rc = self.fx.tmp / "probe.rc"
        self.plain_job()
        self.assertEqual(self.exec_job(4).returncode, 0)
        # Single quotes so `$?` reaches bash instead of expanding when the
        # definition is sourced.
        self.fx.write_job("demo",
                          'JOB_SCHEDULE="0 3 * * *"\n'
                          "JOB_COMMAND='sh {script} status demo > {out} 2>&1;"
                          " echo $? > {rc}'\n".format(
                              script=self.fx.folder / "cron-jobs.sh",
                              out=probe_out, rc=probe_rc))
        self.assertEqual(self.exec_job(5).returncode, 0)
        self.assertEqual(probe_rc.read_text().strip(), "0", probe_out.read_text())

    def test_a_run_killed_after_its_start_leaves_the_counter_ahead(self):
        """The seventh round's finding. A start recorded as if it were an
        outcome made this run indistinguishable from one that finished: the
        reviewer's probe exited -9 and `status` answered 0 beside a stale
        `done`. Nothing is recorded at spawn now, so the run launchd counted
        has no record and the job is reported.

        stdout is the job's own log, the way the plist points it, so the run
        starts no tee and the SIGKILL leaves no process behind.
        """
        self.plain_job()
        self.assertEqual(self.exec_job(4).returncode, 0)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  f"JOB_COMMAND='{KILL_THE_RUNNER}'\n")
        log = self.fx.logs / "demo.log"
        with open(log, "ab") as out:
            killed = subprocess.run(
                ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                env=stub_env(self.fx, self.bin, 5, state="running"),
                stdout=out, stderr=subprocess.PIPE, text=True, timeout=60)
        self.assertEqual(killed.returncode, -signal.SIGKILL)
        done = self.status(5)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("wrote nothing", done.stdout)
        # The mechanism behind that verdict: the EXIT trap does not run on
        # SIGKILL, so run 5 left the record naming run 4.
        self.assertEqual(record_fields(self.fx),
                         {"exit": "0", "runs": "4", "lifetime": LIFETIME,
                          "boot": BOOT})


class RecordedOutcomeTest(unittest.TestCase):
    """The outcome is read from the record the run wrote, and launchd's
    failure stands until a record retires it.

    REGRESSION (the #486 review, ninth round). Two findings, one inversion.

    F3: completion metadata and the parsed log outcome were two independent
    readings of one run, and they disagree when the job's own output has no
    trailing newline. `printf error; exit 7` writes `error[demo] ... FAILED
    rc=7`, which the anchored pattern does not match, while the identity
    fields advanced as usual -- so an earlier `done` passed every freshness
    check and suppressed the failure. The run now records its own exit code
    and nothing parses log text to decide pass or fail.

    F4: an installation that predates the record has a green log and no
    record, and requiring one reported it broken every night although
    launchd's own last exit was zero. Missing recovery evidence is not
    failure evidence. No record means no opinion, and launchd's verdict
    decides -- which reports the same job when launchd's exit is non-zero.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "local.system-tools.cron.demo.plist").write_text("<plist/>\n")
        self.bin = stub_bin(self.fx.tmp)
        self.log = self.fx.logs / "demo.log"

    def job(self, command):
        self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND={command}\n')

    def exec_job(self, runs):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, runs),
            capture_output=True, text=True, timeout=60)

    def status(self, runs, last_exit):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "status", "demo"],
            env=stub_env(self.fx, self.bin, runs, last_exit=last_exit),
            capture_output=True, text=True, timeout=60)

    def parsed_latest_outcome(self):
        """What an anchored parse of the log text answers, which is what the
        decision used to rest on."""
        found = re.findall(r"^\[demo\] [0-9T:+-]+ (done|FAILED rc=[0-9]+)",
                           self.log.read_text(), re.M)
        return found[-1] if found else ""

    def test_a_failure_whose_output_lacks_a_newline_is_still_reported(self):
        """F3, driven the way the reviewer drove it. Run 1 succeeds, run 2
        exits 7 after writing output with no trailing newline, and launchd is
        made to report a clean exit so that only the record can answer."""
        self.job('"true"')
        self.assertEqual(self.exec_job(1).returncode, 0)
        self.job("'printf error; exit 7'")
        self.assertEqual(self.exec_job(2).returncode, 7)

        # The disagreement itself: the failure is in the log, and an anchored
        # parse of the log still answers with run 1's `done`.
        self.assertIn("error[demo]", self.log.read_text())
        self.assertEqual(self.parsed_latest_outcome(), "done")

        # The verdict does not rest on that parse any more.
        broken = self.status(2, last_exit=0)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("recorded exit 7", broken.stdout)
        # The mechanism behind it: run 2 wrote its own exit code down.
        self.assertEqual(record_fields(self.fx)["exit"], "7")

    def test_the_record_outranks_the_log_text(self):
        """The same rule with the disagreement made blatant. Whatever the log
        says, the run that finished is the one that knows what it exited
        with."""
        self.job("'exit 7'")
        self.assertEqual(self.exec_job(2).returncode, 7)
        self.log.write_text("[demo] 2026-09-21T03:00:00-0600 done\n")
        self.assertEqual(self.parsed_latest_outcome(), "done")
        broken = self.status(2, last_exit=0)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("recorded exit 7", broken.stdout)

    def test_a_green_job_with_no_record_is_not_reported(self):
        """F4, the migration case. Every installation that predates the record
        looks like this: a log full of successful runs, nothing beside it, and
        launchd reporting a clean exit. Nothing here is evidence of a failure.
        """
        self.job('"true"')
        self.log.write_text("[demo] 2026-09-20T03:00:12-0600 done\n")
        self.assertFalse((self.fx.logs / ".demo.runs").exists())
        green = self.status(3, last_exit=0)
        self.assertEqual(green.returncode, 0, green.stdout)

    def test_a_missing_record_does_not_suppress_a_launchd_failure(self):
        """The inverse, and the half F4 must not take with it. The same job
        with the same missing record is reported when launchd's own last exit
        is non-zero: absence of evidence suppresses nothing either."""
        self.job('"true"')
        self.log.write_text("[demo] 2026-09-20T03:00:12-0600 done\n")
        broken = self.status(3, last_exit=1)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("exited 1", broken.stdout)

    def test_a_manual_run_records_its_failure_with_no_launchd_identity(self):
        """REGRESSION (the #486 review, tenth round). Every completed run has
        an outcome; only some have a launchd identity.

        launchd holds no coalition for a label it has bootstrapped and not yet
        spawned, which is every label after a reboot, so a run by hand in that
        window could not name a lifetime -- and the writer aborted on that,
        leaving the previous lifetime's record to answer for it. The probe:
        a scheduled success, a reboot, a manual run that exits 7, and `status`
        answering 0 beside it.
        """
        self.job('"true"')
        self.assertEqual(self.exec_job(4).returncode, 0)
        self.assertEqual(record_fields(self.fx)["exit"], "0")
        # The reboot: bootstrapped and not yet spawned, so `runs = 0`, no
        # coalition block and `last exit code = (never exited)`.
        self.job("'exit 7'")
        self.assertEqual(self.exec_job(0).returncode, 7)
        broken = self.status(0, last_exit=0)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("recorded exit 7", broken.stdout)
        # The mechanism: `exit=` is written, and the identity is left out
        # rather than aborting the write.
        self.assertEqual(record_fields(self.fx), {"exit": "7"})

    def test_a_manual_run_clears_a_failure_with_no_launchd_identity(self):
        """REGRESSION (the #486 review, tenth round), the other direction and
        the one that costs an operator time: a hand-run recovery could not
        clear a finding until the next scheduled invocation, which for a
        weekly job is days. The probe read `exec_exit=0 status_exit=1`.
        """
        self.job("'exit 7'")
        self.assertEqual(self.exec_job(4).returncode, 7)
        self.assertEqual(self.status(4, last_exit=7).returncode, 1)
        self.job('"true"')
        self.assertEqual(self.exec_job(0).returncode, 0)
        fixed = self.status(0, last_exit=7)
        self.assertEqual(fixed.returncode, 0, fixed.stdout)
        self.assertEqual(record_fields(self.fx), {"exit": "0"})

    def test_a_record_without_identity_waits_behind_launchd_to_suppress(self):
        """A record with no identity carries an outcome and cannot supersede.

        The two halves of one rule. A recorded FAILURE reports on its own:
        nothing has superseded it, and reporting is the safe direction. A
        recorded SUCCESS may not retire launchd's failure, because "later than
        launchd's last spawn" is what the three identity fields prove and
        nothing else does -- so it waits behind launchd's verdict and answers
        only where launchd has none.
        """
        self.job('"true"')
        record = self.fx.logs / ".demo.runs"
        record.write_text("exit=0\n")
        # launchd reports a failure: the success cannot prove it came after.
        self.assertEqual(self.status(5, last_exit=1).returncode, 1)
        # launchd reports a clean exit: nothing to contradict.
        self.assertEqual(self.status(5, last_exit=0).returncode, 0)
        # A failure recorded the same way reports even against a clean launchd.
        record.write_text("exit=7\n")
        broken = self.status(5, last_exit=0)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("recorded exit 7", broken.stdout)

    def test_a_hand_run_after_a_scheduled_failure_retires_it(self):
        """The one thing that may retire launchd's failure, end to end:
        sd:1201's own case. launchd spawned run 2 and reports exit 7; a hand
        run afterwards never reaches launchd, so it records launchd's current
        count with its own exit 0, and that is a later completed success in
        this lifetime."""
        self.job("'exit 7'")
        self.assertEqual(self.exec_job(2).returncode, 7)
        self.assertEqual(self.status(2, last_exit=7).returncode, 1)
        self.job('"true"')
        self.assertEqual(self.exec_job(2).returncode, 0)
        self.assertEqual(record_fields(self.fx)["exit"], "0")
        fixed = self.status(2, last_exit=7)
        self.assertEqual(fixed.returncode, 0, fixed.stdout)

    def test_a_hand_run_replaces_a_record_it_cannot_write_in_place(self):
        """REGRESSION (sd:1265, the codex probe on #493). The record is
        replaced by rename, so a read-only record in a writable folder is
        still replaced: a failed hand run after a recorded success reports,
        where an in-place write failed silently and left the success."""
        self.job('"true"')
        self.assertEqual(self.exec_job(1).returncode, 0)
        record = self.fx.logs / ".demo.runs"
        record.chmod(0o444)
        self.job("'exit 7'")
        self.assertEqual(self.exec_job(1).returncode, 7)
        self.assertEqual(record_fields(self.fx)["exit"], "7")
        broken = self.status(1, last_exit=7)
        self.assertEqual(broken.returncode, 1, broken.stdout)

    def test_a_record_that_cannot_be_written_keeps_the_attempt(self):
        """sd:1265. When no record can be written at all, the attempt marker
        stays, so the earlier success is withdrawn rather than left to
        answer for a run that failed."""
        self.job('"true"')
        self.assertEqual(self.exec_job(1).returncode, 0)
        logs = self.fx.logs
        (logs / ".demo.runs").chmod(0o444)
        # A directory where the temp file goes: its write fails too.
        (logs / ".demo.runs.tmp").mkdir()
        self.job("'exit 7'")
        self.assertEqual(self.exec_job(1).returncode, 7)
        self.assertEqual(record_fields(self.fx)["exit"], "0")
        self.assertTrue((logs / ".demo.attempt").exists())
        broken = self.status(1, last_exit=7)
        self.assertEqual(broken.returncode, 1, broken.stdout)


class NeverSpawnedTest(unittest.TestCase):
    """A job launchd has not run yet is pending, not broken.

    REGRESSION (the #486 review, eleventh round). A newly installed job has no
    record, no log and no launchd verdict, and that read as unknown -- which
    this file reports, because a 0 with nothing behind it retires launchd's
    counter in local-health-check (round 3). So every newly installed job was
    a nightly finding until its first slot, which for a monthly job is weeks,
    with nothing anyone could act on.

    launchd distinguishes the two states itself. A label it holds and has not
    spawned prints `runs = 0` and `last exit code = (never exited)`; a label
    it does not hold prints neither. The first is launchd saying it has no
    verdict yet, and there is no outcome BECAUSE there has been no run. The
    second is round 3's case and stays reported.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        # A monthly job: the cadence that made this expensive.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 1 * *"\nJOB_COMMAND="true"\n')
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "local.system-tools.cron.demo.plist").write_text("<plist/>\n")
        self.bin = stub_bin(self.fx.tmp)

    def status(self, runs, last_exit=1, held=True):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "status", "demo"],
            env=stub_env(self.fx, self.bin, runs, last_exit=last_exit, held=held),
            capture_output=True, text=True, timeout=60)

    def test_a_newly_installed_job_is_not_reported_before_its_first_run(self):
        """The finding itself. Nothing on disk, nothing in the log, and
        launchd reporting `runs = 0` with `(never exited)`."""
        self.assertFalse((self.fx.logs / "demo.log").exists())
        self.assertFalse((self.fx.logs / ".demo.runs").exists())
        pending = self.status(0)
        self.assertEqual(pending.returncode, 0, pending.stdout)
        self.assertIn("not spawned yet", pending.stdout)

    def test_a_recorded_failure_survives_the_never_spawned_state(self):
        """The adjacent case, and the one a careless fix swallows. A run by
        hand after a reboot records `exit=` with no identity, because launchd
        holds no coalition for a label it has not spawned. That failure is
        still the last completed run there was, and pending is about the
        ABSENCE of an outcome, not about overriding one."""
        (self.fx.logs / ".demo.runs").write_text("exit=7\n")
        broken = self.status(0)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("recorded exit 7", broken.stdout)

    def test_a_spawned_job_that_exited_non_zero_is_still_reported(self):
        """The other adjacent case: launchd has a verdict and it is a failure.
        Nothing about the never-spawned state may reach this."""
        broken = self.status(3, last_exit=1)
        self.assertEqual(broken.returncode, 1, broken.stdout)
        self.assertIn("exited 1", broken.stdout)

    def test_a_label_launchd_does_not_hold_is_still_reported(self):
        """PIN (round 3). `launchctl print` failing is not launchd saying it
        has not run the job; it is launchd saying nothing at all, and an
        installed plist that is not loaded must not go quiet. Both readings of
        the never-spawned state are required for exactly this reason."""
        unknown = self.status(0, held=False)
        self.assertEqual(unknown.returncode, 1, unknown.stdout)
        self.assertIn("holds no verdict", unknown.stdout)



class FailureNotificationTest(unittest.TestCase):
    """A failed run is recorded and reported; only one at risk pushes (sd:5997).

    sd:3454 moved every failure to the run's report. sd:5997 brings back one
    push, for the critical case: a failure that did not grade itself with
    `SD_REPORT_ATTENTION: data safe, one step failed: <step>` (ruling on
    sd:6030). It goes through local-notify, once until a run is not at risk.
    The fixture's recording `osascript` and `curl` catch any other post, on
    both PATHs a run can be started with: the plain one `Fixture.exec_job`
    builds and `stub_env`'s.
    """

    SAFE = "SD_REPORT_ATTENTION: data safe, one step failed: NAS copy"

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 3"\n')
        # A notify.conf of the kind the wrapper used to read; nothing may use it.
        (self.fx.conf_dir / "notify.conf").write_text("NTFY_TOPIC=example-topic\n")
        self.curl_log = self.fx.tmp / "curl-calls.txt"
        curl = self.fx.quiet / "curl"
        curl.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" >> '{self.curl_log}'\n")
        curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
        # local-notify beside the copy: one line per call, its words joined
        # by `|`, and it exits NOTIFY_EXIT.
        notify = self.fx.tmp / "local-notify" / "notify.sh"
        notify.parent.mkdir()
        self.notify_log = self.fx.tmp / "notify-calls.txt"
        notify.write_text("#!/bin/sh\n"
                          f"(IFS='|'; printf '%s\\n' \"$*\") >> '{self.notify_log}'\n"
                          'exit "${NOTIFY_EXIT:-0}"\n')

    def pushes(self):
        return self.notify_log.read_text().splitlines() if self.notify_log.exists() else []

    def job(self, command):
        self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="{command}"\n')

    def assert_recorded_and_no_other_post(self):
        self.assertEqual(self.fx.notifications(), [])
        self.assertFalse(self.curl_log.exists(), self.curl_log.read_text() if self.curl_log.exists() else "")
        self.assertIn("demo FAILED rc=3", (self.fx.logs / "failures.log").read_text())

    def test_a_failure_pushes_once_until_a_run_is_not_at_risk(self):
        for _ in range(2):
            self.assertEqual(self.fx.exec_job("demo").returncode, 3)
        self.assert_recorded_and_no_other_post()
        pushes = self.pushes()
        self.assertEqual(len(pushes), 1, pushes)
        words = pushes[0].split("|")
        self.assertEqual(words[:6], ["-t", f"demo failed on {host_name()}: data at risk",
                                     "-p", "high", "-c", "ntfy"], words)
        self.assertIn("exit 3", words[6])
        self.job("true")
        self.assertEqual(self.fx.exec_job("demo").returncode, 0)
        self.job("exit 3")
        self.assertEqual(self.fx.exec_job("demo").returncode, 3)
        self.assertEqual(len(self.pushes()), 2, self.pushes())

    # sd:14085 lane review: a run refused before its workload starts
    # touched no data, so it grades itself safe and pages no phone. Every
    # exit between the EXIT trap and the workload's start, one per case.
    PRESTART = {
        "a Skill rule": PROMPT_JOB + 'JOB_ALLOWED_TOOLS="Read Skill(watch-list)"\n',
        "an unreadable rule list": PROMPT_JOB + "JOB_ALLOWED_TOOLS='Read Bash(gh pr view:*'\n",
        "a prompt and a command": PROMPT_JOB + 'JOB_COMMAND="true"\n',
        "an allowlist and the opt-out": PROMPT_JOB + 'JOB_ALLOWED_TOOLS="Read"\nJOB_UNRESTRICTED=1\n',
        "a bad JOB_UNRESTRICTED": PROMPT_JOB + "JOB_UNRESTRICTED=yes\n",
        "a bad grace": 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\nCRON_JOBS_TIMEOUT_GRACE=abc\n',
        "a bad timeout": 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\nJOB_TIMEOUT=2d\n',
        "no schedule": 'JOB_COMMAND="true"\n',
        "an unusable JOB_DIR": 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n'
                               'JOB_DIR=/nonexistent.example.test\n',
    }

    def assert_graded_safe(self, result):
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.pushes(), [])
        self.assertFalse(self.fx.claude_was_called())
        log = (self.fx.logs / "demo.log").read_text()
        self.assertRegex(log, r"(?m)^SD_REPORT_ATTENTION: data safe, one step failed: .*"
                              r"before the job started$")
        self.assertNotIn("at-risk push", result.stdout + result.stderr + log)
        self.assertIn("demo FAILED rc=", (self.fx.logs / "failures.log").read_text())

    def test_a_run_refused_before_its_workload_pages_nothing(self):
        for case, text in self.PRESTART.items():
            with self.subTest(case=case):
                (self.fx.logs / ".demo.pushed").unlink(missing_ok=True)
                self.notify_log.unlink(missing_ok=True)
                self.fx.write_job("demo", text)
                self.assert_graded_safe(self.fx.exec_job("demo"))

    def test_a_run_with_no_agent_to_start_pages_nothing(self):
        self.fx.write_job("demo", PROMPT_JOB)
        empty = self.fx.tmp / "no-brew"
        empty.mkdir()
        self.assert_graded_safe(self.fx.exec_job(
            "demo", {"CLAUDE_BIN": "", "PATH": f"{self.fx.quiet}:/usr/bin:/bin",
                     "HOMEBREW_PREFIX": str(empty)}))

    def recording_sd(self):
        """An sd that keeps the arguments of the run's `reports ingest`."""
        calls = self.fx.tmp / "ingest-call.txt"
        sd = self.fx.tmp / "recording-sd"
        sd.write_text("#!/bin/sh\n[ \"$1 $2\" = 'reports ingest' ] || exit 0\n"
                      f"printf '%s\\n' \"$@\" > '{calls}'\n")
        sd.chmod(0o755)
        return {"SD_REPORT_BIN": str(sd)}, calls

    def pack_title(self, calls):
        """The title the pinned pack's ingest gives the recorded run."""
        from sd_db import reporting
        from sd_db.database import connect
        from sd_db.migrate import initialise
        args = calls.read_text().splitlines()
        flag = {args[i]: args[i + 1] for i in range(3, len(args) - 1) if args[i].startswith("--")}
        path = self.fx.tmp / f"sd-{flag['--run-id']}.db"
        initialise(path)
        db = connect(path)
        try:
            reporting.ingest_log(
                db, job=args[2], run_id=flag["--run-id"], started=flag["--started"],
                ended=flag["--ended"], exit_code=int(flag["--exit-code"]),
                log_path=flag["--log"], offset=int(flag["--offset"]))
            return db.execute("SELECT title FROM item WHERE kind='report'").fetchone()["title"]
        finally:
            db.close()

    def test_the_pack_files_a_refused_run_as_data_safe(self):
        # sd:14085 lane review 2: the page was gone, but the pack's ingest
        # grades only the marks after the run's one start line, and a run
        # refused before it printed none, so it filed "data at risk".
        env, calls = self.recording_sd()
        empty = self.fx.tmp / "no-brew"
        empty.mkdir()
        cases = {**{case: (text, {}) for case, text in self.PRESTART.items()},
                 "no agent": (PROMPT_JOB, {"CLAUDE_BIN": "", "HOMEBREW_PREFIX": str(empty),
                                           "PATH": f"{self.fx.quiet}:/usr/bin:/bin"})}
        for case, (text, extra) in cases.items():
            with self.subTest(case=case):
                calls.unlink(missing_ok=True)
                self.fx.write_job("demo", text)
                self.assertNotEqual(self.fx.exec_job("demo", {**env, **extra}).returncode, 0)
                self.assertRegex(self.pack_title(calls),
                                 r"^demo: data safe, one step failed: .*before the job started$")

    def test_the_pack_files_a_failed_workload_at_risk(self):
        env, calls = self.recording_sd()
        self.assertEqual(self.fx.exec_job("demo", env).returncode, 3)
        self.assertEqual(self.pack_title(calls), "demo: data at risk")

    def test_a_failed_agent_run_still_pages(self):
        # The grade covers only the steps before the workload: an agent
        # that ran and failed may have written, so it still pages.
        self.fx.write_job("demo", PROMPT_JOB + 'JOB_ALLOWED_TOOLS="Read"\n')
        result = self.fx.exec_job("demo", {"FAKE_CLAUDE_EXIT": "4"})
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertTrue(self.fx.claude_was_called())
        self.assertEqual(len(self.pushes()), 1, self.pushes())
        self.assertNotIn("data safe", (self.fx.logs / "demo.log").read_text())

    def test_a_failure_graded_data_safe_pushes_nothing(self):
        self.job(f"echo {self.SAFE}; exit 3")
        self.assertEqual(self.fx.exec_job("demo").returncode, 3)
        self.assert_recorded_and_no_other_post()
        self.assertEqual(self.pushes(), [])

    def test_a_grade_quoted_inside_a_line_does_not_count(self):
        self.job(f"echo quoted: {self.SAFE}; exit 3")
        self.assertEqual(self.fx.exec_job("demo").returncode, 3)
        self.assertEqual(len(self.pushes()), 1, self.pushes())

    def test_an_older_runs_grade_does_not_cover_this_run(self):
        # A lost report starts this run's report at the older run's offset
        # (sd:3537), so the report's span holds that run's grade. The push
        # reads only this run's own lines.
        log = self.fx.logs / "demo.log"
        log.write_text(f"[demo] an older run\n{self.SAFE}\n")
        (self.fx.logs / ".demo.unreported").write_text("0\n")
        self.assertEqual(self.fx.exec_job("demo").returncode, 3)
        self.assertEqual(len(self.pushes()), 1, self.pushes())

    def test_a_push_that_failed_is_tried_by_the_next_failing_run(self):
        for _ in range(2):
            run = self.fx.exec_job("demo", {"NOTIFY_EXIT": "1"})
            self.assertEqual(run.returncode, 3)
            self.assertIn("at-risk push did not go out", run.stderr)
        self.assertEqual(len(self.pushes()), 2, self.pushes())

    def test_a_missing_notifier_is_named_and_keeps_the_exit_code(self):
        (self.fx.tmp / "local-notify" / "notify.sh").unlink()
        run = self.fx.exec_job("demo")
        self.assertEqual(run.returncode, 3)
        self.assertIn("at-risk push did not go out", run.stderr)

    def test_a_failure_the_trap_reports_before_the_workload_pushes_nothing(self):
        # JOB_DIR that does not exist: the run ends before cmd_exec's end,
        # and exec_exit writes its outcome and report. It pushed until
        # sd:14085: no workload ran, so the trap grades the data safe. A
        # trap after the workload started still pushes:
        # test_a_runner_ended_by_a_signal_names_it_and_stays_at_risk.
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n'
                                  f'JOB_DIR="{self.fx.tmp / "no-such-directory"}"\n')
        self.assertNotEqual(self.fx.exec_job("demo").returncode, 0)
        self.assertEqual(self.pushes(), [])
        self.assertIn("demo FAILED rc=", (self.fx.logs / "failures.log").read_text())

    INTERRUPTED = "interrupted by a signal to the runner (shutdown, unload or ^C)"

    def interrupt(self, signal_name, before=""):
        """A run whose job sends `signal_name` to its runner, then sleeps so
        the runner dies while it still waits."""
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  f"JOB_COMMAND='{before}kill -{signal_name} "
                                  "$(ps -o ppid= -p $PPID); sleep 1'\n")
        return self.fx.exec_job("demo")

    def log(self):
        return (self.fx.logs / "demo.log").read_text()

    def assert_interrupted(self):
        log = self.log()
        self.assertRegex(log, r"\[demo\] \S+ " + re.escape(self.INTERRUPTED) + "\n")
        self.assertIn(f"\nSD_REPORT_ATTENTION: {self.INTERRUPTED}\n", log)
        self.assertRegex(log, r"FAILED rc=[0-9]+")

    def test_a_runner_ended_by_a_signal_names_it_and_stays_at_risk(self):
        # sd:7105. A shutdown sends launchd's TERM to the runner while the
        # job runs. The log, the report and the push name that cause; the
        # grade stays the job's, at risk (ruling on sd:6030).
        for name, number in (("TERM", signal.SIGTERM), ("HUP", signal.SIGHUP)):
            with self.subTest(name):
                (self.fx.logs / ".demo.pushed").unlink(missing_ok=True)
                self.notify_log.unlink(missing_ok=True)
                run = self.interrupt(name)
                self.assertEqual(run.returncode, -number, run.stderr)
                self.assert_interrupted()
                self.assertNotIn("data safe", self.log())
                pushes = self.pushes()
                self.assertEqual(len(pushes), 1, pushes)
                self.assertTrue(pushes[0].split("|")[6].startswith(
                    f"{self.INTERRUPTED}; exit 1, "), pushes)
        # The next run's own failure pushes as before.
        self.job("true")
        self.assertEqual(self.fx.exec_job("demo").returncode, 0)
        self.job("exit 3")
        self.assertEqual(self.fx.exec_job("demo").returncode, 3)
        self.assertEqual(len(self.pushes()), 2, self.pushes())

    def test_an_interrupted_job_that_logged_its_data_safe_pushes_nothing(self):
        run = self.interrupt("TERM", before=f"echo {self.SAFE}; ")
        self.assertEqual(run.returncode, -signal.SIGTERM, run.stderr)
        self.assert_interrupted()
        self.assertEqual(self.pushes(), [])

    def term_the_runner_from_outside(self, sleep, timeout_line=""):
        """A run TERMed by another process, launchd's way, while its job
        sleeps for `sleep`. Returns the job's pid once the runner has exited."""
        began = self.fx.tmp / f"job-began-{sleep}"
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n' + timeout_line
                          + f"JOB_COMMAND='{names_its_pid(began, f'exec sleep {sleep}')}'\n")
        run = subprocess.Popen(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env={"PATH": self.fx.path(), "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "SD_REPORT_BIN": "/usr/bin/true"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pid = job_pid(began)
        self.assertIsNotNone(pid, "the job starts")
        self.addCleanup(kill_group, pid)
        os.kill(run.pid, signal.SIGTERM)
        self.assertEqual(run.wait(timeout=30), -signal.SIGTERM)
        return pid

    def test_a_runner_ended_by_a_signal_stops_its_job(self):
        # Left alone, the job ran on with nobody to report its end.
        for sleep, timeout_line in (("53.1", ""), ("53.2", 'JOB_TIMEOUT="0"\n')):
            with self.subTest(timeout_line or "default limit"):
                pid = self.term_the_runner_from_outside(sleep, timeout_line)
                self.assertTrue(group_gone(pid, within=0), f"sleep {sleep} outlived its runner")
                self.assert_interrupted()

    def test_a_terminal_interrupt_ends_the_job_and_stays_at_risk(self):
        # ^C reaches the hand-run's whole group: the runner, perl and tee.
        # Bash waits for the job, which perl ends with INT, and the job's own
        # exit grades the run; the runner is not the one interrupted. The
        # marker is a builtin's: a `touch` the job waits on swallowed the INT
        # in 5 of 30 runs, and `sleep` started after it. INT is set back to
        # its default, as a terminal has it: the gate runs suites as
        # background legs, which inherit INT ignored, and a non-interactive
        # sh cannot take that back, so the job never saw the INT.
        began = self.fx.tmp / "job-began"
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  f"JOB_COMMAND='{names_its_pid(began, 'exec sleep 54.1')}'\n")
        run = subprocess.Popen(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env={"PATH": self.fx.path(), "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "SD_REPORT_BIN": "/usr/bin/true"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        self.addCleanup(kill_group, run.pid)
        pid = job_pid(began)
        self.assertIsNotNone(pid, "the job starts")
        self.addCleanup(kill_group, pid)
        os.killpg(run.pid, signal.SIGINT)
        run.wait(timeout=30)
        self.assertTrue(group_gone(pid, within=0), "sleep 54.1 outlived the run")
        self.assertIn("demo FAILED rc=130", (self.fx.logs / "failures.log").read_text())
        self.assertNotIn(self.INTERRUPTED, self.log())
        self.assertEqual(len(self.pushes()), 1, self.pushes())

    def test_a_job_that_outlasts_the_grace_period_is_named(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  "JOB_COMMAND='trap \"\" TERM; kill -TERM "
                                  "$(ps -o ppid= -p $PPID); sleep 3'\n")
        run = self.fx.exec_job("demo", {"CRON_JOBS_TIMEOUT_GRACE": "1"})
        self.assertEqual(run.returncode, -signal.SIGTERM, run.stderr)
        self.assert_interrupted()
        self.assertRegex(self.log(), r"\[demo\] \S+ the job still runs 1s after TERM "
                                     r"\(perl pid \d+\); its end goes unreported")

    def test_a_job_that_outlasts_the_grace_period_keeps_the_lock(self):
        """PIN (sd:15435). The run's end releases the lock a daemon it
        left still holds, but not one its own job, still running, does."""
        began = self.fx.tmp / "job-began"
        tail = "trap \"\" TERM; kill -TERM $(ps -o ppid= -p $PPID); exec sleep 6.1"
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\n'
                                  f"JOB_COMMAND='{names_its_pid(began, tail)}'\n")
        with open(self.fx.logs / "demo.log", "ab") as out:
            run = subprocess.run(
                ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                env={"PATH": self.fx.path(), "HOME": str(self.fx.home),
                     "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                     "SD_REPORT_BIN": "/usr/bin/true", "CRON_JOBS_TIMEOUT_GRACE": "1"},
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, timeout=30)
        pid = job_pid(began)
        self.assertIsNotNone(pid, "the job starts")
        self.addCleanup(kill_group, pid)
        self.assertEqual(run.returncode, -signal.SIGTERM, self.log()[-400:])
        self.assertTrue(group_alive(pid), "the job outlasts its runner")
        probe = subprocess.run([sys.executable, "-c", PROBE_LOCK,
                                str(self.fx.logs / ".demo.flock")],
                               capture_output=True, text=True, check=True)
        self.assertEqual(probe.stdout.strip(), "held")

    def test_a_job_ended_by_a_signal_is_still_at_risk(self):
        # Only the runner's own end is an interruption: a workload that a
        # TERM ended is a failure like any other (ruling on sd:6030).
        self.job("kill -TERM \\$\\$")
        self.assertEqual(self.fx.exec_job("demo").returncode, 143)
        self.assertNotIn("data safe", (self.fx.logs / "demo.log").read_text())
        self.assertEqual(len(self.pushes()), 1, self.pushes())

    def test_a_failure_run_under_the_launchctl_stubs_pushes_once(self):
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "local.system-tools.cron.demo.plist").write_text("<plist/>\n")
        run = subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, stub_bin(self.fx.tmp), 2),
            capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 3, run.stderr)
        self.assert_recorded_and_no_other_post()
        self.assertEqual(len(self.pushes()), 1, self.pushes())


class RealNotifierPushTest(unittest.TestCase):
    """The marker stands for a push the phone got: ntfy delivered (sd:5997).

    The real notify.sh runs here, beside the copy, with recording `curl`
    and `osascript` stubs. A banner that showed while ntfy failed or had no
    topic is not a push: the next failing run must try again.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="exit 3"\n')
        notify = self.fx.tmp / "local-notify" / "notify.sh"
        notify.parent.mkdir()
        shutil.copy(FOLDER.parent / "local-notify" / "notify.sh", notify)
        self.curl_log = self.fx.tmp / "curl-calls.txt"
        curl = self.fx.quiet / "curl"
        curl.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{self.curl_log}'\n"
                        'exit "${CURL_EXIT:-0}"\n')
        curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
        self.marker = self.fx.logs / ".demo.pushed"

    def topic(self):
        (self.fx.config / "notify").mkdir()
        (self.fx.config / "notify" / ".env").write_text("NTFY_TOPIC=example-topic\n")

    def posts(self):
        return self.curl_log.read_text().splitlines() if self.curl_log.exists() else []

    def test_a_banner_while_ntfy_fails_is_not_a_push(self):
        self.topic()
        for _ in range(2):
            run = self.fx.exec_job("demo", {"CURL_EXIT": "22"})
            self.assertEqual(run.returncode, 3)
            self.assertIn("at-risk push did not go out", run.stderr)
            self.assertFalse(self.marker.exists())
        self.assertEqual(len(self.posts()), 2, self.posts())

    def test_no_ntfy_topic_is_not_a_push(self):
        for _ in range(2):
            run = self.fx.exec_job("demo")
            self.assertEqual(run.returncode, 3)
            self.assertIn("at-risk push did not go out", run.stderr)
            self.assertFalse(self.marker.exists())
        self.assertEqual(self.posts(), [])

    def test_a_delivered_push_is_sent_once(self):
        self.topic()
        for _ in range(2):
            self.assertEqual(self.fx.exec_job("demo").returncode, 3)
        self.assertTrue(self.marker.exists())
        self.assertEqual(len(self.posts()), 1, self.posts())
        self.assertIn("example-topic", self.posts()[0])


def host_name():
    """The fixture's `hostname -s`, as the script spells the host."""
    return "Fixture-Host"


class WatchdogTest(unittest.TestCase):
    """`watchdog` names a job that stopped running to its own report.

    sd:3454: a stale job prints an `SD_REPORT_ATTENTION:` line, which the
    run's ingest maps to a report that needs attention, so Reports and Today
    carry it. It mails nothing: a notify.sh beside the fixture records any
    call, and must record none.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        notify = self.fx.tmp / "local-notify" / "notify.sh"
        notify.parent.mkdir()
        self.notify_log = self.fx.tmp / "notify-calls.txt"
        notify.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" >> '{self.notify_log}'\n")
        self.agents = self.fx.home / "Library" / "LaunchAgents"
        self.agents.mkdir(parents=True)

    def install(self, job, installed_ago, schedule="0 3 * * *", limit=""):
        self.fx.write_job(job, f'JOB_SCHEDULE="{schedule}"\nJOB_COMMAND="true"\n'
                          + (f'JOB_TIMEOUT="{limit}"\n' if limit else ""))
        plist = self.agents / f"local.system-tools.cron.{job}.plist"
        plist.write_text("<plist/>\n")
        then = time.time() - installed_ago
        os.utime(plist, (then, then))

    def watchdog(self, day="", now="", woke=0):
        # FAKE_DAY stands for the run's date, which the reason must not carry;
        # FAKE_NOW for the clock the ages are measured from. `woke` is how
        # long ago, in seconds, the machine booted or woke; 0 is never.
        stub = self.fx.tmp / "day-bin" / "date"
        stub.parent.mkdir(exist_ok=True)
        at = int(time.time()) - woke if woke else 0
        sysctl = stub.parent / "sysctl"
        sysctl.write_text("#!/bin/sh\nshift\nfor key in \"$@\"; do "
                          f"echo '{{ sec = {at}, usec = 661834 }} Wed Sep 16 08:16:22 2026'; done\n")
        sysctl.chmod(0o755)
        stub.write_text('#!/bin/sh\n[ -n "$FAKE_DAY" ] && [ "$1" = "+%Y-%m-%d" ] && { echo "$FAKE_DAY"; exit 0; }\n'
                        '[ -n "$FAKE_NOW" ] && [ "$1" = "+%s" ] && { echo "$FAKE_NOW"; exit 0; }\n'
                        'exec /bin/date "$@"\n')
        stub.chmod(0o755)
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "watchdog"],
            env={"PATH": self.fx.path(stub.parent), "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "FAKE_DAY": day, "FAKE_NOW": now},
            capture_output=True, text=True, timeout=60)

    def test_a_stale_job_needs_attention_and_mails_nothing(self):
        self.install("demo", 3 * 86400)
        run = self.watchdog()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("STALE   demo", run.stdout)
        self.assertRegex(run.stdout, r"(?m)^SD_REPORT_ATTENTION: watchdog on \S+: demo: never finished a run, "
                                     r"installed \d{4}-\d\d-\d\d \d\d:\d\d$")
        self.assertFalse(self.notify_log.exists(), self.notify_log.read_text() if self.notify_log.exists() else "")

    def test_a_job_within_its_cadence_needs_nothing(self):
        self.install("demo", 3600)
        run = self.watchdog()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("ok      demo", run.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", run.stdout)

    def test_an_unrestricted_prompt_job_needs_attention(self):
        # sd:13576: a prompt job with no JOB_ALLOWED_TOOLS runs with every
        # permission skipped; the watchdog names it until it migrates.
        self.install("demo", 3600)
        self.fx.write_job("demo", PROMPT_JOB)
        run = self.watchdog()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("UNRESTRICTED demo", run.stdout)
        self.assertRegex(run.stdout, r"(?m)^SD_REPORT_ATTENTION: watchdog on \S+: demo: unrestricted")

    def test_an_opted_in_or_allowlisted_prompt_job_needs_nothing(self):
        for extra in ("JOB_UNRESTRICTED=1\n", 'JOB_ALLOWED_TOOLS="Read"\n'):
            self.install("demo", 3600)
            self.fx.write_job("demo", PROMPT_JOB + extra)
            run = self.watchdog()
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertNotIn("UNRESTRICTED", run.stdout)

    def test_a_job_that_will_not_load_is_named_and_the_rest_still_report(self):
        # sd:14085 review: one installed job with a Skill rule (or a rule
        # list nobody can read) used to abort the run before any stale job
        # was reported. Install and run keep refusing it; the watchdog names
        # it and goes on.
        bad = {"skilled": 'JOB_ALLOWED_TOOLS="Read Skill(watch-list)"',
               "quoted": 'JOB_ALLOWED_TOOLS=\'Read Bash(python3 "x":*) Skill\'',
               "broken": 'JOB_ALLOWED_TOOLS="Read Bash(gh pr view:*"'}
        for name, line in bad.items():
            self.install(name, 3600)
            self.fx.write_job(name, PROMPT_JOB + line + "\n")
        self.install("demo", 3 * 86400)
        run = self.watchdog()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        for name in bad:
            self.assertRegex(run.stdout, rf"(?m)^INVALID {name} ")
            self.assertRegex(run.stdout, rf"(?m)^SD_REPORT_ATTENTION: watchdog on \S+: {name}: "
                                         r"job definition does not load$")
        self.assertIn("STALE   demo", run.stdout)
        self.assertNotIn("all installed jobs alive", run.stdout)

    def test_verify_names_a_job_that_will_not_load_and_goes_on(self):
        self.install("skilled", 3600)
        self.fx.write_job("skilled", PROMPT_JOB + 'JOB_ALLOWED_TOOLS="Read Skill(x)"\n')
        self.install("demo", 3600)
        out = subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "verify", "--all"],
            env={"PATH": self.fx.path(), "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config)},
            capture_output=True, text=True, timeout=60)
        self.assertRegex(out.stdout, r"(?m)^  INVALID skilled ")
        self.assertRegex(out.stdout, r"(?m)^  STALE   demo ")
        self.assertIn("verify failed for: demo skilled", out.stderr)

    def test_a_definition_that_fails_mid_load_is_invalid_in_every_shell(self):
        # sd:14220: bash 5 keeps errexit off in a subshell a condition
        # tests; macOS sh (bash 3.2) does not. There verify, list and the
        # watchdog read on past the failing line and took the definition.
        self.install("demo", 3600)
        self.fx.write_job("demo", 'JOB_SCHEDULE="*/10 * * * *"\nJOB_COMMAND="true"\n'
                                  'false\nJOB_COMMAND="true"\n')
        env = {"PATH": self.fx.path(), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config)}
        for shell in ("sh", shutil.which("bash", path=os.environ.get("PATH")) or "/bin/bash"):
            for args, code, wanted in ((("verify", "demo"), 1, r"(?m)^  INVALID demo "),
                                       (("verify", "--all"), 1, r"(?m)^  INVALID demo "),
                                       (("list",), 1, r"ERROR: job demo does not load"),
                                       (("watchdog",), 0, r"(?m)^INVALID demo ")):
                with self.subTest(shell=shell, args=args):
                    run = subprocess.run([shell, str(self.fx.folder / "cron-jobs.sh"), *args],
                                         env=env, capture_output=True, text=True, timeout=60)
                    out = run.stdout + run.stderr
                    self.assertRegex(out, wanted)
                    self.assertEqual(run.returncode, code, out)

    def test_one_jobs_grace_does_not_reach_the_next_jobs_load(self):
        # The load check runs in a child (sd:14220): an exported grace that
        # one job file changed must not become the next job's base.
        self.install("aaa", 3600)
        self.install("demo", 3600)
        self.fx.write_job("aaa", PROMPT_JOB + "CRON_JOBS_TIMEOUT_GRACE=77\n")
        self.fx.write_job("demo", PROMPT_JOB + '[ "$CRON_JOBS_TIMEOUT_GRACE" = 5 ]\n')
        run = subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "list"],
            env={"PATH": self.fx.path(), "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "CRON_JOBS_TIMEOUT_GRACE": "5"},
            capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_every_rule_shape_is_a_job_that_loads(self):
        self.install("demo", 3600)
        self.fx.write_job("demo", PROMPT_JOB + 'JOB_ALLOWED_TOOLS=\'Read mcp__srv__tool '
                          'Bash(python3 "x y.py":*) Write(/tmp/a b) Bash(grep -E "(a|b)":*)\'\n')
        run = self.watchdog()
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("watchdog: all installed jobs alive", run.stdout)

    @staticmethod
    def stamp(ago):
        return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(time.time() - ago))

    def test_a_lock_skipped_job_is_stale_though_its_log_is_fresh(self):
        """sd:3538: a skip line touches the log; only an outcome line counts."""
        self.install("demo", 5 * 86400)
        (self.fx.logs / "demo.log").write_text(
            f"[demo] {self.stamp(3 * 86400)} done\n"
            f"[demo] {self.stamp(3600)} skipped: previous run still active\n")
        run = self.watchdog()
        self.assertIn("STALE   demo (last finished run 72h ago)", run.stdout)

    def test_a_paused_skip_counts_as_a_tick(self):
        """sd:12279: a paused routine's job logs `skipped: paused` at each
        slot; the watchdog reads that as alive, not stale."""
        self.install("demo", 5 * 86400)
        (self.fx.logs / "demo.log").write_text(
            f"[demo] {self.stamp(3 * 86400)} done\n"
            f"[demo] {self.stamp(3600)} skipped: paused (routine sys.routine demo)\n")
        run = self.watchdog()
        self.assertIn("ok      demo", run.stdout)

    def test_a_failed_run_counts_as_a_run(self):
        self.install("demo", 5 * 86400)
        (self.fx.logs / "demo.log").write_text(
            f"[demo] {self.stamp(3 * 86400)} done\n[demo] {self.stamp(3600)} FAILED rc=2\n")
        run = self.watchdog()
        self.assertIn("ok      demo", run.stdout)

    def test_a_run_finished_before_the_log_rotated_still_counts(self):
        """sd:7235: maintenance rotates a log by copying its tail to
        <job>.log.1 and truncating <job>.log, so a run that finished before
        the rotation is on record only in the .1 file."""
        self.install("demo", 5 * 86400)
        logs = self.fx.logs
        (logs / "demo.log").write_text("")
        (logs / "demo.log.1").write_text(f"[demo] {self.stamp(3600)} done\n")
        run = self.watchdog()
        self.assertIn("ok      demo", run.stdout)
        self.assertNotIn("never finished", run.stdout)

    def test_the_live_log_wins_over_the_rotated_one(self):
        self.install("demo", 5 * 86400)
        logs = self.fx.logs
        (logs / "demo.log").write_text(f"[demo] {self.stamp(3 * 86400)} done\n")
        (logs / "demo.log.1").write_text(f"[demo] {self.stamp(3600)} done\n")
        run = self.watchdog()
        self.assertIn("STALE   demo (last finished run 72h ago)", run.stdout)

    def test_a_run_in_progress_after_rotation_does_not_hide_the_last_one(self):
        self.install("demo", 5 * 86400)
        logs = self.fx.logs
        (logs / "demo.log").write_text(f"[demo] {self.stamp(60)} starting (cwd: /tmp)\n")
        (logs / "demo.log.1").write_text(f"[demo] {self.stamp(3600)} FAILED rc=2\n")
        self.assertIn("ok      demo", self.watchdog().stdout)

    def test_a_log_without_an_outcome_measures_from_install(self):
        self.install("demo", 3 * 86400)
        (self.fx.logs / "demo.log").write_text(
            f"[demo] {self.stamp(3600)} skipped: previous run still active\n")
        run = self.watchdog()
        self.assertIn("STALE   demo (never finished a run, installed 72h ago)", run.stdout)

    def test_the_reason_follows_the_stale_runs_not_the_day(self):
        """sd:4182: the ingest folds a run into the open report with its reason.
        A job still stale a night later gives the same reason though its age
        grew; a new stale state gives another (sd:3537: a checksum of job
        names alone made "never finished" and "cannot read its time" for one
        job one report)."""
        def reason(day, now=""):
            run = self.watchdog(day, now)
            return run.stdout, [l for l in run.stdout.splitlines() if l.startswith("SD_REPORT_ATTENTION: ")]
        self.install("demo", 3 * 86400)
        out, first = reason("2026-10-12")
        later_out, later = reason("2026-10-13", str(int(time.time()) + 86400))
        self.assertIn("STALE   demo (never finished a run, installed 72h ago)", out)
        self.assertIn("STALE   demo (never finished a run, installed 96h ago)", later_out)
        log = self.fx.logs / "demo.log"
        log.write_text("[demo] 12 done\n")
        _, unreadable = reason("2026-10-13")
        log.write_text(f"[demo] {self.stamp(3 * 86400)} done\n")
        _, finished = reason("2026-10-13")
        log.write_text(f"[demo] {self.stamp(2 * 86400)} done\n")
        _, finished_again = reason("2026-10-13")
        self.assertEqual(len(first), 1, out)
        self.assertEqual(later, first)
        self.assertEqual(len({" ".join(r) for r in (first, unreadable, finished, finished_again)}), 4,
                         (first, unreadable, finished, finished_again))

    def test_a_job_with_slots_through_the_day_is_stale_within_hours(self):
        """Every job with no day field had 26 h, so a 5-minute or hourly
        job that stopped stayed `ok` for up to two days of 10:00 reads.
        The age is now the widest gap between two hours that hold a
        slot, the job's limit (a run may last that long while later
        slots skip) and an hour: 4 h for an hourly job with the default
        2 h limit. The gap counts hours, so a 5-minute job has 1 h."""
        for schedule, limit, fresh, stale in (
                ("15 * * * *", "", 3, 5),         # 1 h + 2 h + 1 h
                ("*/5 * * * *", "5m", 1, 3),      # 1 h + 5 m + 1 h
                ("0 */4 * * *", "", 6, 8),        # 4 h + 2 h + 1 h
                ("30 4,16 * * *", "", 14, 16),    # 12 h + 2 h + 1 h
                ("30 16,04 * * *", "1h", 13, 15),  # 12 h + 1 h + 1 h
        ):
            for hours, word in ((fresh, "ok      demo"), (stale, f"STALE   demo (last finished run {stale}h ago)")):
                with self.subTest(schedule=schedule, hours=hours):
                    self.install("demo", 5 * 86400, schedule, limit)
                    (self.fx.logs / "demo.log").write_text(f"[demo] {self.stamp(hours * 3600 + 60)} done\n")
                    self.assertIn(word, self.watchdog().stdout)

    def test_a_daily_job_and_one_with_no_limit_keep_26_hours(self):
        # One slot a day is the old case. With JOB_TIMEOUT=0 a run may
        # last any time, so only the old age is safe to claim.
        for schedule, limit in (("0 3 * * *", ""), ("15 * * * *", "0")):
            with self.subTest(schedule=schedule):
                self.install("demo", 5 * 86400, schedule, limit)
                (self.fx.logs / "demo.log").write_text(f"[demo] {self.stamp(25 * 3600)} done\n")
                self.assertIn("ok      demo", self.watchdog().stdout)
                (self.fx.logs / "demo.log").write_text(f"[demo] {self.stamp(27 * 3600)} done\n")
                self.assertIn("STALE   demo (last finished run 27h ago)", self.watchdog().stdout)

    def test_a_machine_that_just_woke_is_given_the_same_age_awake(self):
        """A laptop asleep overnight runs the watchdog and its missed
        slots together on wake: the hourly job's last run is hours old
        and it is not stale yet. Only time awake past the age is."""
        self.install("demo", 5 * 86400, "15 * * * *")
        (self.fx.logs / "demo.log").write_text(f"[demo] {self.stamp(9 * 3600)} done\n")
        self.assertIn("ok      demo", self.watchdog(woke=600).stdout)
        self.assertIn("ok      demo", self.watchdog(woke=3 * 3600).stdout)
        self.assertIn("STALE   demo (last finished run 9h ago)", self.watchdog(woke=5 * 3600).stdout)
        self.assertIn("STALE   demo (last finished run 9h ago)", self.watchdog().stdout)

    def test_a_job_stopped_for_days_is_stale_whatever_the_wake_time(self):
        """A laptop's watchdog runs at wake, so the machine always woke
        less than the job's short age ago: an hourly job that stopped a
        week before read `ok` every morning. Before the short ages it
        read stale after 26 h, and that stays the ceiling."""
        self.install("demo", 9 * 86400, "15 * * * *")
        (self.fx.logs / "demo.log").write_text(f"[demo] {self.stamp(7 * 86400)} done\n")
        self.assertIn("STALE   demo (last finished run 168h ago)", self.watchdog(woke=3600).stdout)
        # Under 26 h a fresh wake still gives the job its age awake.
        (self.fx.logs / "demo.log").write_text(f"[demo] {self.stamp(25 * 3600)} done\n")
        self.assertIn("ok      demo", self.watchdog(woke=3600).stdout)
        (self.fx.logs / "demo.log").write_text(f"[demo] {self.stamp(27 * 3600)} done\n")
        self.assertIn("STALE   demo (last finished run 27h ago)", self.watchdog(woke=3600).stdout)

    def test_an_unreadable_run_time_is_stale_not_fresh(self):
        self.install("demo", 3600)
        (self.fx.logs / "demo.log").write_text("[demo] 12 done\n")
        run = self.watchdog()
        self.assertIn("STALE   demo (cannot read the time of its last run: 12)", run.stdout)
        self.assertRegex(run.stdout, r"(?m)^SD_REPORT_ATTENTION: watchdog on \S+: demo: cannot read 12$")

    def test_each_stale_job_is_its_own_line(self):
        """sd:4664: one line per stale job, so a job that runs again leaves a
        subset, which the pack folds into the open report (pack sd:4658)."""
        self.install("demo", 3 * 86400)
        self.install("other", 3 * 86400)
        both = [l for l in self.watchdog().stdout.splitlines() if l.startswith("SD_REPORT_ATTENTION: ")]
        (self.fx.logs / "other.log").write_text(f"[other] {self.stamp(3600)} done\n")
        one = [l for l in self.watchdog().stdout.splitlines() if l.startswith("SD_REPORT_ATTENTION: ")]
        self.assertEqual(len(both), 2, both)
        self.assertEqual(one, [l for l in both if ": demo: " in l])


class UnfinishedRunTest(unittest.TestCase):
    """A run that started and recorded nothing withdraws the record's success.

    REGRESSION (the #486 review, fifteenth round). launchd's identity cannot
    see a hand run: `run` and `exec` never reach launchd, so `runs` does not
    move and two successive hand runs carry the identical identity triple.
    The first one's `exit=0` therefore kept proving it was "the run launchd
    last spawned" after a second hand run died on SIGKILL without writing
    anything, and launchd's own failure stayed suppressed by a run that was no
    longer the newest. An attempt marker, written before the command runs and
    removed when an outcome is recorded, is the only evidence that the second
    run existed.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        agents = self.fx.home / "Library" / "LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "local.system-tools.cron.demo.plist").write_text("<plist/>\n")
        self.bin = stub_bin(self.fx.tmp)
        self.log = self.fx.logs / "demo.log"
        self.attempt = self.fx.logs / ".demo.attempt"

    def job(self, command):
        self.fx.write_job("demo", f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND={command}\n')

    def exec_job(self, command, runs=4):
        self.job(command)
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, runs),
            capture_output=True, text=True, timeout=60)

    def kill_a_run(self, runs=4):
        """A hand run that dies where no trap can see it. stdout is the job's
        own log, the way the plist points it, so the run starts no tee and the
        SIGKILL leaves no process behind."""
        self.job(f"'{KILL_THE_RUNNER}'")
        with open(self.log, "ab") as out:
            return subprocess.run(
                ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                env=stub_env(self.fx, self.bin, runs),
                stdout=out, stderr=subprocess.PIPE, text=True, timeout=60)

    def status(self, runs=4, last_exit=1):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "status", "demo"],
            env=stub_env(self.fx, self.bin, runs, last_exit=last_exit),
            capture_output=True, text=True, timeout=60)

    def test_a_hand_run_killed_after_a_success_stops_suppressing_the_failure(self):
        """The finding itself. launchd's last scheduled run exited 1, a hand
        run then succeeded and retired it, and a second hand run was killed.
        The counter never moved, so the record still names "the run launchd
        last spawned" -- and it is no longer this job's newest run."""
        self.assertEqual(self.exec_job('"exit 7"').returncode, 7)
        self.assertEqual(self.exec_job('"true"').returncode, 0)
        self.assertEqual(self.status().returncode, 0, "the hand run must retire the failure")
        killed = self.kill_a_run()
        self.assertEqual(killed.returncode, -signal.SIGKILL)
        after = self.status()
        self.assertEqual(after.returncode, 1, after.stdout)
        # The mechanism: the record is untouched, and the marker is what says
        # a later run started.
        self.assertEqual(record_fields(self.fx),
                         {"exit": "0", "runs": "4", "lifetime": LIFETIME,
                          "boot": BOOT})
        self.assertEqual(self.attempt.read_text().strip(), BOOT)

    def test_a_dangling_attempt_is_not_a_failure_on_its_own(self):
        """Unknown is not broken. With launchd reporting a clean exit there is
        no failure anywhere, and a run that died without writing must not
        invent one."""
        self.assertEqual(self.exec_job('"true"').returncode, 0)
        self.assertEqual(self.kill_a_run().returncode, -signal.SIGKILL)
        done = self.status(last_exit=0)
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_a_completed_run_leaves_no_attempt_behind(self):
        """Both completions clear it: the success path in `cmd_exec` and the
        EXIT trap that catches a failure."""
        self.assertEqual(self.exec_job('"true"').returncode, 0)
        self.assertFalse(self.attempt.exists(), "a completed success owes nothing")
        self.assertEqual(self.exec_job('"exit 7"').returncode, 7)
        self.assertFalse(self.attempt.exists(), "a caught failure owes nothing")

    def test_a_marker_from_an_earlier_boot_is_debris(self):
        """A machine that lost power mid-run leaves a marker no process will
        ever remove. The boot it was written in is in the file, and a marker
        from an earlier boot holds nothing back."""
        self.assertEqual(self.exec_job('"true"').returncode, 0)
        self.assertEqual(self.kill_a_run().returncode, -signal.SIGKILL)
        self.attempt.write_text(f"{LATER_BOOT}\n")
        done = self.status()
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_a_hand_run_that_retires_a_failure_still_retires_it(self):
        """PIN, not a regression: this passes against the committed head too.
        It is here because the simpler alternative to this fix -- stop letting
        any record suppress launchd's failure -- would break exactly this, and
        this is sd:1201's whole complaint."""
        self.assertEqual(self.exec_job('"true"').returncode, 0)
        done = self.status()
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertFalse(self.attempt.exists())


UTC_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


class RunStampTest(UnfinishedRunTest.__base__):
    """Each run stamps its start, end and exit code beside its log (sd:2210).

    launchd keeps no run time, and a log's write time is not one: Management
    reads `logs/.<job>.stamp` as the job's last run. The start is written when
    the run takes its lock, the end and exit when it records an outcome, so a
    stamp with a start and no end is a run in progress or one no trap saw end.
    """

    setUp = UnfinishedRunTest.setUp
    job = UnfinishedRunTest.job
    exec_job = UnfinishedRunTest.exec_job
    kill_a_run = UnfinishedRunTest.kill_a_run

    def stamp(self):
        text = (self.fx.logs / ".demo.stamp").read_text()
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def test_a_finished_run_stamps_its_start_end_and_exit(self):
        self.assertEqual(self.exec_job('"exit 7"').returncode, 7)
        failed = self.stamp()
        self.assertEqual(sorted(failed), ["ended", "exit", "started"])
        self.assertRegex(failed["started"], UTC_STAMP)
        self.assertRegex(failed["ended"], UTC_STAMP)
        self.assertLessEqual(failed["started"], failed["ended"])
        self.assertEqual(failed["exit"], "7")
        self.assertEqual(self.exec_job('"true"').returncode, 0)
        passed = self.stamp()
        self.assertEqual(passed["exit"], "0")
        self.assertGreaterEqual(passed["started"], failed["started"])

    def test_a_run_that_fails_before_its_command_still_stamps_its_end(self):
        """The EXIT trap's path: an unusable JOB_DIR ends the shell at the `cd`."""
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n'
                                  f'JOB_DIR="{self.fx.tmp}/no-such-dir"\n')
        done = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                              env=stub_env(self.fx, self.bin, 4), capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertEqual(self.stamp()["exit"], "1")
        self.assertRegex(self.stamp()["ended"], UTC_STAMP)

    def test_a_run_no_trap_saw_end_leaves_a_start_and_no_end(self):
        self.assertEqual(self.exec_job('"true"').returncode, 0)
        self.assertEqual(self.kill_a_run().returncode, -signal.SIGKILL)
        killed = self.stamp()
        self.assertEqual(sorted(killed), ["started"])
        self.assertRegex(killed["started"], UTC_STAMP)


def kill_group(pgid):
    """SIGKILL a process group that may already be gone. A group left
    holding only a zombie answers EPERM on macOS: nothing is left to end."""
    try:
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def names_its_pid(pid_file, tail):
    """Shell text for a job that writes its own pid to `pid_file`, then
    runs `tail`. The job leads its own process group, so that pid finds
    this run's processes and no other's: `pgrep -f` and `pkill -f` found
    every process on the machine with the same command line, another
    gate's included (sd:9522, sd:9567). `echo` is a builtin, so nothing
    the job forks can swallow a signal before it."""
    return f'echo $$ > "{pid_file}"; {tail}'


def job_pid(pid_file, within=10):
    """The pid the job wrote, once it has written all of it, or None."""
    deadline = time.monotonic() + within
    while True:
        text = pid_file.read_text() if pid_file.exists() else ""
        if text.endswith("\n"):
            return int(text)
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)


def group_alive(pgid):
    """Whether any process of the group runs: a live member in `ps`. A
    zombie runs nothing, but killpg 0 succeeds for it on Linux (and
    answers EPERM on macOS), so the signal cannot tell (sd:9575)."""
    out = subprocess.run(["ps", "-A", "-o", "pgid=,stat="],
                         capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] == str(pgid) and not fields[1].startswith("Z"):
            return True
    return False


def group_gone(pgid, within=5):
    deadline = time.monotonic() + within
    while group_alive(pgid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not group_alive(pgid)


class GroupAliveTest(unittest.TestCase):
    """group_alive reads the group's live members, not killpg 0 (sd:9575).

    REGRESSION. On Linux killpg 0 succeeds for a group that holds only a
    zombie, so a job that had ended read as one outliving its run."""

    def test_a_group_holding_only_a_zombie_runs_nothing(self):
        child = subprocess.Popen(["sh", "-c", "exit 0"], start_new_session=True)
        self.addCleanup(child.wait)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not ps_states(child.pid).startswith("Z"):
            time.sleep(0.05)
        self.assertTrue(ps_states(child.pid).startswith("Z"), "the child is a zombie")
        # Linux's answer: killpg 0 finds the zombie and succeeds.
        with unittest.mock.patch.object(os, "killpg", return_value=None):
            self.assertFalse(group_alive(child.pid))

    def test_a_group_with_a_running_member_is_alive(self):
        child = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.assertTrue(group_alive(child.pid))


def ps_states(pid):
    """The `ps` state of pid, or "" once it is gone."""
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                         capture_output=True, text=True).stdout
    return out.strip()


def started(log, before=0):
    """Wait until `log` holds more `starting` lines than `before`: the run
    writes that line after it holds the lock."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if log.exists() and log.read_text().count(" starting (cwd:") > before:
            return True
        time.sleep(0.05)
    return False


class StaleLockTest(UnfinishedRunTest.__base__):
    """A killed run does not stop the next one, and a live job keeps its lock (sd:1251).

    REGRESSION. The lock was a directory the EXIT trap removed, and SIGKILL
    runs no trap: every later run printed "skipped: previous run still
    active" and exited 0 for good. Its first repair judged the owner's pid
    dead and removed the directory, which two runs could both do, and which
    a workload outliving its runner did not survive. The lock is now a
    kernel `flock` the workload inherits.
    """

    setUp = UnfinishedRunTest.setUp
    job = UnfinishedRunTest.job
    exec_job = UnfinishedRunTest.exec_job
    kill_a_run = UnfinishedRunTest.kill_a_run

    def run_in_background(self, command, **popen):
        self.job(command)
        before = self.log.read_text().count(" starting (cwd:") if self.log.exists() else 0
        run = subprocess.Popen(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, 4),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **popen)
        self.addCleanup(run.wait)
        self.assertTrue(started(self.log, before), "the run starts")
        return run

    def run_own_workload(self, tail):
        """Start a run whose workload writes its pid, then runs `tail`, and
        return the run once the workload is up. Its pid leads its own group,
        and only that group is ended (sd:9522): `pkill -f` ended another
        gate's workload too. Waiting for the workload, not the `starting`
        line, also means it holds the lock before the runner is killed."""
        pid_file = self.fx.tmp / "workload.pid"
        run = self.run_in_background(f"'{names_its_pid(pid_file, tail)}'")
        pid = job_pid(pid_file)
        self.assertIsNotNone(pid, "the workload never started")
        self.addCleanup(kill_group, pid)
        return run

    def second_run(self):
        return subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, 4),
            capture_output=True, text=True, timeout=60)

    def test_a_run_after_a_killed_run_is_not_skipped(self):
        self.assertEqual(self.kill_a_run().returncode, -signal.SIGKILL)
        after = self.exec_job('"true"')
        self.assertNotIn("skipped", after.stderr)
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertTrue(self.log.read_text().rstrip().endswith("done"),
                        self.log.read_text()[-400:])

    def test_a_live_run_still_holds_the_lock(self):
        """PIN: the lock still does its job while its owner runs."""
        run = self.run_in_background('"sleep 30"', start_new_session=True)
        # The whole group: `sleep` outlives a kill of its shell alone.
        self.addCleanup(kill_group, run.pid)
        second = self.second_run()
        self.assertIn("skipped: previous run still active", second.stderr)
        self.assertEqual(second.returncode, 0)

    def test_a_job_that_outlives_its_runner_still_holds_the_lock(self):
        """REGRESSION (sd:1251 review). `bash -c` outlives a runner killed
        alone, and the runner's death is not the job's. The run shares this
        test's process group on purpose: group identity proves nothing, the
        held file does."""
        run = self.run_own_workload("exec sleep 31.4159")
        os.kill(run.pid, signal.SIGKILL)
        run.wait()
        second = self.second_run()
        self.assertIn("skipped: previous run still active", second.stderr)

    def test_a_daemon_the_job_left_does_not_hold_the_lock(self):
        """REGRESSION (sd:15435). A job started a daemon (1Password's op)
        that inherited the lock's fd and outlived the run, so the lock read
        held until it exited: every later run skipped, and a nightly
        reinstall refused "a run is in progress". The run releases the
        lock when it ends, whoever still holds the file open."""
        pid_file = self.fx.tmp / "workload.pid"
        self.job(f"'{names_its_pid(pid_file, 'sleep 33.1 >/dev/null 2>&1 &')}'")
        # stdout on the log, as launchd runs it: a hand run's tee keeps
        # the caller's pipe in the job, and the daemon would hold it too.
        with open(self.log, "ab") as out:
            first = subprocess.run(
                ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
                env=stub_env(self.fx, self.bin, 4), stdin=subprocess.DEVNULL,
                stdout=out, stderr=subprocess.STDOUT, timeout=30)
        self.assertEqual(first.returncode, 0, self.log.read_text()[-400:])
        pid = job_pid(pid_file)
        self.assertIsNotNone(pid, "the workload never started")
        self.addCleanup(kill_group, pid)
        self.assertTrue(group_alive(pid), "the daemon outlives the run")
        probe = subprocess.run([sys.executable, "-c", PROBE_LOCK,
                                str(self.fx.logs / ".demo.flock")],
                               capture_output=True, text=True, check=True)
        self.assertEqual(probe.stdout.strip(), "free")
        after = self.exec_job('"true"')
        self.assertNotIn("skipped", after.stderr)
        self.assertEqual(after.returncode, 0, after.stderr)

    def test_a_step_run_leaves_its_runners_home_lock_alone(self):
        """PIN (sd:15435 review). A step's run (`cron-jobs.sh run` inside
        a runner job) inherits the runner's fd 9, HOME's lock while the
        logs move waits; the step's end released it with the runner
        still at work."""
        outer = self.fx.tmp / ".runner.flock"
        held = open(outer, "a")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.job('"true"')
        fd = held.fileno()
        run = subprocess.run(
            ["sh", "-c", f'exec sh "$0" exec demo 9>&{fd}',
             str(self.fx.folder / "cron-jobs.sh")],
            env=stub_env(self.fx, self.bin, 4), pass_fds=(fd,),
            capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        probe = subprocess.run([sys.executable, "-c", PROBE_LOCK, str(outer)],
                               capture_output=True, text=True, check=True)
        self.assertEqual(probe.stdout.strip(), "held")

    def test_a_surviving_tee_does_not_hold_the_lock(self):
        """REGRESSION (#576 review). The log's tee is a helper, not the job.
        The workload here closes its own copy of the lock and keeps writing,
        so after the runner is killed only tee could still hold it."""
        run = self.run_own_workload("exec 8>&-; exec sleep 32.7182")
        os.kill(run.pid, signal.SIGKILL)
        run.wait()
        after = self.exec_job('"true"')
        self.assertNotIn("skipped", after.stderr)
        self.assertEqual(after.returncode, 0, after.stderr)

    def test_concurrent_runs_start_exactly_one(self):
        """REGRESSION (sd:1251 review). Six runs at once, after a killed one,
        and one starts: taking the lock is a single kernel call."""
        self.assertEqual(self.kill_a_run().returncode, -signal.SIGKILL)
        self.job('"sleep 2"')
        runs = [subprocess.Popen(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, 4),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
            start_new_session=True) for _ in range(6)]
        errors = [run.communicate(timeout=60)[1] for run in runs]
        self.assertEqual(len([error for error in errors if "skipped" not in error]), 1, errors)


class StaleLockCleanupTest(unittest.TestCase):
    """A run of StaleLockTest ends its own workload and no other (sd:9522).

    REGRESSION. Its cleanup was `pkill -f "sleep 31.4159"`, which ends every
    process with that command line on the machine. Gates run this suite side
    by side, so one run's cleanup ended another's workload, its lock went
    free, and that run's second run started: "skipped: previous run still
    active" not found. Four loops at once failed 24 of 120 runs.
    """

    def test_a_run_leaves_a_workload_it_did_not_start_alone(self):
        decoys = [subprocess.Popen(["sleep", seconds]) for seconds in ("31.4159", "32.7182")]
        for decoy in decoys:
            self.addCleanup(decoy.wait)
            self.addCleanup(decoy.kill)
        for name in ("test_a_job_that_outlives_its_runner_still_holds_the_lock",
                     "test_a_surviving_tee_does_not_hold_the_lock"):
            result = unittest.TestResult()
            StaleLockTest(name).run(result)
            self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
        self.assertEqual([decoy.poll() for decoy in decoys], [None, None],
                         "a run's cleanup ended a process it did not start")

class AbandonedRunTest(UnfinishedRunTest.__base__):
    """A run that died unseen is reported, as its own state (sd:1259).

    REGRESSION. With launchd's last scheduled exit at 0, the ladder in
    `job_is_broken` ends at launchd's verdict, so a hand run killed after it
    left no trace in `status`. It is not a failure -- nothing says the job
    fails -- so the exit code stays 0 and the verdict line names it.
    """

    setUp = UnfinishedRunTest.setUp
    job = UnfinishedRunTest.job
    exec_job = UnfinishedRunTest.exec_job
    kill_a_run = UnfinishedRunTest.kill_a_run
    status = UnfinishedRunTest.status

    def test_a_killed_hand_run_is_named_and_not_failed(self):
        self.assertEqual(self.exec_job('"true"').returncode, 0)
        self.assertEqual(self.kill_a_run().returncode, -signal.SIGKILL)
        done = self.status(last_exit=0)
        self.assertEqual(done.returncode, 0, done.stdout)
        verdict = done.stdout.splitlines()[0]
        self.assertIn("abandoned", verdict)
        self.assertIn("demo", verdict)

    def test_a_hand_run_in_progress_is_not_abandoned(self):
        self.assertEqual(self.exec_job('"true"').returncode, 0)
        self.job('"sleep 30"')
        run = subprocess.Popen(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, 4),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        self.addCleanup(run.wait)
        self.addCleanup(kill_group, run.pid)
        self.assertTrue(started(self.log, 1), "the run starts")
        done = self.status(last_exit=0)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertNotIn("abandoned", done.stdout)
        self.assertIn("hand run is in progress", done.stdout)

    def test_status_prints_launchds_state_and_no_argument_or_environment(self):
        """PIN (sd:15896). The night triage run reads a job's launchd
        state through `status`, not `launchctl print`, which shows the
        service's arguments and environment to the model."""
        front = self.fx.tmp / "front"
        front.mkdir()
        (front / "launchctl").write_text(
            "#!/bin/sh\n"
            "[ \"$1\" != print ] || printf '\\targuments = {\\n\\t\\t/bin/sh\\n\\t\\t--token=IN-ARGUMENTS\\n\\t}\\n"
            "\\tenvironment = {\\n\\t\\tAPI_TOKEN => IN-ENVIRONMENT\\n\\t}\\n'\n"
            f'exec "{self.bin}/launchctl" "$@"\n')
        (front / "launchctl").chmod(0o755)
        env = stub_env(self.fx, self.bin, 4, state="running", last_exit=0)
        env["PATH"] = f"{front}:{env['PATH']}"
        raw = subprocess.run(["launchctl", "print", "gui/501/x.cron.demo"], env=env, capture_output=True, text=True)
        self.assertIn("IN-ARGUMENTS", raw.stdout, "the stub prints what launchd prints")
        self.assertIn("IN-ENVIRONMENT", raw.stdout)
        done = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "status", "demo"],
                              env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for field in ("  state = running", "  last exit code = 0", "  runs = 4"):
            self.assertIn(field, done.stdout.splitlines())
        for word in ("IN-ARGUMENTS", "IN-ENVIRONMENT", "arguments", "environment", "API_TOKEN"):
            self.assertNotIn(word, done.stdout + done.stderr)

    def test_status_reads_no_field_from_an_argument_or_an_environment_value(self):
        """sd:16004: the filter took a field name anywhere on the line, so an
        argument or a value that spells one was printed, and read as launchd's."""
        front = self.fx.tmp / "front"
        front.mkdir()
        (front / "launchctl").write_text(
            "#!/bin/sh\n"
            "[ \"$1\" != print ] || printf '\\targuments = {\\n\\t\\tstate = x\\n\\t\\truns = 9\\n"
            "\\t\\t--note=runs = 9\\n\\t}\\n\\tenvironment = {\\n\\t\\tNOTE => state = x\\n"
            "\\t\\tMORE => a\\n\\tlast exit code = 9\\n\\t}\\n'\n"
            f'exec "{self.bin}/launchctl" "$@"\n')
        (front / "launchctl").chmod(0o755)
        env = stub_env(self.fx, self.bin, 4, state="running", last_exit=0)
        env["PATH"] = f"{front}:{env['PATH']}"
        done = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "status", "demo"],
                              env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([line for line in done.stdout.splitlines() if " = " in line],
                         ["  state = running", "  runs = 4", "  last exit code = 0", "  job state = exited"])
        self.assertIn("a run is in progress", done.stdout)

    def test_a_hand_run_whose_files_wait_in_the_checkout_is_in_progress(self):
        """Review of sd:14065, class "a reader of a kept job's files reads
        LOG_DIR": a hand run that holds its lock in the checkout's logs/
        keeps its attempt marker and record there; `status` read HOME's
        and called the job failed."""
        self.assertEqual(self.exec_job('"exit 7"').returncode, 7)
        old = self.fx.folder / "logs"
        for path in self.fx.logs.glob("*demo*"):
            path.rename(old / path.name)
        (old / ".demo.attempt").write_text(BOOT + "\n")
        (self.fx.logs / "failures.log").write_text("")
        with (old / ".demo.flock").open("ab") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            done = self.status(last_exit=1)
        self.assertIn("hand run is in progress", done.stdout)
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_a_hand_run_after_a_failure_is_in_progress_not_failed(self):
        """REGRESSION (#576 review). A live hand run is the recovery in
        progress. The previous run's failure must not hide it behind FAIL."""
        self.assertEqual(self.exec_job('"exit 7"').returncode, 7)
        self.job('"sleep 30"')
        run = subprocess.Popen(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=stub_env(self.fx, self.bin, 4),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        self.addCleanup(run.wait)
        self.addCleanup(kill_group, run.pid)
        self.assertTrue(started(self.log, 1), "the run starts")
        done = self.status(last_exit=1)
        self.assertIn("hand run is in progress", done.stdout)
        self.assertEqual(done.returncode, 0, done.stdout)


class JobTimeoutTest(unittest.TestCase):
    """JOB_TIMEOUT: a hung run is stopped, with its whole process group (sd:2018).

    REGRESSION. Nothing bounded a run, so a job that hung held its `flock`
    for hours and every later slot logged "skipped: previous run still
    active" and exited 0. A run past its limit now has its process group sent
    TERM, then KILL after a grace period, and fails with exit 124.

    Each workload writes its own pid, which leads its process group: the
    test looks for and ends that group alone. `pgrep -f` and `pkill -f`
    found another gate's run of the same test too (sd:9567).
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.log = self.fx.logs / "demo.log"

    def job(self, command, timeout=None):
        text = f'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND={command}\n'
        if timeout is not None:
            text += f'JOB_TIMEOUT="{timeout}"\n'
        self.fx.write_job("demo", text)

    def run_job(self, env=None, timeout=20):
        return self.fx.exec_job("demo", {"CRON_JOBS_TIMEOUT_GRACE": "1", **(env or {})},
                                timeout=timeout)

    def own(self, tail):
        """JOB_COMMAND for `tail` behind a line naming the job's pid. The
        cleanup ends that group if a failing case left it running."""
        self.pid_file = self.fx.tmp / "job.pid"
        self.pid_file.unlink(missing_ok=True)
        self.addCleanup(self.end_own, self.pid_file)
        return f"'{names_its_pid(self.pid_file, tail)}'"

    @staticmethod
    def end_own(pid_file):
        pid = job_pid(pid_file, within=0)
        if pid is not None:
            kill_group(pid)

    def assert_gone(self):
        pid = job_pid(self.pid_file, within=0)
        self.assertIsNotNone(pid, "the job never wrote its pid")
        self.assertTrue(group_gone(pid), "the job's process group outlived the run")

    def test_a_hung_job_is_stopped_with_its_process_group(self):
        """The background child as well as the foreground one: the group,
        not the shell `bash -c` started."""
        self.job(self.own("sleep 41.4142 & sleep 41.4142; wait"), timeout="1")
        began = time.monotonic()
        result = self.run_job()
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertLess(time.monotonic() - began, 15)
        log = self.log.read_text()
        self.assertRegex(log, r"\[demo\] \S+ timed out after 1s \(JOB_TIMEOUT\); "
                              r"sending TERM to process group \d+")
        self.assertIn("FAILED rc=124", log)
        # TERM reached the background child too: KILL, which goes to the
        # group as well, was never needed.
        self.assertNotIn("sending KILL", log)
        self.assert_gone()

    def test_a_denied_process_group_runs_nothing_and_holds_no_lock(self):
        """sd:7901, operator ruling 2026-11-06: with setpgid denied no
        signal reaches what a job forks, and the lock went with the
        runner while a worker ran on. The limit now refuses before the
        job runs, by name, and the next run takes the lock."""
        ran = self.fx.folder / "ran-7901"
        self.job(f"'touch \"{ran}\"; sleep 30'", timeout="20")
        denied = {"PERL5LIB": str(FOLDER.parent / "lib/tests/denied_group"),
                  "PERL5OPT": "-MDeniedGroup"}
        began = time.monotonic()
        result = self.run_job(env=denied)
        self.assertLess(time.monotonic() - began, 10, "the job ran")
        self.assertEqual(result.returncode, 125, result.stdout + result.stderr)
        self.assertIn("process group denied (Operation not permitted); the job limit needs its own "
                      "process group, nothing was run", self.log.read_text())
        self.assertFalse(ran.exists(), "the job ran")
        self.job("'true'")
        after = self.run_job()
        self.assertNotIn("skipped", after.stderr)
        self.assertEqual(after.returncode, 0, after.stderr)

    def test_only_the_job_sets_its_process_group(self):
        """sd:7901: the runner's setpgrp($pid, $pid) raced the job's own
        call into EPERM, and the job could refuse a run. The job alone
        sets its group now."""
        self.job("'true'")
        result = self.run_job(env={"PERL5LIB": str(FOLDER.parent / "lib/tests/denied_group"),
                                   "PERL5OPT": "-MParentGroup"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("ParentGroup:", result.stdout + result.stderr + self.log.read_text())

    def test_a_stall_before_the_exec_is_bounded(self):
        """sd:7901 review: 8feefe9b waited for the exec before it armed the
        limit, so a job whose exec stalled ran past it holding the lock."""
        self.job("'true'", timeout="1")
        for when in ("before", "after"):
            with self.subTest(when=when):
                began = time.monotonic()
                result = self.run_job(env={"PERL5LIB": str(FOLDER.parent / "lib/tests/denied_group"),
                                           "PERL5OPT": "-MPreExecStall",
                                           "PRE_EXEC_STALL": f"{when}:{self.fx.folder / when}"})
                self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
                self.assertLess(time.monotonic() - began, 3.5, "the limit waited out the stall")

    def test_a_job_gone_at_the_term_ends_inside_the_grace(self):
        """sd:7901 review: 5cc43789 probed the group before it reaped the
        job. On Linux an unreaped zombie leader answers that probe, so a
        job that died at the TERM waited the grace and logged a KILL."""
        self.job(self.own("exec sleep 47.1828"), timeout="1")
        began = time.monotonic()
        result = self.run_job(env={"PERL5LIB": str(FOLDER.parent / "lib/tests/denied_group"),
                                   "PERL5OPT": "-MZombieGroup", "CRON_JOBS_TIMEOUT_GRACE": "5"})
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertLess(time.monotonic() - began, 3.5, "the limit waited out the grace")
        self.assertNotIn("still running", self.log.read_text())

    def test_a_reaped_job_s_pid_is_never_signalled(self):
        """sd:7901 review: once the job was reaped, a KILL that found its
        group empty fell back to the bare PID, which another process may
        hold by then. The group probe here answers yes past the reap."""
        self.job(self.own("exec sleep 53.5897"), timeout="1")
        kills = self.fx.folder / "kills"
        result = self.run_job(env={"PERL5LIB": str(FOLDER.parent / "lib/tests/denied_group"),
                                   "PERL5OPT": "-MKillLog", "KILL_LOG": str(kills),
                                   "KILL_LOG_GROUP_ALIVE": "1"})
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        lines = kills.read_text().splitlines()
        self.assertIn("still running", self.log.read_text())
        self.assertEqual([line for line in lines if int(line.split()[1]) > 0], [])

    def test_a_timeout_logs_the_process_tree_before_the_kill(self):
        """sd:5064: the log named the group only, so what hung was a guess.
        Each process in the group goes to the log, with its parent and age,
        before TERM."""
        self.job(self.own("sleep 45.2361 & sleep 45.2361; wait"), timeout="1")
        self.assertEqual(self.run_job().returncode, 124)
        log = self.log.read_text().splitlines()
        head = next(i for i, line in enumerate(log) if "timed out after 1s" in line)
        group = re.search(r"process group (\d+)", log[head]).group(1)
        self.assertEqual(log[head + 1], "  PID PPID PGID ELAPSED COMMAND", log)
        tree = [line.split(None, 4) for line in log[head + 2:] if line.startswith("  ")]
        self.assertEqual(sorted(row[4] for row in tree if row[4] == "sleep 45.2361"),
                         ["sleep 45.2361", "sleep 45.2361"], log)
        self.assertTrue(all(row[2] == group for row in tree), log)

    def test_the_lock_is_free_after_a_timeout(self):
        self.job(self.own("exec sleep 43.1415"), timeout="1")
        self.assertEqual(self.run_job().returncode, 124)
        self.job('"true"', timeout="1")
        after = self.run_job()
        self.assertNotIn("skipped", after.stdout + after.stderr)
        self.assertEqual(after.returncode, 0, after.stdout + after.stderr)

    def test_a_job_that_ignores_term_is_killed(self):
        self.job(self.own('trap "" TERM; sleep 42.7182; exit 0'), timeout="1")
        result = self.run_job()
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertRegex(self.log.read_text(),
                         r"process group \d+ still running 1s after TERM; sending KILL")
        self.assert_gone()

    def test_a_job_within_its_limit_keeps_its_exit_code(self):
        """PIN: the limit changes nothing for a run that ends inside it."""
        self.job('"exit 7"', timeout="30")
        result = self.run_job()
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)
        self.assertNotIn("timed out", self.log.read_text())

    def test_units_are_read(self):
        """`1m` is sixty seconds, not one."""
        self.job('"sleep 1.5"', timeout="1m")
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_the_machine_default_applies_when_the_job_sets_none(self):
        self.job(self.own("exec sleep 44.1421"))
        result = self.run_job({"CRON_JOBS_JOB_TIMEOUT": "1"})
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertIn("timed out after 1s", self.log.read_text())

    def test_zero_in_the_job_turns_the_machine_default_off(self):
        self.job('"sleep 1.5"', timeout="0")
        result = self.run_job({"CRON_JOBS_JOB_TIMEOUT": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_an_unreadable_value_fails_the_run_and_names_the_variable(self):
        self.job('"true"', timeout="soon")
        result = self.run_job()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("JOB_TIMEOUT", result.stdout + result.stderr)
        self.assertIn("FAILED rc=1", self.log.read_text())

    def test_a_terminal_on_stdin_is_not_read(self):
        """A hand-run from a terminal: the job gets /dev/null, as it does
        under launchd, rather than a terminal it would wait on."""
        controller, terminal = pty.openpty()
        self.addCleanup(os.close, controller)
        self.addCleanup(os.close, terminal)
        self.job("'read -r line || echo stdin-at-eof'", timeout="5")
        env = {"PATH": self.fx.path(), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
               "SD_REPORT_BIN": "/usr/bin/true"}
        result = subprocess.run(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env=env, stdin=terminal, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("stdin-at-eof", self.log.read_text())

    def test_the_built_in_default_is_two_hours(self):
        """PIN: a job that sets nothing is still bounded."""
        self.assertRegex(SCRIPT.read_text(), r'(?m)^DEFAULT_JOB_TIMEOUT=2h$')

    def test_a_signal_to_the_runner_still_reaches_the_job(self):
        """PIN. The job runs in a process group of its own, and launchd's
        TERM on `bootout` goes to the runner's group. The runner passes it on,
        or a stopped job would leave its workload running."""
        self.job(self.own("exec sleep 45.2718"), timeout="1h")
        run = subprocess.Popen(
            ["sh", str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"],
            env={"PATH": self.fx.path(), "HOME": str(self.fx.home),
                 "SYSTEM_TOOLS_CONFIG": str(self.fx.config),
                 "SD_REPORT_BIN": "/usr/bin/true"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)
        self.addCleanup(run.wait)
        self.addCleanup(kill_group, run.pid)
        self.assertTrue(started(self.log), "the run starts")
        self.assertIsNotNone(job_pid(self.pid_file), "the job starts")
        os.killpg(run.pid, signal.SIGTERM)
        self.assert_gone()
        # Reaped here: a group left holding only a zombie answers killpg
        # with EPERM on macOS, and the cleanup above would raise it.
        run.wait(timeout=10)


class OwnGroupCleanupTest(unittest.TestCase):
    """A run of a signal or timeout test looks for and ends its own job
    only (sd:9567).

    REGRESSION. These tests found their job by its command line, through
    `pgrep -f` and `pkill -f` on the whole machine. Gates run this suite
    side by side: one run's cleanup ended another's job, and a job of
    another run read as this one's job outliving its run.
    """

    CASES = (
        ("FailureNotificationTest", "test_a_runner_ended_by_a_signal_stops_its_job", ("53.1", "53.2")),
        ("FailureNotificationTest", "test_a_terminal_interrupt_ends_the_job_and_stays_at_risk", ("54.1",)),
        ("JobTimeoutTest", "test_a_hung_job_is_stopped_with_its_process_group", ("41.4142",)),
        ("JobTimeoutTest", "test_a_job_gone_at_the_term_ends_inside_the_grace", ("47.1828",)),
        ("JobTimeoutTest", "test_a_reaped_job_s_pid_is_never_signalled", ("53.5897",)),
        ("JobTimeoutTest", "test_a_timeout_logs_the_process_tree_before_the_kill", ("45.2361",)),
        ("JobTimeoutTest", "test_the_lock_is_free_after_a_timeout", ("43.1415",)),
        ("JobTimeoutTest", "test_a_job_that_ignores_term_is_killed", ("42.7182",)),
        ("JobTimeoutTest", "test_the_machine_default_applies_when_the_job_sets_none", ("44.1421",)),
        ("JobTimeoutTest", "test_a_signal_to_the_runner_still_reaches_the_job", ("45.2718",)),
    )

    def test_a_run_leaves_processes_it_did_not_start_alone(self):
        for case, name, sleeps in self.CASES:
            with self.subTest(name):
                decoys = [subprocess.Popen(["sleep", seconds]) for seconds in sleeps]
                for decoy in decoys:
                    self.addCleanup(decoy.wait)
                    self.addCleanup(decoy.kill)
                result = unittest.TestResult()
                globals()[case](name).run(result)
                self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
                self.assertEqual([decoy.poll() for decoy in decoys], [None] * len(decoys),
                                 "a run's cleanup ended a process it did not start")


class TimeoutBreakerTest(unittest.TestCase):
    """Three timeouts in a row open a job's breaker (sd:6831).

    REGRESSION. A hung /Volumes/change-me-backup-disk held build-dispatch to its 90 s limit
    for 12.6 hours on 2026-10-27/28: every two-minute slot spawned a run
    that timed out, 383 rc=124 lines in failures.log. Now the third
    timeout in a row logs one `breaker open` line; later slots skip until
    a probe is due, and a probe's timeout adds no failures.log line.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.logs = self.fx.logs
        self.ran = self.fx.tmp / "ran"
        self.state = self.logs / ".demo.timeouts"

    def job(self, rc):
        self.fx.write_job("demo", 'JOB_SCHEDULE="*/2 * * * *"\n'
                          f'JOB_COMMAND="echo x >> {self.ran}; exit {rc}"\n')

    def runs(self):
        return len(self.ran.read_text().splitlines()) if self.ran.exists() else 0

    def failures(self):
        path = self.logs / "failures.log"
        return path.read_text().splitlines() if path.exists() else []

    def test_three_timeouts_open_the_breaker_and_later_slots_skip(self):
        self.job(124)
        for _ in range(3):
            self.assertEqual(self.fx.exec_job("demo").returncode, 124)
        result = self.fx.exec_job("demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("skipped: breaker open after 3 timeouts in a row", result.stderr)
        self.assertEqual(self.runs(), 3)
        failures = self.failures()
        # The streak's first timeout and the breaker line (sd:13133).
        self.assertEqual(len(failures), 2, failures)
        self.assertIn("demo breaker open: 3 timeouts in a row", failures[-1])

    def test_a_due_probe_runs_and_its_timeout_logs_no_new_failure(self):
        self.job(124)
        self.state.write_text(f"3 {int(time.time()) - 3600}\n")
        result = self.fx.exec_job("demo")
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertEqual(self.runs(), 1)
        self.assertEqual(self.failures(), [])
        self.assertEqual(self.state.read_text().split()[0], "4")

    def test_a_probe_that_passes_closes_the_breaker(self):
        self.job(0)
        self.state.write_text(f"3 {int(time.time()) - 3600}\n")
        self.assertEqual(self.fx.exec_job("demo").returncode, 0)
        self.assertFalse(self.state.exists())

    def test_a_job_with_no_timeouts_logs_no_missing_state_file(self):
        # sd:6938: bash opens `< file` before `2>/dev/null`, so every
        # run without a state file printed "No such file or directory".
        for rc in (0, 124):
            self.state.unlink(missing_ok=True)
            self.job(rc)
            result = self.fx.exec_job("demo")
            self.assertNotIn(".demo.timeouts", result.stdout + result.stderr)

    def test_another_failure_resets_the_count(self):
        self.job(124)
        self.state.write_text(f"2 {int(time.time())}\n")
        self.job(1)
        self.assertEqual(self.fx.exec_job("demo").returncode, 1)
        self.assertFalse(self.state.exists())


class JobPathTest(unittest.TestCase):
    """The PATH a plist gives its job, built from this machine's Homebrew.

    The script probes the fixed prefix /opt/homebrew, so the copy under test
    names a fixture folder there instead, holding an executable `brew`.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.prefix = self.fx.tmp / "brew"
        (self.prefix / "bin").mkdir(parents=True)
        brew = self.prefix / "bin" / "brew"
        brew.write_text("#!/bin/sh\n")
        brew.chmod(brew.stat().st_mode | stat.S_IXUSR)
        script = self.fx.folder / "cron-jobs.sh"
        script.write_text(script.read_text().replace("/opt/homebrew", str(self.prefix)))
        self.fx.write_job("demo", 'JOB_SCHEDULE="0 3 * * *"\nJOB_COMMAND="true"\n')

    def job_path(self):
        env = {"PATH": self.fx.path(stub_bin(self.fx.tmp)), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "CRON_TEST_HELD": "0"}
        result = subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                                env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        plist = self.fx.home / "Library" / "LaunchAgents" / f"{LABEL_PREFIX}.cron.demo.plist"
        return plistlib.loads(plist.read_bytes())["EnvironmentVariables"]["PATH"].split(":")

    def test_rustup_proxies_come_before_brew_bin(self):
        """REGRESSION (pack sd:2881). brew bin can hold the rust formula's
        cargo, which ignores rust-toolchain.toml; a login shell finds the
        rustup proxy first, and the job has to find the same one."""
        rustup = self.prefix / "opt" / "rustup" / "bin"
        rustup.mkdir(parents=True)
        path = self.job_path()
        self.assertIn(str(rustup), path)
        self.assertEqual(path.index(str(rustup)) + 1, path.index(str(self.prefix / "bin")))

    def test_no_rustup_entry_without_the_folder(self):
        """PIN. A machine without Homebrew's rustup gets no entry that does not exist."""
        path = self.job_path()
        self.assertNotIn(str(self.prefix / "opt" / "rustup" / "bin"), path)
        self.assertIn(str(self.prefix / "bin"), path)


class UsageTest(unittest.TestCase):
    """The no-arg usage and the help print one usage line (sd:3541)."""

    def test_no_arg_usage_is_the_help_usage_and_names_every_verb(self):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        env = {"PATH": fx.path(), "HOME": str(fx.home), "SYSTEM_TOOLS_CONFIG": str(fx.config)}
        script = str(fx.folder / "cron-jobs.sh")
        bare = subprocess.run(["sh", script], env=env, capture_output=True, text=True, timeout=60)
        helped = subprocess.run(["sh", script, "help"], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(bare.returncode, 1)
        self.assertEqual(bare.stderr.strip(), helped.stdout.splitlines()[0])
        for verb in ("verify", "exec <job>", "watchdog", "test"):
            self.assertIn(verb, bare.stderr)


class JobLaunchTest(unittest.TestCase):
    """sd:6456. launchd starts job-launch, which runs cron-jobs.sh as a child.

    REGRESSION. Under launchd Apple's /bin/bash passes its Full Disk Access
    only to Apple tools; Homebrew python under it was charged to itself and
    lost its grant on each upgrade. `install` builds the launcher once and
    never rebuilds it: a rebuild changes its code hash and drops its grant.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.fx.write_job("demo", 'JOB_SCHEDULE="manual"\nJOB_COMMAND="true"\n')
        self.plist = self.fx.home / "Library" / "LaunchAgents" / "local.system-tools.cron.demo.plist"
        self.launcher = self.fx.home / ".local" / "libexec" / "system-tools" / "job-launch"
        self.stubs = stub_bin(self.fx.tmp)
        self.launcher.unlink()
        self.cc_log = self.fx.tmp / "cc-calls"
        # A stub compiler: records its arguments and writes the -o file.
        (self.stubs / "cc").write_text(
            '#!/bin/sh\necho "$*" >> "$CC_LOG"\n'
            'while [ $# -gt 0 ]; do [ "$1" = -o ] && { printf x > "$2"; chmod +x "$2"; }; shift; done\n')
        (self.stubs / "cc").chmod(0o755)

    def install(self):
        env = {"PATH": self.fx.path(self.stubs), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "CRON_TEST_HELD": "0", "CRON_TEST_RUNS": "0",
               "CRON_TEST_BOOTSTRAP_COUNT": str(self.fx.tmp / "bootstrap-count"), "CC_LOG": str(self.cc_log)}
        return subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), "install", "demo"],
                              env=env, capture_output=True, text=True, timeout=60)

    def test_the_plist_starts_the_launcher_with_apple_bash_as_its_child(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = plistlib.loads(self.plist.read_bytes())["ProgramArguments"]
        self.assertEqual(args, [str(self.launcher), "/bin/bash",
                                str(self.fx.folder / "cron-jobs.sh"), "exec", "demo"])

    def test_install_builds_a_missing_launcher_and_names_the_grant(self):
        result = self.install()
        self.assertTrue(os.access(self.launcher, os.X_OK), result.stdout + result.stderr)
        self.assertIn(f"-o {self.launcher} {self.fx.folder / 'job-launch.c'}", self.cc_log.read_text())
        self.assertIn("grant it Full Disk Access", result.stdout)

    def test_install_never_rebuilds_a_launcher_that_exists(self):
        self.launcher.write_text("granted")
        self.launcher.chmod(0o755)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.cc_log.exists())
        self.assertEqual(self.launcher.read_text(), "granted")

    def test_a_failed_build_installs_nothing(self):
        (self.stubs / "cc").write_text("#!/bin/sh\nexit 1\n")
        result = self.install()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("cannot build", result.stderr)
        self.assertFalse(self.plist.exists())


class ManualScheduleTest(unittest.TestCase):
    """sd:4965. `JOB_SCHEDULE="manual"` installs a job that runs only when started.

    REGRESSION. The plist carries no StartCalendarInterval and RunAtLoad is
    false, so only `launchctl kickstart` (Management's Run now) starts it.
    `install`, `list` and `status` say "manual", and `watchdog` measures no
    cadence for it: a manual job has none, and its one-field schedule ended
    the sweep on an unbound `$3`. launchctl is the stub on PATH.
    """

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.destroy)
        self.fx.write_job("demo", 'JOB_SCHEDULE="manual"\nJOB_COMMAND="true"\n')
        self.plist = self.fx.home / "Library" / "LaunchAgents" / "local.system-tools.cron.demo.plist"

    def run_script(self, *args, env=None):
        base = {"PATH": self.fx.path(stub_bin(self.fx.tmp)), "HOME": str(self.fx.home),
                "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "CRON_TEST_HELD": "0", "CRON_TEST_RUNS": "0",
                "CRON_TEST_BOOTSTRAP_COUNT": str(self.fx.tmp / "bootstrap-count")}
        base.update(env or {})
        return subprocess.run(["sh", str(self.fx.folder / "cron-jobs.sh"), *args],
                              env=base, capture_output=True, text=True, timeout=60)

    def run_bounded(self, *args, seconds=20):
        """run_script in its own process group, killed whole past the
        bound: a looping subshell keeps the pipes open after its parent
        dies. Returns (None, ...) when the bound ran out."""
        env = {"PATH": self.fx.path(stub_bin(self.fx.tmp)), "HOME": str(self.fx.home),
               "SYSTEM_TOOLS_CONFIG": str(self.fx.config), "CRON_TEST_HELD": "0", "CRON_TEST_RUNS": "0",
               "CRON_TEST_BOOTSTRAP_COUNT": str(self.fx.tmp / "bootstrap-count")}
        proc = subprocess.Popen(["sh", str(self.fx.folder / "cron-jobs.sh"), *args], env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
        try:
            out, err = proc.communicate(timeout=seconds)
            return proc.returncode, out, err
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            out, err = proc.communicate()
            return None, out, err

    def test_install_writes_a_plist_with_no_calendar_and_no_run_at_load(self):
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("installed: demo  (schedule: manual, runs only when started", result.stdout)
        config = plistlib.loads(self.plist.read_bytes())
        self.assertNotIn("StartCalendarInterval", config)
        self.assertIs(config["RunAtLoad"], False)
        self.assertEqual(config["ProgramArguments"][-2:], ["exec", "demo"])

    def test_a_scheduled_job_keeps_its_calendar(self):
        self.fx.write_job("demo", 'JOB_SCHEDULE="5 3 * * *"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        config = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(config["StartCalendarInterval"], [{"Minute": 5, "Hour": 3}])

    def test_an_out_of_range_field_is_refused(self):
        """sd:10805: a number outside its field passed to the plist, which
        launchd never fires; each field, alone and in a list."""
        for cron in ("60 3 * * *", "5,60 3 * * *", "5 24 * * *",
                     "5 1,24 * * *", "5 3 0 * *", "5 3 1,0 * *",
                     "5 3 * 13 *", "5 3 * 1,13 *", "5 3 * * 8",
                     "5 3 * * 1,8", "5 3 * * x", "5 3 1,,2 * *"):
            with self.subTest(cron=cron):
                self.fx.write_job("demo", f'JOB_SCHEDULE="{cron}"\nJOB_COMMAND="true"\n')
                result = self.run_script("install", "demo")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn(f"JOB_SCHEDULE '{cron}'", result.stderr)
                self.assertFalse(self.plist.exists(), cron)

    def test_a_step_that_never_ends_the_field_is_refused(self):
        """sd:10772 review: `*/0` added 0 to the field each pass, so the
        render never ended, and `list`, install and promote readiness hung
        (an attended run has no bound). A step that is no whole number
        from 1, or text before the slash, is refused, and fast."""
        for cron in ("*/0 3 * * *", "5 */00 * * *", "*/x 3 * * *",
                     "*/ 3 * * *", "*/-1 3 * * *", "5/2 3 * * *",
                     "5 3 * * */0", "*/999999999999 3 * * *"):
            with self.subTest(cron=cron):
                self.fx.write_job("demo", f'JOB_SCHEDULE="{cron}"\nJOB_COMMAND="true"\n')
                for verb in (("list",), ("list", "demo"), ("install", "demo")):
                    rc, out, err = self.run_bounded(*verb)
                    self.assertIsNotNone(rc, f"{' '.join(verb)} hung on {cron!r}")
                    self.assertEqual(rc, 1, out + err)
                    self.assertIn(f"JOB_SCHEDULE '{cron}'", err)
                self.assertFalse(self.plist.exists(), cron)
        # The cross-product too: every field stepped by 1 is 3.7 million
        # entries, which the shell loop renders for hours.
        for cron in ("*/1 */1 */1 */1 */1", "*/1 */1 1,2 * *"):
            with self.subTest(cron=cron):
                self.fx.write_job("demo", f'JOB_SCHEDULE="{cron}"\nJOB_COMMAND="true"\n')
                rc, out, err = self.run_bounded("list", "demo")
                self.assertIsNotNone(rc, f"list hung on {cron!r}")
                self.assertEqual(rc, 1, out + err)
                self.assertIn(f"JOB_SCHEDULE '{cron}' names", err)
        self.fx.write_job("demo", 'JOB_SCHEDULE="*/1 */1 * * *"\nJOB_COMMAND="true"\n')
        rc, out, err = self.run_bounded("list", "demo")
        self.assertEqual(rc, 0, out + err)
        self.fx.write_job("demo", 'JOB_SCHEDULE="*/15 */6 * * */2"\nJOB_COMMAND="true"\n')
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        config = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(4 * 4 * 4, len(config["StartCalendarInterval"]))

    def test_every_edge_of_each_field_installs(self):
        """sd:10805: the range check keeps both ends, and weekday 7."""
        self.fx.write_job("demo", 'JOB_SCHEDULE="0,59 0,23 1,31 1,12 0,7"\nJOB_COMMAND="true"\n')
        result = self.run_script("install", "demo")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        config = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(32, len(config["StartCalendarInterval"]))

    def test_list_and_status_say_manual(self):
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        listed = self.run_script("list")
        self.assertRegex(listed.stdout, r"(?m)^demo\s+manual\s")
        # Installed and never started: launchd holds the label at `runs = 0`.
        status = self.run_script("status", "demo", env={"CRON_TEST_HELD": "1"})
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertIn("  schedule: manual; runs only when started (launchctl kickstart)", status.stdout)

    def test_watchdog_skips_a_manual_job(self):
        self.assertEqual(self.run_script("install", "demo").returncode, 0)
        then = time.time() - 30 * 86400
        os.utime(self.plist, (then, then))
        result = self.run_script("watchdog")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("manual  demo", result.stdout)
        self.assertNotIn("STALE", result.stdout)
        self.assertNotIn("SD_REPORT_ATTENTION", result.stdout)


if __name__ == "__main__":
    unittest.main()
