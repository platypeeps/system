"""The catalogue's JOB_COMMANDs read their environment when they run, not when loaded.

`cmd_exec` sources the job file (`load_job`) before it sources
`~/.config/shell/env.sh`, and under launchd the plist hands the run only
`HOME` and `PATH`. A `${VAR}` expanded inside a double-quoted JOB_COMMAND is
therefore read before env.sh has set it, and an operator's SD_PACK_ROOT there
never reached agent-meter or shadow-sync (sd:1238, 332d7ec72031). Escaped, the
expansion happens in the `bash -c` that runs the command, after env.sh.

Each example that names SD_PACK_ROOT is found on disk, not listed here, and
run through `cron-jobs.sh exec` the way launchd runs it, with SD_PACK_ROOT
set only in the fixture's env.sh.
"""

import fnmatch
import hashlib
import json
import os
import pathlib
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

from tests.test_cron_jobs import FOLDER, Fixture

import importlib.util
_spec = importlib.util.spec_from_file_location("sd_steps", FOLDER / "sd_steps.py")
sd_steps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sd_steps)

EXAMPLES = FOLDER / "examples"

# A pack interpreter, `sd` and `sd-ship` that only say they were the ones run.
RECORDER = '#!/bin/sh\nprintf "%s\\n" "$0" >> "$PACK_MARKER"\n'


class PackRootFromEnvShTest(unittest.TestCase):
    def test_every_pack_example_reads_sd_pack_root_from_env_sh(self):
        jobs = sorted(path for path in EXAMPLES.glob("*.job") if "SD_PACK_ROOT" in path.read_text())
        self.assertTrue(jobs, "no example names SD_PACK_ROOT; this test checks nothing")
        for job in jobs:
            with self.subTest(job=job.name):
                fx = Fixture()
                self.addCleanup(fx.destroy)
                pack = fx.tmp / "custom-pack"
                marker = fx.tmp / "pack-ran"
                for relative in (".venv/bin/python", "bin/sd", "bin/sd-ship", "dashboard/dashboard.sh"):
                    program = pack / relative
                    program.parent.mkdir(parents=True, exist_ok=True)
                    program.write_text(RECORDER)
                    program.chmod(0o755)
                # kiss-audit feeds this pack file to claude as its prompt,
                # the morning run its three.
                prompt = pack / "skills/sd-next/references/kiss-audit.md"
                prompt.parent.mkdir(parents=True, exist_ok=True)
                prompt.write_text("pack kiss audit, 'quoted' `x` $(no)\n")
                for name in MORNING_TEXTS:
                    (pack / "skills" / name).parent.mkdir(parents=True, exist_ok=True)
                    (pack / "skills" / name).write_text(f"custom pack {name}\n")
                (fx.home / "repos").mkdir()
                # The working folders the examples name beside the checkout.
                for sibling in ("local-agent-meter",):
                    (fx.tmp / sibling).mkdir(exist_ok=True)
                env_sh = fx.home / ".config" / "shell" / "env.sh"
                env_sh.parent.mkdir(parents=True)
                env_sh.write_text(f'export SD_PACK_ROOT="{pack}"\nexport PACK_MARKER="{marker}"\n')
                fx.write_job(job.stem, job.read_text())
                # The morning run fails a reply with no RESULT: line.
                said = {"FAKE_CLAUDE_SAY": "RESULT: filed 0, built 0, asked 0"} if job.stem == "morning-run" else None
                result = fx.exec_job(job.stem, said)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                ran = marker.read_text().splitlines() if marker.exists() else []
                if job.stem == "morning-run":
                    argv = pathlib.Path(f"{fx.claude_log}.argv").read_text()
                    for name in MORNING_TEXTS:
                        self.assertIn(f"custom pack {name}\n", argv)
                    self.assertEqual(ran, [])
                    continue
                if job.stem == "kiss-audit-weekly":
                    # It runs claude, not a pack program, on the pack's file.
                    argv = pathlib.Path(f"{fx.claude_log}.argv").read_text()
                    self.assertIn(prompt.read_text(), argv)
                    self.assertEqual(ran, [])
                    continue
                # build-dispatch probes the pack first, so it runs two (sd:11401).
                self.assertIn(len(ran), (1, 2) if job.stem == "build-dispatch" else (1,), ran)
                for line in ran:
                    self.assertTrue(pathlib.Path(line).is_relative_to(pack), ran)



class MachineHealthWithoutPackTest(unittest.TestCase):
    """sd:11271: every machine runs machine-health-hourly; one without the pack skips it."""

    def test_a_machine_without_the_pack_skips_and_exits_0(self):
        job = EXAMPLES / "machine-health-hourly.job"
        fx = Fixture()
        self.addCleanup(fx.destroy)
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{fx.tmp / "no pack"}"\n')
        fx.write_job(job.stem, job.read_text())
        result = fx.exec_job(job.stem)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("no sd pack", result.stdout + result.stderr)


class HostTailscaleIsolationTest(unittest.TestCase):
    """sd:13060 review: a job run from the fixture never reaches the
    machine's own tailscale, which sits on the PATH the fixture appends."""

    def test_the_machine_health_job_runs_the_fixture_tailscale(self):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        host = fx.tmp / "host-bin"
        host.mkdir()
        host_calls = fx.tmp / "host-calls"
        (host / "tailscale").write_text(
            f'#!/bin/sh\necho "$*" >> "{host_calls}"\necho "Tailscale is stopped."\nexit 1\n')
        (host / "tailscale").chmod(0o755)
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{fx.tmp / "no pack"}"\n')
        job = EXAMPLES / "machine-health-hourly.job"
        fx.write_job(job.stem, job.read_text())
        with mock.patch.dict(os.environ, {"PATH": f"{host}:{os.environ.get('PATH', '/usr/bin:/bin')}"}):
            result = fx.exec_job(job.stem)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(host_calls.exists(), host_calls.read_text() if host_calls.exists() else "")
        self.assertEqual(fx.tailscale_log.read_text(), "status\n")


class MachineHealthTailscaleTest(unittest.TestCase):
    """sd:13060: a stopped Tailscale is brought up before the job runs sd."""

    def run_job(self, status_out, status_rc, up_rc=0, hang=""):
        job = EXAMPLES / "machine-health-hourly.job"
        text = job.read_text()
        self.assertIn("st_step 20 ", text)
        fx = Fixture()
        self.addCleanup(fx.destroy)
        calls = fx.tmp / "calls"
        stubs = fx.tmp / "ts-bin"
        stubs.mkdir()
        tailscale = stubs / "tailscale"
        tailscale.write_text(
            "#!/bin/sh\n"
            f'echo "tailscale $*" >> "{calls}"\n'
            f'[ "$1" = "{hang}" ] && exec sleep 60\n'
            f'[ "$1" = status ] && {{ printf "%s\\n" "{status_out}"; exit {status_rc}; }}\n'
            f"exit {up_rc}\n")
        tailscale.chmod(0o755)
        pack = fx.tmp / "pack"
        sd = pack / "bin" / "sd"
        sd.parent.mkdir(parents=True)
        sd.write_text(f'#!/bin/sh\necho "sd $*" >> "{calls}"\n')
        sd.chmod(0o755)
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{pack}"\nexport PATH="{stubs}:$PATH"\n')
        # The hung call meets the real bound, shortened.
        fx.write_job(job.stem, text.replace("st_step 20 ", "st_step 3 ") if hang else text)
        result = fx.exec_job(job.stem)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return calls.read_text().splitlines(), result.stdout + result.stderr

    def test_a_stopped_tailscale_comes_up_before_sd(self):
        calls, out = self.run_job("Tailscale is stopped.", 1)
        self.assertEqual(calls, ["tailscale status", "tailscale up", "sd services list --record 3600"])
        self.assertIn("tailscale up (bound", out)

    def test_a_running_tailscale_is_left_alone(self):
        calls, _ = self.run_job("192.0.2.1  host  operator@  macOS  -", 0)
        self.assertEqual(calls, ["tailscale status", "sd services list --record 3600"])

    def test_a_hung_status_is_brought_up_before_sd(self):
        # sd:15242: after a cask upgrade `tailscale status` hung to its
        # bound, no `up` followed, and the machine stayed offline.
        calls, out = self.run_job("", 0, hang="status")
        self.assertIn("tailscale status exited 124", out)
        self.assertEqual(calls, ["tailscale status", "tailscale up", "sd services list --record 3600"])

    def test_a_status_that_fails_otherwise_is_left_alone(self):
        calls, _ = self.run_job("Logged out.", 1)
        self.assertEqual(calls, ["tailscale status", "sd services list --record 3600"])

    def test_a_failed_up_still_runs_sd(self):
        # NeedsLogin and the like: up fails, the report still goes out.
        calls, out = self.run_job("Tailscale is stopped.", 1, up_rc=1)
        self.assertIn("tailscale up failed", out)
        self.assertEqual(calls[-1], "sd services list --record 3600")


class LaneRunJobTest(unittest.TestCase):
    """The lane job is one file for every machine: `sd-ship lane run --hosted` (sd:3003).

    It names no checkout, so a repository moved to another lane host needs no
    new file, and it names no retired flag.
    """

    JOB = EXAMPLES / "lane-run.job"

    def command(self):
        return self.JOB.read_text().split("JOB_COMMAND=", 1)[1]

    def test_the_job_runs_hosted_lanes_and_names_no_checkout_or_retired_flag(self):
        text = self.command()
        self.assertTrue(text.rstrip().endswith('lane run --hosted"'), text)
        for retired in ("-C", "--satellite-only", "change-me"):
            self.assertNotIn(retired, text)

    def test_the_comments_name_the_own_job_for_a_long_lane(self):
        # pack sd:9332's hand-off was dropped; a long lane gets its own job (pack sd:9668).
        notes = self.JOB.read_text().split("JOB_SCHEDULE=", 1)[0]
        self.assertIn("pack sd:9668", notes)
        self.assertIn("lane-run-pack.job", notes)
        for stale in ("one after another", "logs `skipped`", "sd:9332", "hands off"):
            self.assertNotIn(stale, notes)

    def test_the_documented_hub_override_skips_the_pack_path(self):
        # sd:9670 review: an unescaped $SD_PACK_ROOT expanded before env.sh and ran `--skip ""`.
        line = next(text.lstrip("# ") for text in (EXAMPLES / "lane-run-pack.job").read_text().splitlines()
                    if text.lstrip("# ").startswith("JOB_COMMAND="))
        job = self.JOB.read_text().split("JOB_COMMAND=", 1)[0] + line + "\n"
        self.assertEqual(self.run_with_recorder("lane-run", job),
                         ["lane", "run", "--hosted", "--skip", "{pack}"])

    def test_the_pack_job_runs_only_the_pack_lane(self):
        job = EXAMPLES / "lane-run-pack.job"
        self.assertEqual(self.run_with_recorder(job.stem, job.read_text()),
                         ["-C", "{pack}", "lane", "run"])

    def test_the_job_runs_the_pack_sd_ship_with_exactly_those_words(self):
        self.assertEqual(self.run_with_recorder(self.JOB.stem, self.JOB.read_text()),
                         ["lane", "run", "--hosted"])

    def run_with_recorder(self, stem, text):
        """Run the job with a recording sd-ship; return its arguments, one each.

        The pack path holds a space and the recorder writes one line per
        argument, so a lost quote splits the path and fails (sd:9671).
        """
        fx = Fixture()
        self.addCleanup(fx.destroy)
        pack, marker = fx.tmp / "custom pack", fx.tmp / "pack-ran"
        ship = pack / "bin" / "sd-ship"
        ship.parent.mkdir(parents=True)
        ship.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$PACK_MARKER"\n')
        ship.chmod(0o755)
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{pack}"\nexport PACK_MARKER="{marker}"\n')
        fx.write_job(stem, text)
        result = fx.exec_job(stem)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return [arg.replace(str(pack), "{pack}") for arg in marker.read_text().splitlines()]


class PackFullNightlyJobTest(unittest.TestCase):
    """The pack's nightly full run, on the hub only (system sd:11355).

    `nightly-full-run.py` records its verdict in the git common dir of the
    clone it runs from, and the pack's lane gate narrows only behind a fresh
    pass there (pack sd:11313), so the job runs the script from the hub's
    pack clone, `SD_PACK_ROOT`, with that clone's interpreter.
    """

    JOB = EXAMPLES / "pack-full-nightly.job"

    def test_the_job_runs_the_pack_script_from_the_pack_clone(self):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        pack, marker = fx.tmp / "custom pack", fx.tmp / "pack-ran"
        python = pack / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$@" >> "$PACK_MARKER"\n')
        python.chmod(0o755)
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{pack}"\nexport PACK_MARKER="{marker}"\n')
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([arg.replace(str(pack), "{pack}") for arg in marker.read_text().splitlines()],
                         ["{pack}/.venv/bin/python", "{pack}/.github/scripts/nightly-full-run.py"])

    def test_the_job_runs_nightly_with_room_for_a_whole_gate_check(self):
        text = self.JOB.read_text()
        self.assertRegex(re.search(r'^JOB_SCHEDULE="([^"]+)"', text, re.M).group(1), r"^\d+ \d+ \* \* \*$")
        # The check gets 3600 s (GATE_CHECK_SECONDS) with its slot wait inside, plus fetch and grace.
        self.assertEqual(re.search(r'^JOB_TIMEOUT="([^"]+)"', text, re.M).group(1), "75m")


#: The pack the gate pins (`.sd-pack-rev`), which the hub runs once the pin lands.
PINNED_PACK = pathlib.Path(os.environ.get("SD_ACCEPTANCE_PACK")
                           or pathlib.Path(__file__).resolve().parents[2] / ".ci/pack")

# A pack `sd` that records its words; with SPAWN_PID set, it starts a sleeper
# through the pinned pack's own `build_run.spawn`, the call the tick makes for
# a supervisor, then outlives the job's limit. SPAWN_STALL seconds pass first,
# as a loaded gate delays the tick's start.
FAKE_DISPATCH = """#!{python}
import os, pathlib, sys, time
with open(os.environ["PACK_MARKER"], "a") as out:
    out.write(" ".join(sys.argv[1:]) + "\\n")
if os.environ.get("SPAWN_PID"):
    time.sleep(float(os.environ.get("SPAWN_STALL", "0")))
    sys.path.insert(0, {lib!r})
    from sd_db import build_run
    pid = build_run.spawn([sys.executable, "-c", "import time; time.sleep(60)"],
                          log=pathlib.Path(os.environ["SPAWN_PID"]).with_suffix(".log"))
    pathlib.Path(os.environ["SPAWN_PID"]).write_text(str(pid))
    time.sleep(30)
"""


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class BuildDispatchJobTest(unittest.TestCase):
    """The build-dispatch tick of each lane host: `sd builds dispatch` every two minutes (sd:6098).

    The tick spawns each supervisor in a session of its own, so the job's
    90 s limit and its lock must not reach one (design, Dispatcher).
    """

    JOB = EXAMPLES / "build-dispatch.job"

    def test_the_job_ticks_every_two_minutes_with_a_90_second_limit(self):
        text = self.JOB.read_text()
        self.assertEqual(re.search(r'^JOB_SCHEDULE="([^"]+)"', text, re.M).group(1), "*/2 * * * *")
        self.assertEqual(re.search(r'^JOB_TIMEOUT="([^"]+)"', text, re.M).group(1), "90s")

    # The job file before round 4 of sd:7932: the tick as the pack runs it,
    # with no guard of its own. A copy in a config folder can keep it.
    OLD_JOB = ('JOB_SCHEDULE="*/2 * * * *"\nJOB_TIMEOUT="90s"\n'
               'JOB_COMMAND="\\"\\${SD_PACK_ROOT:-\\$HOME/repos/platypeeps/sd-workflow}/bin/sd\\" '
               'assignments dispatch"\n')

    def run_job(self, job_text=None, satellite=None, **extra):
        """`satellite`: None is the hub (no hub.json); "new" or "old" a
        satellite whose pack holds the host-scoping commit or stops before
        it; "unreadable" one whose pack is no git checkout."""
        fx = self.fx = Fixture()
        self.addCleanup(fx.destroy)
        # The runner reads the guard from lib/ beside its folder.
        shutil.copytree(FOLDER.parent / "lib", fx.tmp / "lib", dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("tests", "__pycache__"))
        pack, self.marker = fx.tmp / "custom-pack", fx.tmp / "pack-ran"
        self.pack = pack
        sd = pack / "bin" / "sd"
        sd.parent.mkdir(parents=True)
        sd.write_text(FAKE_DISPATCH.format(python=sys.executable, lib=str(PINNED_PACK / "lib")))
        sd.chmod(0o755)
        # A report and a push each leave a line here.
        self.calls = fx.tmp / "report-and-push"
        recorder = f'#!/bin/sh\nprintf "%s\\n" "$0 $*" >> "{self.calls}"\n'
        report = fx.tmp / "sd-report"
        notify = fx.tmp / "local-notify" / "notify.sh"
        notify.parent.mkdir()
        for program in (report, notify):
            program.write_text(recorder)
            program.chmod(0o755)
        extra.setdefault("SD_REPORT_BIN", str(report))
        lines = [f'export SD_PACK_ROOT="{pack}"', f'export PACK_MARKER="{self.marker}"']
        if satellite is not None:
            hub_json = fx.home / ".config" / "sd" / "hub.json"
            hub_json.parent.mkdir(parents=True)
            hub_json.write_text('{"hub": "hub.example.test", "port": 8769}\n')
        if satellite in ("new", "old"):
            self.git("init", "-q")
            self.git("commit", "-q", "--allow-empty", "-m", "before host scoping")
            self.git("commit", "-q", "--allow-empty", "-m", "host scoping")
            self.scoped = self.git("rev-parse", "HEAD")
            # The runner's own environment, as SD_DISPATCH_PACK_MIN is a
            # test value no env.sh sets.
            extra["SD_DISPATCH_PACK_MIN"] = self.scoped
            if satellite == "old":
                self.git("checkout", "-q", "--detach", "HEAD~1")
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text("".join(f"{line}\n" for line in lines))
        fx.write_job(self.JOB.stem, job_text or self.JOB.read_text())
        self.extra = extra
        return fx.exec_job(self.JOB.stem, extra_env=extra)

    def git(self, *args):
        # No GIT_* variable, no global or system config and no XDG ignore or
        # attributes: the operator's hooksPath or signing cannot reach the
        # fixture (system sd:7972, sd:7991). The keys match GIT_ISOLATION in
        # local-machine-setup/tests/fixture_config.py.
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_COUNT="2",
                   GIT_CONFIG_KEY_0="core.excludesFile", GIT_CONFIG_VALUE_0=os.devnull,
                   GIT_CONFIG_KEY_1="core.attributesFile", GIT_CONFIG_VALUE_1=os.devnull)
        return subprocess.run(["git", "-C", str(self.pack), "-c", "user.name=fixture",
                               "-c", "user.email=fixture@example.test", *args],
                              check=True, capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL).stdout.strip()

    def ran(self):
        return self.marker.read_text().splitlines() if self.marker.exists() else []

    def assert_skipped(self, result, why):
        """One skipped line, exit 0, and no failure: no failures.log line,
        no report, no push (round 5 of sd:7932)."""
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.ran(), [])
        skipped = [line for line in result.stderr.splitlines() if "skipped:" in line]
        self.assertEqual(len(skipped), 1, result.stderr)
        self.assertIn(f"skipped: the pack at {self.pack} {why}", skipped[0])
        self.assertIn("(pack sd:7933); this tick dispatches nothing", skipped[0])
        self.assertNotIn("FAILED", result.stdout + result.stderr)
        self.assertFalse((self.fx.logs / "failures.log").exists())
        self.assertFalse(self.calls.exists(), self.calls.exists() and self.calls.read_text())

    def test_the_job_runs_the_pack_sd_with_exactly_those_words(self):
        """The hub: no hub.json, so the guard passes with no pack read."""
        result = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.marker.read_text().splitlines(), ["builds dispatch"])

    def test_the_job_is_the_tick_alone(self):
        """The guard is the runner's, so no job file needs one."""
        command = re.search(r'^JOB_COMMAND="(.*)"$', self.JOB.read_text(), re.M).group(1)
        self.assertEqual(command, r'\"\${SD_PACK_ROOT:-\$HOME/repos/platypeeps/sd-workflow}/bin/sd\" '
                                  r'builds dispatch')

    def test_the_pack_fixture_ignores_a_hostile_global_git_config(self):
        """A global hook that exits 1 and a failing signer must not reach it (system sd:7972)."""
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        hook_ran = tmp / "hook-ran"
        (tmp / "hooks").mkdir()
        for name in ("pre-commit", "commit-msg"):
            hook = tmp / "hooks" / name
            hook.write_text(f"#!/bin/sh\necho {name} >> '{hook_ran}'\nexit 1\n")
            hook.chmod(0o755)
        config = tmp / "hostile.gitconfig"
        config.write_text(f"[core]\n\thooksPath = {tmp / 'hooks'}\n[commit]\n\tgpgsign = true\n"
                          "[gpg]\n\tprogram = /usr/bin/false\n")
        operator_repo = tmp / "operator-repo.git"
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(config), "GIT_DIR": str(operator_repo)}):
            result = self.run_job(satellite="new")
        self.assertFalse(operator_repo.exists(), "a fixture git call reached the inherited GIT_DIR")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.ran(), ["builds dispatch"])
        self.assertFalse(hook_ran.exists(), "the operator's hook ran")

    def test_a_satellite_on_a_scoped_pack_dispatches(self):
        result = self.run_job(satellite="new")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.ran(), ["builds dispatch"])

    def test_the_hub_on_a_pack_git_cannot_read_dispatches(self):
        """The hub's lanes are its own: no hub.json, no pack check."""
        result = self.run_job(self.OLD_JOB)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.ran(), ["assignments dispatch"])
        self.assertNotIn("skipped:", result.stderr)

    def test_a_tick_on_an_old_pack_skips_and_fails_nothing(self):
        """The new job file: a pack with no host scoping (pack sd:7933)."""
        result = self.run_job(satellite="old")
        self.assert_skipped(result, f"does not hold {self.scoped}")

    def test_an_old_job_file_on_an_old_pack_skips_too(self):
        """A config folder's copy from before the runner's guard."""
        result = self.run_job(self.OLD_JOB, satellite="old")
        self.assert_skipped(result, f"does not hold {self.scoped}")

    def test_a_pack_moved_back_after_a_tick_skips_the_next(self):
        """Follow or a rollback moves the pack after the install."""
        first = self.run_job(self.OLD_JOB, satellite="new")
        self.assertEqual(self.ran(), ["assignments dispatch"], first.stdout + first.stderr)
        self.git("checkout", "-q", "--detach", "HEAD~1")
        self.marker.unlink()
        self.calls.unlink()  # the first tick's report
        self.assert_skipped(self.fx.exec_job(self.JOB.stem, extra_env=self.extra),
                            f"does not hold {self.scoped}")

    def test_a_tick_on_an_unreadable_pack_skips_and_fails_nothing(self):
        result = self.run_job(self.OLD_JOB, satellite="unreadable")
        self.assert_skipped(result, "does not hold")
        self.assertIn("or git could not read it", result.stderr)

    def test_the_pinned_pack_has_the_dispatch_verb_and_its_supervise_flag(self):
        """The job's own verb runs on the pinned pack, not only on a later one.

        The tick spawns its supervisors as `dispatch --supervise RUN` (pack #1669).
        """
        command = re.search(r'^JOB_COMMAND="(.*)"$', self.JOB.read_text(), re.M).group(1)
        verb = command.split(r'/bin/sd\" ', 1)[1].split()
        sd = [sys.executable, str(PINNED_PACK / "bin" / "sd")]
        result = subprocess.run([*sd, *verb, "--help"],
                                capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, f"{PINNED_PACK}: {result.stdout}{result.stderr}")
        self.assertIn("--supervise", result.stdout)

    def test_a_spawned_supervisor_outlives_the_limit_and_holds_no_lock(self):
        """A tick killed at its limit leaves its supervisor running, and the next slot runs.

        The limit here is 10 s, not 90 s. A supervisor left in the job's process
        group would die with the TERM; one that kept fd 8 open would hold the
        job's flock, and every later slot would log `skipped`. The fake stalls
        3 s before it spawns, as a loaded gate delays Python's start and the
        sd_db import: a 2 s limit killed the tick before the spawn (sd:6742).
        """
        pid_file = pathlib.Path(tempfile.mkdtemp(prefix="build-dispatch.")) / "supervisor.pid"
        self.addCleanup(shutil.rmtree, pid_file.parent, ignore_errors=True)
        # ponytail: a wall-clock limit; a load that delays the spawn 10 s still fails it.
        text = self.JOB.read_text().replace('JOB_TIMEOUT="90s"', 'JOB_TIMEOUT="10s"')
        self.assertNotEqual(text, self.JOB.read_text())
        result = self.run_job(text, SPAWN_PID=str(pid_file), SPAWN_STALL="3")
        self.assertTrue(pid_file.exists(), result.stdout + result.stderr)
        pid = int(pid_file.read_text())
        self.addCleanup(lambda: alive(pid) and os.kill(pid, signal.SIGKILL))
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertTrue(alive(pid), "the supervisor died with the tick")
        again = self.fx.exec_job(self.JOB.stem)
        log = (self.fx.logs / f"{self.JOB.stem}.log").read_text()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertNotIn("skipped", log)
        self.assertEqual(self.marker.read_text().splitlines(), ["builds dispatch"] * 2)

# A scan-for-secrets.sh that exits with SCAN_RC for `critical`, and records
# each call; `mask` exits 0, so only the record shows it ran.
FAKE_SCAN = """#!/bin/sh
printf '%s\\n' "$1" >> "$SCAN_MARKER"
case $1 in
  mask) exit 0 ;;
  critical) exit "${SCAN_RC:-0}" ;;
esac
exit 64
"""


class SecretScanWeeklyTest(unittest.TestCase):
    """The weekly job scans and pages; it never masks (sd:1254). An
    unattended in-place rewrite can lose a line a session appends between
    the last check and the truncate, so masking stays a step the operator
    runs by hand. The job's exit code is the scan's: 2 pages."""

    def run_job(self, scan_rc):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        scan = fx.tmp / "local-scan-for-secrets" / "scan-for-secrets.sh"
        scan.parent.mkdir()
        scan.write_text(FAKE_SCAN)
        marker = fx.tmp / "scan-calls"
        job = EXAMPLES / "secret-scan-weekly.job"
        fx.write_job(job.stem, job.read_text())
        result = fx.exec_job(job.stem, extra_env={"SCAN_MARKER": str(marker), "SCAN_RC": str(scan_rc)})
        return result, marker.read_text().splitlines() if marker.exists() else []

    def test_the_job_never_masks(self):
        self.assertNotIn("mask", (EXAMPLES / "secret-scan-weekly.job").read_text().split("JOB_COMMAND=", 1)[1])
        result, calls = self.run_job(0)
        self.assertEqual(calls, ["critical"], result.stdout + result.stderr)

    def test_the_exit_code_is_the_scans(self):
        for scan_rc in (0, 2):
            with self.subTest(scan=scan_rc):
                result, _ = self.run_job(scan_rc)
                self.assertEqual(result.returncode, scan_rc, result.stdout + result.stderr)

def fixed_week(fx):
    """Pin the hourly copy's 7-day cutoff at 2025-12-25: a `date` stub that
    answers that one question and hands every other call to the real date."""
    stub = fx.quiet / "date"
    stub.write_text('#!/bin/sh\ncase "$*" in *-v-7d*|*"7 days ago"*) echo 2025-12-25; exit 0 ;; esac\n'
                    'exec /bin/date "$@"\n')
    stub.chmod(0o755)


# A stand-in for sd db, the interpreter that runs offsite-verify, and
# mirror-sync.sh: each records its call and exits with its own code.
RECORD = '#!/bin/sh\nprintf "%s %s\\n" "{name}" "$*" >> "$CHAIN_MARKER"\nexit "${{{rc}:-0}}"\n'
# MIRROR_SLEEP holds the copy the way the share did under nas-full-copy (sd:4912).
# A staged copy names its pair in MIRROR_SYNC_PAIRS, and the record shows it;
# one that exits 0 copied the pair, as the job marks only what is there (sd:16821).
MIRROR_RECORD = ('#!/bin/sh\nprintf "mirror %s %s %s\\n" "${MIRROR_SYNC_PAIRS:-$MIRROR_SYNC_CONF}" "$MIRROR_SYNC_ADDITIVE" "$*"'
                 ' >> "$CHAIN_MARKER"\n[ -z "$MIRROR_SLEEP" ] || sleep "$MIRROR_SLEEP"\n[ "${MIRROR_RC:-0}" = 0 ] || exit "$MIRROR_RC"\n'
                 '[ -z "$MIRROR_SYNC_PAIRS" ] || cp -R "${MIRROR_SYNC_PAIRS%%|*}/." "${MIRROR_SYNC_PAIRS#*|}/"\n')


def run_of(name):
    """A synthetic run id for the snapshot `name`, 32 hex digits as sd-db writes."""
    return hashlib.md5(name.encode(), usedforsecurity=False).hexdigest()


def write_snapshot(folder):
    """A whole snapshot in `folder`, named for it: the database and the manifest that lists it."""
    folder.mkdir(parents=True)
    (folder / "sd.db").write_text(folder.name + "\n")
    (folder / "backup-manifest.json").write_text(json.dumps({
        "format": "sd-db-backup", "version": 1, "counts": {"state": 1},
        "run_id": run_of(folder.name), "database": "sd.db",
        "entries": {"sd.db": hashlib.sha256((folder / "sd.db").read_bytes()).hexdigest()}}) + "\n")


class HourlyBackupJobTest(unittest.TestCase):
    """The hourly snapshot, then its copy to the NAS and the NAS prune, in one job (sd:4009, sd:4011).

    The copy runs only after a snapshot that succeeded and a preflight that
    proved the NAS folder is on the share; the prune only after the copy. A
    separate schedule would not order them: launchd runs missed jobs together at wake.
    """

    JOB = EXAMPLES / "sd-db-backup-hourly.job"
    #: A placeholder the operator replaces.
    NAS = "/Volumes/change-me-nas-share/Backup/sd-backups-hourly"

    def run_job(self, job_text=None, **codes):
        fx = self.fx = Fixture()
        self.addCleanup(fx.destroy)
        fixed_week(fx)
        # PRUNE_SLEEP holds the prune the way a slow share did (sd:4690).
        sd_db = RECORD.format(name="sd", rc="SNAPSHOT_RC").replace(
            "exit", 'case "$*" in *--prune-only*) [ -z "$PRUNE_SLEEP" ] || sleep "$PRUNE_SLEEP" ;; esac\nexit', 1)
        programs = {
            fx.home / "repos/platypeeps/sd-workflow/bin/sd": sd_db,
            fx.tmp / "python": RECORD.format(name="python", rc="PREFLIGHT_RC"),
            fx.tmp / "local-mirror-sync/mirror-sync.sh": MIRROR_RECORD,
        }
        for path, text in programs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            path.chmod(0o755)
        marker = fx.tmp / "chain-calls"
        # A local root with one snapshot and a NAS folder, both in the
        # fixture: the staged copy writes beside the NAS folder (sd:11061).
        self.backups, self.nas = fx.tmp / "backups", fx.tmp / "nas"
        getattr(self, "prepare", lambda fx: self.snapshot(self.backups, "2026-01-01.1"))(fx)
        env = {"CHAIN_MARKER": str(marker), "SD_DB_PYTHON": str(fx.tmp / "python"),
               "SD_DB_BACKUP_HOURLY_DESTINATION": str(self.backups),
               "SD_DB_BACKUP_HOURLY_NAS_FOLDER": str(self.nas), **codes}
        fx.write_job(self.JOB.stem, job_text or self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem, extra_env=env)
        return result, marker.read_text().splitlines() if marker.exists() else []

    def test_a_slow_share_ends_the_prune_at_its_own_bound(self):
        """REGRESSION (sd:4690). The prune reads the NAS share; at 01:50 a slow
        share held it until the job's 20-minute limit failed the whole run,
        and the log did not say which step hung. The prune now runs under
        st_step with a 300 s bound; the run shrinks it to 2 s."""
        text = self.JOB.read_text()
        self.assertIn('st_step 300 \\"$HOME/repos/platypeeps/sd-workflow/bin/sd\\" db backup --prune-only', text)
        started = time.monotonic()
        result, calls = self.run_job(text.replace("st_step 300 ", "st_step 2 "), PRUNE_SLEEP="20")
        self.assertLess(time.monotonic() - started, 15, result.stdout + result.stderr)
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertEqual([call.split()[0] for call in calls], ["sd", "python", "mirror", "sd"])
        log = result.stdout + result.stderr + "".join(p.read_text() for p in (self.fx.logs).glob("*.log"))
        self.assertIn("timed out after 2s: ", log)

    def test_a_slow_share_ends_the_copy_at_its_own_bound(self):
        """REGRESSION (sd:4912). At 23:50 on 2026-10-15 the NAS copy held the
        run until the job's limit, and the log named no step. The copy now
        runs under st_step with a 2700 s bound; the run shrinks it to 2 s.
        Nothing is pruned after a copy that did not finish."""
        text = self.JOB.read_text()
        self.assertIn('st_step 2700 sh \\"$ROOT/../local-mirror-sync/sd-backup-publish.sh\\" hourly ', text)
        started = time.monotonic()
        result, calls = self.run_job(text.replace("st_step 2700 ", "st_step 2 "), MIRROR_SLEEP="20")
        self.assertLess(time.monotonic() - started, 15, result.stdout + result.stderr)
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr)
        self.assertEqual([call.split()[0] for call in calls], ["sd", "python", "mirror"])
        log = result.stdout + result.stderr + "".join(p.read_text() for p in (self.fx.logs).glob("*.log"))
        self.assertIn("timed out after 2s: sh ", log)
        self.assertIn("sd-backup-publish.sh hourly ", log)

    def test_the_bounded_steps_end_inside_the_job_limit(self):
        """sd:4912: each bounded step ends before JOB_TIMEOUT, with five
        minutes left for the snapshot and the preflight, so a stuck step is
        named by its own bound and not by the job's limit. The longest run
        before this, at 02:50 on 2026-10-17, spent 2442 s before its prune."""
        text = self.JOB.read_text()
        limit = re.search(r'^JOB_TIMEOUT="(\d+)m"$', text, re.M)
        self.assertTrue(limit, "JOB_TIMEOUT is not in minutes")
        bounds = [int(n) for n in re.findall(r"st_step (\d+) ", text)]
        self.assertEqual(len(bounds), 2, bounds)
        self.assertLessEqual(sum(bounds) + 300, int(limit.group(1)) * 60, (bounds, limit.group(0)))
        self.assertLess(int(limit.group(1)), 60, "a run must free its lock before the next hourly slot")

    def test_the_snapshot_then_the_preflight_then_the_additive_copy_then_the_prune(self):
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 4, calls)
        self.assertEqual(calls[0], f"sd db backup --destination {self.backups} --keep 24 --no-row-prune")
        self.assertTrue(calls[1].startswith("python "), calls)
        self.assertTrue(calls[1].endswith(f"offsite-verify.py --preflight-only --destination {self.nas}"), calls)
        # The newest snapshot is staged, then moved to its name (sd:11061);
        # no pass walks the whole root (sd:13184).
        self.assertEqual(calls[2], f"mirror {self.backups}/2026-01-01.1|{self.nas}/.incoming/2026-01-01.1 1 sync")
        self.assertEqual(calls[3], f"sd db backup --prune-only --destination {self.nas} --keep-days 7 --prune-unmanifested")
        self.assertTrue((self.nas / "2026-01-01.1").is_dir(), calls)
        self.assertEqual(self.proven(), ["2026-01-01.1"])

    def snapshot(self, root, name, proven=False):
        """A snapshot folder; `proven` adds the NAS marker of a whole copy."""
        write_snapshot(root / name)
        if proven:
            (root / ".whole").mkdir(exist_ok=True)
            (root / ".whole" / f"{name}@{run_of(name)}").write_text("")

    def stage(self, name):
        return f"mirror {self.backups}/{name}|{self.nas}/.incoming/{name} 1 sync"

    def nas_dated(self):
        return sorted(p.name for p in self.nas.iterdir() if p.name[0].isdigit())

    def proven(self):
        """The names marked whole, each marker holding its snapshot's run (sd:16743)."""
        marks = sorted(p.name.partition("@")[::2] for p in (self.nas / ".whole").iterdir())
        self.assertEqual([run for _, run in marks], [run_of(name) for name, _ in marks])
        return [name for name, _ in marks]

    def test_old_snapshots_the_nas_holds_or_pruned_are_not_copied_again(self):
        """REGRESSION (sd:13184). Each hour walked every local snapshot
        onto the share, and the share timed out on old ones. A snapshot
        the NAS holds proven whole is not copied, and one named 7 days
        back or more is not either: the NAS prune deleted it."""
        def nas_holds(fx):
            for name in ("2025-12-20.1", "2025-12-25.1", "2026-01-01.1"):
                self.snapshot(fx.tmp / "backups", name)
            self.snapshot(fx.tmp / "nas", "2026-01-01.1", proven=True)
        self.prepare = nas_holds
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([call.split()[0] for call in calls], ["sd", "python", "sd"])
        self.assertEqual(self.nas_dated(), ["2026-01-01.1"])

    def test_snapshots_a_stopped_hour_missed_are_copied_newest_first(self):
        """sd:13184: each local snapshot the NAS lacks goes through
        .incoming, newest first, so a stop leaves the newest whole. A
        folder with no manifest, such as a name promote holds, is not one."""
        def behind(fx):
            for name in ("2026-01-01.1", "2026-01-01.2", "2026-01-01.10"):
                self.snapshot(fx.tmp / "backups", name)
            (fx.tmp / "backups" / "2026-01-01.3").mkdir()
            self.snapshot(fx.tmp / "nas", "2026-01-01.1", proven=True)
        self.prepare = behind
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[2:4], [self.stage("2026-01-01.10"), self.stage("2026-01-01.2")])
        self.assertEqual(len(calls), 5, calls)
        self.assertEqual(self.nas_dated(), ["2026-01-01.1", "2026-01-01.10", "2026-01-01.2"])
        self.assertEqual(self.proven(), ["2026-01-01.1", "2026-01-01.10", "2026-01-01.2"])

    def test_a_gap_and_a_stopped_stage_below_the_newest_are_finished(self):
        """sd:13184 review: a stopped run published the newest and left an
        older snapshot staged in .incoming, or not copied at all. A NAS
        cutoff at its newest name never came back for either."""
        def gaps(fx):
            for name in ("2026-01-01.1", "2026-01-01.2", "2026-01-01.3", "2026-01-01.4"):
                self.snapshot(fx.tmp / "backups", name)
            for name in ("2026-01-01.1", "2026-01-01.4"):
                self.snapshot(fx.tmp / "nas", name, proven=True)
            (fx.tmp / "nas" / ".incoming" / "2026-01-01.3").mkdir(parents=True)
        self.prepare = gaps
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[2:4], [self.stage("2026-01-01.3"), self.stage("2026-01-01.2")])
        self.assertEqual(len(calls), 5, calls)
        self.assertEqual(self.nas_dated(), [f"2026-01-01.{i}" for i in range(1, 5)])
        self.assertEqual(list((self.nas / ".incoming").iterdir()), [])

    def test_a_nas_folder_with_only_its_newest_gets_the_older_ones(self):
        """sd:13184 round 3: a cutoff at the NAS folder's oldest name stood
        in for the 7-day prune. A new NAS folder whose first run stopped
        after the newest never got the rest."""
        def sparse(fx):
            for name in ("2025-12-26.1", "2026-01-01.1", "2026-01-01.2"):
                self.snapshot(fx.tmp / "backups", name)
            self.snapshot(fx.tmp / "nas", "2026-01-01.2", proven=True)
        self.prepare = sparse
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[2:4], [self.stage("2026-01-01.1"), self.stage("2025-12-26.1")])
        self.assertEqual(self.nas_dated(), ["2025-12-26.1", "2026-01-01.1", "2026-01-01.2"])

    def place(self, name):
        return f"mirror {self.backups}/{name}|{self.nas}/{name} 1 sync"

    def test_a_manifest_alone_proves_no_whole_nas_snapshot(self):
        """sd:13184 round 3: rsync can stop after the manifest and before
        sd.db, so a dated NAS folder with its manifest proved nothing and
        was skipped for ever. A dated folder this job did not mark is
        completed where it stands, then marked."""
        def unproven(fx):
            self.snapshot(fx.tmp / "backups", "2026-01-01.1")
            self.snapshot(fx.tmp / "nas", "2026-01-01.1")
        self.prepare = unproven
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[2], self.place("2026-01-01.1"))
        self.assertEqual(self.nas_dated(), ["2026-01-01.1"])
        self.assertEqual(self.proven(), ["2026-01-01.1"])

    def test_a_stopped_check_never_hides_a_dated_nas_copy(self):
        """sd:13184 round 4: the first run after the change finds valid
        NAS copies with no marker. Moving one to .incoming to check it hid
        it from restore for good when the run stopped and the local
        snapshot rotated out. An unmarked copy keeps its dated name: a
        stop leaves it there, unmarked, and the next run checks it again."""
        def upgrade(fx):
            self.snapshot(fx.tmp / "backups", "2026-01-01.1")
            self.snapshot(fx.tmp / "nas", "2026-01-01.1")
        self.prepare = upgrade
        result, calls = self.run_job(MIRROR_RC="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.nas_dated(), ["2026-01-01.1"])
        self.assertTrue((self.nas / "2026-01-01.1" / "backup-manifest.json").is_file())
        self.assertEqual(list((self.nas / ".incoming").iterdir()), [])
        self.assertEqual(self.proven(), [])

    def test_a_repair_that_stops_is_not_skipped_by_the_next_run(self):
        """sd:13184 round 3: a stopped repair left a partial folder under
        its dated name, and later runs skipped it. With no marker it is
        never skipped: the next run completes it and marks it."""
        def partial(fx):
            for name in ("2026-01-01.1", "2026-01-01.2"):
                self.snapshot(fx.tmp / "backups", name)
            self.snapshot(fx.tmp / "nas", "2026-01-01.1", proven=True)
            (fx.tmp / "nas" / "2026-01-01.2").mkdir()
        self.prepare = partial
        result, calls = self.run_job(MIRROR_RC="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(calls[2:], [self.place("2026-01-01.2")])
        self.assertEqual(self.proven(), ["2026-01-01.1"])
        # The next hour, on the NAS state the stopped run left.
        left = self.nas

        def again(fx):
            for name in ("2026-01-01.1", "2026-01-01.2"):
                self.snapshot(fx.tmp / "backups", name)
            shutil.copytree(left, fx.tmp / "nas")
        self.prepare = again
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[2], self.place("2026-01-01.2"))
        self.assertEqual(self.proven(), ["2026-01-01.1", "2026-01-01.2"])

    def test_an_unmarked_dated_copy_beside_a_stage_is_completed_in_place(self):
        # sd:13184 round 4: the dated copy is completed from the local
        # snapshot; the stage of its name stays, as the job deletes none.
        def both(fx):
            self.snapshot(fx.tmp / "backups", "2026-01-01.1")
            self.snapshot(fx.tmp / "nas", "2026-01-01.1")
            (fx.tmp / "nas" / ".incoming" / "2026-01-01.1").mkdir(parents=True)
        self.prepare = both
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[2], self.place("2026-01-01.1"))
        self.assertTrue((self.nas / ".incoming" / "2026-01-01.1").is_dir())
        self.assertEqual(self.proven(), ["2026-01-01.1"])

    def test_a_nas_name_that_holds_another_run_fails_and_prunes_nothing(self):
        """REGRESSION (sd:16743): the marker of a NAS folder named no run,
        so a folder of another run passed for this hour's copy."""
        def collided(fx):
            self.snapshot(fx.tmp / "backups", "2026-01-01.1")
            self.snapshot(fx.tmp / "nas", "2026-01-01.1")
            (fx.tmp / "nas/2026-01-01.1/backup-manifest.json").write_text(json.dumps({"run_id": run_of("other")}))
            (fx.tmp / "nas/.whole").mkdir()
            (fx.tmp / "nas/.whole/2026-01-01.1").write_text("")
        self.prepare = collided
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual([call.split()[0] for call in calls], ["sd", "python"])
        log = result.stdout + result.stderr + "".join(p.read_text() for p in (self.fx.logs).glob("*.log"))
        self.assertIn(f"holds run {run_of('other')}, not {run_of('2026-01-01.1')}", log)
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: NAS copy", log)

    def test_a_marker_whose_snapshot_the_prune_deleted_goes(self):
        # sd:13184 round 3: markers are the job's own files; one whose dated
        # folder is gone is removed, so the folder of markers stays small.
        def pruned(fx):
            self.snapshot(fx.tmp / "backups", "2026-01-01.1")
            self.snapshot(fx.tmp / "nas", "2026-01-01.1", proven=True)
            (fx.tmp / "nas" / ".whole" / "2025-12-01.1").write_text("")
        self.prepare = pruned
        result, calls = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.proven(), ["2026-01-01.1"])

    def test_the_job_names_the_default_root_and_nas_placeholder(self):
        text = self.JOB.read_text()
        self.assertIn('${SD_DB_BACKUP_HOURLY_DESTINATION:-/Volumes/change-me-backup-disk/Backup Local/sd-backups}', text)
        self.assertIn(f'SD_DB_BACKUP_HOURLY_NAS_FOLDER-{self.NAS}}}', text)

    def test_a_failed_copy_prunes_nothing(self):
        result, calls = self.run_job(MIRROR_RC="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual([call.split()[0] for call in calls], ["sd", "python", "mirror"])
        self.assertFalse((self.nas / "2026-01-01.1").exists(), calls)

    def test_a_failed_snapshot_copies_nothing(self):
        result, calls = self.run_job(SNAPSHOT_RC="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual([call.split()[0] for call in calls], ["sd"])

    def test_a_failed_preflight_copies_nothing(self):
        result, calls = self.run_job(PREFLIGHT_RC="1")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual([call.split()[0] for call in calls], ["sd", "python"])

    def test_a_running_nas_full_copy_skips_the_nas_copy(self):
        """REGRESSION (sd:12009). On 2026-12-03 the hub's first run of this
        example started at 03:48 while nas-full-copy (from 23:00) held the
        share, and its NAS copy ran into the 2700 s bound. While
        nas-full-copy's lock names a live pid, the snapshot is taken, the
        NAS copy and prune are skipped, and the run passes."""
        state = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state)
        lock = state / "system/mirror-sync/nas-full-copy/lock"
        lock.mkdir(parents=True)
        (lock / "pid").write_text(str(os.getpid()))
        result, calls = self.run_job(XDG_STATE_HOME=str(state))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([call.split()[0] for call in calls], ["sd"])
        log = result.stdout + result.stderr + "".join(p.read_text() for p in (self.fx.logs).glob("*.log"))
        self.assertIn("NAS copy skipped: nas-full-copy is writing to the share", log)

    def test_a_dead_nas_full_copy_lock_still_copies(self):
        state = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state)
        lock = state / "system/mirror-sync/nas-full-copy/lock"
        lock.mkdir(parents=True)
        (lock / "pid").write_text("999999")
        result, calls = self.run_job(XDG_STATE_HOME=str(state))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 4, calls)

    def test_a_named_destination_still_copies_to_the_nas(self):
        # A promoted satellite names its own local root (design, "Bulk storage
        # and paths"); its hourly copy is the recovery point all the same.
        result, calls = self.run_job(SD_DB_BACKUP_HOURLY_DESTINATION="/tmp/somewhere")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls[0], "sd db backup --destination /tmp/somewhere --keep 24 --no-row-prune")
        self.assertEqual(calls[2:], [f"sd db backup --prune-only --destination {self.nas} --keep-days 7 --prune-unmanifested"])

    def test_an_empty_nas_folder_takes_the_snapshot_only(self):
        # A one-off or a test switches the copy off by name, not by moving the root.
        # With no destination named, the default root and its mount check.
        result, calls = self.run_job(SD_DB_BACKUP_HOURLY_NAS_FOLDER="", SD_DB_BACKUP_HOURLY_DESTINATION="")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, ["sd db backup --destination /Volumes/change-me-backup-disk/Backup Local/sd-backups"
                                 " --require-mount /Volumes/change-me-backup-disk --keep 24 --no-row-prune"])


class ReportRefusalWordsTest(unittest.TestCase):
    def test_the_pinned_pack_refuses_in_the_words_the_runner_reads(self):
        """`sd reports ingest` exits 1 for its refusal and for a hub that
        is down, so the runner reads the refusal's words before it drops
        a queued run (sd:15853). A pack that changes them leaves every
        such record in its queue again: this fails first."""
        words = "this report identity already has different evidence"
        self.assertIn(words, (FOLDER / "cron-jobs.sh").read_text())
        self.assertIn(words, (PINNED_PACK / "lib" / "sd_db" / "reporting.py").read_text())


#: The pack texts the morning run feeds to claude, under the pack's skills/.
MORNING_TEXTS = ("sd-next/references/triage.md", "sd-next/references/health.md",
                 "_shared/references/decide-ask-record.md")


#: The secret files no unattended run's file tool may read (sd:15853): with
#: --restricted the operator's own Read deny rules are gone, so each job
#: that starts claude carries them.
SECRET_DENIES = ["Read(//**/.env)", "Read(//**/.env.*)", "Read(//**/*.env)", "Read(//**/.envrc)",
                 "Read(//**/secrets/**)", "Read(//**/*.key)",
                 "Read(//**/*-key.pem)", "Read(//**/*.p12)", "Read(//**/*.pfx)", "Read(//**/id_rsa)",
                 "Read(//**/id_ecdsa)", "Read(//**/id_ed25519)", "Read(//**/.netrc)", "Read(//**/.pypirc)",
                 "Read(~/.ssh/**)", "Read(~/.config/gh/hosts.yml)", "Read(~/.aws/credentials)"]


class DependabotDailyJobTest(unittest.TestCase):
    """The daily sweep reads Dependabot PR prose and changelogs others
    wrote, and its file tools reach every checkout (sd:15853). It held
    `Bash(git:*)`, `Bash(gh api:*)` and `Bash(gh pr:*)`, so a steered run
    could read any file with git and post it (sd:15877). fnmatch stands
    in for the rules: a `*` in either matches any text."""

    JOB = EXAMPLES / "dependabot-daily.job"
    DENIED = ["Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch",
              "Bash(find* -exec*)", "Bash(find* -ok*)", "Bash(find* -delete*)", "Bash(find* -fprint*)",
              "Bash(find* -fls*)",
              "Bash(git*--output*)", "Bash(git*--upload-pack*)", "Bash(git*/../*)",
              "Bash(gh api*-X*)", "Bash(gh api*-iX*)", "Bash(gh api --method GET*--method*)",
              "Bash(gh api*--hostname*)", "Bash(gh api*://*)",
              "Bash(gh api*--input*)", "Bash(gh api*--field*)", "Bash(gh api*-F*)", "Bash(gh api*-iF*)",
              "Bash(gh pr*--admin*)", "Bash(gh pr*--body-file*)", "Bash(gh pr*-F*)"] + SECRET_DENIES

    @classmethod
    def setUpClass(cls):
        cls.fx = Fixture()
        cls.addClassCleanup(cls.fx.destroy)
        cls.repos = cls.fx.home / "repos"
        for name in ("one", "org/two", "org/deep/three", "org/x) Bash(rm", "org/sp ace"):
            (cls.repos / name / ".git").mkdir(parents=True)
        # A linked worktree's .git is a file.
        (cls.repos / "org" / "linked").mkdir()
        (cls.repos / "org" / "linked" / ".git").write_text("gitdir: elsewhere\n")
        cls.fx.write_job(cls.JOB.stem, cls.JOB.read_text())
        cls.started = int(time.time())
        result = cls.fx.exec_job(cls.JOB.stem, {"FAKE_CLAUDE_SAY": "RESULT: swept"})
        cls.ended = int(time.time())
        assert result.returncode == 0, result.stdout + result.stderr
        cls.argv = cls.fx.claude_argv()
        cls.allowed = cls.rules("--allowedTools")
        cls.denied = cls.rules("--disallowedTools")
        cls.two = f"git -C {cls.repos}/org/two"
        cls.dir = f"{cls.fx.home}/worktrees/dependabot-daily/org-two-7"

    @classmethod
    def rules(cls, flag):
        return re.findall(r"Bash\([^)]*\)|\S+", cls.argv[cls.argv.index(flag) + 1])

    @staticmethod
    def matches(command, rules):
        """Whether a Bash rule matches: `x:*` is `x` or `x <anything>`."""
        for rule in rules:
            if not rule.startswith("Bash("):
                continue
            pattern = rule[len("Bash("):-1]
            if pattern.endswith(":*"):
                if command == pattern[:-2] or command.startswith(pattern[:-2] + " "):
                    return True
            elif fnmatch.fnmatchcase(command, pattern):
                return True
        return False

    def runs(self, command):
        return self.matches(command, self.allowed) and not self.matches(command, self.denied)

    def test_the_deny_list_is_the_pinned_one(self):
        self.assertEqual(self.denied, self.DENIED)

    def test_every_command_the_routine_runs_is_allowed(self):
        branch = "dependabot/npm_and_yarn/example-1.2.3"
        for command in (
                f'find "{self.repos}" -mindepth 2 -maxdepth 3 -name .git',
                "gh repo view org/two --json viewerPermission --jq .viewerPermission",
                "gh pr list --repo org/two --author app/dependabot --json number,title",
                "gh pr view 7 --repo org/two --json body,headRefOid,comments",
                "gh pr checks 7 --repo org/two",
                "gh pr merge 7 --repo org/two --squash --delete-branch",
                "gh pr close 7 --repo org/two --delete-branch",
                "gh pr comment 7 --repo org/two --body 'sd-ship hold #7 at abc, record r1: gate failed'",
                "gh api --method GET user --jq .login",
                'gh api --method GET "repos/org/two/issues?state=open&creator=dependabot[bot]"',
                "gh api --method GET repos/org/two/commits/abc123/check-runs --paginate",
                f"{self.two} remote get-url origin",
                f"{self.two} fetch origin {branch}",
                f"{self.two} worktree list",
                f"{self.two} worktree list --porcelain",
                f"{self.two} worktree add --track -b {branch} {self.dir} origin/{branch}",
                f"{self.two} worktree remove --force {self.dir}",
                f"{self.two} worktree prune",
                f"{self.two} branch -D {branch}",
                f"{self.two} rev-list origin/{branch}..{branch}",
                f"{self.two} rev-parse {branch}",
                f"git -C {self.repos}/one rev-parse HEAD",
                f"git -C {self.repos}/org/linked fetch origin {branch}",
                f"sd-ship -C {self.dir} prepare --no-item --review-id r1 --catch-up --json",
                "date +%s"):
            with self.subTest(command=command):
                self.assertTrue(self.runs(command))

    def test_no_git_or_gh_command_outside_the_routine_runs(self):
        two, api = self.two, "gh api --method GET repos/org/two"
        for command in (
                "git push origin main", f"{two} push origin main", f"{two} commit -m x", f"{two} reset --hard",
                "git -c alias.x='!sh' x", f"{two} -c alias.x='!sh' x", f"git -c core.pager=sh -C {self.repos}/one log",
                f"{two} diff --no-index /dev/null /etc/hosts", f"{two} config alias.x '!sh'",
                # The verb a rule allows, spelled behind another one.
                f"{two} push origin x fetch origin y", f"git -C /elsewhere fetch origin {two} fetch origin x",
                f"{two} fetch /elsewhere", f"{two} fetch origin --upload-pack=sh",
                f"{two} remote get-url origin x", f"{two} rev-list origin/x --output=/tmp/x",
                f"{two} branch -D main", f"{two} worktree remove --force {self.repos}/one",
                f"{two} worktree remove --force {self.dir}/../../other",
                # A checkout the routine's find does not list, or a sibling of one it does.
                f"git -C {self.repos}/org/deep/three fetch origin x", f"git -C {self.repos}/org/two-b fetch origin x",
                "gh api repos/org/two/issues -f title=x", "gh api graphql -f query=x",
                "gh api -X POST repos/org/two/issues", "gh api --method POST repos/org/two/issues",
                f"{api}/issues -X POST", f"{api}/issues -XPOST", f"{api}/issues -iXPOST",
                f"{api}/issues --method POST", f"{api}/issues --method=POST", f'{api}/issues "-X" POST',
                f"{api}/issues --input /x/.env", f"{api}/issues -F a=@/x/.env", f"{api}/issues -iFa=@/x/.env",
                f"{api}/issues --field a=@/x/.env", f"{api}/issues --hostname example.test",
                "gh api --method GET https://example.test/?a=b",
                "gh pr create --title x", "gh pr edit 7 --add-label x", "gh pr review 7 --approve",
                "gh pr merge 7 --repo org/two --squash --admin", "gh pr comment 7 --body-file /x/.env",
                "gh pr comment 7 -F /x/.env", "gh issue create", "gh gist create x", "gh repo delete org/two",
                "find . -name x -exec rm {} ;", "find . -execdir sh -c x ;", "find . -ok rm {} ;",
                "find . -name x -delete", "find . -fprint out", "find . -fprintf out %p", "find . -fls out",
                "date -f /x/.env +%s", "date 010100002030"):
            with self.subTest(command=command):
                self.assertFalse(self.runs(command))

    def test_a_gate_socket_under_the_jobs_tmpdir_fits_macos_path_cap(self):
        """sd:16251: a Docker repository's gate runs off the RAM disk, in a
        folder under the job's TMPDIR. Under launchd's own, tsx's socket
        path took 106 bytes, and the pinned Node ended listen with EINVAL."""
        inherited = "/private/var/folders/49/" + "x" * 30 + "/T"
        done = subprocess.run(
            ["/bin/bash", "-c", '. "$1" >/dev/null; sh -c \'printf %s "$TMPDIR"\'', "sh", str(self.JOB)],
            capture_output=True, text=True, timeout=30, check=True,
            env={"HOME": str(self.fx.home), "PATH": os.environ["PATH"], "ROOT": str(FOLDER),
                 "ST_SECRET_DENIES": "", "TMPDIR": inherited})
        socket = "/sd-local-gate-99999-abcdefgh/t/tsx-501/99999.pipe"
        self.assertGreater(len(inherited + socket), 103)
        self.assertLessEqual(len(done.stdout + socket), 103, done.stdout)

    def test_a_checkout_whose_name_could_write_a_rule_gets_none(self):
        """A folder name goes into the rule list as text, so one with a
        parenthesis or a space would add rules of its own."""
        self.assertEqual([rule for rule in self.allowed if "rm" in rule or "sp" in rule.split("-C")[-1].split("/")[-1]],
                         [])
        folders = {rule.split()[2] for rule in self.allowed if rule.startswith("Bash(git ")}
        self.assertEqual(folders, {f"{self.repos}/one", f"{self.repos}/org/two", f"{self.repos}/org/linked"})

    def test_the_prompt_names_the_forms_the_rules_allow(self):
        """The routine writes `gh api user` and `git -C <dir>`; the rules
        refuse both, and a subagent never sees this prompt."""
        prompt = self.argv[self.argv.index("-p") + 1]
        for words in ("gh api --method GET <path>", "git -C <checkout> rev-parse <branch>", "never git -C <dir>",
                      "word for word to every subagent", "worktree add --track -b <branch> <dir> origin/<branch>"):
            self.assertIn(words, prompt)

    def test_the_run_gets_a_deadline_inside_its_limit(self):
        """sd:16376: a run of many long prepares was killed at its limit
        and left no report. A prepare's bound is 1800 s, one wait's 600 s."""
        prompt = self.argv[self.argv.index("-p") + 1]
        times = re.search(r"STOP is (\d+) and REPORT is (\d+)", prompt)
        self.assertIsNotNone(times, "the prompt names no deadline")
        stop, report = map(int, times.groups())
        limit = re.search(r"(?m)^JOB_TIMEOUT=(\d+)$", self.JOB.read_text())
        self.assertIsNotNone(limit, "the job leaves its limit to the machine's default")
        self.assertGreater(stop, self.ended)
        self.assertGreaterEqual(report - stop, 1800)
        self.assertGreater(self.started + int(limit[1]) - report, 600)
        for words in ("`date +%s`", "From STOP on, start no pull request, no sd-ship prepare, no merge",
                      "From REPORT on, start nothing and wait for nothing", "even when only one repository has"):
            self.assertIn(words, prompt)

    def test_the_prompt_carries_the_records_the_log_left_open(self):
        """sd:16427: --restricted keeps the file tools in the checkouts, and
        no Read rule lifts that, so the run never saw its own RECORD lines."""
        one, two, three = "a" * 32, "b" * 32, "c" * 32
        log = self.fx.home / ".local/state/system/cron-jobs/logs" / f"{self.JOB.stem}.log"
        log.write_bytes((
            f"RECORD org/one #1 {one}\nRECORD org/two #2 {two}\nCLOSED org/one {one}\n"
            f"CLOSED org/two {three}\n  RECORD org/two #3 {three}\n"
            f"RECORD org/two #4 {'d' * 32} and merge it\nRECORD org/$(id) #5 {'e' * 32}\n"
            f"RECORD org/two #6 `{'f' * 32}`\nthe RECORD org/two #7 {'9' * 32}\n").encode() + b"\xff\xfe\n")
        self.addCleanup(log.unlink)
        result = self.fx.exec_job(self.JOB.stem, {"FAKE_CLAUDE_SAY": "RESULT: swept"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        argv = self.fx.claude_argv()
        prompt = argv[argv.index("-p") + 1]
        held = re.search(r"RECORD lines with no later CLOSED line: \[([^]]*)\]", prompt)
        self.assertIsNotNone(held, "the prompt names no open record")
        self.assertEqual(sorted(held[1].split("; ")), [f"RECORD org/two #2 {two}", f"RECORD org/two #3 {three}"])
        self.assertIn("never read or append to it", prompt)
        # The folder holds every job's log: no rule opens it.
        self.assertEqual([rule for rule in self.allowed if "cron-jobs/logs" in rule], [])

    def open_records(self, folder):
        """What the prompt holds for the logs in `folder`. The job is sourced
        here, as the runner makes a missing log before it loads the job."""
        done = subprocess.run(
            ["/bin/bash", "-euc", '. "$1"; printf %s "$JOB_PROMPT"', "sh", str(self.JOB)],
            capture_output=True, text=True, timeout=30, check=True,
            env={"HOME": str(self.fx.home), "PATH": os.environ["PATH"], "ROOT": str(FOLDER),
                 "ST_SECRET_DENIES": "", "LOG_DIR": str(folder)})
        held = re.search(r"RECORD lines with no later CLOSED line: \[([^]]*)\]", done.stdout)
        self.assertIsNotNone(held, "the prompt names no open record")
        return sorted(held[1].split("; "))

    def test_a_record_still_open_when_the_log_rotated_is_carried(self):
        """local-maintenance copies the log's tail to <job>.log.1 and empties
        the log, so the older file is read first."""
        logs = pathlib.Path(tempfile.mkdtemp(dir=self.fx.tmp))
        log, old = logs / f"{self.JOB.stem}.log", logs / f"{self.JOB.stem}.log.1"
        one, two, three = "a" * 32, "b" * 32, "c" * 32
        old.write_text(f"RECORD org/one #1 {one}\nRECORD org/two #2 {two}\nCLOSED org/two {three}\n")
        log.write_text("")
        self.assertEqual(self.open_records(logs), [f"RECORD org/one #1 {one}", f"RECORD org/two #2 {two}"])
        log.write_text(f"CLOSED org/one {one}\nRECORD org/two #3 {three}\n")
        self.assertEqual(self.open_records(logs), [f"RECORD org/two #2 {two}", f"RECORD org/two #3 {three}"])
        old.chmod(0)
        self.assertEqual(self.open_records(logs), ["unknown"])

    def test_the_run_prints_again_each_record_it_leaves_open(self):
        """A rotation keeps a tail alone, and the next one replaces it."""
        prompt = self.argv[self.argv.index("-p") + 1]
        self.assertIn("Print again each line from the brackets whose record you did not close", prompt)

    def test_a_log_that_cannot_be_read_is_not_one_with_no_open_record(self):
        logs = pathlib.Path(tempfile.mkdtemp(dir=self.fx.tmp))
        self.assertEqual(self.open_records(logs), ["unknown"])
        (logs / f"{self.JOB.stem}.log").write_text("no record\n")
        self.assertEqual(self.open_records(logs), ["none"])

    def test_a_run_the_deadline_cut_names_what_it_left(self):
        prompt = self.argv[self.argv.index("-p") + 1]
        self.assertIn("`RESULT: swept, left for the next run: <owner/name>, <owner/name>`", prompt)
        self.assertIn("`SD_REPORT_ATTENTION: dependabot-daily: the deadline left repositories for the next run`", prompt)
        for reply, code in (("RESULT: swept, left for the next run: org/one, org/two", 0),
                            ("RESULT: swept, left for the next run: ", 1), ("RESULT: swept by hand", 1)):
            with self.subTest(reply=reply):
                result = self.fx.exec_job(self.JOB.stem, {"FAKE_CLAUDE_SAY": reply})
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)


class NightBuildJobTest(unittest.TestCase):
    """The night build writes code in auto mode, so no tool list fits it.
    It ran with no bound of its own at all (sd:15887)."""

    JOB = EXAMPLES / "night-build.job"
    PUSH = ["Bash(*git push*)", "Bash(*git -* push*)"]

    def run_job(self):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        prompt = fx.home / ".config/system/cron-jobs/prompts/night-build.md"
        prompt.parent.mkdir(parents=True)
        prompt.write_text("the night build's text\n")
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return fx, fx.claude_argv()

    def test_auto_mode_stays_with_a_folder_bound_and_no_mcp_server(self):
        fx, argv = self.run_job()

        def flag(name):
            return argv[argv.index(name) + 1]
        self.assertEqual(flag("-p"), "the night build's text")
        self.assertEqual(flag("--permission-mode"), "auto")
        self.assertEqual(json.loads(flag("--settings")),
                         {"permissions": {"blockWritesOutsideWorkingDirectories": True}})
        self.assertEqual(flag("--add-dir"), f"{fx.home}/worktrees")
        self.assertTrue((fx.home / "worktrees").is_dir())
        # One folder, not a list that runs on: the next word is a flag.
        self.assertTrue(argv[argv.index("--add-dir") + 2].startswith("--"))
        self.assertIn("--strict-mcp-config", argv)
        # Its builders need the operator's agent, hooks and skills.
        for word in ("--restricted", "--mcp-config", "--dangerously-skip-permissions"):
            self.assertNotIn(word, argv)
        self.assertIn(f"{fx.home}/worktrees", flag("--append-system-prompt"))

    def test_it_reads_no_secret_file_and_pushes_nothing(self):
        argv = self.run_job()[1]
        denied = re.findall(r"Bash\([^)]*\)|\S+", argv[argv.index("--disallowedTools") + 1])
        self.assertEqual(denied, self.PUSH + SECRET_DENIES)
        patterns = [rule[len("Bash("):-1] for rule in self.PUSH]

        def refused(command):
            return any(fnmatch.fnmatchcase(command, pattern) for pattern in patterns)
        for command in ("git push", "git push origin main", "git -C /x push", "git -C /x push origin main",
                        "git -c push.default=current push", "git --no-pager push", "rtk git push origin x",
                        "rtk proxy git -C /x push", "/usr/bin/git push", "bash -c 'git push'"):
            self.assertTrue(refused(command), command)
        for command in ("git -C /x fetch -q origin", "git -C /x worktree add -b night-1 /y origin/main",
                        "git commit -m 'fix: hold the push rule'", "git -C /x commit -F /y/message",
                        "git merge --no-ff -m 'chore: merge origin/main' origin/main",
                        "sd-ship -C /y lane enqueue --item 7 --title 'fix: x' --body-file /z --deliver"):
            self.assertFalse(refused(command), command)


class KissAuditJobTest(unittest.TestCase):
    """The weekly KISS audit reads commit text others wrote, so what it
    may do is its rule list (sd:15853). It held `Bash(git -C:*)`, which
    is every git verb in every folder, and it ran with the operator's
    settings files and MCP servers. It held `Bash(git grep:*)` too, and
    no pattern bounds that: `-O<command>` in any spelling runs a
    program, and `--untracked` reads git-ignored files. The Grep tool
    searches in its place."""

    JOB = EXAMPLES / "kiss-audit-weekly.job"
    #: Every rule the run holds. A new one is a change of its authority.
    ALLOWED = sorted([
        "Bash(git log:*)", "Bash(git show:*)", "Bash(git ls-tree:*)",
        "Bash(sd store items:*)", "Bash(sd note list:*)", "Bash(sd task show:*)", "Bash(sd skill list:*)",
        "Bash(sd builds list:*)", "Bash(sd today:*)", "Bash(sd db repo list:*)",
        "Bash(sd db fence)", "Bash(sd-ship lane list:*)",
        "Bash(sd task add:*)", "Bash(sd task note:*)", "Bash(sd task status:*)",
    ])
    DENIED = ["Bash(sd task note*--answers*)", "Bash(sd today*snooze*)", "Bash(git*--output*)"] + SECRET_DENIES

    def run_job(self):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        text = fx.tmp / "pack/skills/sd-next/references/kiss-audit.md"
        text.parent.mkdir(parents=True)
        text.write_text("the pack's kiss audit: git -C '<path>' log\n")
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{fx.tmp / "pack"}"\n')
        (fx.home / "repos").mkdir()
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem, {"FAKE_CLAUDE_RUN": 'pwd > "$FAKE_CLAUDE_LOG.cwd"'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return fx, pathlib.Path(f"{fx.claude_log}.argv").read_text()

    def flag(self, argv, name):
        lines = argv.splitlines()
        return lines[lines.index(name) + 1]

    def test_the_kiss_audit_holds_no_rule_that_reaches_a_git_write(self):
        fx, argv = self.run_job()
        allowed = self.flag(argv, "--allowedTools")
        self.assertEqual(sorted(re.findall(r"Bash\([^)]*\)|\S+", allowed)), self.ALLOWED)
        # `Bash(git -C:*)` matched `git -C <dir> push`, and a rule with a
        # `*` inside it matches `git -C <dir> push ... log` as well.
        self.assertNotIn("-C", allowed)
        for rule in self.ALLOWED:
            self.assertNotIn("*", rule.removesuffix(":*)"), rule)
        for verb in ("push", "commit", "reset", "clean", "checkout", "fetch", "diff", "grep", "Read", "Grep",
                     "Glob"):
            self.assertNotIn(verb, allowed)
        self.assertEqual(self.flag(argv, "--disallowedTools"), " ".join(self.DENIED))

    def test_the_kiss_audit_loads_no_settings_file_or_mcp_server_and_one_file_tool(self):
        """Grep is the one file tool, with no allow rule: it reads in
        the start folder alone, and the deny list names the secret
        files there."""
        fx, argv = self.run_job()
        for word in ("--restricted", "--strict-mcp-config"):
            self.assertIn(word, argv.splitlines())
        for word in ("--mcp-config", "--dangerously-skip-permissions"):
            self.assertNotIn(word, argv)
        self.assertEqual(self.flag(argv, "--tools"), "Bash,Grep")

    def test_the_kiss_audit_writes_comment_and_question_notes_only(self):
        """The audit's text writes question notes and one comment. The
        deny pattern on `--answers` is a second line: `--ans=0` passes
        it. The firm guard is the pack's SD_NOTE_KINDS, which reads the
        parsed line and reads an answer as a decision, so no spelling
        of the flag closes a waiting question."""
        fx, _ = self.run_job()
        self.assertEqual(fx.claude_env().get("SD_NOTE_KINDS"), "comment,question")

    def test_the_kiss_audit_starts_where_the_checkouts_are_and_says_how_to_enter_one(self):
        """No rule holds -C, so the run enters a checkout with `cd`: it
        starts in the folder that holds them, and one sentence before
        the pack's text says so, and names the Grep tool for the
        pack's `git grep`."""
        fx, argv = self.run_job()
        cwd = pathlib.Path(f"{fx.claude_log}.cwd").read_text().strip()
        self.assertEqual(os.path.realpath(cwd), os.path.realpath(fx.home / "repos"))
        text = argv.index("the pack's kiss audit: git -C '<path>' log\n")
        self.assertIn("first run 'cd <path>' as a command of its own, then the command without -C", argv[:text])
        # The start folder is the bound: `cd` into a managed checkout
        # outside it is refused (a real run, sd:15853), and no rule is
        # added for it. The frame says what the run does then.
        self.assertIn("If 'cd' into a checkout is refused, it stands outside the folder this run may enter: "
                      "skip that repository, name it in your last message as not audited, and go on.", argv[:text])
        self.assertIn("It allows no 'git grep' either", argv[:text])
        self.assertIn("use the Grep tool on that checkout's folder, with the term as a fixed string", argv[:text])
        self.assertIn("You hold no other file tool", argv[:text])


class MorningRunJobTest(unittest.TestCase):
    """The morning run (sd:15853; the pack's session-automations design,
    section 5): one unattended run of the pack's triage and machine health
    texts on the hub. The job file is the whole of it, so its tool list,
    its prompt and its slot are pinned here."""

    JOB = EXAMPLES / "morning-run.job"
    HEALTH = "<checkout>/local-health-check/health-check.sh"
    #: Every rule the run holds. A new one is a change of its authority.
    ALLOWED = sorted([
        "Bash(sd today:*)", "Bash(sd task show:*)", "Bash(sd note list:*)", "Bash(sd store items:*)",
        "Bash(sd reports list:*)", "Bash(sd builds list:*)", "Bash(sd builds pickup)", "Bash(sd gate status:*)",
        "Bash(sd db repo list:*)",
        "Bash(sd task status:*)", "Bash(sd task note:*)", "Bash(sd task edit:*)", "Bash(sd task add:*)",
        "Bash(sd builds build:*)", "Bash(sd builds cancel:*)",
        "Bash(git log:*)", "Bash(git show:*)",
        f"Bash({HEALTH} check:*)",
        # sd:15955: four reads the texts and the frame lead to, refused in
        # the first run. Each writes nothing: `config get` prints one
        # declared key, `db fence` takes no argument, bare `db status`
        # opens this home's store read-only, and `lane list` reads the
        # queue on a read-only connection.
        "Bash(sd config get:*)", "Bash(sd db fence)",
        "Bash(sd db status)",
        "Bash(sd-ship lane list)",
    ])
    #: A second line behind that list: no answer to a waiting question, no
    #: hidden Today row, no file written by git, no secret file read.
    DENIED = ["Bash(sd task note*--answers*)", "Bash(sd today*snooze*)", "Bash(git*--output*)"] + SECRET_DENIES

    def run_job(self, reply="RESULT: filed 0, built 0, asked 0", without=None, job=None, **env):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        pack = fx.tmp / "pack"
        for name in MORNING_TEXTS:
            (pack / "skills" / name).parent.mkdir(parents=True, exist_ok=True)
            (pack / "skills" / name).write_text("" if name == without else f"the pack's {name}, 'quoted' `x` $(no)\n")
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{pack}"\n')
        (fx.home / "repos").mkdir()
        fx.write_job(self.JOB.stem, job or self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem, dict(env, FAKE_CLAUDE_SAY=reply))
        argv = pathlib.Path(f"{fx.claude_log}.argv")
        return fx, result, argv.read_text() if argv.exists() else None

    def test_the_run_may_write_the_note_kinds_the_pack_names(self):
        """The deny pattern on `--answers` is a second line: `--ans=0`
        and quotes inside the flag pass it. The firm guard is the pack's
        SD_NOTE_KINDS, which reads the parsed line, and the pack names
        its value. A pack that reads an answering note as the kind
        `answer` refuses it under this list; an older pack reads it as
        a decision, which the list holds, so there the pattern guards."""
        text = self.JOB.read_text()
        self.assertEqual(re.findall(r"^MR_NOTE_KINDS=.*$", text, re.M), ['MR_NOTE_KINDS="comment,question,decision"'])
        fx, result, _ = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(fx.claude_env().get("SD_NOTE_KINDS"), "comment,question,decision")
        # An emptied value exports nothing: a pack without the guard reads no limit.
        fx, result, _ = self.run_job(job=re.sub(r'(?m)^MR_NOTE_KINDS=.*$', 'MR_NOTE_KINDS=""', text))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("SD_NOTE_KINDS", fx.claude_env())

    def test_a_reply_with_no_result_line_fails_the_run(self):
        """`claude -p` exits 0 whatever the run concluded, and
        JOB_RESULT_OK reads JOB_PROMPT jobs only: a run that ended on
        "Writing the report now." counted as a clean morning run."""
        failed = ("failed: claude exited {}, or the reply's last RESULT: line is not "
                  "'RESULT: filed <n>, built <n>, asked <n>'")
        for reply, code, env, line in (
                ("the tables\nRESULT: filed 2, built 3, asked 1", 0, {}, None),
                ("Writing the report now.", 1, {}, failed.format(0)),
                ("", 1, {}, failed.format(0)),
                ("the result: nothing, RESULT: mid-line", 1, {}, failed.format(0)),
                # Any `RESULT: ` line passed, so a run that said it failed was a clean run.
                ("the tables\nRESULT: failed: sd answers nothing", 1, {}, failed.format(0)),
                ("RESULT: filed 2, built 3, asked 1\nthen it broke\nRESULT: failed", 1, {}, failed.format(0)),
                ("RESULT: filed some, built 3, asked 1", 1, {}, failed.format(0)),
                ("RESULT: filed 0, built 0, asked 0", 1, {"FAKE_CLAUDE_EXIT": "7"}, failed.format(7))):
            with self.subTest(reply=reply, env=env):
                fx, result, _ = self.run_job(reply, **env)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                log = (fx.logs / "morning-run.log").read_text().splitlines()
                # The reply reaches the log either way: it is the report.
                for said in reply.splitlines():
                    self.assertIn(said, log)
                self.assertEqual([entry for entry in log if entry.startswith("failed:")], [line] if line else [])

    def flag(self, fx, argv, name):
        lines = argv.splitlines()
        return lines[lines.index(name) + 1].replace(str(fx.folder.parent), "<checkout>")

    def test_the_morning_job_allows_no_push_merge_delete_or_send(self):
        fx, result, argv = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # Unlisted is refused, and no settings file or MCP server adds a tool.
        self.assertEqual(self.flag(fx, argv, "--permission-mode"), "dontAsk")
        for word in ("--restricted", "--strict-mcp-config"):
            self.assertIn(word, argv.splitlines())
        for word in ("--mcp-config", "--dangerously-skip-permissions"):
            self.assertNotIn(word, argv)
        self.assertEqual(self.flag(fx, argv, "--tools"), "Bash")
        allowed = self.flag(fx, argv, "--allowedTools")
        self.assertEqual(sorted(re.findall(r"Bash\([^)]*\)|\S+", allowed)), self.ALLOWED)
        # The one sd-ship verb is the queue read, as an exact rule.
        self.assertEqual(re.findall(r"Bash\(sd-ship[^)]*\)", allowed), ["Bash(sd-ship lane list)"])
        for name in ("push", "merge", "sd-ship", "gh ", "rm ", "sudo", "curl", "fetch", "mail", "slack",
                     "notion", "drive", "mcp__", "write", "edit", "acknowledge", "kickstart", "config set",
                     "config unset", "retry", "enqueue", "adjudicate"):
            self.assertNotIn(name, allowed.replace("Bash(sd-ship lane list)", "")
                             .replace(self.HEALTH, "").replace("sd task edit", "").lower())
        # A `*` inside a rule would let one grant reach another command.
        for rule in self.ALLOWED:
            self.assertNotIn("*", rule.removesuffix(":*)"), rule)
        self.assertEqual(self.flag(fx, argv, "--disallowedTools"), " ".join(self.DENIED))

    def test_it_holds_no_file_tool_and_reads_no_file_outside_git(self):
        """--restricted keeps a file tool inside the working folder, and
        that folder holds every checkout with its .env files. The texts
        name no file read but `git show`, which prints tracked content
        only, so the run holds no file tool at all. `git diff` is out
        too: it prints any file once a path is outside the worktree."""
        fx, result, argv = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.flag(fx, argv, "--tools"), "Bash")
        allowed = self.flag(fx, argv, "--allowedTools")
        for name in ("Read", "Grep", "Glob", "git diff", "git status", "git grep", "cat", "tail", "head"):
            self.assertNotIn(name, allowed)
        self.assertIn("You hold no file tool: read a tracked file in a checkout with "
                      "'git show origin/main:<path>'", argv)
        self.assertEqual(self.flag(fx, argv, "--disallowedTools").split()[-len(SECRET_DENIES):], SECRET_DENIES)

    def test_the_frame_names_the_forms_the_run_may_use(self):
        """sd:15955: the texts name `sd-ship -C <checkout> lane list`,
        which no exact rule matches, and write a note of several lines
        as `$'...'`, which the run's shell check refuses. The frame
        names the form of each that the run holds."""
        argv = self.run_job()[2]
        for words in ("where a text names 'sd-ship -C <checkout> lane list', enter the checkout and run "
                      "'sd-ship lane list' there; no other sd-ship verb is yours",
                      "This run refuses the $'...' quoting the texts show: write a note of more than one line "
                      "in plain single quotes with the line breaks typed in it"):
            self.assertIn(words, argv)

    def test_the_prompt_skips_a_fresh_claim(self):
        argv = self.run_job()[2]
        for words in ("skip an alert another run claimed under 24 hours ago",
                      "latest note is a claim ('claimed ...' or '<who> claims it') under 24 hours old",
                      "latest 'night-triage on' note is under 24 hours old and starts 'claims it', 'filed as' or "
                      "'waits until'"):
            self.assertIn(words, argv)

    def test_the_packs_three_texts_are_the_prompt(self):
        """The file is the prompt, as for kiss-audit: a copy in the job
        drifts from the text the typed run reads (sd:12083)."""
        argv = self.run_job()[2]
        places = [argv.index(f"the pack's {name}, 'quoted' `x` $(no)\n") for name in MORNING_TEXTS]
        self.assertEqual(places, sorted(places))
        self.assertIn("No operator is present", argv[:places[0]])
        self.assertIn("for each repository whose lane this machine hosts", argv[:places[0]])
        # The start folder is the bound: `cd` into a managed checkout
        # outside it is refused (a real run, sd:15853), and no rule is
        # added for it. The frame says what the run does then.
        self.assertIn("If 'cd' into a checkout is refused, it stands outside the folder this run may enter: "
                      "list its repository in the table 'needs a session' with the next action "
                      "'triage it in a session', and go on with the next one.", argv[:places[0]])
        for name in MORNING_TEXTS:
            self.assertTrue((PINNED_PACK / "skills" / name).stat().st_size, f"the pinned pack has no {name}")

    def test_a_missing_text_fails_the_run_and_starts_no_claude(self):
        for name in MORNING_TEXTS:
            with self.subTest(text=name):
                fx, result, argv = self.run_job(without=name)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIsNone(argv)
                self.assertIn(f"failed: no morning run text at {fx.tmp}/pack/skills/{name}",
                              (fx.logs / "morning-run.log").read_text())

    def test_it_asks_for_attention_only_when_a_row_waits(self):
        """Two fixed lines: a count or an item in one would open a new
        report each morning; the same wait folds into the open one. Each
        ends with the table that names its rows, and the log that holds it."""
        argv = self.run_job()[2]
        log_name = f"{self.JOB.stem}.log"
        rows = f"SD_REPORT_ATTENTION: morning run: rows need a session: see 'needs a session' in {log_name}"
        waits = ("SD_REPORT_ATTENTION: morning run: questions wait for the operator: "
                 f"see 'waits for the operator' in {log_name}")
        # Reports fold on equal text: a run copied the frame's full stop on one line only.
        self.assertEqual(re.findall(r"print (SD_REPORT_ATTENTION: .*?) on a line of its own, with no full stop added\.",
                                    argv), [rows, waits])
        self.assertEqual(argv.count("SD_REPORT_ATTENTION: "), 2)
        self.assertIn("Print neither line for an empty table", argv)
        for reply, asks in ((f"| item | question |\n{waits}\nRESULT: filed 1, built 0, asked 1", [waits]),
                            ("no row waits\nRESULT: filed 0, built 2, asked 0", [])):
            with self.subTest(reply=reply):
                fx, result, _ = self.run_job(reply)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                log = (fx.logs / "morning-run.log").read_text().splitlines()
                self.assertEqual([line for line in log if line.startswith("SD_REPORT_")], asks)

    def test_it_runs_at_09_40_after_night_triages_bound(self):
        text = self.JOB.read_text()
        self.assertIn('JOB_SCHEDULE="40 9 * * *"', text)
        self.assertIn('JOB_TIMEOUT="75m"', text)
        night = (EXAMPLES / "night-triage.job").read_text()
        self.assertIn('JOB_SCHEDULE="40 8 * * *"', night)
        self.assertIn('JOB_TIMEOUT="55m"', night)
        self.assertLessEqual(8 * 60 + 40 + 55, 9 * 60 + 40)


class NightlyReviewJobTest(unittest.TestCase):
    """The nightly review runs `nightly-review.sh run` at 06:15, bounded at 30 minutes (sd:3638).

    06:15 keeps it after the night build and out of the 02:xx slot, which
    needs a scheduled wake. Its exit code is the script's, so a failed
    review pages like any failed job.
    """

    JOB = EXAMPLES / "nightly-review.job"

    def run_job(self, rc):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        script = fx.tmp / "local-nightly-review" / "nightly-review.sh"
        script.parent.mkdir()
        script.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$REVIEW_MARKER"\nexit "${REVIEW_RC:-0}"\n')
        marker = fx.tmp / "review-calls"
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem, extra_env={"REVIEW_MARKER": str(marker), "REVIEW_RC": str(rc)})
        return result, marker.read_text().splitlines() if marker.exists() else []

    def test_the_job_runs_at_06_15_with_a_30_minute_limit(self):
        text = self.JOB.read_text()
        self.assertIn('JOB_SCHEDULE="15 6 * * *"', text)
        self.assertIn('JOB_TIMEOUT="30m"', text)

    def test_the_job_runs_the_script_once_and_keeps_its_exit_code(self):
        for rc in (0, 1):
            with self.subTest(rc=rc):
                result, calls = self.run_job(rc)
                self.assertEqual(calls, ["run"], result.stdout + result.stderr)
                self.assertEqual(result.returncode, rc, result.stdout + result.stderr)


class BackupDestinationTest(unittest.TestCase):
    """Backup jobs name no operator disk (sd:11268).

    Each destination is a setting with a change-me placeholder: unset, the
    job refuses; named, it writes there.
    """

    def run_job(self, name, prefix="", suffix="", **env):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        (fx.home / ".config" / "system").mkdir(parents=True)
        (fx.home / ".config" / "system" / "marker").write_text("x")
        fx.write_job(name, prefix + (EXAMPLES / f"{name}.job").read_text() + suffix)
        return fx, fx.exec_job(name, extra_env=env)

    def test_system_config_backup_refuses_without_a_destination(self):
        fx, result = self.run_job("system-config-backup")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        log = result.stdout + result.stderr + "".join(p.read_text() for p in (fx.logs).glob("*.log"))
        self.assertIn("SYSTEM_CONFIG_BACKUP_DESTINATION", log)

    def test_system_config_backup_writes_to_the_named_destination(self):
        dest = pathlib.Path(tempfile.mkdtemp(prefix="example-backup."))
        self.addCleanup(shutil.rmtree, dest, True)
        fx, result = self.run_job("system-config-backup", SYSTEM_CONFIG_BACKUP_DESTINATION=str(dest / "system-config"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        [archive] = (dest / "system-config").glob("system-config-*.tar.gz")
        # The run's own SYSTEM_TOOLS_CONFIG, not ~/.config/system (sd:16745).
        with tarfile.open(archive) as tar:
            names = tar.getnames()
        self.assertIn("system/cron-jobs/jobs/system-config-backup.job", names)
        self.assertNotIn("system/marker", names)

    def test_system_config_backup_reads_a_destination_set_in_the_job_file(self):
        """REGRESSION (sd:11267 lead review): the header says to set the
        destination in the job file, but JOB_COMMAND runs in a child
        `bash -c` that saw no unexported assignment and refused."""
        dest = pathlib.Path(tempfile.mkdtemp(prefix="example-backup."))
        self.addCleanup(shutil.rmtree, dest, True)
        fx, result = self.run_job("system-config-backup", prefix=f"SYSTEM_CONFIG_BACKUP_DESTINATION='{dest}'\n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(1, len(list(dest.glob("system-config-*.tar.gz"))))

    def test_every_destination_a_job_reads_is_exported(self):
        """REGRESSION (sd:11267 lead review): a `*_DESTINATION` the command
        reads must reach its child shell when set in the job file."""
        for job in sorted(EXAMPLES.glob("*.job")):
            text = job.read_text()
            command = "".join(re.findall(r"(?m)^JOB_COMMAND=.*$", text))
            for name in sorted(set(re.findall(r"\$\{(\w+_DESTINATION):-", command))):
                self.assertRegex(text, rf"(?m)^export {name}$", f"{job.name} does not export {name}")

    def test_system_config_backup_prunes_only_its_own_folder(self):
        """REGRESSION (sd:11267 lead review): the destination is a setting
        now, so it can be a shared Backup folder; a recursive prune deleted
        another machine's old tarballs in a subfolder."""
        dest = pathlib.Path(tempfile.mkdtemp(prefix="example-backup."))
        self.addCleanup(shutil.rmtree, dest, True)
        other = dest / "retired-mac" / "system-config-2020-01-01.tar.gz"
        other.parent.mkdir()
        other.write_text("x")
        os.utime(other, (0, 0))
        fx, result = self.run_job("system-config-backup", SYSTEM_CONFIG_BACKUP_DESTINATION=str(dest))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(other.exists(), "the prune reached a subfolder")

    def test_system_config_backup_keeps_another_hosts_tarball_in_a_shared_folder(self):
        """REGRESSION (sd:11267 lead review): two machines naming one
        destination wrote the same dated name, so the second replaced the
        first; each tarball now names its host, and the prune takes only
        this host's."""
        dest = pathlib.Path(tempfile.mkdtemp(prefix="example-backup."))
        self.addCleanup(shutil.rmtree, dest, True)
        today = subprocess.run(["date", "+%Y-%m-%d"], capture_output=True, text=True).stdout.strip()
        other = dest / f"system-config-otherhost-{today}.tar.gz"
        old_other = dest / "system-config-otherhost-2020-01-01.tar.gz"
        for path in (other, old_other):
            path.write_text("other")
        os.utime(old_other, (0, 0))
        fx, result = self.run_job("system-config-backup", SYSTEM_CONFIG_BACKUP_DESTINATION=str(dest))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual("other", other.read_text())
        self.assertTrue(old_other.exists(), "the prune took another host's tarball")
        self.assertEqual(3, len(list(dest.glob("system-config-*.tar.gz"))))

    def test_system_config_backup_keeps_an_old_date_only_tarball(self):
        """REGRESSION (sd:11267 lane review): a date-only name from before
        tarballs named their host may be a retired machine's last backup in
        a shared destination; the prune keeps it."""
        dest = pathlib.Path(tempfile.mkdtemp(prefix="example-backup."))
        self.addCleanup(shutil.rmtree, dest, True)
        legacy = dest / "system-config-2025-01-01.tar.gz"
        legacy.write_text("retired")
        os.utime(legacy, (0, 0))
        fx, result = self.run_job("system-config-backup", SYSTEM_CONFIG_BACKUP_DESTINATION=str(dest))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(legacy.exists(), "the prune took a date-only tarball")

    def test_system_config_backup_keeps_a_host_whose_name_extends_this_one(self):
        """REGRESSION (sd:11267 lead review, round 4): `system-config-$H-*`
        on host `mac` also matched `mac-mini`'s old tarballs; the prune
        now names the date shape exactly."""
        dest = pathlib.Path(tempfile.mkdtemp(prefix="example-backup."))
        self.addCleanup(shutil.rmtree, dest, True)
        # The job runs under the fixture's `hostname`, never the real one.
        host = "fixture-host"
        longer = dest / f"system-config-{host}-mini-2020-01-01.tar.gz"
        mine = dest / f"system-config-{host}-2020-01-01.tar.gz"
        for path in (longer, mine):
            path.write_text("old")
            os.utime(path, (0, 0))
        fx, result = self.run_job("system-config-backup", SYSTEM_CONFIG_BACKUP_DESTINATION=str(dest))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(longer.exists(), "the prune took a longer host name's tarball")
        self.assertFalse(mine.exists(), "the prune kept this host's old tarball")

    def job_command(self, name, **env):
        clean = {k: v for k, v in os.environ.items() if not k.endswith("_DESTINATION")}
        result = subprocess.run(
            ["/bin/bash", "-c", '. "$1"; printf "%s" "$JOB_COMMAND"', "job", str(EXAMPLES / f"{name}.job")],
            env=dict(clean, ROOT=str(EXAMPLES.parent), **env), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    SD_DB_JOBS = (("sd-db-backup", "SD_DB_BACKUP_DESTINATION"),
                  ("sd-db-backup-hourly", "SD_DB_BACKUP_HOURLY_DESTINATION"))

    def test_a_named_disk_destination_keeps_its_mount_check(self):
        """REGRESSION (sd:11268 review): the jobs say to set the destination
        to a disk; naming it dropped --require-mount, so a detached disk
        sent the snapshot to the boot disk's /Volumes folder."""
        for name, var in self.SD_DB_JOBS:
            with self.subTest(job=name):
                command = self.job_command(name, **{var: "/Volumes/Example Disk/Backup/sd-backups"})
                self.assertIn('--destination "/Volumes/Example Disk/Backup/sd-backups"'
                              ' --require-mount "/Volumes/Example Disk"', command)
                # A path off /Volumes is a local root (a promoted satellite).
                self.assertNotIn("--require-mount", self.job_command(name, **{var: "/tmp/somewhere"}))

    def test_a_destination_naming_no_disk_refuses(self):
        """PIN: /Volumes itself, or a dot name, is no disk to check."""
        for name, var in self.SD_DB_JOBS:
            for dest in ("/Volumes", "/Volumes/", "/Volumes/../Users/operator", "/Volumes/./x"):
                with self.subTest(job=name, dest=dest):
                    command = self.job_command(name, **{var: dest})
                    self.assertNotIn("bin/sd", command)
                    self.assertIn("exit 1", command)

    def test_system_config_backup_refuses_a_volume_path_on_the_boot_disk(self):
        """REGRESSION (sd:11268 review): the check matched /Volumes/*/*
        only and judged the disk folder alone; a disk root, or a path
        that leaves the disk by '..', wrote to the boot disk."""
        # REGRESSION (sd:11487): a regressed refusal wrote the backup to
        # /tmp. The command now finds its writers as stubs that record and
        # fail, so a regression fails here and writes nothing outside.
        stubs = pathlib.Path(tempfile.mkdtemp(prefix="example-writers."))
        self.addCleanup(shutil.rmtree, stubs, True)
        calls = stubs / "calls"
        for writer in ("mkdir", "tar", "mv", "find", "ls"):
            (stubs / writer).write_text(f'#!/bin/sh\nprintf "%s\\n" "$0 $*" >> "{calls}"\nexit 1\n')
            (stubs / writer).chmod(0o755)
        suffix = f'JOB_COMMAND="PATH=\'{stubs}\':\\$PATH; $JOB_COMMAND"\n'
        for dest in ("/Volumes/example-detached-disk", "/Volumes", "/Volumes/../tmp/example-config"):
            with self.subTest(dest=dest):
                fx, result = self.run_job("system-config-backup", suffix=suffix,
                                          SYSTEM_CONFIG_BACKUP_DESTINATION=dest)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                log = result.stdout + result.stderr + "".join(
                    p.read_text() for p in (fx.logs).glob("*.log"))
                self.assertIn("refusing to write a backup to the boot disk", log)
                self.assertFalse(calls.exists(), calls.read_text() if calls.exists() else "")

    def test_repos_mirror_reads_its_destination(self):
        text = (EXAMPLES / "repos-mirror.job").read_text()
        self.assertIn('${REPOS_MIRROR_DESTINATION:-/Volumes/change-me-backup-disk/Backup Local}', text)


class NeedsSweepNightlyTest(unittest.TestCase):
    """The nightly Needs you sweep (sd:9764) runs the pack's `sd reports sweep`.

    The verb (pack sd:9759) closes what Today's Attention list holds but no
    longer needs the operator, each with a note; the job log keeps its lines.
    """

    JOB = EXAMPLES / "needs-sweep-nightly.job"

    def test_the_job_runs_the_pack_sd_reports_sweep_once_a_night(self):
        text = self.JOB.read_text()
        self.assertRegex(text, r'(?m)^JOB_SCHEDULE="\d+ \d+ \* \* \*"$')
        fx = Fixture()
        self.addCleanup(fx.destroy)
        pack, marker = fx.tmp / "custom pack", fx.tmp / "pack-ran"
        sd = pack / "bin" / "sd"
        sd.parent.mkdir(parents=True)
        sd.write_text('#!/bin/sh\nprintf "%s\\n" "$@" >> "$PACK_MARKER"\n')
        sd.chmod(0o755)
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{pack}"\nexport PACK_MARKER="{marker}"\n')
        fx.write_job(self.JOB.stem, text)
        result = fx.exec_job(self.JOB.stem)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(marker.read_text().splitlines(), ["reports", "sweep"])


class MailIntakeDailyTest(unittest.TestCase):
    """The mail fetch runs on its own job, since the morning digest no longer fetches mail (sd:4869).

    `fetch` exits 3 on a quiet day, and cron-jobs counts every non-zero code as
    a failure, so the job turns 3 into 0 and keeps 1 a failure.
    """

    JOB = EXAMPLES / "mail-intake-daily.job"

    def run_job(self, fetch_rc):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        script = fx.tmp / "local-mail-intake" / "mail-intake.sh"
        script.parent.mkdir()
        script.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$MAIL_MARKER"\nexit "$FETCH_RC"\n')
        marker = fx.tmp / "mail-calls"
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem, extra_env={"MAIL_MARKER": str(marker), "FETCH_RC": str(fetch_rc)})
        return result, marker.read_text().splitlines() if marker.exists() else []

    def test_a_quiet_day_passes_and_an_error_fails(self):
        for fetch_rc, job_rc in ((0, 0), (3, 0), (1, 1)):
            with self.subTest(fetch=fetch_rc):
                result, calls = self.run_job(fetch_rc)
                self.assertEqual(calls[0], "fetch", result.stdout + result.stderr)
                self.assertEqual(result.returncode, job_rc, result.stdout + result.stderr)

    def test_after_a_fetch_it_stamps_what_todays_window_aged_out(self):
        # hoa sd:14647: nothing stamped after the digest dropped mail, so 428 rows stayed undelivered.
        # A failed fetch stamps nothing; a quiet stamp (3) still passes.
        for fetch_rc, expected in ((0, ["fetch", "stamp --through 48h"]), (3, ["fetch", "stamp --through 48h"]),
                                   (1, ["fetch"])):
            with self.subTest(fetch=fetch_rc):
                result, calls = self.run_job(fetch_rc)
                self.assertEqual(calls, expected, result.stdout + result.stderr)


class GenaiTracesArchiveTest(unittest.TestCase):
    """The hourly archive (sd:5775) passes `archive`'s exit 3, nothing to do,
    as 0: an unmounted share must not page every hour. A failed write, exit
    1, still fails the run."""

    def test_the_job_runs_every_hour_so_rotation_cannot_outrun_it(self):
        # 30 backups of 100 MB: a daily run lost files to a 3 GB burst.
        text = (EXAMPLES / "genai-traces-archive.job").read_text()
        schedule = re.search(r'^JOB_SCHEDULE="([^"]+)"', text, re.M).group(1).split()
        self.assertTrue(schedule[0].isdigit(), schedule)
        self.assertEqual(schedule[1:], ["*", "*", "*", "*"])

    def test_the_job_runs_archive_and_passes_only_exit_3(self):
        for archive_rc, job_rc in ((0, 0), (3, 0), (1, 1)):
            with self.subTest(archive=archive_rc):
                fx = Fixture()
                self.addCleanup(fx.destroy)
                script = fx.tmp / "local-telemetry" / "telemetry.sh"
                script.parent.mkdir()
                script.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$ARCHIVE_MARKER"\n'
                                  'exit "$ARCHIVE_RC"\n')
                marker = fx.tmp / "archive-calls"
                job = EXAMPLES / "genai-traces-archive.job"
                fx.write_job(job.stem, job.read_text())
                result = fx.exec_job(job.stem, extra_env={
                    "ARCHIVE_MARKER": str(marker), "ARCHIVE_RC": str(archive_rc)})
                self.assertEqual(result.returncode, job_rc, result.stdout + result.stderr)
                self.assertEqual(marker.read_text().splitlines(), ["archive"])


class BackupVerifyDailyTest(unittest.TestCase):
    """Lead review of sd:13528: before its conf is copied, backup-verify
    exits 3, nothing to check, and the job passed that on, so the runner
    paged data at risk with every backup healthy. The job passes 3 as 0;
    a failed target, exit 1, still fails it."""

    def test_the_job_runs_the_verifier_and_passes_only_exit_3(self):
        for verify_rc, job_rc in ((0, 0), (3, 0), (1, 1)):
            with self.subTest(verify=verify_rc):
                fx = Fixture()
                self.addCleanup(fx.destroy)
                script = fx.tmp / "local-mirror-sync" / "backup-verify.py"
                script.parent.mkdir(exist_ok=True)
                script.write_text("import os, sys\n"
                                  "open(os.environ['VERIFY_MARKER'], 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                                  "sys.exit(int(os.environ['VERIFY_RC']))\n")
                marker = fx.tmp / "verify-calls"
                job = EXAMPLES / "backup-verify-daily.job"
                fx.write_job(job.stem, job.read_text())
                result = fx.exec_job(job.stem, extra_env={
                    "VERIFY_MARKER": str(marker), "VERIFY_RC": str(verify_rc)})
                self.assertEqual(result.returncode, job_rc, result.stdout + result.stderr)
                self.assertEqual(marker.read_text().splitlines(), ["run"])


class TelemetryPushTest(unittest.TestCase):
    """The ten-minute push (sd:12652, sd:13542) passes `push`'s exit 3, mode off,
    as 0; a collector that did not take the points, exit 1, fails it."""

    def test_the_job_runs_push_and_passes_only_exit_3(self):
        for push_rc, job_rc in ((0, 0), (3, 0), (1, 1)):
            with self.subTest(push=push_rc):
                fx = Fixture()
                self.addCleanup(fx.destroy)
                script = fx.tmp / "local-telemetry" / "telemetry.sh"
                script.parent.mkdir()
                script.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$PUSH_MARKER"\n'
                                  'exit "$PUSH_RC"\n')
                marker = fx.tmp / "push-calls"
                job = EXAMPLES / "telemetry-push.job"
                fx.write_job(job.stem, job.read_text())
                result = fx.exec_job(job.stem, extra_env={
                    "PUSH_MARKER": str(marker), "PUSH_RC": str(push_rc)})
                self.assertEqual(result.returncode, job_rc, result.stdout + result.stderr)
                self.assertEqual(marker.read_text().splitlines(), ["push"])


class PollerCadenceTest(unittest.TestCase):
    """The frequent pollers' audited schedules (sd:13542): each wakes
    launchd, and on the hub most read the workflow database.

    service-status stays at 5: the Usage page reads its rows stale after
    15 minutes, and a 10-minute run with a 4-minute bound leaves one late
    run short of that. repo-sync-follow stays at 5: satellites run it, it
    costs one tag fetch, and cswap's refusal count waits on it.
    workspace-mcp-watch stays at 10 (operator, sd:13542). telemetry-push
    goes to 10: its events move once by cursor, so a wider slot loses
    none; only the gauges sample half as often."""

    WANT = {
        "cswap-sync": "*/5 * * * *",
        "service-status": "*/5 * * * *",
        "repo-sync-follow": "*/5 * * * *",
        "telemetry-push": "*/10 * * * *",
        "workspace-mcp-watch": "*/10 * * * *",
    }

    def test_each_poller_runs_on_its_audited_schedule(self):
        for job, schedule in self.WANT.items():
            with self.subTest(job):
                text = (EXAMPLES / f"{job}.job").read_text()
                self.assertIn(f'\nJOB_SCHEDULE="{schedule}"\n', text)


if __name__ == "__main__":
    unittest.main()


def add_mirror(fx, rc):
    """A mirror-sync.sh beside the job's folder that exits rc, when rc is set."""
    if rc is None:
        return
    mirror = fx.tmp / "local-mirror-sync/mirror-sync.sh"
    mirror.parent.mkdir(parents=True, exist_ok=True)
    mirror.write_text(f"#!/bin/sh\nexit {rc}\n")
    mirror.chmod(0o755)


class HourlyBackupGradeTest(unittest.TestCase):
    """The hourly backup grades a failed NAS step data safe (sd:5997).

    The snapshot is verified on the local disk before the NAS step runs, so
    that step failing leaves the data safe, and the run says so with the
    line the wrapper's push reads (ruling on sd:6030). A failed snapshot
    prints no grade: its data is at risk. Both still fail the run.
    """

    JOB = EXAMPLES / "sd-db-backup-hourly.job"
    SAFE = "SD_REPORT_ATTENTION: data safe, one step failed: NAS copy"

    def run_job(self, snapshot_rc, preflight_rc, mirror_rc=None):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        fixed_week(fx)
        add_mirror(fx, mirror_rc)
        # The pack's sd at the default the job names, exiting SNAPSHOT_RC,
        # and the interpreter offsite-verify runs under, exiting PREFLIGHT_RC.
        sd_db = fx.home / "repos/platypeeps/sd-workflow/bin/sd"
        sd_db.parent.mkdir(parents=True)
        sd_db.write_text('#!/bin/sh\nexit "$SNAPSHOT_RC"\n')
        sd_db.chmod(0o755)
        python = fx.tmp / "preflight"
        python.write_text('#!/bin/sh\nexit "$PREFLIGHT_RC"\n')
        python.chmod(0o755)
        write_snapshot(fx.tmp / "backups" / "2026-01-01.1")
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem, {
            "SNAPSHOT_RC": str(snapshot_rc), "PREFLIGHT_RC": str(preflight_rc),
            "SD_DB_PYTHON": str(python),
            "SD_DB_BACKUP_HOURLY_DESTINATION": str(fx.tmp / "backups"),
            "SD_DB_BACKUP_HOURLY_NAS_FOLDER": str(fx.tmp / "nas")})
        return result, (fx.logs / f"{self.JOB.stem}.log").read_text().splitlines()

    def test_a_failed_nas_step_after_the_snapshot_is_graded_data_safe(self):
        result, log = self.run_job(0, 4)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn(self.SAFE, log)

    def test_a_failed_snapshot_is_not_graded(self):
        result, log = self.run_job(5, 0)
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertNotIn(self.SAFE, log)

    def test_a_share_that_does_not_answer_skips_the_copy_with_a_warning(self):
        """REGRESSION (sd:8549). mirror-sync exits 75 when the share does not
        answer; the run passes with one warning line, and offsite-verify
        reports a NAS copy over 3 h old."""
        result, log = self.run_job(0, 0, mirror_rc=75)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(SKIPPED, log)
        self.assertNotIn(self.SAFE, log)

    def publish(self, mirror_body, stale=False, hang=None):
        """Run the job with a real st_step and a mirror-sync stub.

        The NAS already holds the last hour's complete snapshot,
        2026-01-01.1; this hour's, 2026-01-01.2, holds two files. The
        stub copies the pair MIRROR_SYNC_PAIRS names. `hang`
        names a program that hangs on the NAS folder, as a stale smbfs
        mount does (sd:8549), with the probe bound shrunk to 2 s.
        """
        fx = Fixture()
        self.addCleanup(fx.destroy)
        mirror = fx.tmp / "local-mirror-sync/mirror-sync.sh"
        mirror.parent.mkdir(parents=True, exist_ok=True)
        mirror.write_text(
            '#!/bin/sh\n'
            '[ -n "$MIRROR_SYNC_PAIRS" ] || exit 9; src=${MIRROR_SYNC_PAIRS%%|*}\n'
            'rest=${MIRROR_SYNC_PAIRS#*|}; dst=${rest%%|*}\n'
            '[ "$MIRROR_SYNC_ADDITIVE" = 1 ] || exit 8\n'
            # The real mirror-sync probes the share first; the stub's
            # own writes stand clear of a hanging program.
            'PATH=/bin:/usr/bin; mkdir -p "$dst"\n' + mirror_body)
        sd_db = fx.home / "repos/platypeeps/sd-workflow/bin/sd"
        sd_db.parent.mkdir(parents=True)
        sd_db.write_text("#!/bin/sh\nexit 0\n")
        sd_db.chmod(0o755)
        backups = fx.tmp / "backups"
        for name in ("2026-01-01.1", "2026-01-01.2"):
            write_snapshot(backups / name)
        self.nas = fx.tmp / "nas"
        (self.nas / "2026-01-01.1").mkdir(parents=True)
        for name in ("backup-manifest.json", "sd.db"):
            (self.nas / "2026-01-01.1" / name).write_text((backups / "2026-01-01.1" / name).read_text())
        # Proven whole by an earlier run's marker (sd:13184).
        (self.nas / ".whole").mkdir()
        (self.nas / ".whole" / f"2026-01-01.1@{run_of('2026-01-01.1')}").write_text("")
        fixed_week(fx)
        if stale:
            # A copy an earlier hour's bound stopped, of a snapshot since
            # published by the root copy.
            (self.nas / ".incoming/2026-01-01.0").mkdir(parents=True)
            (self.nas / ".incoming/2026-01-01.0/backup-manifest.json").write_text("{}\n")
        env = {"SD_DB_PYTHON": "true", "SD_DB_BACKUP_HOURLY_DESTINATION": str(backups),
               "SD_DB_BACKUP_HOURLY_NAS_FOLDER": str(self.nas)}
        if hang:
            stub = fx.tmp / "hang-bin" / hang
            stub.parent.mkdir()
            real = shutil.which(hang)
            stub.write_text(f'#!/bin/sh\ncase "$*" in *"{self.nas}"*) sleep 30 ;; esac\nexec {real} "$@"\n')
            stub.chmod(0o755)
            env.update(PATH=f"{stub.parent}:{fx.path()}", MIRROR_SYNC_PROBE_TIMEOUT="2")
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        self.started = time.monotonic()
        result = fx.exec_job(self.JOB.stem, env, timeout=40)
        log = (fx.logs / f"{self.JOB.stem}.log").read_text()
        return result, log

    def dated(self):
        return sorted(p.name for p in self.nas.iterdir() if p.name[0].isdigit())

    def test_a_copy_stopped_partway_publishes_no_partial_snapshot(self):
        """REGRESSION (sd:11061): a copy stopped at its 2700 s bound left
        this hour's folder half written under its dated name, and
        offsite-verify, which restores the newest one, failed with the
        last hour's complete snapshot on the share."""
        # Like rsync stopped partway: each folder it reaches gets its
        # manifest, and the database never arrives.
        result, log = self.publish(
            'if [ -f "$src/backup-manifest.json" ]; then cp "$src/backup-manifest.json" "$dst/"\n'
            'else for d in "$src"/*/; do n=$(basename "$d"); [ -e "$dst/$n" ] && continue\n'
            '  mkdir "$dst/$n" && cp "$d/backup-manifest.json" "$dst/$n/"; done; fi\n'
            'exit 124\n')
        self.assertEqual(result.returncode, 124, result.stdout + result.stderr + log)
        self.assertEqual(self.dated(), ["2026-01-01.1"], log)

    def test_a_complete_copy_publishes_the_snapshot_whole(self):
        result, log = self.publish('cp -R "$src/." "$dst/"\n')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertEqual(self.dated(), ["2026-01-01.1", "2026-01-01.2"], log)
        self.assertEqual((self.nas / "2026-01-01.2" / "sd.db").read_text(), "2026-01-01.2\n")
        self.assertEqual(list((self.nas / ".incoming").iterdir()), [], log)

    def test_the_job_deletes_nothing_under_incoming_it_did_not_stage_this_run(self):
        """sd:11061 review: the job cannot tell a stopped copy of its own
        from anything else in .incoming, so it deletes neither."""
        result, log = self.publish('cp -R "$src/." "$dst/"\n', stale=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertTrue((self.nas / ".incoming/2026-01-01.0/backup-manifest.json").is_file(), log)

    def test_a_share_that_hangs_before_the_copy_skips_it_with_a_warning(self):
        """sd:11061 review: the staging folder is made on the share before
        mirror-sync's probe runs. On a stale mount it hung to the 2700 s
        bound and failed the run, where mirror-sync's probe skips it
        with a warning (sd:8549)."""
        result, log = self.publish('cp -R "$src/." "$dst/"\n', hang="mkdir")
        self.assertLess(time.monotonic() - self.started, 20, log)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertIn(SKIPPED, log)
        self.assertEqual(self.dated(), ["2026-01-01.1"], log)

    def test_a_share_that_hangs_at_its_listing_skips_it_with_a_warning(self):
        # sd:13184: the newest NAS name is read before any copy, under
        # the same probe bound as the other share steps.
        result, log = self.publish('cp -R "$src/." "$dst/"\n', hang="ls")
        self.assertLess(time.monotonic() - self.started, 20, log)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertIn(SKIPPED, log)
        self.assertEqual(self.dated(), ["2026-01-01.1"], log)

    def test_a_share_that_hangs_at_the_rename_skips_it_with_a_warning(self):
        result, log = self.publish('cp -R "$src/." "$dst/"\n', hang="mv")
        self.assertLess(time.monotonic() - self.started, 20, log)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertIn(SKIPPED, log)


#: The warning line a backup job prints when the share does not answer.
SKIPPED = "warning: NAS copy skipped: the share did not answer"


class NightlyBackupGradeTest(unittest.TestCase):
    """The nightly backup grades a failed NAS copy data safe (sd:6030).

    Same contract as the hourly job: the snapshot is verified on the local
    disk before the optional NAS copy runs, so that copy failing leaves the
    data safe. A failed snapshot prints no grade. Both still fail the run.
    """

    JOB = EXAMPLES / "sd-db-backup.job"
    SAFE = "SD_REPORT_ATTENTION: data safe, one step failed: NAS copy"
    # Run exits 0; the line opens one Reports row, and a repeat folds
    # into it, as its text carries no date (sd:11328).
    SKIP_ALERT = ("SD_REPORT_ATTENTION: data safe, NAS copy skipped:"
                  " the share did not answer; the next run retries")
    BOUND_ALERT = ("SD_REPORT_ATTENTION: data safe, NAS copy stopped at its"
                   " 5400 s bound; the next run goes on")

    def run_job(self, snapshot_rc, preflight_rc, nas=True, env_sh=False, mirror_rc=None,
                step_rc=None):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        add_mirror(fx, mirror_rc)
        self.steps = fx.tmp / "steps"
        if step_rc is not None:
            # A recording st_step: it logs its bound, then fails with
            # step_rc, or runs the command when step_rc is 0.
            (fx.tmp / "lib/bounded.sh").write_text(
                f'st_step() {{ echo "$1" >> "{self.steps}"; shift\n'
                f'  [ {step_rc} -eq 0 ] || return {step_rc}; "$@"; }}\n'
                'st_bounded() { shift; "$@"; }\n')
        sd_db = fx.home / "repos/platypeeps/sd-workflow/bin/sd"
        sd_db.parent.mkdir(parents=True)
        sd_db.write_text('#!/bin/sh\nexit "$SNAPSHOT_RC"\n')
        sd_db.chmod(0o755)
        python = fx.tmp / "preflight"
        python.write_text('#!/bin/sh\nexit "$PREFLIGHT_RC"\n')
        python.chmod(0o755)
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        env = {"SNAPSHOT_RC": str(snapshot_rc), "PREFLIGHT_RC": str(preflight_rc),
               "SD_DB_PYTHON": str(python), "SD_DB_BACKUP_DESTINATION": str(fx.tmp / "backups")}
        if nas and env_sh:
            shell = fx.home / ".config/shell"
            shell.mkdir(parents=True)
            (shell / "env.sh").write_text(f'export SD_DB_BACKUP_NAS_FOLDER="{fx.tmp / "nas"}"\n')
        elif nas:
            env["SD_DB_BACKUP_NAS_FOLDER"] = str(fx.tmp / "nas")
        result = fx.exec_job(self.JOB.stem, env)
        return result, (fx.logs / f"{self.JOB.stem}.log").read_text().splitlines()

    def test_a_failed_nas_copy_after_the_snapshot_is_graded_data_safe(self):
        result, log = self.run_job(0, 4)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn(self.SAFE, log)

    def test_a_failed_snapshot_is_not_graded(self):
        result, log = self.run_job(5, 0)
        self.assertEqual(result.returncode, 5, result.stdout + result.stderr)
        self.assertNotIn(self.SAFE, log)

    def test_a_share_that_does_not_answer_skips_the_copy_with_one_alert(self):
        """REGRESSION (sd:8549): mirror-sync's 75 is a skip, not a failure.
        REGRESSION (sd:11328): the skip printed a warning alone, so the
        off-box copy lagged with nothing in Reports."""
        result, log = self.run_job(0, 0, mirror_rc=75)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([line for line in log if line.startswith("SD_REPORT_ATTENTION")],
                         [self.SKIP_ALERT], log)
        self.assertNotIn(self.SAFE, log)

    def test_the_snapshot_copy_runs_under_a_bound_inside_the_job_limit(self):
        """REGRESSION (sd:11057): the copy had no bound, so a slow share
        ran the job into its 2 h limit, which fails it ungraded."""
        result, log = self.run_job(0, 0, mirror_rc=0, step_rc=0)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.steps.is_file(), log)
        bound = int(self.steps.read_text().split()[0])
        self.assertLess(bound, 2 * 3600 - 15 * 60, "leave the snapshot its time")

    def test_the_run_and_its_copy_bound_stay_out_of_the_bulk_window(self):
        """REGRESSION (sd:11551): at 02:10 the copy shared the share with
        nas-full-copy (23:00 to 05:00); it took 75 min on 11-28 and 11-29
        and moved no data for 1800 s on 11-30 and 12-01, so offsite-verify
        found the newest NAS snapshot 51.8 h old. The window and the times
        are read from the files, not pinned here."""
        script = (FOLDER.parent / "local-mirror-sync/nas-full-copy.sh").read_text()
        start = int(re.search(r"^START_HOUR=(\d+)$", script, re.M).group(1)) * 60
        # The script stops rsync at END_HOUR, then grants 2 min of kill grace.
        end = int(re.search(r"^END_HOUR=(\d+)$", script, re.M).group(1)) * 60 + 2

        def at(job):
            minute, hour = re.search(r'^JOB_SCHEDULE="(\d+) (\d+) \* \* \*"$',
                                     (EXAMPLES / job).read_text(), re.M).groups()
            return int(hour) * 60 + int(minute)

        def busy(minute):
            minute %= 24 * 60
            return minute >= start or minute < end if start > end else start <= minute < end

        bound = int(re.search(r'st_step (\d+) sh \\"\$ROOT/\.\./local-mirror-sync/sd-backup-publish\.sh\\" nightly',
                              self.JOB.read_text()).group(1))
        # The runner starts sd-db-backup first; the step is manual (sd:13704).
        run = at("runner-backup-nightly.job")
        self.assertFalse(busy(run), f"sd-db-backup starts at minute {run}, inside "
                         f"nas-full-copy's window {start}..{end}")
        self.assertFalse(busy(run + bound // 60), "the copy's bound reaches the window")
        steps = re.search(r'runner ([\w -]+)"', (EXAMPLES / "runner-backup-nightly.job").read_text())
        order = steps.group(1).split()
        self.assertLess(order.index("sd-db-backup"), order.index("offsite-verify"),
                        "verify reads tonight's copy")

    def test_a_copy_stopped_at_its_bound_warns_and_passes(self):
        """sd:11057: the snapshot is verified and local; the next night's
        additive copy goes on, and offsite-verify catches a second miss."""
        result, log = self.run_job(0, 0, mirror_rc=0, step_rc=124)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + "\n".join(log))
        self.assertEqual([line for line in log if line.startswith("SD_REPORT_ATTENTION")],
                         [self.BOUND_ALERT], log)
        self.assertNotIn(self.SAFE, log)

    def test_a_failed_copy_still_fails_the_run(self):
        result, log = self.run_job(0, 0, mirror_rc=1)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(self.SAFE, log)

    def test_a_nas_folder_set_in_env_sh_reaches_the_job(self):
        # A launchd run's settings come from env.sh; the job file reads them
        # when it loads, so env.sh must come first.
        result, log = self.run_job(0, 4, env_sh=True)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn(self.SAFE, log)

    def test_the_job_copies_the_snapshot_folder_and_nothing_else(self):
        """REGRESSION (sd:10899): the bulk copy of Backup ran in this
        job's process group; on 2026-11-26 it held the run to the 2 h
        limit after the snapshot was verified and on the NAS. The job now
        runs mirror-sync once, for the snapshot pair it names; a bulk
        run here hangs, so a job that still ran one would time out."""
        fx = Fixture()
        self.addCleanup(fx.destroy)
        mirror = fx.tmp / "local-mirror-sync/mirror-sync.sh"
        mirror.parent.mkdir(parents=True, exist_ok=True)
        calls = fx.tmp / "calls"
        mirror.write_text(
            '#!/bin/sh\n'
            f'printf "%s|%s\\n" "${{MIRROR_SYNC_CONF:-}}" "$MIRROR_SYNC_PAIRS" >> "{calls}"\n'
            '[ -n "$MIRROR_SYNC_PAIRS" ] || { sleep 30; exit 0; }\n'
            'src=${MIRROR_SYNC_PAIRS%%|*}; rest=${MIRROR_SYNC_PAIRS#*|}; dst=${rest%%|*}\n'
            'mkdir -p "$dst" && cp -R "$src/." "$dst/"\n')
        sd_db = fx.home / "repos/platypeeps/sd-workflow/bin/sd"
        sd_db.parent.mkdir(parents=True)
        sd_db.write_text("#!/bin/sh\nexit 0\n")
        sd_db.chmod(0o755)
        backups = fx.tmp / "backups"
        (backups / "2026-01-01.1").mkdir(parents=True)
        (backups / "2026-01-01.1" / "db.sqlite").write_text("db\n")
        (backups / "2026-01-01.1" / "backup-manifest.json").write_text(
            json.dumps({"run_id": run_of("2026-01-01.1")}) + "\n")
        nas = fx.tmp / "nas"
        nas.mkdir()
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem, {
            "SD_DB_PYTHON": "true", "SD_DB_BACKUP_DESTINATION": str(backups),
            "SD_DB_BACKUP_NAS_FOLDER": str(nas), "CRON_JOBS_JOB_TIMEOUT": "10s"}, timeout=40)
        log = (fx.logs / f"{self.JOB.stem}.log").read_text()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertTrue((nas / "sd-backups/2026-01-01.1/db.sqlite").is_file(), log)
        self.assertNotIn(self.SKIP_ALERT, log)
        snap = backups / "2026-01-01.1"
        self.assertEqual(calls.read_text(),
                         f"|{snap}|{nas}/sd-backups/.incoming/2026-01-01.1|runner-journal/*.lock\n"
                         f"|{backups}|{nas}/sd-backups|runner-journal/*.lock\n")

    def publish(self, mirror_body, hang=None, incoming=None, hang_on=None):
        """Run the job with a real st_step and a mirror-sync stub.

        The NAS already holds last night's complete snapshot, 2026-01-01;
        tonight's, 2026-01-02, holds two files. `hang` names a program
        that hangs on the NAS folder, as a stale smbfs mount does
        (sd:8549), with the probe bound shrunk to 2 s. `incoming` gets
        the NAS's .incoming folder and the snapshot root, to stage what
        an earlier night left there. `hang_on` names the hanging folder
        under the fixture, the NAS's sd-backups when unset.
        """
        fx = Fixture()
        self.addCleanup(fx.destroy)
        mirror = fx.tmp / "local-mirror-sync/mirror-sync.sh"
        mirror.parent.mkdir(parents=True, exist_ok=True)
        mirror.write_text(
            '#!/bin/sh\n'
            'src=${MIRROR_SYNC_PAIRS%%|*}; rest=${MIRROR_SYNC_PAIRS#*|}; dst=${rest%%|*}\n'
            # The real mirror-sync probes the share first; the stub's
            # own writes stand clear of a hanging program.
            'PATH=/bin:/usr/bin; mkdir -p "$dst"\n' + mirror_body)
        sd_db = fx.home / "repos/platypeeps/sd-workflow/bin/sd"
        sd_db.parent.mkdir(parents=True)
        sd_db.write_text("#!/bin/sh\nexit 0\n")
        sd_db.chmod(0o755)
        backups = fx.tmp / "backups"
        for name in ("2026-01-01", "2026-01-02"):
            (backups / name).mkdir(parents=True)
            (backups / name / "backup-manifest.json").write_text(json.dumps({"run_id": run_of(name)}) + "\n")
            (backups / name / "sd.db").write_text(name + "\n")
        self.nas = fx.tmp / "nas" / "sd-backups"
        (self.nas / "2026-01-01").mkdir(parents=True)
        for name in ("backup-manifest.json", "sd.db"):
            (self.nas / "2026-01-01" / name).write_text((backups / "2026-01-01" / name).read_text())
        self.outside = fx.tmp / "outside"
        (self.outside / "keep").mkdir(parents=True)
        if incoming:
            (self.nas / ".incoming").mkdir()
            incoming(self.nas / ".incoming", str(backups))
        env = {"SD_DB_PYTHON": "true", "SD_DB_BACKUP_DESTINATION": str(backups),
               "SD_DB_BACKUP_NAS_FOLDER": str(fx.tmp / "nas")}
        if hang:
            stub = fx.tmp / "hang-bin" / hang
            stub.parent.mkdir()
            real = shutil.which(hang)
            where = fx.tmp / hang_on if hang_on else self.nas
            stub.write_text(f'#!/bin/sh\ncase "$*" in *"{where}"*) sleep 30 ;; esac\nexec {real} "$@"\n')
            stub.chmod(0o755)
            env.update(PATH=f"{stub.parent}:{fx.path()}", MIRROR_SYNC_PROBE_TIMEOUT="2")
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        self.started = time.monotonic()
        result = fx.exec_job(self.JOB.stem, env, timeout=40)
        log = (fx.logs / f"{self.JOB.stem}.log").read_text()
        return result, log

    def dated(self):
        return sorted(p.name for p in self.nas.iterdir() if p.name[0].isdigit())

    def test_a_copy_stopped_partway_publishes_no_partial_snapshot(self):
        """REGRESSION (sd:11057 review): a copy stopped at the bound left
        tonight's folder half written under its dated name, and
        offsite-verify, which restores the newest one, failed the morning
        with last night's complete snapshot on the share."""
        # Like rsync stopped partway: each folder it reaches gets its
        # manifest, and the database never arrives.
        result, log = self.publish(
            'if [ -f "$src/backup-manifest.json" ]; then cp "$src/backup-manifest.json" "$dst/"\n'
            'else for d in "$src"/*/; do n=$(basename "$d"); [ -e "$dst/$n" ] && continue\n'
            '  mkdir "$dst/$n" && cp "$d/backup-manifest.json" "$dst/$n/"; done; fi\n'
            'exit 124\n')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertIn("stopped at its", log)
        self.assertEqual(self.dated(), ["2026-01-01"], log)

    def test_a_root_copy_stopped_after_the_publish_keeps_tonight_newest(self):
        """sd:11057 review: the root copy after the publish brings only
        older folders, so stopping it leaves tonight's snapshot whole."""
        result, log = self.publish(
            '[ -f "$src/backup-manifest.json" ] || exit 124\n'
            'cp -R "$src/." "$dst/"\n')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertIn("stopped at its", log)
        self.assertEqual(self.dated(), ["2026-01-01", "2026-01-02"], log)
        self.assertEqual((self.nas / "2026-01-02" / "sd.db").read_text(), "2026-01-02\n")

    def test_a_complete_copy_publishes_the_snapshot_whole(self):
        result, log = self.publish('cp -R "$src/." "$dst/"\n')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertEqual(self.dated(), ["2026-01-01", "2026-01-02"], log)
        self.assertEqual((self.nas / "2026-01-02" / "sd.db").read_text(), "2026-01-02\n")
        self.assertFalse((self.nas / ".incoming" / "2026-01-02").exists(), log)
        self.assertFalse((self.nas / ".incoming" / "2026-01-02.owner").exists(), log)

    def test_a_share_that_hangs_before_the_copy_skips_it_with_a_warning(self):
        """REGRESSION (sd:11066): the staging folder is made on the share
        before mirror-sync's probe runs. On a stale mount it hung to the
        5400 s bound, where mirror-sync's probe skips with a warning."""
        result, log = self.publish('cp -R "$src/." "$dst/"\n', hang="mkdir")
        self.assertLess(time.monotonic() - self.started, 20, log)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertIn(self.SKIP_ALERT, log)
        self.assertEqual(self.dated(), ["2026-01-01"], log)

    def test_a_share_that_hangs_on_read_skips_before_the_preflight(self):
        """REGRESSION (sd:11328): nothing probed the share before the
        preflight, which runs outside every bound, so a share that hangs
        reads held the run to the 2 h job limit and failed it ungraded."""
        result, log = self.publish('cp -R "$src/." "$dst/"\n', hang="ls", hang_on="nas")
        self.assertLess(time.monotonic() - self.started, 20, log)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertIn(self.SKIP_ALERT, log)
        self.assertEqual(self.dated(), ["2026-01-01"], log)

    def test_a_share_that_hangs_at_the_rename_skips_it_with_a_warning(self):
        """REGRESSION (sd:11066): the rename into the dated name hung the
        same way, unbounded."""
        result, log = self.publish('cp -R "$src/." "$dst/"\n', hang="mv")
        self.assertLess(time.monotonic() - self.started, 20, log)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertIn(self.SKIP_ALERT, log)
        self.assertEqual(self.dated(), ["2026-01-01"], log)

    def test_a_part_this_job_staged_is_deleted_a_later_night(self):
        """REGRESSION (sd:11067): a copy a bound stopped left its part in
        .incoming, and a later night, staging another name, never
        deleted it: up to a whole snapshot each time."""
        def stage(inc, root):
            (inc / "2025-12-31").mkdir()
            (inc / "2025-12-31" / "sd.db").write_text("part\n")
            (inc / "2025-12-31.owner").write_text(root)
        result, log = self.publish('cp -R "$src/." "$dst/"\n', incoming=stage)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        self.assertEqual(sorted(p.name for p in (self.nas / ".incoming").iterdir()), [], log)

    def test_a_stopped_copy_leaves_an_owner_file_naming_the_root(self):
        result, log = self.publish('[ -f "$src/backup-manifest.json" ] || exit 9\n'
                                   'cp "$src/backup-manifest.json" "$dst/"; exit 124\n')
        self.assertIn("stopped at its", log)
        owner = self.nas / ".incoming" / "2026-01-02.owner"
        self.assertEqual(owner.read_text(), str(self.nas.parent.parent / "backups"), log)
        self.assertTrue((self.nas / ".incoming" / "2026-01-02").is_dir(), log)

    def test_a_failed_owner_write_stages_no_copy(self):
        """REGRESSION (sd:11067 review): the staging chain went on past a
        failed owner write and copied a part no later night could prove
        it staged, so it stayed for good."""
        def stage(inc, root):
            (inc / "2026-01-02.owner").mkdir()  # the write into it fails
        result, log = self.publish('cp -R "$src/." "$dst/"\n', incoming=stage)
        self.assertNotEqual(result.returncode, 0, log)
        self.assertIn(self.SAFE, log)
        self.assertFalse((self.nas / ".incoming" / "2026-01-02").exists(), log)
        self.assertEqual(self.dated(), ["2026-01-01"], log)

    def test_a_failed_incoming_folder_fails_the_run(self):
        def stage(inc, root):
            inc.rmdir()
            inc.write_text("not a folder\n")
        result, log = self.publish('cp -R "$src/." "$dst/"\n', incoming=stage)
        self.assertNotEqual(result.returncode, 0, log)
        self.assertIn(self.SAFE, log)
        self.assertEqual(self.dated(), ["2026-01-01"], log)

    def locked_part(self, inc, root, name):
        """An owned part a delete cannot remove: its folder is read-only."""
        (inc / name).mkdir()
        (inc / name / "sd.db").write_text("part\n")
        (inc / f"{name}.owner").write_text(root)
        (inc / name).chmod(0o555)
        self.addCleanup((inc / name).chmod, 0o755)

    def test_a_failed_delete_keeps_the_owner_file(self):
        """REGRESSION (sd:11067 review): the owner file went even when the
        part's delete failed, and the rest of the part lost its proof."""
        result, log = self.publish('cp -R "$src/." "$dst/"\n',
                                   incoming=lambda inc, root: self.locked_part(inc, root, "2025-12-31"))
        self.assertTrue((self.nas / ".incoming" / "2025-12-31.owner").is_file(), log)
        self.assertNotEqual(result.returncode, 0, log)
        self.assertIn(self.SAFE, log)

    def test_a_failed_delete_before_the_last_part_fails_the_run(self):
        """sd:11067 review class: the loop's exit was the last part's, so
        an earlier part's failed delete read as success."""
        def stage(inc, root):
            self.locked_part(inc, root, "2025-12-30")
            (inc / "2025-12-31").mkdir()
            (inc / "2025-12-31.owner").write_text(root)
        result, log = self.publish('cp -R "$src/." "$dst/"\n', incoming=stage)
        self.assertNotEqual(result.returncode, 0, log)
        self.assertIn(self.SAFE, log)
        self.assertFalse((self.nas / ".incoming" / "2025-12-31").exists(), log)
        self.assertTrue((self.nas / ".incoming" / "2025-12-30.owner").is_file(), log)
        self.assertEqual(self.dated(), ["2026-01-01", "2026-01-02"], log)

    def test_the_job_deletes_nothing_in_incoming_it_cannot_prove_it_staged(self):
        """sd:11061 review: no blind rm. A part with no owner file, an
        owner file naming another root, a name that is not a dated
        folder, and a link out of .incoming all stay."""
        def stage(inc, root):
            for name in ("2025-12-29", "2025-12-30", "notes"):
                (inc / name).mkdir()
                (inc / name / "f").write_text("x\n")
            (inc / "2025-12-30.owner").write_text("/elsewhere/sd-backups")
            (inc / "notes.owner").write_text(root)
            (inc / "...owner").write_text(root)
            (inc / "..owner").write_text(root)
            (inc / "2025-12-28").symlink_to(self.outside)
            (inc / "2025-12-28.owner").write_text(root)
        result, log = self.publish('cp -R "$src/." "$dst/"\n', incoming=stage)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + log)
        left = sorted(p.name for p in (self.nas / ".incoming").iterdir())
        self.assertEqual(left, ["...owner", "..owner", "2025-12-29", "2025-12-30",
                                "2025-12-30.owner", "notes", "notes.owner"], log)
        self.assertTrue((self.outside / "keep").is_dir(), log)
        self.assertEqual(self.dated(), ["2026-01-01", "2026-01-02"], log)

    def test_the_example_bulk_pair_leaves_the_snapshot_folder_out(self):
        """sd:9070: the job copies sd-backups itself, so the example's one
        bulk pair leaves it out and does not copy it twice."""
        pairs = [line.split("|") for line in (FOLDER.parent / "local-mirror-sync/mirrors-nas.conf.example")
                 .read_text().splitlines() if line and not line.startswith("#")]
        self.assertEqual(len(pairs), 1, pairs)
        self.assertIn("/sd-backups", pairs[0][2].split(","), pairs[0])

    def test_without_a_nas_folder_the_job_is_the_snapshot_alone(self):
        result, log = self.run_job(0, 4, nas=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn(self.SAFE, log)


class NasBulkCopyJobTest(unittest.TestCase):
    """mirror-sync-nas copies the rest of Backup to the NAS (sd:10899).

    It ran inside sd-db-backup until a slow share held that job to its
    2 h limit; apart, a slow share fails this job alone. A share that
    does not answer (75) warns and passes; any other failure fails the
    run, graded data safe: the folder is still on the local disk.
    """

    JOB = EXAMPLES / "mirror-sync-nas.job"
    SAFE = "SD_REPORT_ATTENTION: data safe, one step failed: NAS copy"
    # Run exits 0; the line opens one Reports row, and a repeat folds
    # into it, as its text carries no date (sd:11328).
    SKIP_ALERT = ("SD_REPORT_ATTENTION: data safe, NAS copy skipped:"
                  " the share did not answer; the next run retries")
    BOUND_ALERT = ("SD_REPORT_ATTENTION: data safe, NAS copy stopped at its"
                   " 5400 s bound; the next run goes on")

    def run_job(self, preflight_rc=0, mirror_rc=0, nas=True):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        mirror = fx.tmp / "local-mirror-sync/mirror-sync.sh"
        mirror.parent.mkdir(parents=True, exist_ok=True)
        self.calls = fx.tmp / "calls"
        mirror.write_text(
            '#!/bin/sh\n'
            'printf "%s %s %s %s\\n" "$MIRROR_SYNC_CONF" "$MIRROR_SYNC_ADDITIVE" '
            f'"$MIRROR_SYNC_PAIR_BOUND" "$*" >> "{self.calls}"\n'
            f'exit {mirror_rc}\n')
        python = fx.tmp / "preflight"
        python.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" > "{fx.tmp / "preflight.args"}"\n'
                          f'exit {preflight_rc}\n')
        python.chmod(0o755)
        self.preflight_args = fx.tmp / "preflight.args"
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        env = {"SD_DB_PYTHON": str(python)}
        if nas:
            env["SD_DB_BACKUP_NAS_FOLDER"] = str(fx.tmp / "nas")
        self.nas = fx.tmp / "nas"
        result = fx.exec_job(self.JOB.stem, env)
        return result, (fx.logs / f"{self.JOB.stem}.log").read_text().splitlines()

    def test_the_copy_is_the_bulk_list_additive_and_bounded(self):
        result, _log = self.run_job()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        conf, additive, bound, verb = self.calls.read_text().split()
        self.assertEqual((conf, additive, verb), ("mirrors-nas.conf", "1", "sync"))
        pairs = [line for line in (FOLDER.parent / "local-mirror-sync/mirrors-nas.conf.example")
                 .read_text().splitlines() if line and not line.startswith("#")]
        self.assertGreater(int(bound), 0)
        # The runner's default 2 h limit, less ten minutes for the probes.
        self.assertLessEqual(int(bound) * len(pairs), 2 * 3600 - 600)

    def test_the_preflight_checks_the_nas_folder_first(self):
        result, log = self.run_job(preflight_rc=4)
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertIn(f"--destination {self.nas}", self.preflight_args.read_text())
        self.assertFalse(self.calls.exists())
        self.assertIn(self.SAFE, log)

    def test_a_share_that_does_not_answer_warns_and_passes(self):
        result, log = self.run_job(mirror_rc=75)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("warning: Backup copy to the NAS did not finish (bound or share)", log)
        self.assertNotIn(self.SAFE, log)

    def test_a_failed_copy_fails_the_run_graded_data_safe(self):
        result, log = self.run_job(mirror_rc=1)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(self.SAFE, log)

    def test_without_a_nas_folder_the_run_fails_naming_it(self):
        """Review (sd:10899): a plain hub seeds this job from the example.
        Passing with nothing copied hid a hub that never set the folder;
        the run fails, naming the variable and both remedies."""
        result, log = self.run_job(nas=False)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertFalse(self.calls.exists())
        text = "\n".join(log)
        self.assertIn("SD_DB_BACKUP_NAS_FOLDER is not set", text)
        self.assertIn("env.sh", text)
        self.assertIn("mirror-sync-nas.job", text)
        self.assertNotIn(self.SAFE, log)


# A pack `sd` that fails with LOCKED_RC and the given message for its first
# SD_FAILS runs, then passes; each run appends its words to PACK_MARKER.
FLAKY_SD = """#!/bin/sh
printf '%s\\n' "$*" >> "$PACK_MARKER"
n=$(wc -l < "$PACK_MARKER")
if [ "$n" -le "$SD_FAILS" ]; then
  echo "error: $SD_MESSAGE" >&2
  exit 1
fi
echo synced
"""


def locked(times):
    """A stand-in for subprocess.run whose first `times` runs lose the lock."""
    def run(argv, **_kw):
        run.calls += 1
        locked_out = run.calls <= times
        return subprocess.CompletedProcess(
            argv, 1 if locked_out else 0,
            b"error: database is locked\n" if locked_out else b"synced\n")
    run.calls = 0
    return run


class ShadowSyncLockRetryTest(unittest.TestCase):
    """A run that loses the lock to another writer retries (sd:8437, sd:8550).

    `sd shadow sync` already waits about a minute for the lock; a run still
    locked out after that is retried up to SHADOW_SYNC_RETRIES times (default
    4), SHADOW_SYNC_RETRY_WAIT seconds apart (default 120). Any other
    failure fails at once, as before.
    """

    JOB = EXAMPLES / "shadow-sync-hourly.job"

    def run_job(self, fails, message):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        pack, marker = fx.tmp / "custom-pack", fx.tmp / "pack-ran"
        sd = pack / "bin" / "sd"
        sd.parent.mkdir(parents=True)
        sd.write_text(FLAKY_SD)
        sd.chmod(0o755)
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{pack}"\nexport PACK_MARKER="{marker}"\n')
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem, {
            "SD_FAILS": str(fails), "SD_MESSAGE": message,
            "SHADOW_SYNC_RETRY_WAIT": "0"})
        runs = marker.read_text().splitlines() if marker.exists() else []
        return result, runs

    def test_the_default_wait_is_two_minutes(self):
        waits = []
        sd_steps.shadow_sync({"SD_PACK_ROOT": "/nonexistent.example.test"}, run=locked(5),
                             sleep=waits.append)
        self.assertEqual(waits, [120] * 4)

    def test_a_locked_run_is_retried_once_and_passes(self):
        result, runs = self.run_job(1, "database is locked")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(runs, ["shadow sync --strict"] * 2)

    def test_the_default_is_four_retries(self):
        run = locked(9)
        self.assertEqual(sd_steps.shadow_sync({}, run=run, sleep=lambda _s: None), 1)
        self.assertEqual(run.calls, 5)

    def test_a_retry_count_that_is_no_number_fails(self):
        for value in ("-1", "x", "1e3", "\u0664", " 4"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    sd_steps.count({"SHADOW_SYNC_RETRIES": value}, "SHADOW_SYNC_RETRIES", 4)

    def test_a_run_locked_four_times_passes(self):
        # A 30-minute ship holds the lock past one retry (sd:8550).
        result, runs = self.run_job(4, "database is locked")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(runs), 5)

    def test_a_run_locked_five_times_fails(self):
        result, runs = self.run_job(5, "database is locked")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(runs), 5)

    def test_any_other_failure_is_not_retried(self):
        result, runs = self.run_job(1, "collection failed")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(runs, ["shadow sync --strict"])


class SdStepsHelpTest(unittest.TestCase):
    """Convention 1: help exits 0, a bare or unknown call exits 1."""

    def test_help_and_bare_calls(self):
        script = FOLDER / "sd_steps.py"
        for args, rc, stream in ((["help"], 0, "stdout"), ([], 1, "stderr"), (["bogus"], 1, "stderr")):
            with self.subTest(args=args):
                run = subprocess.run([sys.executable, str(script), *args], capture_output=True,
                                     text=True, timeout=30)
                self.assertEqual(run.returncode, rc)
                self.assertIn("shadow-sync", getattr(run, stream))


class RunnerStepNamesTest(unittest.TestCase):
    """sd:13704: a runner step is a job name, never a path or an option."""

    def test_a_step_that_is_no_job_name_is_refused_before_any_run(self):
        ran = []
        for steps in ([], [""], ["../x"], ["-h"], ["a b"], ["job\nx"], ["\u00fcber"],
                      ["UPPER"], ["a" * 5000 + "/"], ["ok-job", "../x"]):
            with self.subTest(steps=steps):
                with self.assertRaises(ValueError):
                    sd_steps.runner({"HOME": "/nonexistent.example.test"}, steps,
                                    run=lambda *a, **k: ran.append(a))
        self.assertEqual(ran, [])


class SkillIntakeWeeklyTest(unittest.TestCase):
    """system sd:13408: the weekly watched-repo review runs the pack's
    `sd skill intake --review-watched --json`; a pack without the flag
    skips, and a pack whose help fails fails the run.

    The verb exits 0 when a repository's review fails (pack sd:13302),
    so the job reads its report: a failed entry, an outcome it does not
    know, or a report it cannot read fails the run (review, sd:13408).
    """

    JOB = EXAMPLES / "skill-intake-weekly.job"
    REVIEWED = {"url": "https://example.test/a/b", "outcome": "reviewed", "result": "3 commits"}
    UNCHANGED = {"url": "https://example.test/a/c", "outcome": "unchanged", "result": "no change"}
    FAILED = {"url": "https://example.test/a/d", "outcome": "failed", "why": "the review run exited 1"}

    def run_job(self, help_text, help_rc=0, review_rc=0, report=None):
        import json
        fx = Fixture()
        self.addCleanup(fx.destroy)
        pack = fx.tmp / "pack"
        sd = pack / "bin" / "sd"
        sd.parent.mkdir(parents=True)
        sd.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$SD_MARKER"\n'
                      'case "$*" in *--help*) printf "%s\\n" "$HELP_TEXT"; exit "$HELP_RC" ;; esac\n'
                      'printf "%s\\n" "$REVIEW_JSON"\nexit "$REVIEW_RC"\n')
        sd.chmod(0o755)
        marker = fx.tmp / "sd-calls"
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{pack}"\n')
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        if report is None:
            report = {"reviewed": [self.REVIEWED]}
        result = fx.exec_job(self.JOB.stem, extra_env={
            "SD_MARKER": str(marker), "HELP_TEXT": help_text,
            "HELP_RC": str(help_rc), "REVIEW_RC": str(review_rc),
            "REVIEW_JSON": report if isinstance(report, str) else json.dumps(report)})
        return result, marker.read_text().splitlines() if marker.exists() else []

    def test_a_pack_with_the_flag_runs_the_review(self):
        for review_rc in (0, 1):
            with self.subTest(review=review_rc):
                result, calls = self.run_job("  --review-watched  the weekly step", review_rc=review_rc)
                self.assertEqual(calls, ["skill intake --help", "skill intake --review-watched --json"],
                                 result.stdout + result.stderr)
                self.assertEqual(result.returncode, review_rc, result.stdout + result.stderr)

    def test_a_failed_review_fails_the_run(self):
        flag = "  --review-watched  the weekly step"
        for name, entries, rc in (("none watched", [], 0),
                                  ("all fine", [self.REVIEWED, self.UNCHANGED], 0),
                                  ("one failed", [self.REVIEWED, self.FAILED], 1),
                                  ("all failed", [self.FAILED, dict(self.FAILED, url="https://example.test/x/y")], 1),
                                  ("unknown outcome", [dict(self.REVIEWED, outcome="reviewed-ish")], 1),
                                  ("entry not an object", ["failed"], 1)):
            with self.subTest(name):
                result, _calls = self.run_job(flag, report={"reviewed": entries})
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, rc, out)
                if rc:
                    self.assertIn("failed:", out)
        result, _calls = self.run_job(flag, report={"reviewed": [self.REVIEWED, self.FAILED]})
        self.assertIn("https://example.test/a/d failed the review run exited 1", result.stdout + result.stderr)

    def test_a_non_ascii_multiline_entry_prints_on_one_line(self):
        entry = dict(self.FAILED, url="https://example.test/\u00fc/b", why="line one\n<b>two</b>")
        with mock.patch.dict(os.environ, {"LC_ALL": "C", "LANG": "C"}):
            result, _calls = self.run_job("--review-watched", report={"reviewed": [entry]})
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, out)
        self.assertIn("https://example.test/\u00fc/b failed line one <b>two</b>\n", out)
        self.assertIn("failed: 1 of 1 watched repositories", out)

    def test_an_unreadable_report_fails_the_run(self):
        flag = "  --review-watched  the weekly step"
        for report in ("", "not json", "[]", '{"reviewed": {}}', '{"other": []}', "null"):
            with self.subTest(report=report):
                result, _calls = self.run_job(flag, report=report)
                out = result.stdout + result.stderr
                self.assertEqual(result.returncode, 1, out)
                self.assertIn("failed: unreadable --review-watched report", out)

    def test_a_pack_without_the_flag_skips_and_exits_0(self):
        result, calls = self.run_job("  --refresh URL  judge every skill")
        self.assertEqual(calls, ["skill intake --help"], result.stdout + result.stderr)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("skipped: the pack has no sd skill intake --review-watched",
                      result.stdout + result.stderr)

    def test_a_pack_whose_help_fails_fails_the_run(self):
        result, calls = self.run_job("--review-watched", help_rc=2)
        self.assertEqual(calls, ["skill intake --help"], result.stdout + result.stderr)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_it_is_weekly_and_off_the_02xx_slot(self):
        text = self.JOB.read_text()
        schedule = re.search(r'^JOB_SCHEDULE="([^"]+)"', text, re.M).group(1).split()
        self.assertNotEqual(schedule[1], "2", schedule)
        self.assertEqual(schedule[2:4], ["*", "*"], schedule)
        self.assertTrue(schedule[4].isdigit(), schedule)


class PreviewCopyTest(unittest.TestCase):
    """system sd:16406: after the nightly backup, the preview dashboard's
    copy of the database follows the newest snapshot. A machine with no
    preview installed copies nothing. The pack's refresh_copy does the
    work; a stand-in records its arguments here."""

    JOB = EXAMPLES / "sd-preview-copy.job"
    PACK = """import os
def refresh_copy(roots, target, report=None):
    report(f"refresh {list(roots)} {target}")
    if os.environ.get("REFRESH_FAILS"):
        raise RuntimeError("refresh refused, the old copy stays")
    open(target, "w").write("new copy")
"""

    def run_job(self, plists, backup='SD_DB_BACKUP_DESTINATION="/snap/sd backups"\n', fails=""):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        pack = fx.tmp / "custom pack"
        (pack / "lib/sd_db").mkdir(parents=True)
        (pack / "lib/sd_db/__init__.py").touch()
        (pack / "lib/sd_db/preview_copy.py").write_text(self.PACK)
        python = pack / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        python.chmod(0o755)
        env_sh = fx.home / ".config/shell/env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{pack}"\n')
        agents = fx.home / "Library/LaunchAgents"
        agents.mkdir(parents=True, exist_ok=True)
        for prefix, body in plists.items():
            (agents / f"{prefix}.sd-dashboard.plist").write_bytes(
                body if isinstance(body, bytes) else plistlib.dumps(body))
        self.copy = fx.home / ".local/share/sd/preview.db"
        self.copy.parent.mkdir(parents=True)
        if fails:
            self.copy.write_text("old copy")
        if backup is not None:
            fx.write_job("sd-db-backup", f'JOB_SCHEDULE="manual"\nJOB_COMMAND="true"\n{backup}')
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        result = fx.exec_job(self.JOB.stem, extra_env={"REFRESH_FAILS": fails})
        return result.returncode, result.stdout + result.stderr

    LIVE = {"EnvironmentVariables": {"PATH": "/bin"}}
    PREVIEW = {"EnvironmentVariables": {"PATH": "/bin", "SD_PREVIEW": "15925"}}

    def test_no_preview_installed_exits_0_and_writes_nothing(self):
        for name, plists in (("no agent", {}), ("the live dashboard alone", {"local.live": self.LIVE}),
                             ("no environment", {"local.live": {}})):
            with self.subTest(name):
                rc, out = self.run_job(plists)
                self.assertEqual(rc, 0, out)
                self.assertIn("skipped: no preview dashboard is installed here", out)
                self.assertNotIn("refresh [", out)
                self.assertFalse(self.copy.exists())

    def test_an_installed_preview_gets_the_newest_snapshot(self):
        rc, out = self.run_job({"local.live": self.LIVE, "local.preview": self.PREVIEW})
        self.assertEqual(rc, 0, out)
        self.assertIn(f"refresh ['/snap/sd backups'] {self.copy}\n", out)
        self.assertEqual(self.copy.read_text(), "new copy")
        self.assertNotIn("SD_REPORT_ATTENTION", out)

    def test_a_replaced_placeholder_disk_is_the_snapshot_root(self):
        """REGRESSION (sd:16406 review): the backup example says to set the
        variable or replace its change-me disk; the second way failed."""
        backup = (EXAMPLES / "sd-db-backup.job").read_text()
        for nas in ("", 'SD_DB_BACKUP_NAS_FOLDER="/Volumes/Example Share/Backup"\n'):
            with self.subTest(nas=nas):
                rc, out = self.run_job({"local.preview": self.PREVIEW},
                                       nas + backup.replace("change-me-backup-disk", "Example Disk"))
                self.assertEqual(rc, 0, out)
                self.assertIn(f"refresh ['/Volumes/Example Disk/Backup/sd-backups'] {self.copy}\n", out)

    def test_a_failed_refresh_fails_the_run_and_leaves_the_old_copy(self):
        rc, out = self.run_job({"local.preview": self.PREVIEW}, fails="1")
        self.assertNotEqual(rc, 0, out)
        self.assertIn("refresh refused, the old copy stays", out)
        self.assertIn("SD_REPORT_ATTENTION: data safe, one step failed: preview copy\n", out)
        self.assertEqual(self.copy.read_text(), "old copy")

    def test_an_unknown_snapshot_root_or_agent_fails_the_run(self):
        """Unknown is no "not installed": a quiet pass leaves a stale copy."""
        for name, plists, backup in (
                ("no backup job", {"local.preview": self.PREVIEW}, None),
                ("a backup job with no root", {"local.preview": self.PREVIEW}, ""),
                ("a backup job that does not load", {"local.preview": self.PREVIEW}, "exit 3\n"),
                ("a damaged agent", {"local.preview": b"<plist><dict>"}, ""),
                ("an agent of another shape", {"local.preview": ["x"]}, "")):
            with self.subTest(name):
                rc, out = self.run_job(plists, backup)
                self.assertNotEqual(rc, 0, out)
                self.assertRegex(out, r"(?m)^failed: preview-copy: .*(SD_DB_BACKUP_DESTINATION|sd-dashboard\.plist)")
                self.assertFalse(self.copy.exists())


class FleetDriftWeeklyTest(unittest.TestCase):
    """system sd:16243: the weekly job reads `sd fleet stamp --dry-run
    --json` and reports the repositories the stamp can write and has not;
    the verb exits 3 whenever one repository is refused, as guests are."""

    JOB = EXAMPLES / "fleet-drift-weekly.job"
    CHANGE = {"path": ".claude/settings.json", "where": "tracked", "action": "create", "diff": "+x"}
    CLEAN = {"repo": "/r/clean", "slug": "org/clean", "changes": [], "refused": []}
    DRIFTED = {"repo": "/r/one", "slug": "org/one", "changes": [CHANGE], "refused": []}
    GUEST = {"repo": "/r/guest", "slug": "guest/two", "changes": [CHANGE],
             "refused": ["tracked files: you do not administer guest/two"]}

    def run_job(self, repos, rc=0):
        fx = Fixture()
        self.addCleanup(fx.destroy)
        sd = fx.tmp / "custom pack" / "bin" / "sd"
        sd.parent.mkdir(parents=True)
        sd.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$SD_MARKER"\nprintf "%s\\n" "$STAMP"\nexit "$STAMP_RC"\n')
        sd.chmod(0o755)
        env_sh = fx.home / ".config" / "shell" / "env.sh"
        env_sh.parent.mkdir(parents=True)
        env_sh.write_text(f'export SD_PACK_ROOT="{sd.parent.parent}"\n')
        fx.write_job(self.JOB.stem, self.JOB.read_text())
        marker = fx.tmp / "sd-calls"
        result = fx.exec_job(self.JOB.stem, extra_env={
            "SD_MARKER": str(marker), "STAMP_RC": str(rc),
            "STAMP": repos if isinstance(repos, str) else json.dumps({"dry_run": True, "repos": repos})})
        self.assertEqual(marker.read_text().splitlines(), ["fleet stamp --dry-run --json"])
        out = result.stdout + result.stderr
        return result.returncode, out, re.findall(r"(?m)^SD_REPORT_ATTENTION: (.*)$", out)

    def test_one_owned_repository_with_a_change_prints_one_attention_line(self):
        rc, out, attention = self.run_job([self.CLEAN, self.DRIFTED, self.GUEST], rc=3)
        self.assertEqual(rc, 0, out)
        self.assertEqual(attention, ["these repositories lack part of the fleet baseline: org/one; "
                                     "run `sd fleet stamp` in each checkout"])
        self.assertIn("org/one: .claude/settings.json\n", out)

    def test_refused_guests_alone_print_none(self):
        rc, out, attention = self.run_job([self.CLEAN, self.GUEST], rc=3)
        self.assertEqual((rc, attention), (0, []), out)
        self.assertIn("refused guest/two: tracked files: you do not administer guest/two\n", out)

    def test_the_line_is_the_same_whatever_the_order(self):
        """A changed line opens a second report beside the open one."""
        other = dict(self.DRIFTED, slug="", repo="/r/\u00fc\nx")
        lines = [self.run_job(repos)[2] for repos in ([self.DRIFTED, other], [other, self.DRIFTED])]
        self.assertEqual(lines[0], lines[1])
        self.assertEqual(lines[0], ["these repositories lack part of the fleet baseline: /r/\u00fc x, org/one; "
                                    "run `sd fleet stamp` in each checkout"])

    def test_a_dry_run_that_failed_or_does_not_read_fails_the_run(self):
        for name, repos, rc in (("usage error", [self.CLEAN], 2), ("no output", "", 0), ("not json", "x", 3),
                                ("no repositories", [], 0), ("repos an object", '{"repos": {}}', 0),
                                ("a list", "[]", 0), ("entry not an object", ["x"], 0),
                                ("no refused key", [{"slug": "org/one", "changes": []}], 0),
                                ("changes not objects", [dict(self.DRIFTED, changes=["x"])], 0),
                                ("changes a string", [dict(self.DRIFTED, changes="x")], 0)):
            with self.subTest(name):
                code, out, _attention = self.run_job(repos, rc=rc)
                self.assertNotEqual(code, 0, out)
                self.assertNotIn("SD_REPORT_ATTENTION: these", out)

    def test_it_is_weekly_and_off_the_02xx_slot(self):
        schedule = re.search(r'^JOB_SCHEDULE="([^"]+)"', self.JOB.read_text(), re.M).group(1).split()
        self.assertNotEqual(schedule[1], "2", schedule)
        self.assertEqual(schedule[2:4], ["*", "*"], schedule)
        self.assertTrue(schedule[4].isdigit(), schedule)
